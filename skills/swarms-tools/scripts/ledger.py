"""The Ledger: the record of every picked Item and posted PR, with its Target and what became of it.

Callers record a pick (add_pick), record a post (record_post), store why an Item ended (set_reason), bring the
outcomes over from GitHub (sync) and ask for reports (stats, unexplained, finished, rows). The file format, the
column list, the one file per machine, their union and the rules that merge two copies of a row stay in here.

The Ledger lives in the Tasks root, one file per machine under ledger/, and every read is the union of them. A
write happens inside tasks_root.write, so it is pulled first and pushed after. With `file`, a call reads and
writes the rows of that one file: no union, and no commit or push. A call that names a Lead still looks in the
Tasks root for that Item's DROPPED.md, and pulls it to look.

There is no active Target (docs/adr/0001-no-active-target.md). A row's Target is the one whose repo its PR is
in. A row with no PR and no recorded Target belongs to the Framework.

A refusal is a SystemExit whose message starts with FAIL. The one that asks for a first day to sync an empty
Ledger from keeps the wording it had before this file.
"""
from __future__ import annotations

import collections
import contextlib
import datetime as dt
import os
import re
import statistics
import tempfile
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Callable

import target
import tasks_root
from target import Target

TARGETS = target.load()
COLUMNS = ["listed", "item", "source", "type", "est_lines", "pr", "opened", "lines",
           "state", "merged", "hours", "reason", "brief", "later", "closed", "target", "updated"]
# sync writes this when the maintainer closed a PR without a word; the morning status asks Khalil for the reason.
NO_COMMENT = "closed with no comment from Kye"
# The morning status started asking why Kye closed a PR on this day; earlier closes keep the reason sync stored.
REASONS_START = dt.date(2026, 12, 5)
# How long after a merge a revert or someone's fix still counts against the PR, in the `later` column.
FOLLOW_UP_DAYS = 14
SIZE_BUCKETS = ((30, "under 30"), (100, "30 to 99"), (300, "100 to 299"), (None, "300 and up"))
PICK_FIELDS = ("listed", "item", "source", "est_lines")
# A pick in one of these states is settled: nobody opens a PR for it, and nobody looks it up again.
CLOSED_PICK_STATES = ("taken", "dropped")
GITHUB_FIELDS = ("pr", "type", "opened", "lines", "state", "merged", "hours", "later", "reason", "closed")
# The sources swarms-picks step 6 lists; stats group by the first word, so one spelling per kind.
SOURCE_FORMS = [r"issue #\d+", r"old issue #\d+", r"meeting \d{4}-\d{2}-\d{2}", "bounty", "kye request",
                "bug found by reading", "bug found by running", "deletion", "lint lead", r"sibling of #\d+",
                "style rule", "speed"]
SOURCE_ALIASES = re.compile(
    rf"(?:kye(?:'s)?[ -]issue|{re.escape(TARGETS[target.DEFAULT].code.repo.lower())}|issue)\s*#\s*(\d+)")


@dataclass(frozen=True)
class Outcome:
    """What GitHub holds for one PR of mine, as sync takes it."""

    number: int
    title: str
    kind: str  # the title's type, such as FIX
    body: str
    state: str  # open, merged or closed
    opened: dt.datetime
    merged: dt.datetime | None
    closed: dt.datetime | None
    lines: int  # added plus deleted
    changes_requested: bool
    later: str  # what undid it after it merged, or ""
    said: Callable[[], str]  # the maintainer's last words on it; asked only for a row with no reason yet


@dataclass(frozen=True)
class Taken:
    """Someone else's PR that closes the issue of a pick."""

    by: str
    number: int
    hours: float  # from the issue's opening to that PR's


# ---------------------------------------------------------------- the files


def path() -> Path:
    """This machine's Ledger file. The Ledger is every machine's file read as one."""
    return tasks_root.root() / "ledger" / f"{tasks_root.machine()}.tsv"


