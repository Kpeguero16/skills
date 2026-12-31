"""The Council record: the item file, dispatches, saved verdicts and Khalil's decisions in one task folder.

The owner writes the record. Each reply echoes its dispatch, even if the spec changed. Callers use the functions
under "The record's interface" at the end, which take a task folder and plain values, and never read item.json's
keys. Nothing here reads beyond the task folder: a rule that needs a fact from GitHub takes it as an argument.
A refusal is a SystemExit whose message starts with FAIL.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from typing import NamedTuple

MODELS = {"proof": ("sol", "hydrogen"), "kye": ("opus", "sonnet"),
          "minimalist": ("hydrogen", "sol"), "portfolio": ("sonnet", "opus")}
STAND_INS = {"proof": "sonnet", "minimalist": "sonnet"}  # when neither of the seat's own models can run

TRIGGERS = ["public-api", "dependency", "size", "security"]


def require(ok, message):
    if not ok:
        raise SystemExit("FAIL " + message)


def read(path):
    require(path.is_file(), f"missing {path}")
    return path.read_text(encoding="utf-8")


def load(task):
    return json.loads(read(task / "item.json"))


def write(task, item):
    tmp = task / "item.json.tmp"
    tmp.write_text(json.dumps(item, indent=2) + "\n", encoding="utf-8")
    tmp.replace(task / "item.json")


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def revision(task, item):
    spec = read(task / "spec.md")
    require(spec.strip(), "empty spec")
    if item["mode"] == "new" and item.get("number"):
        spec = re.sub(rf"(?im)^Issue: #{item['number']}$", "Issue: new", spec, count=1)
    facts = {k: v for k, v in item.items() if k not in ("runs", "decisions", "number", "opened", "changes", "approved_at")}
    return digest(json.dumps(facts, sort_keys=True) + "\n" + spec)


def latest(item, rev):
    return {r["seat"]: r for r in item["runs"] if r["revision"] == rev}


def require_active(item, finishing=None):
    require(not any(d["result"] == "drop" for d in item["decisions"]), "dropped item")
    for run in item["runs"]:
        if run.get("standing") and finishing != (run["revision"], str(run["round"])):
            raise SystemExit(f"FAIL drop item, standing blocker from {run['seat']}")


def _dispatch(item, rev, seat, number, model):
    require_active(item, (rev, number))
    require(seat in MODELS and model in MODELS[seat] and model != item["owner"], f"invalid model for {seat}")
    previous = latest(item, rev).get(seat)
    require(not previous or "reply" in previous, "pending dispatch, use retry")
    runs = item["runs"]
    last = runs[-1] if runs else {}
    current = last.get("round", 0)
    requested = last.get("requested", False)
    ruling = number == "ruling"
    if ruling:
        require(current == 3 and previous and previous["round"] == 3 and previous.get("blocker")
                and not previous["ruling"] and not previous["standing"], "only a new round 3 blocker gets a ruling")
        n = 3
    else:
        require(number.isdecimal(), "invalid round")
        n = int(number)
        if last.get("revision") != rev:
            prior = last.get("revision")
            requested = any(_answer(item, kind, prior) == "change" for kind in ("split", "escalation"))
            if requested:
                require(n == current + 1, "requested revision needs the next round")
                require(not latest(item, rev), "requested revision needs a new spec")
            elif current and n == 1:
                # Rework or a trigger discovered during coding starts a fresh council.
                check_votes(item, prior)
            else:
                require(n == current + 1, "new revision needs the next round")
                require(current < 3 and not last.get("requested"), "revision needs Khalil's change request")
        else:
            require(not any(_answer(item, kind, rev) == "change" for kind in ("split", "escalation")),
                    "revise the spec first")
            require(n == current or (not requested and n == current + 1 and n <= 3), "invalid round")
            if n > current:
                require(round_finished(latest(item, rev)), "missing seat")
            if previous:
                require(previous["round"] < n and previous.get("verdict") == "CHANGES",
                        "only seats with open findings rerun")
    run = dict(seat=seat, round=n, requested=requested, ruling=ruling, model=model, revision=rev)
    header = f"{item['item']} {seat} {number} {model} {rev}"
    require(all(r["header"] != header for r in item["runs"]), "duplicate dispatch")
    item["runs"].append(dict(run, header=header, at=now()))
    return header


def next_model(item, seat, previous, unavailable):
    """One more try for the first model unless it's unavailable, then each model the seat hasn't tried this round."""
    if previous.get("attempt", 1) == 1 and not unavailable:
        return previous["model"]
    tried = {r["model"] for r in item["runs"]
             if all(r[k] == previous[k] for k in ("seat", "revision", "round", "ruling")) and "reply" not in r}
    return next((m for m in (*MODELS[seat], STAND_INS.get(seat)) if m and m != item["owner"] and m not in tried), None)


def _retry(item, rev, seat, model, words=None, unavailable=None):
    previous = latest(item, rev).get(seat)
    require(previous and "reply" not in previous, "no pending dispatch")
    count = previous.get("attempt", 1) + 1
    if words:
        # Khalil named a model outside the seat's pair, so keep his words with the run.
        # init keeps an owner it doesn't know as typed, so match names inside each other and refuse a bare vendor.
        owner = item["owner"]
        require(re.fullmatch("[a-z]+", model) and model not in owner and owner not in model
                and model not in ("claude", "gpt", "gemini"), f"invalid model for {seat}")
    else:
        expected = next_model(item, seat, previous, unavailable)
        require(expected, f"no model left for {seat}, stop and ask Khalil")
        require(model == expected, f"{seat} goes to {expected} next, ask Khalil before using another model")
    previous["failed"] = True
    header = f"{item['item']} {seat} retry-{count} {previous['round']} {model} {rev}"
    item["runs"].append(dict(previous, failed=False, header=header, model=model, attempt=count, substitute=words,
                             at=now()))
    if unavailable:
        previous["unavailable"] = unavailable
    return header


def _save(item, reply):
    lines = [line for line in reply.strip().splitlines() if line.strip()]
    require(len(lines) >= 2, "missing dispatch or verdict")
    header, verdict, *findings = lines
    run = next((r for r in item["runs"] if r["header"] == header and "reply" not in r and not r.get("failed")), None)
    require(run, "no matching dispatch")
    require(verdict in ("APPROVE", "CHANGES"), "expected APPROVE or CHANGES")
    levels, triggers = [], []
    for line in findings:
        if line.startswith("note "):
            continue
        level = line.split(" ")[0]
        if level == "trigger":
            name = line.split(" ")[1:2]
            require(name and name[0] in TRIGGERS and re.search(r"\S+:\d+\b|`.+`", line),
                    f"trigger needs one of {', '.join(TRIGGERS)} and command or file:line")
            triggers += name
            continue
        require(level in ("blocker", "should", "nit") and re.search(r"\S+:\d+\b|`.+`", line),
                "finding needs severity and command or file:line")
        levels.append(level)
    changes = bool({"blocker", "should"}.intersection(levels))
    require(changes == (verdict == "CHANGES") or levels and set(levels) == {"nit"}, "invalid findings")
    prior = [r for r in item["runs"] if r["seat"] == run["seat"] and r["revision"] == run["revision"]
             and "reply" in r]
    previous = {line for line in prior[-1]["reply"].splitlines() if line.startswith("blocker ")} if prior else set()
    resolved = {line.removeprefix("note resolved ") for line in findings if line.startswith("note resolved ")}
    upheld = previous - resolved or previous.intersection(findings)
    run["standing"] = "blocker" in levels and (
        run.get("requested") or run["round"] > 3 or run["ruling"] or bool(upheld)
    )
    run.update(reply=reply, verdict="CHANGES" if changes else "APPROVE", blocker="blocker" in levels)
    if triggers:
        run["triggers"] = triggers
    return run


def complete(votes):
    return len(votes) == len(MODELS) and all("verdict" in v for v in votes.values())


def round_finished(votes):
    if not complete(votes):
        return False
    current = max(v["round"] for v in votes.values())
    return all(v["round"] == current or v["verdict"] == "APPROVE" for v in votes.values())


def split(votes):
    return (round_finished(votes) and any(v["round"] >= 3 or v.get("requested") for v in votes.values())
            and not any(v["blocker"] for v in votes.values())
            and any(v["verdict"] == "CHANGES" for v in votes.values()))


def _round_votes(item, run):
    """The newest run of each seat that counts for this run's round. A ruling is for its one seat, and leaves the
    round's own votes as they were."""
    if run["ruling"]:
        return {run["seat"]: run}
    return {r["seat"]: r for r in item["runs"] if r["revision"] == run["revision"] and not r["ruling"]}