def _cell(value) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def _read(file: Path) -> list[dict]:
    if not file.exists():
        return []
    rows = []
    lines = file.read_text(encoding="utf-8").splitlines()
    header = lines[0].split("\t") if lines else COLUMNS
    for line in lines[1:]:
        if line.strip():
            values = line.split("\t")
            rows.append({c: (values[i] if i < len(values) else "") for i, c in enumerate(header)})
    return rows


def _write(file: Path, rows: list[dict]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    body = ["\t".join(COLUMNS)]
    for row in rows:
        body.append("\t".join(_cell(row.get(c, "")) for c in COLUMNS))
    fd, tmp = tempfile.mkstemp(dir=file.parent, prefix=".outcomes.", suffix=".tsv")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(body) + "\n")
        os.replace(tmp, file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _all_machines() -> list[dict]:
    """Every machine's file, this machine's first, as one list of rows."""
    mine = path()
    return _union([_read(f) for f in sorted(mine.parent.glob("*.tsv"), key=lambda f: (f != mine, f.name))])


def _signature(row: dict) -> tuple:
    return tuple(_cell(row.get(c)) for c in COLUMNS if c != "updated")


@contextlib.contextmanager
def _edit(message: str, file: Path | None = None):
    """Yield the Ledger's rows to change in place, then write them to this machine's file, commit and push.
    Changed and new rows get a fresh `updated` stamp. With `file`, that one file: no union and no git."""
    if file is not None:
        rows = _read(file)
        yield rows
        _write(file, rows)
        return
    with tasks_root.write(message):
        rows = _all_machines()
        before = {id(r): _signature(r) for r in rows}
        yield rows
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        changed = {id(r) for r in rows} != set(before) or not path().exists()
        for row in rows:
            row["target"] = _target_of(row)
            if before.get(id(row)) != _signature(row):
                row["updated"] = stamp
                changed = True
        if changed:
            _write(path(), rows)


def rows(file: Path | None = None) -> list[dict]:
    """The Ledger's rows, to read: each a dict of its columns. Pulled first, unless `file` names one file."""
    if file is not None:
        return _read(file)
    tasks_root.pull()
    return _all_machines()


# ---------------------------------------------------------------- one row per Item


def _source_form(text) -> str:
    """The source in its swarms-picks step 6 spelling, or an empty string when it has none."""
    text = _cell(text).lower().rstrip(".")
    alias = SOURCE_ALIASES.fullmatch(text)
    if alias:
        return f"issue #{alias.group(1)}"
    return text if any(re.fullmatch(form, text) for form in SOURCE_FORMS) else ""


def _infer_source(body: str) -> str:
    m = re.search(r"(?i)\b(?:closes|fixes|resolves|part of)\s+#(\d+)", body or "")
    return f"issue #{m.group(1)}" if m else ""


def lead_key(lead) -> str:
    """A Lead's path in one comparable form. A Lead is known by its path inside the Tasks root, since each machine
    keeps that root in its own place. Any other relative path sits under the Framework's code clone, where the
    tasks folder was before the Tasks root, whichever Target the command runs for."""
    lead = _cell(lead)
    if not lead:
        return ""
    if found := re.search(r"(?:^|/)(leads/\d{4}-\d\d-\d\d/[^/]+)$", lead.replace("\\", "/")):
        return found.group(1)
    file = Path(lead).expanduser()
    return os.path.normpath(str(file if file.is_absolute() else TARGETS[target.DEFAULT].code.clone() / file))


def _lead_slug(lead) -> str:
    """A Lead's file name without its number, in one spelling: 2-Agent_Run.md and 5-agent-run.md match.
    PureWindowsPath reads either machine's slashes."""
    stem = re.sub(r"^\d+-", "", PureWindowsPath(_cell(lead)).stem) if _cell(lead) else ""
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")


def _dropped_note(lead: str | None) -> Path | None:
    """The DROPPED.md an owner thread left in the task folder of this Lead's Item, if there is one."""
    if not lead:
        return None
    tasks_root.pull()
    note = tasks_root.root() / re.sub(r"^\d+-", "", PureWindowsPath(lead).stem) / "DROPPED.md"
    return note if note.is_file() else None


def _target_of(row: dict) -> str:
    """The Target whose code or docs repo the row's PR is in. A row with no PR keeps the Target it has, or
    belongs to the Framework: such rows were written before the API was a Target."""
    found = TARGETS.owning((row.get("pr") or "").partition("#")[0])[0]
    return found.name if found else row.get("target") or target.DEFAULT


def _dropped_row(t: Target, rows: list[dict], source, lead) -> dict | None:
    """The dropped row for the same issue of Target t or the same Lead slug, so a dropped Item isn't listed again."""
    issue = re.search(r"issue #(\d+)", _source_form(source))
    slug = _lead_slug(lead)
    return next((r for r in rows if r.get("state") == "dropped" and (
        (issue and re.search(rf"issue #{issue.group(1)}$", r.get("source") or "") and _target_of(r) == t.name)
        or (slug and _lead_slug(r.get("brief")) == slug))), None)


def _pick_for(rows: list[dict], lead) -> dict | None:
    key = lead_key(lead)
    return next((r for r in rows if key and not r.get("pr") and lead_key(r.get("brief")) == key), None)


def _fold_by_lead(rows: list[dict]) -> int:
    """Merge each unlinked pick into the PR row that shares its Lead, keeping the pick's planning fields."""
    folded = 0
    for row in [r for r in rows if r.get("pr")]:
        pick = _pick_for(rows, row.get("brief"))
        if pick is None:
            continue
        row.update({k: pick[k] for k in PICK_FIELDS if pick.get(k)})
        rows.remove(pick)
        folded += 1
    return folded


def _upsert(rows: list[dict], **fields) -> dict:
    """Update the row for this PR, Item or Lead, or add one. Empty values never overwrite."""
    pr, item = fields.get("pr"), fields.get("item")
    row = next((r for r in rows if pr and r.get("pr") == pr), None)
    if row is None and item:
        row = next((r for r in rows if r.get("item") == item and not r.get("pr")), None)
    if row is None and pr:
        row = _pick_for(rows, fields.get("brief"))
        if row is not None:  # the pick's title, source and estimate are what the Ledger ranks on
            fields = {k: v for k, v in fields.items() if k not in PICK_FIELDS or not row.get(k)}
    if row is None:
        row = {c: "" for c in COLUMNS}
        rows.append(row)
    for key, value in fields.items():
        value = _cell(value)  # whitespace-only counts as empty
        if value:
            row[key] = value
    if row.get("source"):
        row["source"] = _source_form(row["source"]) or row["source"]
    return row


def _same_row(rows: list[dict], other: dict) -> dict | None:
    """The row in `rows` that records the same PR or Item as `other`."""
    issue = re.fullmatch(r"issue #\d+", other.get("source") or "")
    return next((r for r in rows if other.get("pr") and r.get("pr") == other["pr"]), None) or next(
        (r for r in rows if not (r.get("pr") and other.get("pr")) and (
            (other.get("item") and r.get("item") == other["item"])
            or (issue and not r.get("pr") and not other.get("pr") and r.get("source") == other["source"]
                and _target_of(r) == _target_of(other)))), None)


def _fill_row(row: dict, other: dict) -> None:
    """Fill the row's gaps from another copy of it; a pick takes the GitHub columns of its PR."""
    if not row.get("pr") and (other.get("pr") or other.get("state") == "taken"):
        row.update({k: other[k] for k in GITHUB_FIELDS if other.get(k)})
    for key, value in other.items():
        if value and (not row.get(key) or (key == "source" and row[key] == "unknown")):
            row[key] = value


def _merge(rows: list[dict], others: list[dict]) -> list[dict]:
    """These rows plus another file's: one row per PR or Item, each gap filled from either copy."""
    out = [dict(r) for r in rows]
    for other in others:
        row = _same_row(out, other)
        if row is None:
            out.append(dict(other))
        else:
            _fill_row(row, other)
    return out


def _union(tables: list[list[dict]]) -> list[dict]:
    """Every machine's file as one Ledger. Each row is its newest copy (by `updated`), with gaps filled from
    older copies in other files. Between copies with the same or no stamp, a later state wins: merged or closed
    over open, then the newer close. Rows of one file are never merged with each other."""
    def newest(r: dict) -> tuple:
        state = r.get("state") or ""
        return (r.get("updated") or "", 0 if not state else 1 if state == "open" else 2,
                max(r.get("closed") or "", r.get("merged") or ""))
    copies = sorted(((newest(r), i, r) for i, rows in enumerate(tables) for r in rows),
                    key=lambda c: c[0], reverse=True)
    out, files = [], {}  # files[id(row)]: the files that row has a copy from
    for _, i, other in copies:
        row = _same_row([r for r in out if i not in files[id(r)]], other)
        if row is None:
            row = dict(other)
            out.append(row)
            files[id(row)] = set()
        else:
            _fill_row(row, other)
        files[id(row)].add(i)
    for row in out:
        row["target"] = _target_of(row)
    return sorted(out, key=lambda r: (r.get("listed") or "", r.get("opened") or "", r.get("pr") or ""))


# ---------------------------------------------------------------- picks, posts and reasons


def _local(ts: dt.datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    return ts.astimezone().strftime(fmt) if ts else ""


def add_pick(t: Target, item: str | None, *, kind: str | None = None, source: str | None = None,
             lead: str | None = None, est_lines: str | None = None, listed: str | None = None,
             pr: str | None = None, file: Path | None = None) -> str:
    """Record an Item the picks run listed for Target t, or with `pr` a PR that exists already. Returns the row
    as the file holds it, tab-separated. Refuses a source in no swarms-picks form, and an Item that was dropped
    before: the same issue of t, the same Lead under another number or spelling, or a DROPPED.md in its task
    folder."""
    if source and not _source_form(source):
        raise SystemExit(f"FAIL source {source!r} isn't one of the swarms-picks forms: "
                         "issue #N, old issue #N, meeting YYYY-MM-DD, bounty, kye request, bug found by reading, "
                         "bug found by running, deletion, lint lead, sibling of #N, style rule, speed")
    with _edit(f"Listed {item or pr}", file) as rows:
        dropped = None if pr else _dropped_row(t, rows, source, lead)
        note = None if pr else _dropped_note(lead)
        if dropped or note:
            why = f"{dropped.get('pr') or dropped['item']}: {dropped.get('reason')}" if dropped else f"the reason in {note}"
            raise SystemExit(f"FAIL this item was dropped before ({why}). "
                             "Take it out of the report and delete its lead, unless that reason is gone.")
        row = _upsert(rows, listed=listed or dt.date.today().isoformat(), item=item, source=source, type=kind,
                      est_lines=est_lines, pr=pr, brief=lead, state="listed" if not pr else None)
        row["target"] = row.get("target") or t.name  # a pick has no PR to name its Target yet
    return "\t".join(row.get(c, "") for c in COLUMNS)


def record_post(pr: str, title: str, *, kind: str, item: str | None = None, lead: str | None = None,
                source: str | None = None, est_lines: str | None = None, listed: str | None = None) -> Path:
    """Record that `pr` (repo#number) is open, on the row of the pick it came from: the same Item or the same
    Lead. A PR nobody picked gets a row of its own. Returns the file written."""
    with _edit(f"Posted {pr}") as rows:
        _upsert(rows, item=item or title, pr=pr, brief=lead, source=source, type=kind, est_lines=est_lines,
                listed=listed, state="open", opened=_local(dt.datetime.now(dt.timezone.utc)))
    return path()


def set_reason(t: Target, reason: str | None, *, pr: str | None = None, lead: str | None = None,
               dropped: bool = False, force: bool = False, file: Path | None = None) -> str:
    """Store why a PR was closed or an Item dropped, and return "<PR or Item>: <reason>". For a Lead, its
    DROPPED.md must be written; the row becomes dropped, as it does for a PR when `dropped`. A reason already
    stored stays unless `force`. "Unknown" is stored as `unknown`, which counts as an answer."""
    with _edit(f"Reason for {pr or lead}", file) as rows:
        if pr:
            row = next((r for r in rows if r.get("pr") == pr), None)
        else:  # an Item dropped at the spec step: its DROPPED.md comes first
            row = _pick_for(rows, lead) if _dropped_note(lead) else None
        if row is None or not _cell(reason):
            raise SystemExit(f"FAIL give --reason, and --pr as the ledger names it, like {t.code.repo}#4077, "
                             f"or --lead for a listed item whose DROPPED.md is written: {pr or lead!r}")
        if row.get("reason") not in ("", NO_COMMENT) and not force:
            raise SystemExit(f"FAIL {pr or row['item']} already has a reason: {row['reason']!r}. "
                             "Add --force to replace it.")
        reason = _cell(reason)
        row["reason"] = "unknown" if reason.lower().rstrip(".") == "unknown" else reason
        if dropped or not pr:
            row["state"] = "dropped"
    return f"{row.get('pr') or row['item']}: {row['reason']}"


def finished(leads: list[str]) -> dict[str, str]:
    """For each of these Leads whose Item has ended, how: its PR, or "dropped"."""
    done = {lead_key(r.get("brief")): r.get("pr") or "dropped" for r in rows()
            if r.get("pr") or r.get("state") == "dropped"}
    return {lead: done[lead_key(lead)] for lead in leads if lead_key(lead) in done}


# ---------------------------------------------------------------- outcomes from GitHub


def _take_outcomes(rows: list[dict], repo: str, outcomes: list[Outcome], since: dt.date) -> tuple[int, int]:
    """Bring the rows for my PRs in one repo up to date with what GitHub holds: (added, updated)."""
    added = updated = 0
    for o in outcomes:
        if o.opened.astimezone().date() < since:
            continue
        key = f"{repo}#{o.number}"
        row = next((r for r in rows if r.get("pr") == key), None) or \
            next((r for r in rows if r.get("item") == o.title and not r.get("pr")), None)
        if row is None:
            row = {c: "" for c in COLUMNS}
            rows.append(row)
            added += 1
        else:
            updated += 1
        # GitHub owns these columns, except that an owner thread's drop stands until the PR merges.
        kept = "dropped" if row.get("state") == "dropped" and o.state != "merged" else o.state
        row.update(pr=key, type=o.kind, opened=_local(o.opened), lines=str(o.lines), state=kept,
                   merged=_local(o.merged),
                   hours=str(round((o.merged - o.opened).total_seconds() / 3600, 1)) if o.merged else "",
                   closed=_local(o.closed) if o.state == "closed" else "")
        # These only fill gaps, so the picks run's values and hand edits survive.
        row["item"] = row.get("item") or o.title
        row["listed"] = row.get("listed") or _local(o.opened, "%Y-%m-%d")
        row["source"] = row.get("source") or _infer_source(o.body) or "unknown"
        row["later"] = o.later or row.get("later", "")
        # A stored reason stays: the maintainer's words, or Khalil's answer from the morning status.
        if not row.get("reason") and (o.state == "closed" or o.changes_requested):
            row["reason"] = o.said() or (NO_COMMENT if o.state == "closed" else "")
    return added, updated


def _mark_taken(rows: list[dict], since: dt.date, taken: Callable[[Target, int], Taken | None]) -> int:
    """Mark each pick whose issue someone else's PR closes as taken; returns how many changed."""
    marked = 0
    for row in rows:
        m = re.fullmatch(r"issue #(\d+)", row.get("source") or "")
        owner = TARGETS.get(row.get("target") or target.DEFAULT)  # the issue number is in the row's Target
        if not m or not owner or row.get("pr") or row.get("state") in CLOSED_PICK_STATES \
                or (row.get("listed") or "") < since.isoformat():
            continue
        found = taken(owner, int(m.group(1)))
        if found is None:
            continue
        # For a taken row, hours runs from the issue to the other person's PR.
        row.update(state="taken", hours=str(round(found.hours, 1)), reason=f"taken by {found.by} in #{found.number}")
        marked += 1
    return marked


def sync(outcomes: Callable[[Target, str, dt.date], list[Outcome]], taken: Callable[[Target, int], Taken | None],
         unread: type[Exception], since: dt.date | None = None, file: Path | None = None) -> tuple[int, int, list[str]]:
    """Bring the Ledger up to date with GitHub: (rows added, rows updated, the repos that couldn't be read).

    The caller reads GitHub. outcomes(t, repo, follow_from) gives the Outcome of every PR of mine in one of t's
    repos, with `later` worked out from the merges since follow_from. It raises `unread` when GitHub can't be
    read, and then that repo's rows stay as they were and the other repos still sync. taken(t, issue) gives
    someone else's PR that closes an issue of t's code repo, or None. `since` is the first day to include, by
    default the Ledger's oldest row.
    """
    with _edit("ledger sync", file) as rows:
        follow_from = since or dt.date.today() - dt.timedelta(days=FOLLOW_UP_DAYS + 1)
        if since is None:
            dates = [r["listed"] for r in rows if r.get("listed")] + [r["opened"][:10] for r in rows if r.get("opened")]
            if not dates:
                raise SystemExit("The ledger is empty. Backfill it first with --since YYYY-MM-DD.")
            since = dt.date.fromisoformat(min(dates))
        added = updated = 0
        failed: list[str] = []
        for t in TARGETS.values():  # every Target's code and docs repo
            for side in t.repos:
                try:
                    counts = _take_outcomes(rows, side.repo, outcomes(t, side.repo, follow_from), since)
                    added, updated = added + counts[0], updated + counts[1]
                except unread as e:  # reported; the other repos still sync
                    failed.append(f"{side.repo}: {e}")
        updated += _fold_by_lead(rows)
        for row in rows:
            form = _source_form(row.get("source"))
            if form and form != row.get("source"):
                row["source"] = form
                updated += 1
        updated += _mark_taken(rows, follow_from, taken)
        rows.sort(key=lambda r: (r.get("listed", ""), r.get("opened", ""), r.get("pr", "")))
        return added, updated, failed


# ---------------------------------------------------------------- reports


def _size_bucket(lines: int) -> str:
    for limit, name in SIZE_BUCKETS:
        if limit is None or lines < limit:
            return name
    return SIZE_BUCKETS[-1][1]


def stats(days: int | None, repo: str | None, mix: Callable[[list[str]], str], file: Path | None = None,
          add: tuple[Path, ...] | list[Path] = ()) -> str:
    """The retro's report: PRs and merges by repo, type, size and source, then the Items never opened, dropped
    or taken, the merges undone later and the reasons for each close.

    `days` keeps the rows listed in that many days, and `repo` the PRs of one repo in every table but the repo
    table. mix(repos) words the Mix, given the repo of each PR. `add` names other Ledger files to merge in.
    """
    found = rows(file)
    for other in add:
        found = _merge(found, _read(Path(other)))
    if days:
        start = (dt.date.today() - dt.timedelta(days=days)).isoformat()
        found = [r for r in found if (r.get("listed") or "") >= start]
    with_pr = [r for r in found if r.get("pr") and (not repo or r["pr"].startswith(repo + "#"))]

    def table(title: str, key, order: list[str] | None = None, among: list[dict] | None = None, rate: bool = False) -> list[str]:
        groups: dict[str, list[dict]] = collections.defaultdict(list)
        for r in with_pr if among is None else among:
            groups[key(r)].append(r)
        out = [f"| {title} | PRs | merged | open | closed |{' merge rate |' if rate else ''} median hours to merge |",
               "| --- " * (7 if rate else 6) + "|"]
        rank = {name: i for i, name in enumerate(order or [])}
        for name, group in sorted(groups.items(), key=lambda kv: (rank.get(kv[0], len(rank)), kv[0])):
            merged = [r for r in group if r["state"] == "merged"]
            hours = [float(r["hours"]) for r in merged if r.get("hours")]
            med = f"{statistics.median(hours):.1f}" if hours else ""
            out.append(f"| {name or '?'} | {len(group)} | {len(merged)} | "
                       f"{sum(r['state'] == 'open' for r in group)} | {sum(r['state'] == 'closed' for r in group)} | "
                       + (f"{len(merged) / len(group):.0%} | " if rate else "") + f"{med} |")
        return out

    lines = [f"{len(with_pr)} PRs, {sum(r['state'] == 'merged' for r in with_pr)} merged."]
    # The Mix covers every Target, whatever `repo` picks; docs PRs don't count.
    lines += [f"Code PRs opened: {mix([r['pr'].rsplit('#', 1)[0] for r in found if r.get('pr')])}."]
    # So do merge rate and hours per repo, named as the Discord list names them.
    def label(r: dict) -> str:
        name = r["pr"].rsplit("#", 1)[0]
        side = TARGETS.owning(name)[1]
        return side.label if side else name

    names = [target.DEFAULT] + [n for n in TARGETS if n != target.DEFAULT]
    lines += [""] + table("Repo", label, [side.label for n in names for side in TARGETS[n].repos],
                          [r for r in found if r.get("pr")], rate=True)
    lines += [""] + table("Type", lambda r: r.get("type", ""))
    lines += [""] + table("Size (lines changed)", lambda r: _size_bucket(int(r.get("lines") or 0)), [b for _, b in SIZE_BUCKETS])
    lines += [""] + table("Source", lambda r: ((r.get("source") or "unknown").split() or ["unknown"])[0])
    never = [r for r in found if not r.get("pr") and r.get("state") not in CLOSED_PICK_STATES]
    lines += ["", f"Listed but never opened: {len(never)}."]
    dropped = [r for r in found if r.get("state") == "dropped"]
    if dropped:
        per = collections.Counter(r.get("target") or target.DEFAULT for r in dropped)
        split = f" ({', '.join(f'{name} {n}' for name, n in per.items())})" if set(per) != {target.DEFAULT} else ""
        lines += ["", f"Dropped at the spec step: {len(dropped)}{split}."]
        lines += [f"- {r['pr'] + ' ' if r.get('pr') else ''}{r['item']}: {r.get('reason', '')}" for r in dropped]
    taken = [r for r in found if not r.get("pr") and r.get("state") == "taken"]
    if taken:
        waits = [float(r["hours"]) for r in taken if r.get("hours")]
        median = f", a median {statistics.median(waits):.1f} hours after the issue opened" if waits else ""
        lines += ["", f"Taken by others first: {len(taken)}{median}."]
        lines += [f"- {r['item']}: {r.get('reason', '')}" for r in taken]
    merged = [r for r in with_pr if r["state"] == "merged"]
    undone = [r for r in merged if r.get("later")]
    lines += ["", f"Reverted, or changed by someone's fix within {FOLLOW_UP_DAYS} days of merging: {len(undone)} of {len(merged)} merged."]
    lines += [f"- {r['pr']} {r['item']}: {r['later']}" for r in undone]
    # The closes are the precedents an Item spec's Merge case cites.
    closed = [r for r in with_pr if r["state"] == "closed"]
    asked = [r for r in with_pr if r["state"] != "closed" and r.get("reason")]
    for title, group in (("Closed, with the reason:", closed), ("Changes requested:", asked)):
        if group:
            lines += ["", title]
            lines += [f"- {r['pr']} {r['item']}: {r.get('reason') or 'no reason recorded'}" for r in group]
    return "\n".join(lines)


def unexplained(since: dt.date | None = None, file: Path | None = None) -> str:
    """The PRs closed on or after `since` (by default the day the status started asking) with no reason from
    the maintainer and no answer from Khalil, one a line, until a reason is stored."""
    since = since or REASONS_START
    found = [r for r in rows(file) if r.get("state") == "closed" and r.get("reason", "") in ("", NO_COMMENT)
             and (r.get("closed") or "")[:10] >= since.isoformat()]
    return "\n".join(f"{r['pr']} closed {r['closed']}: {r.get('item', '')}" for r in found) \
        or f"No PR closed without a reason since {since}."