def _round_line(item, run, state, seats):
    name = f"round {run['round']}" + (" ruling" if run["ruling"] else "")
    return f"Council {name} {state} for {item['item']}: {seats}"


def _opening_line(item, run):
    """The commit line when this dispatch was the last one its round was due, else None."""
    votes = _round_votes(item, run)
    due = [s for s, v in votes.items() if v["round"] == run["round"]]
    # A seat still on an earlier round with open findings is due too.
    waiting = len(votes) < len(MODELS) or any(s not in due and v.get("verdict") != "APPROVE" for s, v in votes.items())
    if waiting and not run["ruling"]:
        return None
    return _round_line(item, run, "opened", ", ".join(due))


def _closing_line(item, run):
    """The commit line when this verdict was the last one its round was due, else None."""
    votes = _round_votes(item, run)
    if not run["ruling"] and not round_finished(votes):
        return None
    given = {s: v["verdict"] for s, v in votes.items() if v["round"] == run["round"]}
    changes = [s for s, verdict in given.items() if verdict == "CHANGES"]
    counts = [f"{len(given) - len(changes)} APPROVE"] if len(given) > len(changes) else []
    if changes:
        counts.append(f"{len(changes)} CHANGES ({', '.join(changes)})")
    return _round_line(item, run, "closed", ", ".join(counts))


def _answer(item, kind, rev):
    return next((d["result"] for d in reversed(item["decisions"])
                 if d["kind"] == kind and d["revision"] == rev), None)


def named_triggers(item):
    """Triggers a seat named. They stay on its run, since adding one to the item's own would void the votes."""
    return sorted({t for r in item["runs"] for t in r.get("triggers", ())} - set(item["triggers"]))


def summary(item, rev):
    votes = latest(item, rev)
    named = {s: " on Khalil's word" if v.get("substitute") else " standing in" if v["model"] == STAND_INS.get(s) else ""
             for s, v in votes.items()}
    seats = ", ".join(f"{s} {v.get('verdict', 'pending')} ({v['model']}{named[s]}, round {v['round']})"
                      for s, v in votes.items())
    found = named_triggers(item)
    return (f"Council {seats}. Changes: {item['changes'].get(rev, 'none')}"
            + (f". Triggers a seat named: {', '.join(found)}" if found else ""))


def check_votes(item, rev):
    votes = latest(item, rev)
    require_active(item)
    decision = _answer(item, "split", rev)
    require(decision != "change" and _answer(item, "escalation", rev) != "change", "change requested")
    if not (split(votes) and decision == "approve"):
        for seat in MODELS:
            require(votes.get(seat, {}).get("verdict") == "APPROVE", f"{seat} missing approval on {rev}")


def _check(item, rev, push=False):
    check_votes(item, rev)
    if item["ask"] or item["triggers"] or named_triggers(item):
        require(_answer(item, "escalation", rev) == "approve", f"missing escalation approval on {rev}")
    if push:
        require(item.get("number") or item["mode"] == "security", "missing recorded issue")
    return summary(item, rev)


def record_approval(task, item):
    """Keep the first time direction passed. Items from before approved_at existed have no key and stay without one,
    since a later approval would look like their first."""
    if item.get("approved_at", "") is not None:
        return
    try:
        _check(item, revision(task, item))
    except SystemExit:
        return
    item["approved_at"] = now()


def early_commits(approved_at, commits):
    """The SHAs of the commits written before direction was approved. Each commit has a `sha` and the time it
    was `written`, which is its author date, the one a rebase keeps."""
    if not approved_at:
        return []
    approved = dt.datetime.fromisoformat(approved_at)
    return [c.sha for c in commits if dt.datetime.fromisoformat(c.written.replace("Z", "+00:00")) < approved]


def _decide(task, item, rev, kind, result, question, answer):
    require(kind in ("split", "escalation", "issue") and result in ("approve", "change", "drop"), "bad decision")
    require(question.strip() and (answer or "").strip(), "give the question Khalil saw and his answer")
    votes = latest(item, rev)
    if kind == "split":
        require(_answer(item, kind, rev) != "change", "revise the spec first")
        last_blocker = round_finished(votes) and any(v["round"] == 3 and v["blocker"] and not v["standing"]
                                               for v in votes.values())
        require(split(votes) or (last_blocker and result != "approve"), "not a qualifying split")
    else:
        if kind == "escalation":
            require(_answer(item, kind, rev) != "change", "revise the spec first")
            check_votes(item, rev)
        else:
            _check(item, rev)
            require(item["mode"] == "new" and not item.get("number"), "not a new issue")
            draft = read(task / "issue.md")
            rev = digest(draft)
    require(rev in question, f"question must show revision {rev}")
    if kind == "issue":
        require(draft.strip() in question, "show the whole issue draft")
    item["decisions"].append(dict(kind=kind, result=result, revision=rev, question=question, answer=answer))


# ---------------------------------------------------------------- the record's interface

class Permit(NamedTuple):
    """What the record allows a publish: `legacy` when a legacy mark stands in for the council, the recorded
    issue's number, and when direction first passed (None for a record from before that time was kept)."""
    legacy: bool
    number: int | None
    approved_at: str | None


def _ordinary(task, target=None):
    """A record that isn't a legacy mark. `target` is the name a caller insists on, such as a --target typed on
    the command line."""
    item = load(task)
    require("legacy" not in item, "legacy PR only, use init for a rework")
    require(target is None or item["target"] == target, "target mismatch")
    return item


def _open(task, target=None, changes=None, edit=None):
    """An ordinary record and its direction revision, after `edit` changed its facts."""
    item = _ordinary(task, target)
    if edit:
        edit(item)
    rev = revision(task, item)
    if changes:
        item["changes"][rev] = changes
    return item, rev


def _keep(task, item):
    record_approval(task, item)
    write(task, item)


def init(task, target, source, owner, issue, repo="code", ask=False, triggers=(), changes=None):
    """Start the record, replacing only a legacy mark. `issue` is an issue number, "new" or "security".
    Returns the direction revision."""
    require(source and owner and issue, "give the source, the owner and the issue")
    if (task / "item.json").exists():
        require("legacy" in load(task), "item already exists")
    owner = owner.strip().lower()
    for family in sorted({model for pair in MODELS.values() for model in pair}):
        if re.search(rf"\b{family}\b", owner):
            owner = family
            break
    item = dict(item=task.resolve().name, target=target, source=source, owner=owner,
                repo=repo, mode=issue, runs=[], decisions=[], ask=ask, triggers=list(triggers), changes={},
                approved_at=None)
    if issue not in ("new", "security"):
        require(re.fullmatch("[1-9][0-9]*", issue), "invalid issue")
        item["number"] = int(issue)
    rev = revision(task, item)
    if changes:
        item["changes"][rev] = changes
    _keep(task, item)
    return rev


def update(task, triggers=(), ask=False, changes=None, target=None):
    """Add triggers, ask for Khalil, or record what the council changed. Returns the direction revision."""
    def edit(item):
        item["triggers"] = sorted(set(item["triggers"]) | set(triggers))
        item["ask"] |= ask

    item, rev = _open(task, target, changes, edit)
    _keep(task, item)
    return rev


def dispatch(task, seat, number, model, changes=None, target=None):
    """Record a seat's dispatch for a round, or for "ruling". Returns the header its reply must echo."""
    item, rev = _open(task, target, changes)
    header = _dispatch(item, rev, seat, str(number), model)
    _keep(task, item)
    return header


def retry(task, seat, model, words=None, unavailable=None, changes=None, target=None):
    """Send a pending seat to another model. `words` is Khalil's reply naming a model outside the seat's own,
    `unavailable` the usage limit or sign-in error that stopped the last one. Returns the new header."""
    item, rev = _open(task, target, changes)
    header = _retry(item, rev, seat, model, (words or "").strip() or None, (unavailable or "").strip() or None)
    _keep(task, item)
    return header


def save(task, reply, target=None):
    """Save a seat's whole reply as its verdict. Returns the commit line when it closes the round, else None."""
    item = _ordinary(task, target)
    run = _save(item, reply)
    _keep(task, item)
    return _closing_line(item, run)


def opening_line(task):
    """The commit line when the newest dispatch opened its round, None while a seat due is still undispatched."""
    item = load(task)
    return _opening_line(item, item["runs"][-1])


def decide(task, kind, result, question, answer, changes=None, target=None):
    """Record Khalil's answer on a split, an escalation or a new issue's draft. `question` is the text he saw."""
    item, rev = _open(task, target, changes)
    _decide(task, item, rev, kind, result, question or "", answer)
    _keep(task, item)


def status(task, changes=None, target=None):
    """The direction revision with the council line, then the issue text revision when there is a draft."""
    item, rev = _open(task, target, changes)
    lines = [f"{rev} {summary(item, rev)}"]
    if (task / "issue.md").exists():
        lines.append(f"Issue {digest(read(task / 'issue.md'))}")
    return lines


def check(task, push=False, changes=None, target=None):
    """The council line and the revision when the direction gate has passed, a refusal otherwise.
    `push` also needs the recorded issue."""
    item, rev = _open(task, target, changes)
    return f"{_check(item, rev, push)} {rev}"


def target_name(task):
    """The Target the record was started for."""
    return load(task)["target"]


def source(task):
    """The lead the item came from, None for a legacy mark."""
    return load(task).get("source")


def pending_seats(task):
    """The (seat, model, time) of each dispatch on the newest revision that has no verdict and hasn't failed. The
    time is in seconds, None for a dispatch from before it was kept."""
    runs = load(task).get("runs") or []
    return [(r["seat"], r["model"], dt.datetime.fromisoformat(r["at"]).timestamp() if r.get("at") else None)
            for r in runs
            if r["revision"] == runs[-1]["revision"] and "reply" not in r and not r.get("failed")]


def mark_legacy(task, target, prs):
    """Let a folder with no record publish only `prs`: an existing PR as {repo, number}, or the PRs of a
    manifest Khalil approved before the council existed."""
    require(not (task / "item.json").exists(), f"{task} already has an item or verdict")
    write(task, dict(target=target, legacy=prs))


def legacy_pr(task):
    """The existing PR, {repo, number}, that a legacy mark covers. None for any other record, or for none."""
    if not (task / "item.json").is_file():
        return None
    return next((pr for pr in load(task).get("legacy", []) if "number" in pr), None)


def may_publish(task, target, prs, security=False, posted=None):
    """Whether the item may publish these PRs, as a Permit or a refusal. `prs` is each PR's id, repo, head and
    base, `security` whether the manifest marks a security fix, and `posted` what GitHub holds for the only
    PR's branch, {number, state}, which a mark for an existing PR needs."""
    item = load(task)
    require(item["target"] == target, "item target mismatch")
    if "legacy" in item:
        allowed = item["legacy"]
        if any("number" in pr for pr in allowed):
            require(len(prs) == 1 and prs[0]["repo"] == allowed[0]["repo"] and posted
                    and posted["number"] == allowed[0]["number"] and posted["state"] == "OPEN",
                    "legacy covers only the existing PR")
        else:
            require(allowed == prs, "legacy covers only the approved manifest PRs")
        return Permit(True, None, None)
    _check(item, revision(task, item), push=True)
    existing = item["mode"].isdecimal()  # Kye's own issue can be public before its security fix
    require((item["mode"] == "security") == bool(security) or existing, "security exemption mismatch")
    require(item["repo"] == "code", "expected the code repo's issue")
    return Permit(False, item.get("number"), item.get("approved_at"))


def issue_to_open(task, repo, draft):
    """The text of the draft file in the task folder and its issue text revision, when the item may open it as a
    new issue on its code or docs repo."""
    item = load(task)
    require(item.get("mode") == "new" and not item.get("number") and item["repo"] == repo,
            "item needs no new issue in this repo")
    _check(item, revision(task, item))
    text = read(draft)
    rev = digest(text)
    require(_answer(item, "issue", rev) == "approve", f"missing issue approval on {rev}")
    return text, rev


def record_issue(task, number, rev):
    """Keep the number of the issue opened from the draft at issue text revision `rev`."""
    item = load(task)
    item.update(number=number, opened=rev)
    write(task, item)
