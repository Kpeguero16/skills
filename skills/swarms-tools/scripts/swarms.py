#!/usr/bin/env python3
"""Deterministic helpers for the swarms skills.

Standard library only, Python 3.10 or newer, macOS and Windows. Run it with
`python3 swarms.py <command>` (`py -3 swarms.py <command>` on Windows) and see
`--help` on each command. The skills in this repo call it so that agents stop
rewriting the same gh queries, scanners and checks every morning.
"""
from __future__ import annotations

import argparse
import ast
import collections
import concurrent.futures as cf
import contextlib
import datetime as dt
import difflib
import hashlib
import io
import json
import os
import platform
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tokenize
import urllib.parse
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

USER = "Kpeguero16"
SIZE_BUCKETS = ((30, "under 30"), (100, "30 to 99"), (300, "100 to 299"), (None, "300 and up"))
SCRIPT_DIR = Path(__file__).resolve().parent
SKILLS_DIR = SCRIPT_DIR.parent.parent


# ---------------------------------------------------------------- targets

# Each target's repos, branches, folders and labels live in swarms/profiles/<target>.json at the root of the
# skills repo, read through target.py next to this file. There is no active target
# (docs/adr/0001-no-active-target.md): main() picks one and passes it to whatever needs its facts.
sys.path.insert(0, str(SCRIPT_DIR))
try:
    import target
    import council
    TARGETS = target.load()
except ImportError as e:
    raise SystemExit(f"FAIL swarms.py can't import target.py from {SCRIPT_DIR} ({e}); it reads swarms/profiles/ "
                     "of the skills clone. Install the skills as links to the clone, not copies.")
except target.ProfileError as e:
    raise SystemExit(f"FAIL {e}")
import models  # noqa: E402
from target import Repo, Target  # noqa: E402

DEFAULT_TARGET = target.DEFAULT


def recorded_target(name: str | None, t: Target, typed: bool, what: str) -> Target:
    """The target a file such as publish.json recorded, which wins over the working tree's. A --target typed on
    the command line that names another fails; a file that recorded none takes the command's target."""
    if not name:
        return t
    if name not in TARGETS:
        raise SystemExit(f"FAIL {what} is for the unknown target {name!r}; the known targets are {', '.join(TARGETS)}")
    if typed and name != t.name:
        raise SystemExit(f"FAIL {what} is for the {name} target, but --target says {t.name}; "
                         f"drop --target or give --target {name}")
    return TARGETS[name]


def owner_repo(repo: str) -> Repo:
    """The code or docs repo of whichever target names `repo`. Fails for any other repo."""
    side = TARGETS.owning(repo)[1]
    if side is None:
        raise SystemExit(f"FAIL {repo} isn't a code or docs repo of any target")
    return side


# ---------------------------------------------------------------- paths


def _home_path(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or (Path.home() / default)).expanduser()


TASKS_REPO = f"{USER}/swarms-tasks"  # private; one clone per machine


def tasks_dir() -> Path:
    """The tasks root: a clone of TASKS_REPO holding reports, leads, specs, PR text, evidence and the ledger."""
    return _home_path("SWARMS_TASKS", "Documents/Programming/swarms-tasks")


def machine() -> str:
    """This machine's name, which names its ledger file."""
    system = platform.system()
    return os.environ.get("SWARMS_MACHINE") or {"Darwin": "mac", "Windows": "pc"}.get(system, system.lower())


def dropped_note(brief: str | None) -> Path | None:
    """The DROPPED.md an owner thread left in the task folder of this brief's item, if there is one."""
    if not brief:
        return None
    tasks_pull()
    note = tasks_dir() / re.sub(r"^\d+-", "", PureWindowsPath(brief).stem) / "DROPPED.md"
    return note if note.is_file() else None


def lead_slug(lead) -> str:
    """A lead's file name without its number, in one spelling: 2-Agent_Run.md and 5-agent-run.md match.
    PureWindowsPath reads either machine's slashes."""
    stem = re.sub(r"^\d+-", "", PureWindowsPath(clean_cell(lead)).stem) if clean_cell(lead) else ""
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")


def ledger_path() -> Path:
    """This machine's ledger file. ledger_rows() reads every machine's file as one ledger."""
    return tasks_dir() / "ledger" / f"{machine()}.tsv"


def venv_python(t: Target) -> Path:
    venv = t.code.clone() / ".venv"
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


# ---------------------------------------------------------------- gh


class GhError(RuntimeError):
    pass


# Failures worth one more try. Nov 4's status run died on a connection reset, and a
# Mac out of local ports says "can't assign requested address".
TRANSIENT = re.compile(
    r"can't assign requested address|connection reset|unexpected EOF|i/o timeout|"
    r"TLS handshake timeout|HTTP 50[234]|timed out|temporarily unavailable|"
    r"stream error|GOAWAY|connection refused",
    re.I,
)


def gh(*args, json_out: bool = True, timeout: int = 120, tries: int = 3, input: str | None = None):
    """Run gh with a timeout and retries on network errors. Raises GhError otherwise."""
    cmd = ["gh", *map(str, args)]
    err = ""
    for attempt in range(tries):
        try:
            p = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                input=input, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            err = f"timed out after {timeout}s"
        else:
            if p.returncode == 0:
                if not json_out:
                    return p.stdout
                return json.loads(p.stdout) if p.stdout.strip() else None
            err = (p.stderr or p.stdout).strip()
            if not TRANSIENT.search(err):
                break
        if attempt < tries - 1:
            time.sleep(5 * 3**attempt)
    shown = " ".join(cmd[:5]) + (" ..." if len(cmd) > 5 else "")
    raise GhError(f"{shown}: {err[:500]}")


def gh_pages(path: str) -> list:
    """GET a paginated REST list and flatten the pages."""
    pages = gh("api", "--paginate", "--slurp", path) or []
    out: list = []
    for page in pages:
        out.extend(page if isinstance(page, list) else [page])
    return out


def raw_file(repo: str, path: str, ref: str) -> str | None:
    """A file's text on a ref, or None when it doesn't exist there."""
    try:
        return gh("api", "-H", "Accept: application/vnd.github.raw+json",
                  f"repos/{repo}/contents/{path}?ref={ref}", json_out=False)
    except GhError as e:
        if "404" in str(e) or "Not Found" in str(e):
            return None
        raise


# ---------------------------------------------------------------- dates


def parse_day(text: str | None) -> dt.date:
    today = dt.date.today()
    if not text or text == "today":
        return today
    if text == "yesterday":
        return today - dt.timedelta(days=1)
    return dt.date.fromisoformat(text)


def day_range(day: dt.date, tz: dt.tzinfo | None = None) -> tuple[str, str]:
    """Local midnight to local midnight. Each end gets its own UTC offset, so DST days work."""
    if tz is None:
        start = dt.datetime.combine(day, dt.time(0, 0, 0)).astimezone()
        end = dt.datetime.combine(day, dt.time(23, 59, 59)).astimezone()
    else:
        start = dt.datetime.combine(day, dt.time(0, 0, 0), tzinfo=tz)
        end = dt.datetime.combine(day, dt.time(23, 59, 59), tzinfo=tz)
    return start.isoformat(), end.isoformat()


def parse_ts(text: str | None) -> dt.datetime | None:
    if not text:
        return None
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00"))


def local(ts: dt.datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    return ts.astimezone().strftime(fmt) if ts else ""


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# ---------------------------------------------------------------- titles, sizes


def pr_type(title: str) -> str:
    m = re.match(r"\s*\[([A-Za-z]+)\]", title or "")
    return m.group(1).upper() if m else ""


# Kye's #3841 table and #4044 rule: without triage rights, every label goes in the body's first line.
# The title types (to category labels) and areas (to the path prefixes the repo's .github/labeler.yml gives
# them) come from the target's profile.


def labels_line(t: Target, title: str, paths: list[str]) -> str:
    """The 'Labels:' line a swarms PR body starts with, or an empty string when the title has no category."""
    category = t.title_types.get(pr_type(title), [""])[0]
    if not category:
        return ""
    areas = sorted(area for area, prefixes in t.areas.items() if any(p.startswith(tuple(prefixes)) for p in paths))
    return "Labels: " + ", ".join([category, *areas, t.ai_label])


def labels_problem(t: Target, title: str, body: str, paths: list[str]) -> str:
    """What's wrong with a swarms PR body's Labels line, or an empty string when it's right."""
    want = labels_line(t, title, paths)
    if not want:
        return f"the title's type {pr_type(title) or '(none)'} has no category in #3841's table"
    first = (body or "").lstrip("\ufeff").split("\n", 1)[0].strip()
    return "" if first == want else f"must start with '{want}' (#4044), not {first[:50]!r}"


def size_bucket(lines: int) -> str:
    for limit, name in SIZE_BUCKETS:
        if limit is None or lines < limit:
            return name
    return SIZE_BUCKETS[-1][1]


# Kye, 2026-10-29: "you're changing five lines of code ... and then you're adding, like, 50 lines of tests".
# 20 non-blank lines: Kye merged tests of 13 and under without comment and flagged 28 and up.
# At 15 with blank lines counted, agents packed statements onto lines to fit (#3337, #3314).
# The floor comes from the target's profile.


def diff_files(text: str) -> list[tuple[str, int]]:
    """(path, non-blank lines added) for each file in a unified diff."""
    files: list[tuple[str, int]] = []
    in_hunk = False
    for line in text.splitlines():
        if line.startswith("diff --git "):
            files.append((line.rsplit(" b/", 1)[-1], 0))
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and files and line.startswith("+") and line[1:].strip():
            files[-1] = (files[-1][0], files[-1][1] + 1)
    return files


def budget_for(t: Target, files: list[tuple[str, int]]) -> tuple[int, int, int]:
    """(lines added under the source folder, lines added under tests/, the test budget)."""
    source = sum(n for path, n in files if path.startswith(f"{t.code.source}/"))
    tests = sum(n for path, n in files if path.startswith(f"{t.code.tests}/"))
    return source, tests, max(t.test_floor, source)


DISCORD_SPECIAL = re.compile(r"([_*~`|])")


def discord_escape(title: str) -> str:
    """Escape what Discord would turn into formatting: __init__ becomes underlined otherwise."""
    return DISCORD_SPECIAL.sub(lambda m: "\\" + m.group(1), title)


DISCORD_LIMIT = 2000  # Discord rejects a message of this many characters or more


def discord_messages(groups: dict[str, list[dict]], limit: float = DISCORD_LIMIT) -> list[str]:
    """The list as messages under the limit, split at line breaks. A section that goes on in the next
    message repeats its heading there. A repo with no PRs gets no heading."""
    messages: list[str] = []
    lines: list[str] = []
    for repo, prs in groups.items():
        side = TARGETS.owning(repo)[1]
        heading = f"**{side.label if side else repo}**"
        for i, pr in enumerate(sorted(prs, key=lambda p: p["createdAt"])):
            item = f"- {discord_escape(pr['title'])} - <{pr['url']}>"
            add = [item] if i else ([""] if lines else []) + [heading, item]
            if lines and len("\n".join(lines + add)) >= limit:
                messages.append("\n".join(lines))
                lines, add = [], [heading, item]
            lines += add
    return messages + (["\n".join(lines)] if lines else [])


# ---------------------------------------------------------------- lint


def unslop_vocabulary() -> list[str]:
    """Rule 7 of the unslop skill next to this one, minus the words it marks '(abstract)'."""
    path = SKILLS_DIR / "unslop" / "SKILL.md"
    if not path.exists():
        return []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"7\. \*\*AI vocabulary\.\*\* (.*)", line.strip())
        if m:
            words = m.group(1).split("Replace with")[0]
            out = []
            for w in words.split(","):
                w = w.strip().rstrip(".")
                if w and "(abstract)" not in w:
                    out.append(w)
            return out
    return []


def strip_code(text: str) -> str:
    """Blank out fenced code blocks and inline code, keeping line numbers."""
    out, fence = [], False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            out.append("")
            continue
        out.append("" if fence else re.sub(r"`[^`\n]*`", "", line))
    return "\n".join(out)


def lint_text(text: str, discord: bool = False, vocabulary: list[str] | None = None) -> list[tuple[int, str]]:
    """Findings as (line, message). Rule numbers point into the unslop skill."""
    found: list[tuple[int, str]] = []
    for i, line in enumerate(text.splitlines(), 1):
        if "—" in line:
            found.append((i, "em dash (unslop rule 13)"))
        if "–" in line:
            found.append((i, "en dash (unslop rule 13)"))
        if re.search("[‘’“”]", line):
            found.append((i, "curly quote (unslop rule 19)"))
    words = vocabulary if vocabulary is not None else unslop_vocabulary()
    if words:
        pattern = re.compile(r"\b(" + "|".join(map(re.escape, words)) + r")\b", re.I)
        for i, line in enumerate(strip_code(text).splitlines(), 1):
            for m in pattern.finditer(line):
                found.append((i, f"'{m.group(1)}' (unslop rule 7)"))
    if discord and len(text) >= 2000:
        found.append((0, f"{len(text)} characters; Discord rejects 2,000 or more"))
    return found


# ---------------------------------------------------------------- style

# The swarms CLAUDE.md asks for these in prose, and says of one: "Multi-line comment blocks keep
# arriving in PRs and keep getting removed." Only the lines a change adds are checked.
DIVIDER = re.compile(r"#\s*[-=*#~_]{4,}")
DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
STYLE_KINDS = {"backtick": "backtick in a docstring", "comment": "comment", "docstring": "no docstring", "type": "no type",
               "except": "bare except", "default": "mutable default", "name": "PEP 8 name"}
MUTABLE = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)


def added_lines(diff: str) -> dict[str, tuple[set[int], list[tuple[int, str]]]]:
    """Per new path in a unified diff: the line numbers it adds, and each line it removes with the
    new-file line number where it used to sit."""
    out: dict[str, tuple[set[int], list[tuple[int, str]]]] = {}
    path, n, in_hunk = None, 0, False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif not in_hunk and line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
            if path:
                out[path] = (set(), [])
        elif line.startswith("@@"):
            n, in_hunk = int(re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", line).group(1)), True
        elif in_hunk and path:
            if line.startswith("+"):
                out[path][0].add(n)
                n += 1
            elif line.startswith("-"):
                out[path][1].append((n, line[1:]))
            elif not line.startswith("\\"):
                n += 1
    return out


def style_findings(t: Target, path: str, text: str, added: set[int] | None,
                   removed: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """(line, what to fix) where the lines a change adds to one Python file break a swarms style rule.

    Backticks in docstrings, comment blocks and dividers count in every file. A missing docstring or
    type hint counts under swarms/ only, and only on a definition the change adds. With added None,
    every line counts, which is how picks finds old code to clean up. Where the target follows Google's
    guide and PEP 8, a bare except and a mutable default count in every file, and a new name under the
    source folder.
    """
    tree = ast.parse(text)
    lines = text.splitlines()
    found: list[tuple[int, str]] = []
    fresh = "new " if added is not None else ""
    if added is None:
        added = set(range(1, len(lines) + 1))

    # Whole-line comments. A line that starts with # inside a prompt string isn't one, so ask the tokenizer.
    comments = [tok.start[0] for tok in tokenize.generate_tokens(io.StringIO(text).readline)
                if tok.type == tokenize.COMMENT and not tok.line[: tok.start[1]].strip()
                and not tok.string.startswith("#!")]
    run: list[int] = []
    for n in [*comments, 0]:
        if run and n == run[-1] + 1:
            run.append(n)
            continue
        new = [x for x in run if x in added]
        if len(run) > 1 and new:
            found.append((new[0], f"comment block of {len(run)} lines; keep one short line, or move it into the docstring"))
        elif new and DIVIDER.match(lines[new[0] - 1].strip()):
            found.append((new[0], "divider comment; delete it"))
        run = [n]

    nested = {sub for node in ast.walk(tree) if isinstance(node, DEFS)
              for sub in ast.walk(node) if sub is not node and isinstance(sub, (*DEFS, ast.ClassDef))}
    google = t.style_guide == "google"
    # A method of a subclass may override a name its base chose, such as visit_Name or do_GET.
    overrides = {sub for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.bases for sub in node.body}
    for node in ast.walk(tree):
        if google and isinstance(node, ast.ExceptHandler) and node.type is None and node.lineno in added:
            found.append((node.lineno, "bare except; name the exceptions it handles"))
        if google and isinstance(node, (*DEFS, ast.Lambda)):
            found += [(d.lineno, "mutable default argument; default to None and build it inside the function")
                      for d in [*node.args.defaults, *node.args.kw_defaults] if d is not None and d.lineno in added
                      and (isinstance(d, MUTABLE) or isinstance(d, ast.Call) and isinstance(d.func, ast.Name)
                           and d.func.id in ("list", "dict", "set"))]
        if not isinstance(node, (ast.Module, ast.ClassDef, *DEFS)):
            continue
        first = node.body[0] if node.body else None
        doc = first if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
            and isinstance(first.value.value, str) else None
        if doc:
            found += [(n, "backtick in a docstring; write the name as plain words")
                      for n in range(doc.lineno, doc.end_lineno + 1) if n in added and "`" in lines[n - 1]]
        if isinstance(node, ast.Module) or not path.startswith(f"{t.code.source}/") or node.lineno not in added:
            continue
        is_class = isinstance(node, ast.ClassDef)
        keyword = "class" if is_class else "def"
        if any(added.issuperset(range(at, node.lineno + 1)) and len(old) - len(old.lstrip()) == node.col_offset
               and re.search(rf"\b{keyword}\s+{re.escape(node.name)}\b", old)
               for at, old in removed if at <= node.lineno):
            continue  # already there: the change replaces its first line where it stood, at the same depth
        if google and node not in overrides and (not re.match(r"_*[A-Z][^_]*$", node.name) if is_class
                                                 else node.name != node.name.lower()):
            found.append((node.lineno, f"{node.name} isn't a PEP 8 name; use {'CapWords' if is_class else 'snake_case'}"))
        accessor = any(isinstance(d, ast.Attribute) and d.attr in ("setter", "deleter") or
                       isinstance(d, ast.Name) and d.id == "overload" for d in node.decorator_list)
        if doc is None and not node.name.startswith("_") and node not in nested and not accessor:
            found.append((node.lineno, f"{fresh}public {'class' if is_class else 'function'} {node.name} has no docstring; "
                                       "write a short phrase, then Args and Returns"))
        if is_class:
            continue
        params = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        missing = [f"parameter {p.arg}" for i, p in enumerate(params)
                   if p.annotation is None and not (i == 0 and p.arg in ("self", "cls"))]
        missing += [f"parameter {stars}{p.arg}" for stars, p in (("*", node.args.vararg), ("**", node.args.kwarg))
                    if p and p.annotation is None]
        if node.returns is None and node.name != "__init__":
            missing.append("the return value")
        if missing:
            found.append((node.lineno, f"{fresh}function {node.name} has no type on {', '.join(missing)}"))
    return sorted(found)


# ---------------------------------------------------------------- PR facts

VIEW_FIELDS = (
    "number,title,url,state,author,isDraft,createdAt,updatedAt,mergedAt,closedAt,mergeable,"
    "mergeStateStatus,reviewDecision,additions,deletions,changedFiles,headRefOid,headRefName,"
    "baseRefName,labels,statusCheckRollup"
)


def search_prs(*filters: str, fields: str = "url,number,title,createdAt,state,repository") -> list[dict]:
    return gh("search", "prs", *filters, "--limit", "1000", "--json", fields) or []


def report_repos() -> list[str]:
    """Every target's code and docs repo, the default target first: the standup's and the Discord list's repos."""
    return [side.repo for n in target_names() for side in TARGETS[n].repos]


def target_names() -> list[str]:
    """Every target's name, the default target first."""
    return [DEFAULT_TARGET] + [n for n in TARGETS if n != DEFAULT_TARGET]


def prs_on_day(day: dt.date, repos: list[str] | None = None) -> dict[str, list[dict]]:
    """My PRs created on day, per repo: every target's repo that report_repos names, unless repos says."""
    start, end = day_range(day)
    out = {}
    for repo in report_repos() if repos is None else repos:
        out[repo] = search_prs("--author=@me", "--repo", repo, f"--created={start}..{end}",
                               fields="number,title,url,createdAt,state,labels")
    return out


def noise_checks(repo: str) -> frozenset[str]:
    """Checks that fail on every PR in a target's repo without starting a step; they never block readiness."""
    side = TARGETS.owning(repo)[1]
    return side.noise_checks if side else frozenset()


def check_results(rollup: list[dict] | None, repo: str) -> list[dict]:
    """Normalize statusCheckRollup into name/result pairs: pass, fail, pending, skip or noise."""
    results: dict[str, str] = {}
    for item in rollup or []:
        if item.get("__typename") == "StatusContext" or "context" in item:
            name = item.get("context", "")
            state = (item.get("state") or "").upper()
            result = {"SUCCESS": "pass", "PENDING": "pending", "EXPECTED": "pending"}.get(state, "fail")
        else:
            name = item.get("name", "")
            if (item.get("status") or "").upper() != "COMPLETED":
                result = "pending"
            else:
                conclusion = (item.get("conclusion") or "").upper()
                result = {"SUCCESS": "pass", "NEUTRAL": "pass", "SKIPPED": "skip"}.get(conclusion, "fail")
        if name in noise_checks(repo):
            result = "noise"
        # A rerun shows up twice; any pass among them wins over an older failure.
        if results.get(name) != "pass":
            results[name] = result
    return [{"name": n, "result": r} for n, r in sorted(results.items())]


_branch_checks: dict[str, dict[str, str]] = {}


def default_branch_checks(repo: str) -> dict[str, str]:
    """Check results on the default branch: the newest result per check name over the last 10 commits."""
    if repo in _branch_checks:
        return _branch_checks[repo]
    seen: dict[str, str] = {}
    try:
        side = TARGETS.owning(repo)[1]
        commits = gh("api", f"repos/{repo}/commits?sha={side.base if side else 'main'}&per_page=10") or []
        for c in commits:
            runs = gh("api", f"repos/{repo}/commits/{c['sha']}/check-runs?per_page=100") or {}
            for run in runs.get("check_runs", []):
                if run.get("status") != "completed" or run["name"] in seen:
                    continue
                seen[run["name"]] = "pass" if run.get("conclusion") in ("success", "neutral", "skipped") else "fail"
    except GhError as e:
        seen["__error__"] = str(e)
    _branch_checks[repo] = seen
    return seen


BOTS = {"coderabbitai", "github-actions", "dependabot", "copilot-pull-request-reviewer", "greptile-apps",
        "macroscopeapp", "cursor", "codecov", "sonarqubecloud", "netlify", "vercel", "mintlify"}


def is_bot(login: str) -> bool:
    login = (login or "").lower()
    return login.endswith("[bot]") or login.removesuffix("[bot]") in BOTS


def changed_lines(diff: str, sign: str) -> dict[str, list[str]]:
    """Lines a unified diff removes ("-") or adds ("+"), per path. Short lines like ')' are skipped."""
    out: dict[str, list[str]] = collections.defaultdict(list)
    header = "--- a/" if sign == "-" else "+++ b/"
    path = None
    for line in diff.splitlines():
        if line.startswith(header[:4]):
            path = line[6:] if line.startswith(header) else None
        elif line.startswith(sign) and not line.startswith(sign * 3) and path:
            text = line[1:].strip()
            if len(text) >= 12:
                out[path].append(text)
    return out


def removed_lines_by_file(diff: str) -> dict[str, list[str]]:
    return changed_lines(diff, "-")


# Kye turned down five PRs on 2026-11-22 that each added their own copy of one check: the logic belonged in one helper.
DEF_CHANGE = re.compile(r"^([+-])(\s*)(?:async\s+)?def\s+(\w+)\s*\(")
COPY_ADVICE = ("write the logic once in a shared helper that every place calls, in one PR; "
               "allow a name only when two functions should share it")


def added_defs(t: Target, diff: str) -> dict[str, dict]:
    """Per function name a unified diff adds under the target's source folder: its files, and whether it reads as a helper
    (private or module-level). A dunder is left out. So is a file that also removes the name, which is an edit,
    and one new file for each file that only removes it, which is a move."""
    found: dict[str, dict[str, bool]] = {}
    removed: dict[str, set[str]] = collections.defaultdict(set)
    path = ""
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = line.rsplit(" b/", 1)[-1]
            continue
        m = DEF_CHANGE.match(line)
        if not m or not (path.startswith(f"{t.code.source}/") and path.endswith(".py")):
            continue
        sign, indent, name = m.groups()
        if sign == "-":
            removed[name].add(path)
        elif not (name.startswith("__") and name.endswith("__")):
            helpers = found.setdefault(name, {})
            helpers[path] = helpers.get(path, False) or name.startswith("_") or not indent
    out = {}
    for name, helpers in found.items():
        files = set(helpers) - removed[name]
        if len(files) > len(removed[name] - set(helpers)):
            out[name] = {"files": files, "helper": any(helpers[path] for path in files)}
    return out


def defs_on_base(t: Target, where: Path, ref: str, names: list[str]) -> dict[str, set[str]]:
    """The files under the target's source folder at ref that define each name. It reads the ref and touches no checkout."""
    git(where, "rev-parse", "--verify", f"{ref}^{{commit}}")
    sp = "[[:space:]]"
    pattern = f"^{sp}*(async{sp}+)?def{sp}+({'|'.join(names)}){sp}*\\("
    out: dict[str, set[str]] = collections.defaultdict(set)
    for line in git(where, "grep", "-E", pattern, ref, "--", t.code.source, check=False).splitlines():
        path, _, text = line[len(ref) + 1:].partition(":")
        m = DEF_CHANGE.match("+" + text)
        if m and path.endswith(".py"):
            out[m.group(3)].add(path)
    return out


def defs_in_open_prs(t: Target, skip: int | None = None) -> dict[int, dict[str, set[str]]]:
    """The functions each of my open PRs in the target's code repo adds, as name -> files."""
    repo = t.code.repo
    prs = gh("pr", "list", "--repo", repo, "--author", USER, "--state", "open", "--limit", "100", "--json", "number") or []
    numbers = [p["number"] for p in prs if p["number"] != skip]
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        diffs = list(pool.map(lambda n: gh("pr", "diff", str(n), "--repo", repo, json_out=False), numbers))
    return {n: {name: e["files"] for name, e in added_defs(t, d).items()} for n, d in zip(numbers, diffs)}


def copy_findings(added: dict[str, dict], on_base: dict[str, set[str]], in_prs: dict[int, dict[str, set[str]]]) -> list[str]:
    """One line per function a change adds that already exists somewhere else. A method with a public name
    is compared only with my open PRs, because classes share names like run."""
    out = []
    for name, entry in sorted(added.items()):
        files = entry["files"]
        mine = ", ".join(sorted(files))
        if len(files) > 1:
            out.append(f"{name} is added to {len(files)} files: {mine}")
        base = sorted(on_base.get(name, set()) - files) if entry["helper"] else []
        if base:
            out.append(f"{name} is added in {mine}, and the base already defines it in {', '.join(base)}")
        for number, theirs in sorted(in_prs.items()):
            other = sorted(theirs.get(name, set()) - files)
            if other:
                out.append(f"{name} is added in {mine}, and my open PR #{number} adds it in {', '.join(other)}")
    return out


def copies_for(t: Target, diff: str, where: Path, ref: str, allow: set[str], skip: int | None = None,
               fetch: tuple[str, str] | None = None) -> list[str]:
    added = {name: entry for name, entry in added_defs(t, diff).items() if name not in allow}
    if not added:
        return []
    if fetch:
        git(where, "fetch", "--quiet", *fetch)
    return copy_findings(added, defs_on_base(t, where, ref, sorted(added)), defs_in_open_prs(t, skip))


def superseded(repo: str, number: int, base: str) -> str | None:
    """Return a reason when none of the lines the PR removes are still on the base branch."""
    diff = gh("pr", "diff", str(number), "--repo", repo, json_out=False)
    removed = removed_lines_by_file(diff)
    total = sum(len(v) for v in removed.values())
    if total < 3 or len(removed) > 10:
        return None
    still = 0
    for path, lines in removed.items():
        text = raw_file(repo, path, base)
        if text is None:
            continue
        have = {line.strip() for line in text.splitlines()}
        still += sum(1 for line in lines if line in have)
    if still == 0:
        return f"{base} no longer has any of the {total} lines this PR removes"
    return None


def pr_facts(url: str) -> dict:
    """Everything the status skill needs about one open PR, plus mechanical signals and a verdict hint."""
    fields = VIEW_FIELDS + ",body,reviews,comments,commits,latestReviews,reviewRequests,headRepositoryOwner"
    pr = gh("pr", "view", url, "--json", fields)
    repo = "/".join(url.split("/")[3:5])
    n = pr["number"]
    me = USER.lower()
    owner, side = TARGETS.owning(repo)
    pr["repo"], pr["target"] = repo, owner.name if owner else ""
    pr["checks"] = check_results(pr.pop("statusCheckRollup", None), repo)
    signals: list[str] = []
    hint = "wait"

    # A target whose profile says ci "none" has no CI that runs, so checks count neither for nor against a PR.
    counted = not owner or owner.ci != "none"
    failing = [c["name"] for c in pr["checks"] if c["result"] == "fail" and counted]
    pending = [c["name"] for c in pr["checks"] if c["result"] == "pending" and counted]
    pr_caused, also_on_base = [], []
    if failing and side:
        base_checks = default_branch_checks(repo)
        for name in failing:
            (also_on_base if base_checks.get(name) == "fail" else pr_caused).append(name)
    else:
        pr_caused = failing
    pr["ci"] = {"failing_pr_caused": pr_caused, "failing_also_on_base": also_on_base, "pending": pending}

    # Activity: who said what, and whether the last word belongs to someone other than me.
    events = []
    for c in pr.get("comments") or []:
        events.append(("comment", c["author"]["login"], c["createdAt"], c.get("body", "")))
    for r in pr.get("reviews") or []:
        events.append((f"review {r.get('state', '').lower()}", r["author"]["login"], r.get("submittedAt"), r.get("body", "")))
    try:
        for c in gh_pages(f"repos/{repo}/pulls/{n}/comments"):
            events.append(("inline comment", c["user"]["login"], c["created_at"], c.get("body", "")))
    except GhError as e:
        signals.append(f"inline comments unread: {e}")
    for c in pr.get("commits") or []:
        authors = [a.get("login") or a.get("name") or "" for a in c.get("authors") or []]
        events.append(("commit", authors[0] if authors else "", c.get("committedDate"), c.get("messageHeadline", "")))
    events = [e for e in events if e[2]]
    events.sort(key=lambda e: e[2])
    cutoff = now_utc() - dt.timedelta(hours=24)
    pr["activity_24h"] = [
        {"kind": k, "who": w, "at": local(parse_ts(t)), "text": (b or "")[:200]}
        for k, w, t, b in events if parse_ts(t) >= cutoff and not is_bot(w)
    ]
    humans = [e for e in events if not is_bot(e[1])]
    last_mine = max((e[2] for e in humans if e[1].lower() == me), default="")
    # An approval or a pushed commit asks nothing of me; a comment or a review with words might.
    unanswered = [e for e in humans if e[1].lower() != me and e[2] > last_mine
                  and e[0] not in ("commit", "review approved") and (e[3] or "").strip()]
    pr["unanswered"] = [{"kind": k, "who": w, "at": local(parse_ts(t)), "text": (b or "")[:300]} for k, w, t, b in unanswered]
    last = parse_ts(humans[-1][2]) if humans else parse_ts(pr["updatedAt"])
    pr["age_days"] = round((now_utc() - parse_ts(pr["createdAt"])).total_seconds() / 86400, 1)
    pr["idle_days"] = round((now_utc() - last).total_seconds() / 86400, 1)
    ai_label = owner.ai_label if owner else ""  # empty when the repo has no AI label
    pr["has_ai_label"] = any(label["name"] == ai_label for label in pr.get("labels") or []) if ai_label else None

    # Drift: commits on the base since the branch point that touch this PR's files.
    base = pr["baseRefName"]
    pr["behind_by"], pr["base_touched_files"] = None, []
    try:
        cmp = gh("api", f"repos/{repo}/compare/{base}...{pr['headRefOid']}")
        pr["behind_by"] = cmp.get("behind_by")
        mine_files = {f["filename"] for f in cmp.get("files") or []}
        if pr["behind_by"]:
            since = gh("api", f"repos/{repo}/compare/{cmp['merge_base_commit']['sha']}...{base}")
            pr["base_touched_files"] = sorted(mine_files & {f["filename"] for f in since.get("files") or []})
    except GhError as e:
        signals.append(f"compare failed: {e}")

    # A docs PR waits for the swarms PR it documents.
    pr["waits_on"], security_fixes = [], []  # code PRs it waits on; those that are security fixes get no docs PR
    code_repo = owner.code.repo if owner else None
    if owner and side is owner.docs:
        body = pr.get("body") or ""
        nums = set(re.findall(rf"github\.com/{re.escape(code_repo)}/pull/(\d+)", body))
        nums |= set(re.findall(rf"\b{re.escape(code_repo)}#(\d+)", body))  # "Merge after kyegomez/swarms#3124"
        for num in sorted(nums, key=int):
            try:
                code_pr = gh("pr", "view", num, "--repo", code_repo, "--json", "state,title,labels")
                state = code_pr["state"]
                if owner.security_docs and marks_security(code_pr.get("title") or "", [
                        label["name"] for label in code_pr.get("labels") or []]):
                    security_fixes.append(f"{code_repo}#{num}")
            except GhError as e:
                if "Could not resolve to a PullRequest" in str(e):
                    continue  # an issue, such as the one the framework PR closes; nothing waits on it
                state = "UNKNOWN"
            pr["waits_on"].append({"pr": f"{code_repo}#{num}", "state": state})

    if owner and side is owner.code and owner.docs_linked:  # the target's rule asks a Docs: line of every PR
        said = docs_line(pr.get("body") or "")
        security = marks_security(pr.get("title") or "", [label["name"] for label in pr.get("labels") or []])
        if security and owner.security_docs and not says_security_docs(owner, said):
            signals.append(f"security fix, which gets no docs PR, but its Docs: line says "
                           f"{'nothing' if said is None else repr(said[:100])} instead of '{owner.security_docs}'")
        elif not security and says_security_docs(owner, said):
            signals.append(f"Docs: {said}, but neither its title nor its labels mark it a security fix")
        else:
            signals.append("no Docs: line, which the target's rule asks of every PR" if said is None else f"Docs: {said[:100]}")

    gone = None
    if pr.get("deletions", 0) >= 3 and side:
        try:
            gone = superseded(repo, n, base)
        except GhError as e:
            signals.append(f"superseded check failed: {e}")

    conflicting = pr.get("mergeable") == "CONFLICTING" or pr.get("mergeStateStatus") == "DIRTY"
    if gone:
        hint, signals = "close", signals + [f"superseded: {gone}"]
    elif security_fixes:
        hint, signals = "close", signals + [f"documents a security fix, which gets no docs PR: {', '.join(security_fixes)}"]
    elif pr["waits_on"] and all(w["state"] == "CLOSED" for w in pr["waits_on"]):  # it documents code that never ships
        hint, signals = "close", signals + [f"closed without merging: {', '.join(w['pr'] for w in pr['waits_on'])}"]
    elif conflicting:
        hint, signals = "rebase", signals + ["conflicts with the base branch"]
    elif pr.get("reviewDecision") == "CHANGES_REQUESTED" or pr["unanswered"]:
        hint = "rework"
        if pr.get("reviewDecision") == "CHANGES_REQUESTED":
            signals.append("changes requested")
        for u in pr["unanswered"]:
            signals.append(f"unanswered {u['kind']} by {u['who']} at {u['at']}")
    elif pr_caused:
        hint, signals = "rework", signals + [f"failing here but not on {base}: {', '.join(pr_caused)}"]
    elif [w for w in pr["waits_on"] if w["state"] == "OPEN"]:
        hint, signals = "wait", signals + [f"waits on {', '.join(w['pr'] for w in pr['waits_on'])}"]
    elif pending:
        hint, signals = "wait", signals + [f"checks pending: {', '.join(pending)}"]
    elif pr["idle_days"] >= 3 and not pr.get("isDraft"):
        hint, signals = "nudge", signals + [f"no human activity for {pr['idle_days']} days"]
    if pr["base_touched_files"]:
        # Master moves daily, so this alone isn't a rebase; GitHub's mergeable state decides that.
        signals.append(f"{base} changed {', '.join(pr['base_touched_files'])} since the branch point")
    if owner and side is owner.code and pr["has_ai_label"] is False:
        signals.append(f"missing the {ai_label} label")
    pr["ready"] = (
        not pr.get("isDraft") and pr.get("mergeable") == "MERGEABLE"
        and pr.get("mergeStateStatus") not in ("BLOCKED", "DIRTY")
        and pr.get("reviewDecision") not in ("CHANGES_REQUESTED", "REVIEW_REQUIRED")
        and not pending and not pr_caused and not pr["unanswered"] and not gone
        and not any(w["state"] != "MERGED" for w in pr["waits_on"])
    )
    pr["hint"], pr["signals"] = hint, signals
    for key in ("comments", "reviews", "commits", "body"):
        pr.pop(key, None)
    return pr


MIX_DAYS = 7  # the status reports the mix over this many days


def code_mix(repos) -> dict[str, int]:
    """Code PRs per target, given the repo of each PR. Docs PRs and repos no profile names don't count."""
    counts = {name: 0 for name in TARGETS}
    for repo in repos:
        t, side = TARGETS.owning(repo)
        if t and side is t.code:
            counts[t.name] += 1
    return counts


def mix_text(counts: dict[str, int]) -> str:
    """'api 1 (25%), framework 3 (75%)': each target's count and share."""
    total = sum(counts.values())
    return ", ".join(f"{name} {n} ({n / total:.0%})" if total else f"{name} 0" for name, n in counts.items())


MIX_GOAL = {"framework": 5, "api": 5}  # the mix's goal, code PRs per target in every 10 (spec #43, section 5)


def lead_slots(found: dict[str, int], total: int = 10) -> tuple[dict[str, int], list[str]]:
    """Shortlist slots per target, reserved by MIX_GOAL, given how many real leads each target has.

    A target with too few leads gives its spare slots to the others, in MIX_GOAL order. The notes say
    which target fell short and who filled its slots, for the report.
    """
    goal = sum(MIX_GOAL.values())
    reserved = {t: total * MIX_GOAL.get(t, 0) // goal for t in found}
    reserved[max(reserved, key=lambda t: MIX_GOAL.get(t, 0))] += total - sum(reserved.values())
    slots = {t: min(n, reserved[t]) for t, n in found.items()}
    notes = [f"{t} had {found[t]} real lead{'s' * (found[t] != 1)} for its {reserved[t]} slot{'s' * (reserved[t] != 1)}."
             for t in found if found[t] < reserved[t]]
    spare = total - sum(slots.values())
    for t in sorted(found, key=lambda t: -MIX_GOAL.get(t, 0)):
        extra = min(spare, found[t] - slots[t])
        if extra > 0:
            slots[t] += extra
            spare -= extra
            notes.append(f"{t} leads fill the {extra} left over.")
    if spare:
        notes.append(f"The shortlist has {total - spare} items, not {total}.")
    return slots, notes


def collect_status(workers: int = 4) -> dict:
    errors: list[str] = []
    try:
        mine = search_prs("--author=@me", "--state=open")
    except GhError as e:
        return {"errors": [f"listing your open PRs failed, so this report is empty: {e}"], "prs": []}
    try:
        theirs = [p for p in search_prs(f"--owner={USER}", "--state=open") if p["url"] not in {m["url"] for m in mine}]
    except GhError as e:
        theirs, errors = [], errors + [f"listing others' PRs on your repos failed: {e}"]
    since = (now_utc() - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        merged = search_prs("--author=@me", f"--merged-at=>={since}", fields="url,number,title,repository,closedAt")
    except GhError as e:
        merged, errors = [], errors + [f"listing merged PRs failed: {e}"]
    week = (dt.date.today() - dt.timedelta(days=MIX_DAYS)).isoformat()
    try:
        opened = search_prs("--author=@me", f"--created=>={week}", fields="url,repository")
        mix = code_mix(p["repository"]["nameWithOwner"] for p in opened)
    except GhError as e:
        mix, errors = None, errors + [f"listing this week's PRs for the mix failed: {e}"]
    urls = [(p["url"], "mine") for p in mine] + [(p["url"], "theirs") for p in theirs]
    prs = []
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(pr_facts, url): (url, whose) for url, whose in urls}
        for fut in cf.as_completed(futures):
            url, whose = futures[fut]
            try:
                facts = fut.result()
                facts["whose"] = whose
                prs.append(facts)
            except GhError as e:
                errors.append(f"{url}: {e}")
    prs.sort(key=lambda p: (p["whose"], p["repo"], p["number"]))
    return {
        "generated": local(now_utc()),
        "counts": {"open": len(prs), "repos": len({p["repo"] for p in prs})},
        "mix": mix,
        "merged_24h": [{"pr": f"{p['repository']['nameWithOwner']}#{p['number']}", "title": p["title"], "url": p["url"]} for p in merged],
        "errors": errors,
        "prs": prs,
    }


# ---------------------------------------------------------------- ledger

LEDGER_COLUMNS = ["listed", "item", "source", "type", "est_lines", "pr", "opened", "lines",
                  "state", "merged", "hours", "reason", "brief", "later", "closed", "target", "updated"]
# sync writes this when Kye closed a PR without a word; the morning status asks Khalil for the reason.
NO_COMMENT = "closed with no comment from Kye"


def read_ledger(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    lines = path.read_text(encoding="utf-8").splitlines()
    header = lines[0].split("\t") if lines else LEDGER_COLUMNS
    for line in lines[1:]:
        if line.strip():
            values = line.split("\t")
            rows.append({c: (values[i] if i < len(values) else "") for i, c in enumerate(header)})
    return rows


SECRETS = [
    (re.compile(r"(?<=://)[^/\s@]+@"), "***@"),  # credentials in a URL
    # A quoted value goes up to its closing quote; an unquoted one, to the next space.
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:API_KEY|TOKEN|SECRET|PASSWORD))([\"']?\s*[=:]\s*)"
                r"(?:([\"'])(?:(?!\3).)*\3|[\"']?[^\s\"']+)"), r"\1\2\3***\3"),
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}"
                r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})"), "***"),
]


def redact(text: str) -> str:
    for pattern, repl in SECRETS:
        text = pattern.sub(repl, text)
    return text


def clean_cell(value) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def write_ledger(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = ["\t".join(LEDGER_COLUMNS)]
    for row in rows:
        body.append("\t".join(clean_cell(row.get(c, "")) for c in LEDGER_COLUMNS))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".outcomes.", suffix=".tsv")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(body) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- tasks repo

# swarms.py pulls the tasks clone before it reads and commits and pushes after it writes. Each machine writes
# only its own ledger file, so two machines' commits never touch the same lines and a rejected push is
# fixed by a rebase and another push.

class TasksSyncError(RuntimeError):
    pass


TASKS_MAX_BYTES = 2_000_000  # bigger files, such as full test logs, stay on the machine that wrote them
STALE_LOCK = 1800  # seconds; a lock this old belongs to a swarms.py that died
_HELD: dict[Path, int] = {}  # lock depth per tasks root, so a write inside a write doesn't wait on itself
_PULLED: set[Path] = set()


def is_clone(root: Path) -> bool:
    return (root / ".git").exists()


def names_tasks_repo(root: Path) -> bool:
    """Whether origin fetches from and pushes only to TASKS_REPO, as git resolves its URLs. A Windows path
    such as C:\\...\\Kpeguero16\\swarms-tasks.git counts, as its POSIX form does."""
    urls = [tasks_git(root, "remote", "get-url", *flags, "origin").stdout.splitlines()
            for flags in ([], ["--push", "--all"])]
    return all(urls) and all(target.repo_of(u) == TASKS_REPO.lower() for u in sum(urls, []))


def synced_clone(root: Path) -> bool:
    """Whether swarms.py commits and pulls in this root. A git checkout of another repo fails, so its files
    are never pushed to the wrong place."""
    if not is_clone(root):
        return False
    if not names_tasks_repo(root):
        raise TasksSyncError(f"tasks: {root}'s origin isn't {TASKS_REPO}, so nothing there is committed or pushed. "
                             "Set SWARMS_TASKS to a clone of it.")
    return True


def tasks_git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


@contextlib.contextmanager
def tasks_lock(root: Path, wait: float = 300):
    """One swarms.py at a time in a tasks root on this machine."""
    root = root.resolve()
    if _HELD.get(root):
        _HELD[root] += 1
        try:
            yield
        finally:
            _HELD[root] -= 1
        return
    lock = root / ".git" / "swarms.lock" if (root / ".git").is_dir() else root / ".swarms.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            with contextlib.suppress(OSError):
                if time.time() - lock.stat().st_mtime > STALE_LOCK:
                    lock.unlink()
                    continue
            if time.monotonic() > deadline:
                raise TasksSyncError(f"{lock} was held for {wait:.0f}s. Delete it if no swarms.py is running.")
            time.sleep(0.1)
    _HELD[root] = 1
    try:
        yield
    finally:
        _HELD.pop(root, None)
        lock.unlink(missing_ok=True)


def gitignore_escape(path: str) -> str:
    return "/" + re.sub(r"([\\\[\]*?!# ])", r"\\\1", path)


def commit_all(root: Path, message: str) -> bool:
    """Commit every change under the root, leaving out files over TASKS_MAX_BYTES. Returns whether it committed.

    A new big file is ignored on this machine. A tracked file that grew past the limit keeps its last committed
    copy in the repo, and git stops looking at this machine's bigger copy (skip-worktree), so it is never
    committed as a deletion and doesn't block a rebase."""
    tasks_git(root, "add", "-A")
    big = {}
    for kind in "AM":
        staged = tasks_git(root, "diff", "--cached", "--name-only", "-z", f"--diff-filter={kind}").stdout.split("\0")
        big.update({f: kind for f in staged
                    if f and (root / f).is_file() and (root / f).stat().st_size > TASKS_MAX_BYTES})
    if big:
        new = [f for f, kind in big.items() if kind == "A"]
        for f, kind in big.items():
            if kind == "A":
                tasks_git(root, "rm", "-q", "--cached", "--", f)
            else:
                tasks_git(root, "restore", "-q", "--staged", "--", f)
                tasks_git(root, "update-index", "--skip-worktree", "--", f)
        exclude = root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as out:
            out.write("".join(gitignore_escape(f) + "\n" for f in new))
        names = list(big)
        print(f"WARN tasks: {len(names)} files over {TASKS_MAX_BYTES // 1_000_000} MB stay on {machine()} only; "
              "the repo keeps the last committed copy of any that were already in it: "
              + ", ".join(names[:5]) + (" ..." if len(names) > 5 else ""), file=sys.stderr)
    if tasks_git(root, "diff", "--cached", "--quiet").returncode == 0:
        return False
    done = tasks_git(root, "commit", "-q", "-m", message)
    if done.returncode:
        raise TasksSyncError(f"tasks: git commit failed in {root}: {(done.stdout + done.stderr).strip()}")
    return True


def rebase_started(root: Path) -> bool:
    """Whether a rebase is in progress in the root, as when one stopped on a conflict."""
    return any((root / tasks_git(root, "rev-parse", "--git-path", d).stdout.strip()).exists()
               for d in ("rebase-merge", "rebase-apply"))


def rebase_on_remote(root: Path, again: bool = True) -> None:
    if tasks_git(root, "rev-parse", "-q", "--verify", "@{u}").returncode:
        return  # the remote branch doesn't exist yet
    done = tasks_git(root, "rebase", "-q", "@{u}")
    if not done.returncode:
        return
    said = (done.stdout + done.stderr).strip()
    if rebase_started(root):
        tasks_git(root, "rebase", "--abort")
        raise TasksSyncError(f"tasks: this machine and {TASKS_REPO} changed the same file, so the rebase in {root} "
                             f"stopped. Resolve it there by hand.\n{said}")
    # The rebase refused to start: another session sharing the clone wrote a file after this one committed.
    # Commit that too and try once more; never stash or discard another session's work.
    if again and commit_all(root, f"Files written on {machine()}"):
        return rebase_on_remote(root, again=False)
    raise TasksSyncError(f"tasks: the rebase in {root} didn't start, most likely because another session changed "
                         f"a file there after this one committed. Run the command again.\n{said}")


def require_tasks_root(root: Path) -> None:
    """Fail when the default tasks root is missing, so a read doesn't see an empty ledger and a write doesn't
    make a plain folder where the clone belongs. A SWARMS_TASKS root may be a plain folder."""
    if not root.exists() and not os.environ.get("SWARMS_TASKS"):
        raise TasksSyncError(f"no tasks root at {root}. Clone {TASKS_REPO} there, or set SWARMS_TASKS.")


def tasks_pull(root: Path | None = None, again: bool = False) -> None:
    """Commit what's lying in the tasks clone, then rebase it on the remote. Once per process unless again."""
    root = (root or tasks_dir()).resolve()
    require_tasks_root(root)
    if not synced_clone(root) or (root in _PULLED and not again):
        return
    with tasks_lock(root):
        commit_all(root, f"Files written on {machine()}")
        fetched = tasks_git(root, "fetch", "-q", "origin")
        if fetched.returncode:
            print(f"WARN tasks: couldn't fetch, so {root} reads its last copy: {fetched.stderr.strip()}",
                  file=sys.stderr)
            return
        rebase_on_remote(root)
    _PULLED.add(root)


def tasks_push(root: Path, tries: int = 5) -> bool:
    """Push the tasks clone. A rejected push is rebased on the remote and pushed again."""
    if tasks_git(root, "rev-list", "--count", "@{u}..HEAD").stdout.strip() == "0":
        return True
    for attempt in range(tries):
        done = tasks_git(root, "push", "-q", "-u", "origin", "HEAD")
        if done.returncode == 0:
            return True
        if not re.search(r"rejected|fetch first|non-fast-forward|cannot lock ref|failed to update ref", done.stderr):
            break
        time.sleep(random.uniform(0, 0.3 * (attempt + 1)))
        tasks_git(root, "fetch", "-q", "origin")
        rebase_on_remote(root)
    print(f"WARN tasks: committed in {root} but not pushed; the next write sends it. "
          f"{(done.stdout + done.stderr).strip()}", file=sys.stderr)
    return False


@contextlib.contextmanager
def tasks_write(message: str):
    """Hold the lock and pull, yield the tasks root, then commit everything under it and push."""
    root = tasks_dir()
    require_tasks_root(root)
    root.mkdir(parents=True, exist_ok=True)
    with tasks_lock(root):
        tasks_pull(root, again=True)
        yield root
        if synced_clone(root):
            commit_all(root, message)
            tasks_push(root)


def ledger_files() -> list[Path]:
    """Every machine's ledger file, this machine's first."""
    mine = ledger_path()
    return sorted(mine.parent.glob("*.tsv"), key=lambda f: (f != mine, f.name))


def ledger_rows() -> list[dict]:
    """The ledger: every machine's file, pulled first, as one list of rows."""
    tasks_pull()
    return ledger_union([read_ledger(f) for f in ledger_files()])


def row_signature(row: dict) -> tuple:
    return tuple(clean_cell(row.get(c)) for c in LEDGER_COLUMNS if c != "updated")


@contextlib.contextmanager
def ledger_edit(message: str, path: Path | None = None):
    """Yield the ledger's rows to change in place, then write them to this machine's file, commit and push.
    Changed and new rows get a fresh `updated` stamp. With `path`, that one file: no union and no git."""
    if path is not None:
        rows = read_ledger(path)
        yield rows
        write_ledger(path, rows)
        return
    with tasks_write(message):
        rows = ledger_union([read_ledger(f) for f in ledger_files()])
        before = {id(r): row_signature(r) for r in rows}
        yield rows
        stamp = now_utc().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        changed = {id(r) for r in rows} != set(before) or not ledger_path().exists()
        for row in rows:
            row["target"] = target_of(row)
            if before.get(id(row)) != row_signature(row):
                row["updated"] = stamp
                changed = True
        if changed:
            write_ledger(ledger_path(), rows)


PICK_FIELDS = ("listed", "item", "source", "est_lines")
# A pick in one of these states is settled: nobody opens a PR for it, and nobody looks it up again.
CLOSED_PICK_STATES = ("taken", "dropped")

# The sources swarms-picks step 6 lists; stats group by the first word, so one spelling per kind.
SOURCE_FORMS = [r"issue #\d+", r"old issue #\d+", r"meeting \d{4}-\d{2}-\d{2}", "bounty", "kye request",
                "bug found by reading", "bug found by running", "deletion", "lint lead", r"sibling of #\d+",
                "style rule", "speed"]
SOURCE_ALIASES = re.compile(rf"(?:kye(?:'s)?[ -]issue|{re.escape(TARGETS[DEFAULT_TARGET].code.repo.lower())}|issue)\s*#\s*(\d+)")


def source_form(text) -> str:
    """The source in its swarms-picks step 6 spelling, or an empty string when it has none."""
    text = clean_cell(text).lower().rstrip(".")
    alias = SOURCE_ALIASES.fullmatch(text)
    if alias:
        return f"issue #{alias.group(1)}"
    return text if any(re.fullmatch(form, text) for form in SOURCE_FORMS) else ""


def brief_key(brief) -> str:
    """A brief path in one comparable form. A lead is known by its path inside the tasks root, since each machine
    keeps that root in its own place. Any other relative path sits under the Framework's code clone, where the
    tasks folder was before the tasks root, whichever target the command runs for."""
    brief = clean_cell(brief)
    if not brief:
        return ""
    if lead := re.search(r"(?:^|/)(leads/\d{4}-\d\d-\d\d/[^/]+)$", brief.replace("\\", "/")):
        return lead.group(1)
    path = Path(brief).expanduser()
    return os.path.normpath(str(path if path.is_absolute() else TARGETS[DEFAULT_TARGET].code.clone() / path))


def dropped_row(t: Target, rows: list[dict], source, lead) -> dict | None:
    """The dropped row for the same issue of target t or the same lead slug, so a dropped item isn't listed again."""
    issue = re.search(r"issue #(\d+)", source_form(source))
    slug = lead_slug(lead)
    return next((r for r in rows if r.get("state") == "dropped" and (
        (issue and re.search(rf"issue #{issue.group(1)}$", r.get("source") or "") and target_of(r) == t.name)
        or (slug and lead_slug(r.get("brief")) == slug))), None)


def pick_for(rows: list[dict], brief) -> dict | None:
    key = brief_key(brief)
    return next((r for r in rows if key and not r.get("pr") and brief_key(r.get("brief")) == key), None)


def fold_by_brief(rows: list[dict]) -> int:
    """Merge each unlinked pick into the PR row that shares its brief, keeping the pick's planning fields."""
    folded = 0
    for row in [r for r in rows if r.get("pr")]:
        pick = pick_for(rows, row.get("brief"))
        if pick is None:
            continue
        row.update({k: pick[k] for k in PICK_FIELDS if pick.get(k)})
        rows.remove(pick)
        folded += 1
    return folded


def ledger_upsert(rows: list[dict], **fields) -> dict:
    """Update the row for this PR, item or brief, or add one. Empty values never overwrite."""
    pr, item = fields.get("pr"), fields.get("item")
    row = next((r for r in rows if pr and r.get("pr") == pr), None)
    if row is None and item:
        row = next((r for r in rows if r.get("item") == item and not r.get("pr")), None)
    if row is None and pr:
        row = pick_for(rows, fields.get("brief"))
        if row is not None:  # the pick's title, source and estimate are what the ledger ranks on
            fields = {k: v for k, v in fields.items() if k not in PICK_FIELDS or not row.get(k)}
    if row is None:
        row = {c: "" for c in LEDGER_COLUMNS}
        rows.append(row)
    for key, value in fields.items():
        value = clean_cell(value)  # whitespace-only counts as empty
        if value:
            row[key] = value
    if row.get("source"):
        row["source"] = source_form(row["source"]) or row["source"]
    return row


GITHUB_FIELDS = ("pr", "type", "opened", "lines", "state", "merged", "hours", "later", "reason", "closed")


def same_row(rows: list[dict], other: dict) -> dict | None:
    """The row in `rows` that records the same PR or item as `other`."""
    issue = re.fullmatch(r"issue #\d+", other.get("source") or "")
    return next((r for r in rows if other.get("pr") and r.get("pr") == other["pr"]), None) or next(
        (r for r in rows if not (r.get("pr") and other.get("pr")) and (
            (other.get("item") and r.get("item") == other["item"])
            or (issue and not r.get("pr") and not other.get("pr") and r.get("source") == other["source"]
                and target_of(r) == target_of(other)))), None)


def fill_row(row: dict, other: dict) -> None:
    """Fill the row's gaps from another copy of it; a pick takes the GitHub columns of its PR."""
    if not row.get("pr") and (other.get("pr") or other.get("state") == "taken"):
        row.update({k: other[k] for k in GITHUB_FIELDS if other.get(k)})
    for key, value in other.items():
        if value and (not row.get(key) or (key == "source" and row[key] == "unknown")):
            row[key] = value


def merge_ledgers(rows: list[dict], others: list[dict]) -> list[dict]:
    """This ledger plus another machine's: one row per PR or item, each gap filled from either copy."""
    out = [dict(r) for r in rows]
    for other in others:
        row = same_row(out, other)
        if row is None:
            out.append(dict(other))
        else:
            fill_row(row, other)
    return out


def target_of(row: dict) -> str:
    """The target whose code or docs repo the row's PR is in. A row with no PR keeps the target it has, or
    belongs to the Framework: such rows were written before the API was a target."""
    found = TARGETS.owning((row.get("pr") or "").partition("#")[0])[0]
    return found.name if found else row.get("target") or DEFAULT_TARGET


def ledger_union(tables: list[list[dict]]) -> list[dict]:
    """Every machine's ledger file as one ledger. Each row is its newest copy (by `updated`), with gaps filled
    from older copies in other files. Between copies with the same or no stamp, a later state wins: merged or
    closed over open, then the newer close. Rows of one file are never merged with each other."""
    def newest(r: dict) -> tuple:
        state = r.get("state") or ""
        return (r.get("updated") or "", 0 if not state else 1 if state == "open" else 2,
                max(r.get("closed") or "", r.get("merged") or ""))
    copies = sorted(((newest(r), i, r) for i, rows in enumerate(tables) for r in rows),
                    key=lambda c: c[0], reverse=True)
    out, files = [], {}  # files[id(row)]: the files that row has a copy from
    for _, i, other in copies:
        row = same_row([r for r in out if i not in files[id(r)]], other)
        if row is None:
            row = dict(other)
            out.append(row)
            files[id(row)] = set()
        else:
            fill_row(row, other)
        files[id(row)].add(i)
    for row in out:
        row["target"] = target_of(row)
    return sorted(out, key=lambda r: (r.get("listed") or "", r.get("opened") or "", r.get("pr") or ""))


def taken_by_others(rows: list[dict], since: dt.date) -> int:
    """Mark each pick whose issue someone else's PR closes as taken; returns how many changed."""
    marked = 0
    for row in rows:
        m = re.fullmatch(r"issue #(\d+)", row.get("source") or "")
        owner = TARGETS.get(row.get("target") or DEFAULT_TARGET)  # the issue number is in the row's target
        if not m or not owner or row.get("pr") or row.get("state") in CLOSED_PICK_STATES \
                or (row.get("listed") or "") < since.isoformat():
            continue
        try:
            issue = gh("issue", "view", m.group(1), "--repo", owner.code.repo,
                       "--json", "createdAt,closedByPullRequestsReferences")
            prs = [gh("pr", "view", ref["url"], "--json", "number,author,createdAt")
                   for ref in issue.get("closedByPullRequestsReferences") or []]
        except GhError:
            continue
        if not prs or any(p["author"]["login"] == USER for p in prs):
            continue
        first = min(prs, key=lambda p: p["createdAt"])
        hours = (parse_ts(first["createdAt"]) - parse_ts(issue["createdAt"])).total_seconds() / 3600
        # For a taken row, hours runs from the issue to the other person's PR.
        row.update(state="taken", hours=str(round(hours, 1)), reason=f"taken by {first['author']['login']} in #{first['number']}")
        marked += 1
    return marked


def maintainer_reason(t: Target, repo: str, number: int) -> str:
    """The last thing t's maintainer wrote on a PR in one of t's repos, as the ledger's reason."""
    data = gh("pr", "view", str(number), "--repo", repo, "--json", "reviews,comments")
    maintainer = t.maintainer
    said = [(c["createdAt"], c.get("body", "")) for c in data.get("comments") or [] if c["author"]["login"] == maintainer]
    said += [(r.get("submittedAt") or "", r.get("body", "")) for r in data.get("reviews") or [] if r["author"]["login"] == maintainer]
    said = [s for s in said if (s[1] or "").strip()]
    return clean_cell(sorted(said)[-1][1])[:300] if said else ""


def infer_source(body: str) -> str:
    m = re.search(r"(?i)\b(?:closes|fixes|resolves|part of)\s+#(\d+)", body or "")
    return f"issue #{m.group(1)}" if m else ""


# Kye reverts with GitHub's Revert button, which opens a PR whose body is "Reverts <repo>#N".
REVERTS = re.compile(r"\bReverts (?:[\w.-]+/[\w.-]+)?#(\d+)")
FOLLOW_UP_DAYS = 14


def undone_later(t: Target, mine: list[dict], merged: list[dict], diffs_of) -> dict[int, str]:
    """What became of my merged PRs: {number: "reverted by #N" or "changed by fix #N"}.

    merged is every PR merged in the repo since the oldest of mine, with its author and files, and
    diffs_of maps PR numbers to their diffs. A later
    [FIX] counts when someone else wrote it, it merged within FOLLOW_UP_DAYS, and it removes a line mine
    added outside tests and examples. Over two weeks of merges that rule paired 7 PRs, 3 of them a real
    rework, so the result is a lead to read. Counting lines put back, or my own later fixes, added only
    coincidences.
    """
    tests, examples = t.code.tests, t.code.examples
    out: dict[int, str] = {}
    for p in merged:
        m = REVERTS.search(p.get("body") or "")
        if m and p["title"].startswith("Revert"):
            out[int(m.group(1))] = f"reverted by #{p['number']}"
    files = {p["number"]: {f["path"] for f in p.get("files") or [] if not f["path"].startswith((f"{tests}/", f"{examples}/"))}
             for p in merged}
    fix_types = {kind for kind, labels in t.title_types.items() if "bug" in labels}  # FIX on the framework, BUGF on the API
    fixes = sorted((p for p in merged if pr_type(p["title"]) in fix_types and p["author"]["login"] != USER),
                   key=lambda p: p["mergedAt"])
    pairs = []
    for pr in mine:
        number, start = pr["number"], parse_ts(pr["mergedAt"])
        for fix in fixes:
            shared = files.get(number, set()) & files[fix["number"]]
            gap = parse_ts(fix["mergedAt"]) - start
            if number not in out and shared and dt.timedelta(0) < gap <= dt.timedelta(days=FOLLOW_UP_DAYS):
                pairs.append((number, fix["number"], shared))
    diffs = diffs_of(sorted({n for mine_n, fix_n, _ in pairs for n in (mine_n, fix_n)}))
    for number, fix, shared in pairs:  # fixes are in merge order, so the first match is the earliest
        added, removed = changed_lines(diffs[number], "+"), changed_lines(diffs[fix], "-")
        if number not in out and any(set(added.get(f, [])) & set(removed.get(f, [])) for f in shared):
            out[number] = f"changed by fix #{fix}"
    return out


def sync_repo(rows: list[dict], repo: str, t: Target, since: dt.date, follow_from: dt.date) -> tuple[int, int]:
    """Bring the ledger rows for my PRs in one of a target's repos up to date with GitHub: (added, updated)."""
    added = updated = 0
    prs = gh("pr", "list", "--repo", repo, "--author", USER, "--state", "all", "--limit", "1000", "--json",
             "number,title,state,createdAt,mergedAt,closedAt,additions,deletions,url,reviewDecision,body")
    # Every sync asks: a revert that merged this fortnight can undo a PR of any age.
    merged = gh("pr", "list", "--repo", repo, "--state", "merged", "--limit", "1000", "--search",
                f"merged:>={follow_from.isoformat()}", "--json", "number,title,body,author,mergedAt,files") or []
    mine = [p for p in prs if p.get("mergedAt") and parse_ts(p["mergedAt"]).astimezone().date() >= follow_from]

    def diffs_of(numbers: list[int], repo: str = repo) -> dict[int, str]:
        with cf.ThreadPoolExecutor(max_workers=4) as pool:
            return dict(zip(numbers, pool.map(
                lambda n: gh("pr", "diff", str(n), "--repo", repo, json_out=False), numbers)))

    later = undone_later(t, mine, merged, diffs_of)
    for p in prs:
        created = parse_ts(p["createdAt"])
        if created.astimezone().date() < since:
            continue
        key = f"{repo}#{p['number']}"
        row = next((r for r in rows if r.get("pr") == key), None) or \
            next((r for r in rows if r.get("item") == p["title"] and not r.get("pr")), None)
        if row is None:
            row = {c: "" for c in LEDGER_COLUMNS}
            rows.append(row)
            added += 1
        else:
            updated += 1
        merged_at = parse_ts(p.get("mergedAt"))
        state = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}[p["state"]]
        # GitHub owns these columns, except that an owner thread's drop stands until the PR merges.
        kept = "dropped" if row.get("state") == "dropped" and state != "merged" else state
        row.update(pr=key, type=pr_type(p["title"]), opened=local(created),
                   lines=str(p["additions"] + p["deletions"]), state=kept, merged=local(merged_at),
                   hours=str(round((merged_at - created).total_seconds() / 3600, 1)) if merged_at else "",
                   closed=local(parse_ts(p.get("closedAt"))) if state == "closed" else "")
        # These only fill gaps, so the picks run's values and hand edits survive.
        row["item"] = row.get("item") or p["title"]
        row["listed"] = row.get("listed") or local(created, "%Y-%m-%d")
        row["source"] = row.get("source") or infer_source(p.get("body", "")) or "unknown"
        row["later"] = later.get(p["number"]) or row.get("later", "")
        # A stored reason stays: Kye's words, or Khalil's answer from the morning status.
        if not row.get("reason") and (state == "closed" or p.get("reviewDecision") == "CHANGES_REQUESTED"):
            row["reason"] = maintainer_reason(t, repo, p["number"]) or (NO_COMMENT if state == "closed" else "")
    return added, updated


def ledger_sync(path: Path | None, since: dt.date | None) -> tuple[int, int, list[str]]:
    """Bring the ledger up to date with GitHub: the tasks repo's ledger, or the one file at `path`."""
    with ledger_edit("ledger sync", path) as rows:
        return sync_rows(rows, since)


def sync_rows(rows: list[dict], since: dt.date | None) -> tuple[int, int, list[str]]:
    follow_from = since or dt.date.today() - dt.timedelta(days=FOLLOW_UP_DAYS + 1)
    if since is None:
        dates = [r["listed"] for r in rows if r.get("listed")] + [r["opened"][:10] for r in rows if r.get("opened")]
        if not dates:
            raise SystemExit("The ledger is empty. Backfill it first with --since YYYY-MM-DD.")
        since = dt.date.fromisoformat(min(dates))
    added = updated = 0
    failed: list[str] = []
    for t in TARGETS.values():  # every target's code and docs repo
        for side in t.repos:
            try:
                counts = sync_repo(rows, side.repo, t, since, follow_from)
                added, updated = added + counts[0], updated + counts[1]
            except GhError as e:  # reported; the other repos still sync
                failed.append(f"{side.repo}: {e}")
    updated += fold_by_brief(rows)
    for row in rows:
        form = source_form(row.get("source"))
        if form and form != row.get("source"):
            row["source"] = form
            updated += 1
    updated += taken_by_others(rows, follow_from)
    rows.sort(key=lambda r: (r.get("listed", ""), r.get("opened", ""), r.get("pr", "")))
    return added, updated, failed


def ledger_stats(rows: list[dict], days: int | None, repo: str | None) -> str:
    if days:
        start = (dt.date.today() - dt.timedelta(days=days)).isoformat()
        rows = [r for r in rows if (r.get("listed") or "") >= start]
    with_pr = [r for r in rows if r.get("pr") and (not repo or r["pr"].startswith(repo + "#"))]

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
    # The mix covers every target, whatever --repo picks; docs PRs don't count.
    lines += [f"Code PRs opened: {mix_text(code_mix(r['pr'].rsplit('#', 1)[0] for r in rows if r.get('pr')))}."]
    # So do merge rate and hours per repo, named as the Discord list names them.
    def label(r: dict) -> str:
        repo = r["pr"].rsplit("#", 1)[0]
        side = TARGETS.owning(repo)[1]
        return side.label if side else repo

    lines += [""] + table("Repo", label, [owner_repo(r).label for r in report_repos()],
                          [r for r in rows if r.get("pr")], rate=True)
    lines += [""] + table("Type", lambda r: r.get("type", ""))
    lines += [""] + table("Size (lines changed)", lambda r: size_bucket(int(r.get("lines") or 0)), [b for _, b in SIZE_BUCKETS])
    lines += [""] + table("Source", lambda r: ((r.get("source") or "unknown").split() or ["unknown"])[0])
    never = [r for r in rows if not r.get("pr") and r.get("state") not in CLOSED_PICK_STATES]
    lines += ["", f"Listed but never opened: {len(never)}."]
    dropped = [r for r in rows if r.get("state") == "dropped"]
    if dropped:
        per = collections.Counter(r.get("target") or DEFAULT_TARGET for r in dropped)
        split = f" ({', '.join(f'{name} {n}' for name, n in per.items())})" if set(per) != {DEFAULT_TARGET} else ""
        lines += ["", f"Dropped at the spec step: {len(dropped)}{split}."]
        lines += [f"- {r['pr'] + ' ' if r.get('pr') else ''}{r['item']}: {r.get('reason', '')}" for r in dropped]
    taken = [r for r in rows if not r.get("pr") and r.get("state") == "taken"]
    if taken:
        waits = [float(r["hours"]) for r in taken if r.get("hours")]
        median = f", a median {statistics.median(waits):.1f} hours after the issue opened" if waits else ""
        lines += ["", f"Taken by others first: {len(taken)}{median}."]
        lines += [f"- {r['item']}: {r.get('reason', '')}" for r in taken]
    merged = [r for r in with_pr if r["state"] == "merged"]
    undone = [r for r in merged if r.get("later")]
    lines += ["", f"Reverted, or changed by someone's fix within {FOLLOW_UP_DAYS} days of merging: {len(undone)} of {len(merged)} merged."]
    lines += [f"- {r['pr']} {r['item']}: {r['later']}" for r in undone]
    # The closes are the precedents an item spec's Merge case cites.
    closed = [r for r in with_pr if r["state"] == "closed"]
    asked = [r for r in with_pr if r["state"] != "closed" and r.get("reason")]
    for title, group in (("Closed, with the reason:", closed), ("Changes requested:", asked)):
        if group:
            lines += ["", title]
            lines += [f"- {r['pr']} {r['item']}: {r.get('reason') or 'no reason recorded'}" for r in group]
    return "\n".join(lines)


# The morning status started asking why Kye closed a PR on this day; earlier closes keep the reason sync stored.
REASONS_START = dt.date(2026, 12, 5)


def unexplained(rows: list[dict], since: dt.date = REASONS_START) -> list[dict]:
    """PRs closed on or after since with no reason from Kye and no answer from Khalil, until one is stored."""
    return [r for r in rows if r.get("state") == "closed" and r.get("reason", "") in ("", NO_COMMENT)
            and (r.get("closed") or "")[:10] >= since.isoformat()]


# ---------------------------------------------------------------- scans

TEXT_EXT = {".py", ".md", ".mdx", ".txt", ".yaml", ".yml", ".json", ".toml", ".ipynb", ".cfg", ".ini"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache", "build", "dist"}
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def iter_text_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if Path(name).suffix in TEXT_EXT:
                yield Path(dirpath) / name


def area_of(t: Target, path: Path, tree: Path, docs: Path | None) -> str:
    if docs and docs in path.parents:
        return "docs"
    rel = path.relative_to(tree).parts
    return rel[0] if rel and rel[0] in (t.code.source, t.code.tests, t.code.examples) else "other"


def roots(tree: Path, docs: Path | None) -> list[Path]:
    return [tree] + ([docs] if docs else [])


def scan_names(t: Target, names: list[str], tree: Path, docs: Path | None, max_hits: int = 15) -> dict:
    wanted = set(names)
    result = {n: {"total": 0, "areas": collections.Counter(), "hits": []} for n in names}
    for root in roots(tree, docs):
        for path in iter_text_files(root):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if not wanted & set(WORD.findall(text)):
                continue
            area = area_of(t, path, tree, docs)
            base = docs if area == "docs" else tree
            for i, line in enumerate(text.splitlines(), 1):
                for name in wanted & set(WORD.findall(line)):
                    count = sum(1 for w in WORD.findall(line) if w == name)
                    entry = result[name]
                    entry["total"] += count
                    entry["areas"][area] += count
                    if len(entry["hits"]) < max_hits:
                        entry["hits"].append(f"{'docs/' if area == 'docs' else ''}{path.relative_to(base).as_posix()}:{i}: {line.strip()[:120]}")
    for entry in result.values():
        entry["areas"] = dict(entry["areas"])
    return result


def telemetry_readers(t: Target, names: list[str], tree: Path) -> list[str]:
    """Classes that call capture_init and take one of the names as an __init__ parameter.

    capture_init reads every constructor parameter off self with getattr, which a text search can't see.
    """
    found = []
    for path in sorted((tree / t.code.source).rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "capture_init" not in text:
            continue
        try:
            module = ast.parse(text)
        except SyntaxError:
            continue
        for cls in (n for n in ast.walk(module) if isinstance(n, ast.ClassDef)):
            calls = {getattr(n.func, "id", getattr(n.func, "attr", "")) for n in ast.walk(cls) if isinstance(n, ast.Call)}
            init = next((n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
            if "capture_init" not in calls or init is None:
                continue
            params = {arg.arg for arg in init.args.args + init.args.kwonlyargs}
            found += [f"self.{name} in {cls.name} ({path.relative_to(tree).as_posix()}:{cls.lineno})"
                      for name in names if name in params]
    return found


def token_counts(tree: Path, docs: Path | None) -> collections.Counter:
    counts: collections.Counter = collections.Counter()
    for root in roots(tree, docs):
        for path in iter_text_files(root):
            try:
                counts.update(WORD.findall(path.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
    return counts


def definitions(paths: list[Path], tree: Path) -> list[dict]:
    """Module-level functions, classes and constants, methods, and self.attributes assigned in classes."""
    found = []
    for root in paths:
        files = [root] if root.is_file() else sorted(root.rglob("*.py"))
        for path in files:
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            try:
                module = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            rel = path.relative_to(tree).as_posix()

            def add(node, kind, name, owner=""):
                found.append({
                    "name": name, "kind": kind, "owner": owner, "file": rel, "line": node.lineno,
                    "lines": (getattr(node, "end_lineno", node.lineno) or node.lineno) - node.lineno + 1,
                    "decorated": bool(getattr(node, "decorator_list", [])),
                })

            for node in module.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add(node, "function", node.name)
                elif isinstance(node, ast.ClassDef):
                    add(node, "class", node.name)
                    for sub in node.body:
                        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            add(sub, "method", sub.name, node.name)
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Attribute) and isinstance(sub.ctx, ast.Store) \
                                and isinstance(sub.value, ast.Name) and sub.value.id == "self":
                            add(sub, "attribute", sub.attr, node.name)
                elif isinstance(node, ast.Assign):
                    for name in node.targets:
                        if isinstance(name, ast.Name) and name.id.isupper():
                            add(node, "constant", name.id)
    return found


def find_unused(paths: list[Path], tree: Path, docs: Path | None) -> list[dict]:
    defs = [d for d in definitions(paths, tree) if not (d["name"].startswith("__") and d["name"].endswith("__"))
            and not d["name"].startswith("test_")]
    counts = token_counts(tree, docs)
    sites = collections.Counter(d["name"] for d in defs)
    out = []
    seen = set()
    for d in defs:
        # Every occurrence of the name is a definition or an assignment: nothing reads it.
        if counts[d["name"]] <= sites[d["name"]] and (d["name"], d["file"], d["line"]) not in seen:
            seen.add((d["name"], d["file"], d["line"]))
            d["public"] = not d["name"].startswith("_")
            out.append(d)
    out.sort(key=lambda d: (d["decorated"], d["public"], -d["lines"]))
    return out


# ---------------------------------------------------------------- leads

# Ruff rules the swarms lint job doesn't run: it runs ruff's defaults. Each hit is a lead to read.
LEAD_RULES = {
    "ARG002": "a parameter the method never reads: a deletion, once scan shows who passes it",
    "S110": "try/except/pass: the error is dropped, which can hide a failed call",
    "B006": "a mutable default argument: every call shares one list or dict",
    "B023": "a function made in a loop reads the loop variable, which has moved on when it runs",
}


def ruff_command(t: Target) -> list[str]:
    """ruff from the target's venv, else from PATH, else through uvx."""
    py = venv_python(t)
    if py.exists() and subprocess.run([str(py), "-m", "ruff", "--version"], capture_output=True).returncode == 0:
        return [str(py), "-m", "ruff"]
    for tool in ("ruff", "uvx"):
        found = shutil.which(tool)
        if found:
            return [found] if tool == "ruff" else [found, "ruff"]
    raise SystemExit(f"FAIL no ruff. Install it with: {py} -m pip install ruff")


def parse_leads(ruff_json: str, tree: Path) -> dict[str, list[str]]:
    """{rule: ["path:line message", ...]} from ruff's JSON output, with paths relative to the tree."""
    hits: dict[str, list[tuple[str, int, str]]] = collections.defaultdict(list)
    for hit in json.loads(ruff_json or "[]"):
        path = Path(hit["filename"]).resolve()
        rel = path.relative_to(tree).as_posix() if tree in path.parents else str(path)
        hits[hit["code"]].append((rel, hit["location"]["row"], hit["message"]))
    return {rule: [f"{rel}:{row} {msg}" for rel, row, msg in sorted(found)] for rule, found in hits.items()}


def merged_prs(repo: str, days: int, fields: str = "number,title,author,mergedAt,files") -> list[dict]:
    """Every PR merged into the repo in the last N days, anyone's, newest first, with its files unless fields drops them."""
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    prs = gh("pr", "list", "--repo", repo, "--state", "merged", "--limit", "1000", "--search", f"merged:>={since}",
             "--json", fields) or []
    return sorted(prs, key=lambda p: p["mergedAt"], reverse=True)


# ---------------------------------------------------------------- competition


def competition(repo: str, terms: list[str], removed: str | None, allow: set[int]) -> list[dict]:
    seen: dict[int, dict] = {}
    for term in terms:
        for p in gh("pr", "list", "--repo", repo, "--state", "all", "--search", term, "--limit", "50", "--json",
                    "number,title,state,author,additions,deletions,url,updatedAt,createdAt") or []:
            if p["number"] in allow:
                continue
            entry = seen.setdefault(p["number"], {**p, "author": p["author"]["login"], "terms": []})
            entry["terms"].append(term)
    if removed:
        pattern = re.compile(removed)
        for entry in seen.values():
            try:
                diff = gh("pr", "diff", str(entry["number"]), "--repo", repo, json_out=False)
                entry["removes_same"] = any(
                    line.startswith("-") and not line.startswith("---") and pattern.search(line)
                    for line in diff.splitlines()
                )
            except GhError as e:
                entry["removes_same"] = None
                entry["error"] = str(e)
    return sorted(seen.values(), key=lambda e: -e["number"])


# ---------------------------------------------------------------- verification

PINNED_ENV = {
    "SWARMS_TELEMETRY_ON": "false",  # on when unset in a tree from before #3915
    "LITELLM_LOCAL_MODEL_COST_MAP": "True",
    "PYTHON_DOTENV_DISABLED": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}


# The API reads its provider and database keys from names like SUPABASE_KEY and SENTRY_DSN, not only *_API_KEY.
SECRET_NAME = re.compile(r"(?:^|_)(?:KEYS?|TOKEN|SECRET|PASSWORD|DSN)(?:_|$)", re.I)


def pinned_env(t: Target, tree: Path) -> dict[str, str]:
    env = dict(os.environ)
    secret = SECRET_NAME.search if t.proof == "api-tests" else (lambda key: key.endswith("_API_KEY"))
    for key in list(env):
        if secret(key):
            env[key] = ""
    env.update({"OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "GEMINI_API_KEY": ""})
    env.update(PINNED_ENV)
    # Replace, not prepend: the main clone's editable install must not win.
    env["PYTHONPATH"] = str(tree)
    return env


def which_swarms(t: Target, tree: Path, python: Path) -> Path:
    probe = "import os, swarms; print(os.path.realpath(swarms.__file__))"
    p = subprocess.run([str(python), "-c", probe], cwd=tree, env=pinned_env(t, tree),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if p.returncode != 0:
        raise SystemExit(f"FAIL import swarms in {tree}:\n{p.stderr[-2000:]}")
    return Path(p.stdout.strip().splitlines()[-1]).resolve()


def resolve_command(cmd: list[str], python: Path) -> list[str]:
    if not cmd:
        raise SystemExit("Give the command after --, for example: -- pytest tests/structs/test_agent.py -q")
    if cmd[0] in ("python", "python3", "py"):
        return [str(python), *cmd[1:]]
    if cmd[0] in ("pytest", "black", "ruff"):
        return [str(python), "-m", *cmd]
    found = shutil.which(cmd[0])  # Windows runs a .cmd shim such as npx only by its full path
    return [found, *cmd[1:]] if found else cmd


def dotenv_files(t: Target, tree: Path) -> list[Path]:
    """The .env files python-dotenv could load for code in tree: in its source folder, the tree or any folder above."""
    return [d / ".env" for d in (tree / t.code.source, tree, *tree.parents) if (d / ".env").is_file()]


def package_origin(t: Target, tree: Path, python: Path) -> list[Path]:
    """Where the target's package imports from in tree. The API's package is only located: importing it loads a .env."""
    if t.proof == "offline-run":
        return [which_swarms(t, tree, python)]
    probe = ("import importlib.util as u, sys; s = u.find_spec(sys.argv[1]); "
             "print(*(s.submodule_search_locations or [s.origin]) if s else [], sep='\\n')")
    p = subprocess.run([str(python), "-c", probe, t.code.package], cwd=tree, env=pinned_env(t, tree),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if p.returncode != 0:
        raise SystemExit(f"FAIL find {t.code.package} in {tree}:\n{p.stderr[-2000:]}")
    return list(dict.fromkeys(Path(line).resolve() for line in p.stdout.splitlines() if line.strip()))


def run_pinned(t: Target, tree: Path, cmd: list[str], python: Path, log: Path | None = None) -> int:
    tree = tree.resolve()
    package = t.code.package
    if t.proof == "api-tests" and (found := dotenv_files(t, tree)):
        raise SystemExit(f"FAIL a .env would be loaded: {', '.join(map(str, found))}. Move it out of the tree "
                         "and the folders above it; only the smoke test runs with real keys.")
    origins = package_origin(t, tree, python)
    outside = [o for o in origins if tree not in o.parents]
    if not origins or outside:
        raise SystemExit(f"FAIL {package} imports from {', '.join(map(str, outside)) or 'nowhere'}, "
                         f"not from the tree under test {tree}")
    origin = ", ".join(map(str, origins))
    print(f"{package} from {origin}", flush=True)
    full = resolve_command(cmd, python)
    p = subprocess.run(full, cwd=tree, env=pinned_env(t, tree), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    output = p.stdout + p.stderr
    if log:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(f"$ {' '.join(full)}\n# cwd {tree}\n# {package} from {origin}\n{output}\n# exit {p.returncode}\n", encoding="utf-8")
    sys.stdout.write(output[-6000:])
    print(f"exit {p.returncode}")
    return p.returncode


# ---------------------------------------------------------------- git (worktrees only, never the main checkout)

# The one exception is prune, which deletes merged branches, linked worktrees and stale tracking refs in the main
# clones through prune_git.


def git(clone: Path, *args, check: bool = True) -> str:
    p = subprocess.run(["git", "-C", str(clone), *map(str, args)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise SystemExit(f"FAIL git {' '.join(map(str, args))} in {clone}: {p.stderr.strip()}")
    return p.stdout.strip()


def remote_for(clone: Path, repo: str) -> str | None:
    """The clone's remote whose URL names `repo`, or None."""
    return next((name for name, url in target.remotes(clone) if target.repo_of(url) == repo.lower()), None)


def upstream_remote(clone: Path, repo: str) -> str:
    """The name of the clone's remote for `repo` itself, not a fork of it."""
    if name := remote_for(clone, repo):
        return name
    raise SystemExit(f"FAIL no remote for {repo} in {clone}. Add it: git remote add upstream https://github.com/{repo}.git, "
                     "then git fetch upstream")


def checkout(run: Path, items: list[tuple[str, str]], base_too: bool = True) -> list[dict]:
    """Detached worktrees under run/ for PR heads (and their merge bases) or plain refs.

    items are (repo, ref) where ref is 'pr:<n>', a branch on the upstream repo, or a SHA.
    One fetch per clone, so parallel agents never fight over fetch locks.
    """
    run = run.resolve()
    run.mkdir(parents=True, exist_ok=True)
    by_repo: dict[str, list[str]] = collections.defaultdict(list)
    for repo, ref in items:
        by_repo[repo].append(ref)
    made = []
    for repo, refs in by_repo.items():
        side = owner_repo(repo)  # a standup run holds every target's PRs
        clone, short, base = side.clone(), side.short, side.base
        remote = upstream_remote(clone, repo)
        specs = [f"+refs/heads/{base}:refs/remotes/{remote}/{base}"]
        facts = {}
        for ref in refs:
            if ref.startswith("pr:"):
                n = ref[3:]
                path = run / f"{short}-{n}.json"
                if path.exists():
                    facts[ref] = json.loads(path.read_text(encoding="utf-8"))
                else:
                    facts[ref] = gh("pr", "view", n, "--repo", repo, "--json", VIEW_FIELDS)
                    path.write_text(json.dumps(facts[ref], indent=1), encoding="utf-8")
                specs.append(f"refs/pull/{n}/head")  # objects only; no ref left behind
                if facts[ref]["baseRefName"] != base:
                    b = facts[ref]["baseRefName"]
                    specs.append(f"+refs/heads/{b}:refs/remotes/{remote}/{b}")
            elif not re.fullmatch(r"[0-9a-f]{7,40}", ref):
                specs.append(f"+refs/heads/{ref}:refs/remotes/{remote}/{ref}")
        git(clone, "fetch", "--quiet", remote, *dict.fromkeys(specs))
        for ref in refs:
            if ref.startswith("pr:"):
                n = ref[3:]
                head = facts[ref]["headRefOid"]
                wt = run / f"wt-{short}-{n}"
                git(clone, "worktree", "add", "--detach", "--quiet", wt, head)
                entry = {"repo": repo, "ref": ref, "head": str(wt), "head_sha": head}
                if base_too:
                    # Queries run in the new worktree: the main clone only ever sees fetch and worktree.
                    on = f"{remote}/{facts[ref]['baseRefName']}"
                    mb = git(wt, "merge-base", "HEAD", on)
                    if mb == head:  # merged: the base is the branch as it was before the merge commit
                        merges = git(wt, "rev-list", "--ancestry-path", "--merges", "--reverse", f"HEAD..{on}").split()
                        mb = git(wt, "merge-base", "HEAD", f"{merges[0]}^1") if merges else mb
                    bwt = run / f"base-{short}-{n}"
                    git(clone, "worktree", "add", "--detach", "--quiet", bwt, mb)
                    entry.update(base=str(bwt), base_sha=mb)
            else:
                wt = run / f"wt-{short}-{re.sub(r'[^A-Za-z0-9._-]', '-', ref)}"
                start = ref if re.fullmatch(r"[0-9a-f]{7,40}", ref) else f"{remote}/{ref}"
                git(clone, "worktree", "add", "--detach", "--quiet", wt, start)
                entry = {"repo": repo, "ref": ref, "head": str(wt), "head_sha": git(wt, "rev-parse", "HEAD")}
            made.append(entry)
    return made


def every_clone() -> list[Path]:
    """Every target's code and docs clone, so cleanup finds a run's worktrees whichever target made them."""
    return list(dict.fromkeys(side.clone() for t in TARGETS.values() for side in t.repos))


def foreign_worktrees(run: Path) -> list[Path]:
    """Every linked worktree under run that's still there, found by its .git file. A folder with a .git of its
    own isn't searched further."""
    found = []
    for folder, dirs, _ in os.walk(run):
        if os.path.isfile(os.path.join(folder, ".git")):
            found.append(Path(folder))
        if os.path.exists(os.path.join(folder, ".git")):
            dirs[:] = []
    return found


def cleanup(run: Path) -> list[str]:
    run = run.resolve()
    removed, problems = [], []
    for clone in every_clone():
        if not clone.exists():
            continue
        listing = git(clone, "worktree", "list", "--porcelain", check=False)
        for line in listing.splitlines():
            if line.startswith("worktree "):
                path = Path(line[9:]).resolve()
                if path == run or run in path.parents:
                    out = subprocess.run(["git", "-C", str(clone), "worktree", "remove", "--force", str(path)],
                                         capture_output=True, text=True)
                    (removed if out.returncode == 0 else problems).append(str(path))
    tried = {Path(p) for p in removed + problems}
    for path in (p for p in foreign_worktrees(run) if p not in tried):  # from a repo that isn't a target's
        common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
        out = subprocess.run(["git", "--git-dir", common, "worktree", "remove", "--force", str(path)],
                             capture_output=True, text=True) if common else None
        if out and out.returncode == 0:
            removed.append(str(path))
        else:
            problems.append(f"can't remove the worktree {path}: "
                            + ((out.stderr.strip() if out else "") or "git can't find the repo that owns it"))
    if problems:  # deleting the folder would leave those worktrees registered in their repos
        return problems + [f"left {run} in place; remove those worktrees by hand, then run cleanup again"]
    shutil.rmtree(run, ignore_errors=True)
    for clone in every_clone():
        if clone.exists():
            for line in git(clone, "worktree", "list", "--porcelain", check=False).splitlines():
                if line.startswith("worktree ") and (run == Path(line[9:]).resolve() or run in Path(line[9:]).resolve().parents):
                    problems.append(f"still listed: {line[9:]}")
    if run.exists():
        problems.append(f"{run} still exists")
    return problems or [f"removed {len(removed)} worktrees and {run}"]


# ---------------------------------------------------------------- prune

# prune plans which merged branches and worktrees go, on the forks and on this machine. PRs are squash-merged on
# the targets, so it decides by PR head SHAs, never by `git branch --merged`. The classifiers take facts (dicts
# from gh, a clone on disk) and return rows; cmd_prune gathers the facts and prints the rows.

IGNORABLE = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".DS_Store", "node_modules"})
ROW_KEYS = ("action", "scope", "repo", "name", "sha", "rule", "pr", "path", "reason", "kind", "size_bytes")
PROTECTED = "named by a thread or scheduled task"
SKIPPED = "a gh query failed, so nothing in this repo was decided"


@dataclass(frozen=True)
class PruneRepo:
    """One repo prune covers: a target's code or docs repo, or the skills repo, which isn't a fork."""

    repo: str  # where my PRs go
    fork: str  # where my branches live; the skills repo is its own fork
    base: str
    clone: Path
    is_target: bool  # a target's repo: F2 and the fork sync apply


@dataclass(frozen=True)
class Protect:
    """What the swarms-prune skill read from T3. Without a complete file no worktree goes."""

    complete: bool = False
    worktrees: frozenset = frozenset()  # same_path() spellings
    branches: frozenset = frozenset()


def same_path(path) -> str:
    """One spelling of a path for comparing: resolved, and case-folded where the file system ignores case."""
    return os.path.normcase(str(Path(path).resolve()))


def load_protect(path: str | None) -> Protect:
    if not path:
        return Protect()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return Protect(complete=data.get("complete") is True,
                       worktrees=frozenset(same_path(p) for p in data.get("worktrees") or ()),
                       branches=frozenset(data.get("branches") or ()))
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise SystemExit(f"FAIL can't read the protect file {path}: {e}")


def prune_repos(home: Path) -> list[PruneRepo]:
    """Every target's code and docs repo, then the skills repo."""
    out = [PruneRepo(repo=side.repo, fork=f"{USER}/{side.repo.split('/')[1]}", base=side.base, clone=side.clone(),
                     is_target=True) for t in TARGETS.values() for side in t.repos]
    return out + [PruneRepo(repo=f"{USER}/skills", fork=f"{USER}/skills", base="main", clone=installed_clone(home),
                            is_target=False)]


def row(action: str, scope: str | None = None, repo: str | None = None, **fields) -> dict:
    out = dict.fromkeys(ROW_KEYS)
    out.update(action=action, scope=scope, repo=repo, **fields)
    return out


def prune_line(r: dict) -> str:
    """One row as swarms.py prints it, such as `DELETE fork Kpeguero16/swarms fix/a 1a2b3c4d F1 #12`, always on
    one line: git's error text is folded."""
    r = dict(r, reason=re.sub(r"\s*\n\s*", " ", r["reason"]) if r["reason"] else r["reason"])
    if r["action"] in ("INFO", "WARN"):
        return f"{r['action']} {r['repo']}: {r['reason']}" if r["repo"] else f"{r['action']} {r['reason']}"
    head = [r["action"], r["kind"]] if r["action"] == "REPORT" else [r["action"]]
    words = head + [r["scope"], r["repo"], r["path"], r["name"], (r["sha"] or "")[:8] or None, r["rule"],
                    f"#{r['pr']}" if r["pr"] else None]
    text = " ".join(str(w) for w in words if w)
    return f"{text}: {r['reason']}" if r["reason"] else text


def owner(p: dict) -> str:
    """The login of the account the PR's head branch lives on, as GitHub spells it."""
    return (p.get("headRepositoryOwner") or {}).get("login") or ""


def is_mine(p: dict) -> bool:
    """Whether the PR's head branch lives on my fork."""
    return owner(p).lower() == USER.lower()


def closed_unmerged(named: list[dict]) -> bool:
    """Whether a branch's PRs (all with its name) include a closed one and no merged one."""
    return any(p["state"] == "CLOSED" for p in named) and not any(p["state"] == "MERGED" for p in named)


def fork_rows(r: PruneRepo, facts: dict, protect: Protect, keep: dict[str, str] | None = None) -> list[dict]:
    """The fork's branches by the remote-branch rules. keep names branches to keep, with the reason."""
    keep = keep or {}
    mine, open_prs = facts["mine"], facts["open"]
    out = []
    for name, tip in sorted(facts["fork_branches"].items()):
        if name == facts["default"]:
            continue
        if any((p["headRefName"] == name and is_mine(p)) or p["baseRefName"] == name for p in open_prs):
            continue  # an open PR's branch is silent
        named = [p for p in mine if p["headRefName"] == name]
        merged = next((p for p in named if p["state"] == "MERGED" and p["headRefOid"] == tip and is_mine(p)), None)
        up = facts["upstream_branches"].get(name)
        rule = pr_n = None
        if merged:
            rule, pr_n = "F1", merged["number"]
        elif r.is_target and not named and up == tip:
            rule = "F2"
        base = dict(scope="fork", repo=r.fork, name=name, sha=tip, rule=rule, pr=pr_n)
        if rule:
            why = PROTECTED if name in protect.branches else keep.get(name)
            out.append(row("KEEP", reason=why, kind="merged-kept", **base) if why else row("DELETE", **base))
            continue
        base.update(rule=None, pr=None)
        landed = [p for p in named if p["state"] == "MERGED"]
        if closed_unmerged(named):
            out.append(row("REPORT", kind="closed-unmerged", **base))
        elif elsewhere := next((p for p in landed if p["headRefOid"] == tip), None):  # same tip, not my fork
            out.append(row("REPORT", kind="merged-kept", reason=f"#{elsewhere['number']} merged from "
                                                                f"{owner(elsewhere)}:{name}, not this fork", **base))
        elif landed:
            last = max(landed, key=lambda p: p["number"])
            out.append(row("REPORT", kind="merged-kept", reason=f"the tip moved after #{last['number']} merged", **base))
        else:
            moved = f"upstream {name} is at {up[:8]}" if r.is_target and up and up != tip else None
            out.append(row("REPORT", kind="no-pr", reason=moved, **base))
    return out


PR_FIELDS = "number,state,headRefName,headRefOid,baseRefName,headRepositoryOwner"
PR_LIMIT = 1000


def repo_facts(r: PruneRepo, fork_pass: bool) -> dict:
    """My PRs, open PRs, the fork's branches and, for the fork pass, its default branch and (on a target) the
    upstream branches. Raises GhError when a query fails or comes back as long as its limit, so a cut-off list
    never passes for a whole one."""
    def prs(*args: str) -> list:
        got = gh("pr", "list", "--repo", r.repo, *args, "--limit", PR_LIMIT, "--json", PR_FIELDS) or []
        if len(got) >= PR_LIMIT:
            raise GhError(f"gh pr list --repo {r.repo} {' '.join(args)} hit its limit of {PR_LIMIT}")
        return got

    branches = lambda repo: {b["name"]: b["commit"]["sha"] for b in gh_pages(f"repos/{repo}/branches")}
    facts = {"mine": prs("--author", USER, "--state", "all"), "open": prs("--state", "open"),
             "fork_branches": branches(r.fork), "upstream_branches": {}, "default": r.base}
    if fork_pass:
        facts["default"] = (gh("api", f"repos/{r.fork}") or {}).get("default_branch") or r.base
        if r.is_target:
            facts["upstream_branches"] = branches(r.repo)
    return facts


def plan_repo(r: PruneRepo, protect: Protect, fork_pass: bool, local_pass: bool, days: int, here: Path,
              mains: tuple, apply: bool = False) -> collections.abc.Iterator[dict]:
    """One repo's rows, each yielded as soon as it's decided, or with apply as soon as it's carried out. The fork
    comes first, and its branches that go leave the fork's list before the local pass, so their tracking refs go
    in the same run. A failed gh query decides nothing in the repo: one WARN row."""
    has_clone = (r.clone / ".git").exists()
    no_clone = row("INFO", repo=r.repo, reason=f"no clone at {r.clone}, local steps skipped")
    if not fork_pass and not has_clone:
        yield no_clone
        return
    try:
        facts = repo_facts(r, fork_pass)
    except GhError as e:
        yield row("WARN", repo=r.repo, reason=f"{SKIPPED}: {e}")
        return
    if apply and local_pass and has_clone:
        yield from prune_worktree_entries(r, protect)
    act = lambda x: apply_row(r, x, days) if apply and x["action"] == "DELETE" else [x]
    if fork_pass:
        keep = {}
        if not r.is_target and has_clone:  # the branch the skills clone works on stays
            current = prune_git(r.clone, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
            keep = {current: f"checked out in {r.clone}"} if current else {}
        for x in (y for planned in fork_rows(r, facts, protect, keep) for y in act(planned)):
            if x["scope"] == "fork" and (x["action"] == "DELETE" or done_elsewhere(x)):
                facts["fork_branches"].pop(x["name"], None)
            yield x
        if apply and r.is_target:
            try:
                gh("repo", "sync", r.fork, "--source", r.repo, "--branch", r.base, json_out=False)
                yield row("INFO", repo=r.fork, reason=f"synced {r.base} with {r.repo}")
            except GhError as e:
                yield row("WARN", repo=r.fork, reason=f"gh repo sync failed: {e}")
    if local_pass and not has_clone:
        yield no_clone
    elif local_pass:
        for x in local_rows(r, facts, protect, days, here, main_clones=mains):
            yield from act(x)


def done_elsewhere(x: dict) -> bool:
    """An INFO row about something someone else deleted between the plan and the apply, which counts as done."""
    return x["action"] == "INFO" and x["scope"] is not None


def plan_result(rows: list[dict], applied: bool = False) -> str:
    scopes = ("fork", "branch", "worktree", "ref")
    n = collections.Counter(x["scope"] for x in rows if x["action"] == "DELETE" or done_elsewhere(x))
    kept = sum(x["action"] == "KEEP" for x in rows)
    warns = sum(x["action"] == "WARN" for x in rows)
    each = ", ".join(f"{s} {n[s]}" for s in scopes)
    verb, done = ("applied", "deleted") if applied else ("plan", "to delete")
    return (f"RESULT {verb}: {sum(n.values())} {done} ({each}), {kept} kept, "
            f"{warns} warning{'' if warns == 1 else 's'}")


LOCK_ERROR = re.compile(r"\.lock\b.*(?:File exists|exists)|Unable to create .*\.lock|cannot lock ref", re.I)


class Stale(Exception):
    """What a check right before a deleting git command found changed since the plan: the reason to keep."""


def prune_git(clone: Path, *args, check=None) -> subprocess.CompletedProcess:
    """git in a clone, tried once more after a lock error, such as another git holding index.lock. check, when
    given, runs before each try and raises Stale to stop."""
    for attempt in range(2):
        if check:
            check()
        p = subprocess.run(["git", "-C", str(clone), *map(str, args)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if p.returncode == 0 or attempt or not LOCK_ERROR.search(p.stderr):
            return p
        time.sleep(2)
    return p


def worktrees(clone: Path) -> list[dict]:
    """`git worktree list --porcelain` as dicts: path, head, branch (None when detached), locked, prunable.
    The first is the main worktree."""
    out, cur = [], None
    for line in prune_git(clone, "worktree", "list", "--porcelain").stdout.splitlines():
        key, _, value = line.partition(" ")
        if key == "worktree":
            cur = {"path": Path(value), "head": None, "branch": None, "locked": False, "prunable": False}
            out.append(cur)
        elif cur is not None and key == "HEAD":
            cur["head"] = value
        elif cur is not None and key == "branch":
            cur["branch"] = value.removeprefix("refs/heads/")
        elif cur is not None and key in ("locked", "prunable"):
            cur[key] = True
    return out


def recent_file(top: Path, since: float) -> bool:
    """Whether any file under top, outside .git and the ignorable folders, changed at or after `since`."""
    for folder, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if d != ".git" and d not in IGNORABLE]
        for f in files:
            if f == ".git" or f in IGNORABLE:
                continue
            try:
                if os.lstat(os.path.join(folder, f)).st_mtime >= since:
                    return True
            except OSError:
                continue
    return False


def any_work_file(top: Path) -> bool:
    """Whether a folder holds a file that isn't ignorable. A folder that can't be read counts as holding one."""
    def unreadable(e: OSError):
        raise e

    try:
        for _, dirs, files in os.walk(top, onerror=unreadable):
            dirs[:] = [d for d in dirs if d not in IGNORABLE]
            if any(f not in IGNORABLE for f in files):
                return True
    except OSError:
        return True
    return False


def work_paths(wt: Path) -> list[str] | None:
    """The paths `git status --porcelain --ignored` lists in a worktree that aren't ignorable, or None when git
    status fails. A tasks/ folder or a .env counts as work. -z keeps git from quoting unusual names."""
    p = prune_git(wt, "status", "--porcelain=v1", "-z", "--ignored")
    if p.returncode != 0:
        return None
    ignorable = lambda path: any(part in IGNORABLE for part in path.replace("\\", "/").split("/"))
    out = []
    entries = iter(p.stdout.split("\0"))
    for line in entries:
        if not line:
            continue
        path = line[3:]
        if "R" in line[:2] or "C" in line[:2]:
            next(entries, None)  # a rename or copy is followed by its old path
        if ignorable(path):
            continue
        if path.endswith("/") and line[:2] in ("??", "!!") and not any_work_file(wt / path):
            continue  # git folds an untracked folder into one entry; this one holds only ignorable files
        out.append(path)
    return out


def worktree_work(wt: Path, days: int, since: float) -> str | None:
    """Why a worktree's files keep it: one changed since `since` (days ago), or work git status lists."""
    if recent_file(wt, since):
        return f"a file changed in the last {days} days"
    work = work_paths(wt)
    if work is None:
        return "git status failed"
    return f"has work: {path_count(len(work))}" if work else None


def path_count(n: int) -> str:
    """`1 path`, `3 paths`."""
    return f"{n} path" if n == 1 else f"{n} paths"


def dir_size(top: Path) -> int:
    total = 0
    for folder, _, files in os.walk(top):
        for f in files:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(folder, f)).st_size
    return total


def local_rows(r: PruneRepo, facts: dict, protect: Protect, days: int = 3, here: Path | None = None,
               now: float | None = None, main_clones: tuple = ()) -> list[dict]:
    """The clone's branches, linked worktrees and tracking refs by the local rules. Fetches the base, and the
    head of any merged PR whose commits the clone lacks, from the upstream remote."""
    clone, base = r.clone, r.base
    remote = remote_for(clone, r.repo)
    if not remote:
        return [row("WARN", repo=r.repo, reason=f"no remote for {r.repo} in {clone}, local steps skipped")]
    p = prune_git(clone, "fetch", "--quiet", remote, f"+refs/heads/{base}:refs/remotes/{remote}/{base}")
    if p.returncode != 0:
        return [row("WARN", repo=r.repo, reason=f"git fetch {remote} {base} failed in {clone}, local steps skipped: "
                                                f"{p.stderr.strip()[:300]}")]
    base_ref = f"refs/remotes/{remote}/{base}"
    branches = dict(line.split("\0") for line in prune_git(
        clone, "for-each-ref", "refs/heads", "--format=%(refname:lstrip=2)%00%(objectname)").stdout.splitlines())
    in_base = set(prune_git(clone, "for-each-ref", f"--merged={base_ref}", "refs/heads",
                            "--format=%(refname:lstrip=2)").stdout.splitlines())
    trees = worktrees(clone)
    mains = {same_path(m) for m in main_clones} | ({same_path(trees[0]["path"])} if trees else set())
    # A worktree whose folder is gone holds its branch until --apply prunes it, which needs a complete protect file
    # and no thread holding such a worktree.
    pruned = protect.complete and not prune_held(trees, protect)
    checked_out = {w["branch"]: w for w in trees if w["branch"] and not (w["prunable"] and pruned)}
    mine, open_prs = facts["mine"], facts["open"]
    merged = sorted((p for p in mine if p["state"] == "MERGED"), key=lambda p: -p["number"])
    by_oid = {p["headRefOid"]: p for p in merged}
    out: list[dict] = []

    # B needs each candidate PR's head; fetch the ones the clone lacks in one go.
    wanted = {p["number"]: p["headRefOid"] for name, tip in branches.items() if tip not in by_oid
              for p in merged if p["headRefName"] == name}
    missing = [n for n, oid in wanted.items() if prune_git(clone, "cat-file", "-e", f"{oid}^{{commit}}").returncode]
    if missing:
        p = prune_git(clone, "fetch", "--quiet", remote, *(f"refs/pull/{n}/head" for n in missing))
        if p.returncode != 0:
            out.append(row("WARN", repo=r.repo, reason=f"couldn't fetch the heads of {len(missing)} merged PRs in "
                                                       f"{clone}, so rule B skipped them: {p.stderr.strip()[:300]}"))

    def qualifies(name: str, tip: str) -> tuple[str, int | None] | None:
        if tip in by_oid:
            return "A", by_oid[tip]["number"]
        for p in merged:
            if p["headRefName"] == name and prune_git(clone, "merge-base", "--is-ancestor", tip,
                                                      p["headRefOid"]).returncode == 0:
                return "B", p["number"]
        if name.startswith("t3/") and name in in_base and name not in checked_out:
            return "C", None
        return None

    here_paths = set()
    if here:
        here_paths = {same_path(here)} | {same_path(q) for q in Path(here).resolve().parents}
    since = (now if now is not None else time.time()) - days * 86400
    decided: set[str] = set()  # worktree paths with a DELETE or KEEP row

    def worktree_reason(w: dict) -> str | None:
        """Why a linked worktree has to stay, or None when it can go."""
        where = same_path(w["path"])
        if not protect.complete:
            return "no complete protect file, so no worktree goes this run"
        if where in protect.worktrees:
            return "protected by a thread"
        if where in here_paths:
            return "prune runs from it"
        if w["locked"]:
            return "locked"
        return worktree_work(w["path"], days, since)

    for name, tip in sorted(branches.items()):
        if name == base:
            continue
        same_name = [p for p in open_prs if p["headRefName"] == name]
        if same_name or any(p["headRefOid"] == tip for p in open_prs):
            for p in same_name:
                if p["headRefOid"] != tip:
                    out.append(row("REPORT", "branch", r.repo, name=name, sha=tip, kind="differs-from-open-pr",
                                   reason=f"#{p['number']} is at {p['headRefOid'][:8]}"))
            continue
        q = qualifies(name, tip)
        w = checked_out.get(name)
        if not q:
            named = [p for p in mine if p["headRefName"] == name]
            if closed_unmerged(named):
                out.append(row("REPORT", "branch", r.repo, name=name, sha=tip, kind="closed-unmerged"))
            elif not named and name not in in_base:
                out.append(row("REPORT", "branch", r.repo, name=name, sha=tip, kind="no-pr"))
            continue
        rule, n = q
        fields = dict(name=name, sha=tip, rule=rule, pr=n)
        linked = w is not None and same_path(w["path"]) not in mains
        if linked:
            fields.update(scope="worktree", path=str(w["path"]), size_bytes=dir_size(w["path"]))
            decided.add(same_path(w["path"]))
        else:
            fields.update(scope="branch")
        if name in protect.branches:
            out.append(row("KEEP", repo=r.repo, kind="merged-kept", reason=PROTECTED, **fields))
        elif w is None:
            out.append(row("DELETE", repo=r.repo, **fields))
        elif not linked:
            out.append(row("KEEP", repo=r.repo, kind="merged-kept", reason=f"checked out in the main clone {w['path']}",
                           **fields))
        else:
            why = worktree_reason(w)
            out.append(row("KEEP", repo=r.repo, kind="merged-kept", reason=why, **fields) if why
                       else row("DELETE", repo=r.repo, **fields))

    # The linked worktrees nothing above decided and no thread holds: work worth a look, or nothing at all.
    free = free_size = 0
    for w in trees[1:]:
        where = same_path(w["path"])
        if w["prunable"] or where in decided | mains | here_paths | protect.worktrees:
            continue
        work = work_paths(w["path"])
        if work:
            out.append(row("REPORT", "worktree", r.repo, path=str(w["path"]), kind="has-work",
                           reason=path_count(len(work))))
        elif work == [] and w["head"] and prune_git(clone, "merge-base", "--is-ancestor", w["head"],
                                                    base_ref).returncode == 0:
            free, free_size = free + 1, free_size + dir_size(w["path"])
    if free:
        out.append(row("REPORT", "worktree", r.repo, kind="commit-free", size_bytes=free_size,
                       reason=f"{free} worktrees, {free_size / 1e6:.1f} MB"))

    fork_remote = remote_for(clone, r.fork)  # the API docs clone has none
    if fork_remote:
        prefix = f"refs/remotes/{fork_remote}/"
        for line in prune_git(clone, "for-each-ref", prefix,
                              "--format=%(refname)%00%(objectname)%00%(symref)").stdout.splitlines():
            ref, oid, symref = line.split("\0")
            b = ref[len(prefix):]
            if not symref and b not in ("HEAD", base) and b not in facts["fork_branches"]:  # an alias stays
                out.append(row("DELETE", "ref", r.repo, name=f"{fork_remote}/{b}", sha=oid))
    return out


# prune --apply plans each repo again from fresh facts, then carries out its DELETE rows one at a time. Each
# DELETE row comes back as what happened: DELETE (done), KEEP (the branch moved since the plan), an INFO with a
# scope (someone else deleted it first, which counts as done) or WARN (it failed; the rest goes on).


def gh_missing(e: GhError) -> bool:
    """Whether gh said the ref isn't there: its HTTP status, not a 404 anywhere in the text, such as a branch
    named fix/404."""
    return re.search(r"\bHTTP 404\b", str(e)) is not None


def apply_fork(r: PruneRepo, x: dict) -> dict:
    """Delete one fork branch after reading its SHA again (and, for F2, the upstream branch's)."""
    b = x["name"]
    ref = urllib.parse.quote(b, safe="/")  # a # or ? in a name would cut the path short at another branch

    def tip(repo: str) -> str | None:
        try:
            return ((gh("api", f"repos/{repo}/git/ref/heads/{ref}") or {}).get("object") or {}).get("sha")
        except GhError as e:
            if gh_missing(e):
                return None
            raise
    gone = dict(x, action="INFO", reason=f"{b} was already gone")
    moved = lambda now: dict(x, action="KEEP", kind="merged-kept", reason=f"the tip moved to {now[:8]} after the plan")
    try:
        if x["rule"] == "F2" and (up := tip(r.repo)) != x["sha"]:  # upstream first, so the fork read is the latest
            went = f"moved to {up[:8]}" if up else "is gone"
            return dict(x, action="KEEP", kind="merged-kept", reason=f"upstream {b} {went} after the plan")
        now = tip(r.fork)
        if now is None:
            return gone
        if now != x["sha"]:
            return moved(now)
    except GhError as e:
        return row("WARN", repo=r.fork, reason=f"couldn't read {b}: {e}")
    try:
        gh("api", "-X", "DELETE", f"repos/{r.fork}/git/refs/heads/{ref}", json_out=False, tries=1)
    except GhError as e:  # it may have gone through anyway: what the branch is now decides
        try:
            now = tip(r.fork)
        except GhError:
            now = x["sha"]
        if now is not None:
            return moved(now) if now != x["sha"] else row("WARN", repo=r.fork, reason=f"couldn't delete {b}: {e}")
    return x


def apply_local(r: PruneRepo, x: dict, days: int = 3) -> list[dict]:
    """Delete one local branch, linked worktree (then its branch) or tracking ref, each only while it's where the
    plan saw it, and a worktree only while it holds no work. Both are checked again before each try: prune_git
    tries once more after a lock error, and a lock that stays is left alone. A worktree removed
    whose branch then can't go comes back as its DELETE and a WARN."""
    clone, name = r.clone, x["name"]
    keep = lambda why, **kw: dict(x, action="KEEP", kind="merged-kept", reason=why, **kw)

    def branch_unmoved():
        if prune_git(clone, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}").stdout.strip() != x["sha"]:
            raise Stale("moved since the plan")

    def failed(what: str, p: subprocess.CompletedProcess, then: str = "") -> dict:
        return row("WARN", repo=r.repo, reason=f"{what} failed{then}: {(p.stderr or p.stdout).strip()[:300]}")

    if x["scope"] == "ref":
        # only if it hasn't moved; --no-deref deletes a symbolic ref itself, never the ref it points at
        p = prune_git(clone, "update-ref", "--no-deref", "-d", f"refs/remotes/{name}", x["sha"])
        return [x if p.returncode == 0 else failed(f"git update-ref -d refs/remotes/{name}", p)]
    done = []
    if x["scope"] == "worktree":
        def where_planned():
            w = next((w for w in worktrees(clone) if same_path(w["path"]) == same_path(x["path"])), None)
            if not w or w["head"] != x["sha"] or w["branch"] != name:
                raise Stale("moved since the plan")

        def still_clean():  # git worktree remove deletes ignored files, such as a .env, so look again first
            where_planned()
            if why := worktree_work(Path(x["path"]), days, time.time() - days * 86400):
                raise Stale(why)
            where_planned()  # last, so a switch during the file checks is caught right before the removal
        try:  # never --force: git refuses a worktree with changes
            p = prune_git(clone, "worktree", "remove", x["path"], check=still_clean)
        except Stale as e:
            return [keep(str(e))]
        if p.returncode:
            return [failed(f"git worktree remove {x['path']}", p, f", so {name} stays")]
        done = [x]
    try:
        p = prune_git(clone, "branch", "-D", name, check=branch_unmoved)
    except Stale as e:  # after a removed worktree, the KEEP is the branch's alone
        return done + [keep(str(e), scope="branch", path=None, size_bytes=None) if done else keep(str(e))]
    return done + [failed(f"git branch -D {name}", p)] if p.returncode else [x]


def apply_row(r: PruneRepo, x: dict, days: int = 3) -> list[dict]:
    return [apply_fork(r, x)] if x["scope"] == "fork" else apply_local(r, x, days)


def prune_held(trees: list[dict], protect: Protect) -> bool:
    """Whether a thread holds a worktree whose folder is gone, by its path or its branch, so git worktree prune
    mustn't run in that clone."""
    return any(w["prunable"] and (same_path(w["path"]) in protect.worktrees or w["branch"] in protect.branches)
               for w in trees)


def prune_worktree_entries(r: PruneRepo, protect: Protect) -> list[dict]:
    """With a complete protect file, worktree entries whose folder is gone are pruned, so their branches can go.
    Without one, a live thread's folder may only be missing for now, so the entries stay."""
    if not protect.complete:
        return [row("INFO", repo=r.repo, reason="no complete protect file, so git worktree prune didn't run")]
    if prune_held(worktrees(r.clone), protect):
        return [row("INFO", repo=r.repo, reason="a thread holds a worktree whose folder is gone, so git worktree "
                                                "prune didn't run")]
    p = prune_git(r.clone, "worktree", "prune", "--verbose")
    n = sum(line.startswith("Removing ") for line in (p.stdout + p.stderr).splitlines())
    if p.returncode:
        return [row("WARN", repo=r.repo, reason=f"git worktree prune failed in {r.clone}: {p.stderr.strip()[:300]}")]
    if n:
        return [row("INFO", repo=r.repo, reason=f"git worktree prune removed {n} "
                                                f"entr{'y' if n == 1 else 'ies'} whose folder was gone")]
    return []


def apply_repo(r: PruneRepo, protect: Protect, fork_pass: bool, local_pass: bool, days: int, here: Path,
               mains: tuple) -> collections.abc.Iterator[dict]:
    """One repo planned again and carried out. Its worktree entries are pruned once its gh queries succeed."""
    yield from plan_repo(r, protect, fork_pass, local_pass, days, here, mains, apply=True)


RESTORE_NOTE = """\
# Branches, worktrees and tracking refs swarms.py prune deleted, one per line, tab separated:
# date, machine, scope, repo, name, full SHA, rule, PR.
# To restore a local branch: git branch <name> <sha> in that repo's clone (a worktree: then git worktree add).
# To restore a fork branch: Restore branch on its PR's page, or gh api repos/<fork>/git/refs -f ref=refs/heads/<name> -f sha=<sha>.
# To restore a tracking ref: git update-ref refs/remotes/<name> <sha> in that repo's clone.
"""


def record_lines(rows: list[dict]) -> list[str]:
    today = dt.date.today().isoformat()
    return ["\t".join([today, machine(), x["scope"], x["repo"], x["name"], x["sha"] or "", x["rule"] or "",
                       str(x["pr"] or "")]) for x in rows if x["action"] == "DELETE"]


def write_record(lines: list[str]) -> str | None:
    """Append the deletions to spring-cleaning/<date>-<machine>.txt in the tasks root. Returns a warning when
    they couldn't be written or pushed."""
    name = f"{dt.date.today().isoformat()}-{machine()}.txt"
    try:
        with tasks_write(f"prune on {machine()}: {len(lines)} deleted") as root:
            f = root / "spring-cleaning" / name
            f.parent.mkdir(parents=True, exist_ok=True)
            text = "" if f.exists() else RESTORE_NOTE
            with f.open("a", encoding="utf-8", newline="\n") as out:
                out.write(text + "".join(line + "\n" for line in lines))
    except (TasksSyncError, OSError) as e:
        return f"the record of what was deleted wasn't written: {e} The rows follow."
    return None


# ---------------------------------------------------------------- rules watch

# swarms/rules.lock holds, per target, the commit of each repo at which Khalil last reviewed its guidance, the
# files each repo block of the profile lists under "guidance". Moving the lock is a PR to the skills repo.
RULES_LOCK = SKILLS_DIR.parent / "swarms" / "rules.lock"


def branch_head(repo: str, branch: str) -> str:
    return gh("api", "-H", "Accept: application/vnd.github.sha", f"repos/{repo}/commits/{branch}", json_out=False).strip()


def guidance_blobs(repo: str, ref: str, paths: list[str]) -> dict[str, tuple[str, str]]:
    """{lowercased path: (path, blob sha)} for the guidance files present at `ref`. GitHub reads template names in any case."""
    tree = gh("api", f"repos/{repo}/git/trees/{ref}?recursive=1")
    if tree.get("truncated"):
        raise GhError(f"the tree of {repo} at {ref[:12]} is too big to list in one call")
    wanted = {p.lower() for p in paths}
    return {e["path"].lower(): (e["path"], e["sha"]) for e in tree["tree"] if e["type"] == "blob" and e["path"].lower() in wanted}


def guidance_diff(repo: str, paths: list[str], old: str, new: str) -> list[tuple[str, str]]:
    """(path, unified diff) for each guidance file that differs between two commits, in the profile's order."""
    if old == new:
        return []
    before, after = guidance_blobs(repo, old, paths), guidance_blobs(repo, new, paths)
    out = []
    for key in dict.fromkeys(p.lower() for p in paths):
        a, b = before.get(key), after.get(key)
        if (a and b and a[1] == b[1]) or not (a or b):
            continue
        old_text = (raw_file(repo, a[0], old) or "") if a else ""
        new_text = (raw_file(repo, b[0], new) or "") if b else ""
        diff = difflib.unified_diff(old_text.splitlines(), new_text.splitlines(),
                                    f"{repo}/{a[0]} @ {old[:12]}" if a else "/dev/null",
                                    f"{repo}/{b[0]} @ {new[:12]}" if b else "/dev/null", lineterm="")
        out.append(((b or a)[0], "\n".join(diff)))
    return out


def read_lock(path: Path = RULES_LOCK) -> dict[str, dict[str, str]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


# Parses the lines rules_report prints, for publish approve. A repo that isn't in the lock ("lock none") doesn't match.
RULES_LINE = re.compile(r"^rules \S+ (\S+/\S+): lock [0-9a-f]{12} -> \S+ ([0-9a-f]{40}),", re.M)


def rules_report(name: str, lock: dict) -> tuple[list[str], dict[str, str]]:
    """The `rules` lines for one target, and each of its repos' head commit."""
    lines, heads = [], {}
    for block in TARGETS[name].repos:
        repo = block.repo
        head = heads[repo] = branch_head(repo, block.base)
        locked = lock.get(name, {}).get(repo)
        if not locked:
            lines.append(f"rules {name} {repo}: lock none -> {block.base} {head}, not in the lock; "
                         "review its guidance and add it to swarms/rules.lock")
            continue
        changes = guidance_diff(repo, list(block.guidance), locked, head)
        count = f"{len(changes)} guidance file{'s' * (len(changes) != 1)} changed" if changes else "no change"
        lines.append(f"rules {name} {repo}: lock {locked[:12]} -> {block.base} {head}, {count}")
        lines += [diff for _, diff in changes]
    return lines, heads


def lock_waits(root: Path, since: dt.date) -> list[str]:
    """How long each upstream guidance change waited for review: from its commit to the commit of `root`'s
    swarms/rules.lock that moved the lock past it, for each lock move since `since`."""
    lines = []
    # First parent: a lock PR counts when it merged, and each move compares with the lock before the merge.
    for entry in git(root, "log", "--first-parent", f"--since={since}", "--reverse", "--format=%H %cI", "--",
                     "swarms/rules.lock").splitlines():
        sha, moved = entry.split()
        moved_at = dt.datetime.fromisoformat(moved.replace("Z", "+00:00"))
        before = json.loads(git(root, "show", f"{sha}^:swarms/rules.lock", check=False) or "{}")
        after = json.loads(git(root, "show", f"{sha}:swarms/rules.lock"))
        for name, repos in after.items():
            for repo, new in repos.items():
                old = before.get(name, {}).get(repo)
                side = TARGETS.owning(repo)[1]
                if not old or old == new or not side:
                    continue
                # The commits the move added, so a change merged after `old` counts whatever its commit date.
                added = set(gh("api", "--paginate", f"repos/{repo}/compare/{old}...{new}?per_page=100",
                               "--jq", ".commits[].sha", json_out=False).split())
                for path in side.guidance:
                    for c in gh("api", f"repos/{repo}/commits?sha={new}&path={path}&per_page=100") or []:
                        if c["sha"] not in added:
                            continue
                        at = dt.datetime.fromisoformat(c["commit"]["committer"]["date"].replace("Z", "+00:00"))
                        lines.append(f"waited {repo} {c['sha'][:12]} {path}: committed {at.date()}, lock moved "
                                     f"{moved_at.date()}, {(moved_at - at).total_seconds() / 86400:.1f} days")
    return lines


# ---------------------------------------------------------------- publish

PLACEHOLDER = re.compile(r"<(?!https?://|!--)(?:[A-Z]|model|url|link|number|date|sha|n|m|[^<>\n]*\s[^<>\n]*)>")
REF = re.compile(r"\{\{(\w+)\.(url|number)\}\}")
# Kye asked on 2026-11-20 for an issue behind every PR, so people can see what's being worked on.
# A disclosure line that names the model ends with "(<model name>, <model id>)".
MODEL_ID = re.compile(r"\([^(),]+,\s*[a-z0-9][a-z0-9._-]*\)\s*$")
# Repo permissions that may set labels on an issue or a PR.
LABELERS = ("triage", "push", "maintain", "admin")


def disclosure_problem(t: Target, text: str, line_start: bool = False) -> str:
    """What's wrong with a text's AI disclosure line under target t's rule, or an empty string."""
    found = [line.strip() for line in text.splitlines()
             if (line.strip().startswith(t.disclosure) if line_start else t.disclosure in line)]
    if not found:
        return f"has no '{t.disclosure}' line; the repo requires AI disclosure"
    if t.disclosure_model_id and not MODEL_ID.search(found[-1]):
        return ("has a disclosure line that names no model ID; end it with the model's name and ID, "
                "such as (Claude Opus 5.5, claude-opus-5-5)")
    refused = models.body_problems(text, t.disclosure, [], t.models)
    return f"{'; '.join(refused)}. {models.redo(t.models, t.start_model)}" if refused else ""


def auto_close_problem(side: Repo | None, text: str) -> str:
    """The words in a title or body that make the repo's workflows close it, or an empty string."""
    hits = dict.fromkeys(m.group(0) for p in (side.auto_close if side else ()) for m in p.finditer(text))
    return f"says {', '.join(map(repr, hits))}, and {side.repo} closes any issue or PR that does; reword it" if hits else ""


# ---------------------------------------------------------------- models


def pr_commits(repo: str, number: int | str) -> list[tuple[str, str, int]]:
    """A PR's commits as (sha, message, parent count)."""
    return [(c["sha"], c["commit"]["message"], len(c["parents"]))
            for c in gh_pages(f"repos/{repo}/pulls/{number}/commits?per_page=100")]


def tree_commits(tree: Path, side: Repo, ref: str) -> tuple[str, list[tuple[str, str, int]]]:
    """The base a tree's branch is compared with, and the commits `ref` has that the base doesn't."""
    base = f"{upstream_remote(tree, side.repo)}/{side.base}"
    out = []
    for entry in git(tree, "log", "--format=%H%x00%P%x00%B%x01", f"{base}..{ref}", "--").split("\x01"):
        if entry.strip():
            sha, parents, message = entry.strip().split("\x00", 2)
            out.append((sha, message, len(parents.split())))
    return base, out


def pr_model_problems(t: Target, body: str | None, commits: list[tuple[str, str, int]]) -> list[str]:
    """Every refused, unnamed or left-out model in a PR's commits and body. A body of None isn't checked."""
    return models.commit_problems(commits, t.models) + (
        [f"the PR body {p}" for p in models.body_problems(body, t.disclosure, commits, t.models)] if body is not None else [])


def open_pr_of(repo: str, head: str) -> dict | None:
    """The open PR on `repo` from the branch `head`, as owner:branch, or None."""
    found = gh("api", f"repos/{repo}/pulls?state=open&head={urllib.parse.quote(head, safe=':')}") or []
    return found[0] if found else None


OPEN_PRS = """query($q:String!,$endCursor:String){search(query:$q,type:ISSUE,first:25,after:$endCursor){
pageInfo{hasNextPage endCursor} nodes{... on PullRequest{url body commits(first:100){totalCount
nodes{commit{oid message parents{totalCount}}}}}}}}"""


def open_pr_models(repo: str) -> list[tuple[str, str, list[tuple[str, str, int]], int]]:
    """(URL, body, commits, commit count) for each open PR of mine on a repo, 25 to a request."""
    pages = gh("api", "graphql", "--paginate", "--slurp", "-f", f"query={OPEN_PRS}",
               "-f", f"q=repo:{repo} is:pr is:open author:{USER}") or []
    return [(pr["url"], pr["body"] or "",
             [(n["commit"]["oid"], n["commit"]["message"], n["commit"]["parents"]["totalCount"]) for n in pr["commits"]["nodes"]],
             pr["commits"]["totalCount"])
            for page in pages for pr in page["data"]["search"]["nodes"]]


def scan_open_models() -> int:
    """Check every open PR of mine on every target's repos, one request chain per repo at a time. Read-only."""
    jobs = [(t, side.repo) for t in TARGETS.values() for side in t.repos]
    with cf.ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        found = list(pool.map(open_pr_models, [repo for _, repo in jobs]))
    bad = total = 0
    for (t, _), prs in zip(jobs, found):
        for url, body, commits, count in prs:
            problems = pr_model_problems(t, body, commits)
            if len(commits) != count:
                problems.append(f"only {len(commits)} of its {count} commits were read")
            total += 1
            bad += bool(problems)
            print("".join(f"FAIL {url} {p}\n" for p in problems), end="")
    print(f"RESULT {bad} of {total} open PRs name a refused, unnamed or left-out model. Only credits are read, so a PR "
          "that leaves a model out of both its commits and its body passes")
    return 1 if bad else 0


def cmd_models(a):
    t = a.t
    if a.start:
        print(t.start_model)
        return 0
    if a.open:
        return scan_open_models()
    if a.number:
        repo = t.repo_for(a.repo).repo
        pr = gh("api", f"repos/{repo}/pulls/{a.number}")
        commits, body, where = pr_commits(repo, a.number), pr.get("body") or "", pr["html_url"]
    elif a.tree:
        tree = Path(a.tree).resolve()
        side = TARGETS.of_tree(tree)[1] or t.code
        base, commits = tree_commits(tree, side, a.commit)
        pr = open_pr_of(side.repo, a.head_branch) if a.head_branch else None
        body, where = (pr.get("body") or "") if pr else None, f"{a.commit} since {base}"
        where += f" and {pr['html_url']}" if pr else ""
    else:
        raise SystemExit("FAIL give a PR number, --tree, --open or --start")
    problems = pr_model_problems(t, body, commits)
    for p in problems:
        print(f"FAIL {p}")
    if not problems:
        print(f"PASS {len(commits)} commits in {where} credit only accepted models")
        return 0
    if any("leaves out" not in p for p in problems):
        print(models.redo(t.models, t.start_model))
    else:
        print("Add the missing model to the body's disclosure line, once Khalil approves that edit, and then push. "
              "Never take the credit out of the commit.")
    return 1


def labels_at_create_problem(t: Target, title: str, labels: list[str]) -> str:
    """What's wrong with the labels a PR gets at create (one category, at least one area), or an empty string."""
    want = t.title_types.get(pr_type(title))
    if not want:
        return f"the title's type {pr_type(title) or '(none)'} isn't one of {', '.join(t.title_types)}"
    categories = [label for label in labels if any(label in v for v in t.title_types.values())]
    if len(categories) != 1 or categories[0] not in want:
        return (f"needs the category label {' or '.join(want)} for {pr_type(title)} and no other category, "
                f"not {categories or 'none'}")
    if not any(label in t.areas for label in labels):
        return f"needs at least one area label: {', '.join(t.areas)}"
    return ""


def body_edit_args(repo: str, url: str, body_file: Path) -> list[str]:
    """The gh arguments that replace a posted PR's body, the way the repo's target allows."""
    owner = TARGETS.owning(repo)[0]
    if owner and owner.body_edit == "gh-api-patch":  # gh pr edit fails there
        return ["api", "-X", "PATCH", f"repos/{repo}/pulls/{url.rstrip('/').split('/')[-1]}", "-F", f"body=@{body_file}"]
    return ["pr", "edit", url, "--body-file", str(body_file)]


def load_manifest(task: Path, t: Target, typed: bool = False) -> tuple[dict, Target]:
    """publish.json with its defaults filled, and its target. The target init recorded, and Khalil approved with
    the text, wins over the command's t; a --target typed that names another fails."""
    path = task / "publish.json"
    if not path.exists():
        raise SystemExit(f"FAIL no publish.json in {task}")
    m = json.loads(path.read_text(encoding="utf-8"))
    t = recorded_target(m.get("target"), t, typed, path)
    ids = []
    for pr in m.get("prs") or []:
        for key in ("id", "repo", "head", "sha", "title", "body"):
            if not pr.get(key):
                raise SystemExit(f"FAIL publish.json: a PR is missing '{key}'")
        if ":" not in pr["head"]:
            raise SystemExit(f"FAIL publish.json: head must be owner:branch, got {pr['head']}")
        side = t.side(pr["repo"])
        pr.setdefault("base", side.base if side else "main")
        pr.setdefault("label", side is t.code and bool(t.ai_label))  # wait for the labeler's AI label
        pr.setdefault("labels", [])  # set at create when the target's labels.mode is at-create
        pr.setdefault("drift", "fail")
        ids.append(pr["id"])
    if not ids or len(ids) != len(set(ids)):
        raise SystemExit("FAIL publish.json needs at least one PR, with unique ids")
    return m, t


GATE_QUESTION = "text-gate.md"  # the text gate question, as Khalil saw it


def approved_files(m: dict) -> list[str]:
    files = ["publish.json"]  # where it posts and how it's announced are part of what Khalil approved
    for pr in m["prs"]:
        files += [pr["title"], pr["body"]] + ([pr["relabel_body"]] if pr.get("relabel_body") else [])
    if m.get("approval"):
        files.append(GATE_QUESTION)
    return list(dict.fromkeys(files))


def khalils_answer(question_file: str | None, texts: dict[str, str], answer: str | None) -> tuple[str, str]:
    """The question Khalil saw and his reply, word for word. Refuses a question that doesn't show every
    text in full, ignoring whitespace, or an empty reply: only Khalil approves what goes public."""
    question = Path(question_file).read_text(encoding="utf-8") if question_file and Path(question_file).is_file() else ""
    flat = lambda text: " ".join(text.split())
    unseen = [name for name, text in texts.items() if flat(text) not in flat(question)]
    if unseen:
        raise SystemExit(f"FAIL the --question file doesn't show {', '.join(unseen)} in full; "
                         "the question Khalil answers must show every text it approves")
    if not clean_cell(answer):
        raise SystemExit("FAIL --answer must hold Khalil's reply to that question, word for word")
    return question, clean_cell(answer)


def texts(pr: dict) -> list[str]:
    """Every file that can end up on GitHub for this PR: title, body, and the relabel body."""
    return [pr["title"], pr["body"]] + ([pr["relabel_body"]] if pr.get("relabel_body") else [])


def sha256(path: Path) -> str:
    """The hash of a text file with LF endings, so git's CRLF checkout on Windows doesn't change it."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def same_text(path: Path, want: str) -> bool:
    """Whether want is the file's hash. Approvals saved before sha256 ignored line endings hold the hash of the
    raw bytes, which were LF, CRLF or a mix."""
    raw = path.read_bytes()
    crlf = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    return want in (sha256(path), hashlib.sha256(crlf).hexdigest(), hashlib.sha256(raw).hexdigest())


def render(text: str, posted: dict[str, dict], pending: str = "(linked in a moment)") -> str:
    def sub(match):
        ref = posted.get(match.group(1))
        if not ref:
            return pending
        return str(ref["number"] if match.group(2) == "number" else ref["url"])
    return REF.sub(sub, text)


def issue_pattern(t: Target) -> re.Pattern:
    words = "|".join(re.escape(w).replace("\\ ", r"\s+") for w in t.issue_link)
    return re.compile(rf"(?i)\b(?:{words})\s+#(\d+)\b")


def issue_ref(t: Target, text: str) -> re.Match | None:
    """The body's link to its issue, in one of the profile's `issue_link` words and, when the profile sets
    `issue_link_lines`, within that many first non-blank lines."""
    lines = t.issue_link_lines
    if lines:
        text = "\n".join([line for line in text.splitlines() if line.strip()][:lines])
    return issue_pattern(t).search(text)


# The API's PR template puts a `Docs:` line under "## Docs". It links the docs PR, or says no docs change is needed.
DOCS_LINE = re.compile(r"^Docs:[ \t]*(.*?)[ \t]*$", re.M)
NO_DOCS_UPDATE = re.compile(r"checked, no update needed[ \t]*[.!]?", re.I)  # all of the line: no "but ..." after it
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
PUBLIC_API = ("a route, a request or response field, a default, a limit, a status code, an error body, pricing, billing, "
              "a rate limit, a model, a swarm or reasoning agent type, or auth")


def docs_line(body: str) -> str | None:
    """What a PR body's `Docs:` line says, or None when it has none. A code block or an HTML comment, such as the
    template's own instructions, holds no line."""
    found = DOCS_LINE.search(strip_code(HTML_COMMENT.sub("", body)))
    return found.group(1) if found else None


def marks_security(title: str, labels: list[str]) -> bool:
    """Whether a PR's title or labels mark it a security fix: a `[SECURITY]` title or the `security` label."""
    return pr_type(title) == "SECURITY" or "security" in labels


def says_security_docs(t: Target, value: str | None) -> bool:
    """Whether a `Docs:` line says exactly what the target's rule asks of a security fix."""
    return bool(t.security_docs) and value == t.security_docs


def sections_problem(t: Target, body: str) -> str:
    """What keeps a body from following the code repo's PR template: its "## " headings, in the profile's order."""
    headings = [h.lower() for h in re.findall(r"^##[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", strip_code(HTML_COMMENT.sub("", body)), re.M)]
    at, off = 0, []
    for want in t.body_sections:
        if want.lower() in headings[at:]:
            at = headings.index(want.lower(), at) + 1
        else:
            off.append(f"## {want}")
    return (f"doesn't follow the repo's PR template, which has the headings "
            f"{', '.join(f'## {h}' for h in t.body_sections)} in that order; missing or out of order: "
            f"{', '.join(off)}") if off else ""


def docs_line_checks(t: Target, m: dict, pr: dict, name: str, body: str, security: bool = False) -> list[str]:
    """PASS and FAIL lines for a code PR body's `Docs:` line under a linked docs rule: it links a docs PR that
    publish.json holds or that exists, or says none is needed, which a public API change never gets. A security
    fix, by its title or labels, gets no docs PR, and its line says what the profile's `security_docs_line` gives."""
    tag, value = f"[{pr['id']}] {name}", docs_line(body)
    docs_prs = [p for p in m["prs"] if p["repo"] == t.docs.repo]
    if security and t.security_docs:
        if says_security_docs(t, value):
            return [f"PASS {tag} Docs: {t.security_docs}, since a security fix gets no docs PR"]
        return [f"FAIL {tag} is a security fix, which gets no {t.docs.repo} PR whatever it changes; write "
                f"`Docs: {t.security_docs}`" + (f" instead of `Docs: {value}`" if value is not None else "")]
    if says_security_docs(t, value):
        return [f"FAIL {tag} says `Docs: {t.security_docs}`, but neither its title nor its labels mark it a security "
                "fix; give it a `[SECURITY]` title if it is one, else link a docs PR or write `Docs: checked, no update needed`"]
    if value is None:
        return [f"FAIL {tag} has no Docs: line; write `Docs: <docs PR URL>`, or `Docs: checked, no update needed`"]
    if NO_DOCS_UPDATE.fullmatch(value):
        if docs_prs:
            return [f"FAIL {tag} says no docs update is needed, but publish.json has the docs PR [{docs_prs[0]['id']}]; "
                    "link it with `Docs: {{" + docs_prs[0]["id"] + ".url}}`"]
        if pr.get("public_api") is not False:
            return [f"FAIL {tag} says no docs update is needed, which {t.maintainer} doesn't accept for a change to "
                    f"{PUBLIC_API}. Link a docs PR, or after checking that this change touches none of them, "
                    f'set "public_api": false on [{pr["id"]}] in publish.json']
        return [f"PASS {tag} Docs: no update needed, and publish.json says the change isn't public"]
    ref = re.fullmatch(r"\{\{(\w+)\.url\}\}", value)
    url = re.fullmatch(rf"https://github\.com/{re.escape(t.docs.repo)}/pull/\d+", value, re.I)
    if ref and any(p["id"] == ref.group(1) for p in docs_prs):
        return [f"PASS {tag} Docs: links the docs PR [{ref.group(1)}]"]
    if url:
        try:
            state = gh("pr", "view", value, "--json", "state")["state"]
        except GhError as e:
            return [f"FAIL {tag} Docs: link {value} could not be read: {e}"]
        return [f"PASS {tag} Docs: links {value}, which is open" if state == "OPEN" else
                f"FAIL {tag} Docs: link {value} is {state.lower()}; a docs PR merges after its API PR, "
                "so a linked one is open and never closed without merging"]
    return [f"FAIL {tag} Docs: says '{value}'; write a {t.docs.repo} PR URL, `{{{{<docs PR id>.url}}}}` for a docs PR in "
            "publish.json, or `checked, no update needed`"]


def docs_checks(t: Target, task: Path, m: dict) -> list[str]:
    """What a linked docs rule asks of the PRs in a task folder: each code body follows the PR template and has its
    `Docs:` line, and each docs PR opens by naming the code PR it documents."""
    if not t.docs_linked:
        return []
    lines = []

    def read(name: str) -> str:
        return (task / name).read_text(encoding="utf-8") if (task / name).exists() else ""

    code_ids = sorted(p["id"] for p in m["prs"] if p["repo"] == t.code.repo)
    security = any(marks_security(read(p["title"]), p["labels"]) for p in m["prs"] if p["repo"] == t.code.repo)
    if m.get("security") and t.security_docs and not security:
        lines.append(f"FAIL publish.json marks a security fix, but no {t.code.label} title or label does; give it a "
                     "`[SECURITY]` title, which takes the security label, so reviewers see why it has no docs PR")
    for pr in m["prs"]:
        if pr["repo"] == t.code.repo:
            for name in texts(pr)[1:]:
                problem = sections_problem(t, read(name))
                lines.append(f"FAIL [{pr['id']}] {name} {problem}" if problem
                             else f"PASS [{pr['id']}] {name} follows the PR template")
                lines += docs_line_checks(t, m, pr, name, read(name), marks_security(read(pr["title"]), pr["labels"]))
        elif pr["repo"] == t.docs.repo and security and t.security_docs:
            lines.append(f"FAIL [{pr['id']}] a security fix gets no {t.docs.repo} PR, even for a status code, an error "
                         "body or a limit a client can see; take this PR out of publish.json")
        elif pr["repo"] == t.docs.repo:
            first = next((line for line in read(pr["body"]).splitlines() if line.strip()), "")
            found = re.match(rf"Docs for {re.escape(t.code.repo)}#(\d+|\{{\{{(\w+)\.number\}}\}})\. Merge after it\.", first)
            ok = found and (found.group(2) is None or found.group(2) in code_ids)
            lines.append(f"PASS [{pr['id']}] {pr['body']} opens by naming the PR it documents" if ok else
                         f"FAIL [{pr['id']}] {pr['body']} must open with `Docs for {t.code.repo}#<code PR number>. Merge "
                         "after it.`, with {{" + (code_ids or [t.name])[0] + ".number}} for the code PR in publish.json")
    return lines


def issue_checks(t: Target, task: Path, m: dict, recorded: int | None = None) -> list[str]:
    """Each code PR closes an open issue, and each docs PR names it. A security fix needs one only when its record names one."""
    if m.get("security") and not recorded:
        return []
    lines, numbers = [], set()

    def read(name: str) -> str:
        return (task / name).read_text(encoding="utf-8") if (task / name).exists() else ""

    code = t.code.repo
    for pr in (p for p in m["prs"] if p["repo"] == code):
        for name in texts(pr)[1:]:
            body = strip_code(read(name))
            found = issue_ref(t, body)
            where = f" in its first {t.issue_link_lines} lines" if t.issue_link_lines else ""
            if found:
                numbers.update(map(int, issue_pattern(t).findall(body)))
            else:
                lines.append(f"FAIL [{pr['id']}] {name} closes no issue{where}: write Closes #N, "
                             "or Part of #N for one PR of a split")
    if recorded:
        if numbers - {recorded}:
            lines.append(f"FAIL code PR must name recorded issue #{recorded}")
        numbers.add(recorded)
        if t.docs_linked:
            for pr in m["prs"]:
                if pr["repo"] != t.docs.repo:
                    continue
                match = re.match(rf"Docs for {re.escape(code)}#(\d+)\.", read(pr["body"]).lstrip())
                if match:
                    body = gh("pr", "view", match[1], "--repo", code, "--json", "body").get("body") or ""
                    body = strip_code(body)
                    if not issue_ref(t, body) or set(issue_pattern(t).findall(body)) != {str(recorded)}:
                        lines.append(f"FAIL code PR #{match[1]} must name recorded issue #{recorded}")
    if len(numbers) > 1:
        return lines + [f"FAIL the {t.code.label} bodies close different issues: {', '.join(f'#{n}' for n in sorted(numbers))}"]
    for number in numbers:
        try:
            issue = gh("api", f"repos/{code}/issues/{number}")
            ok = issue["state"] == "open" and "pull_request" not in issue
            lines.append(f"PASS #{number} is an open issue" if ok else f"FAIL #{number} is not an open issue")
        except GhError as e:
            lines.append(f"FAIL could not read issue #{number}: {e}")
        for pr in (p for p in m["prs"] if p["repo"] != code and not t.docs_linked):  # a linked one names its code PR
            for name in texts(pr)[1:]:
                refs = re.findall(rf"(?<![\w.-]){re.escape(code)}(?:#|/issues/)(\d+)\b", read(name), re.I)
                if str(number) not in refs:
                    lines.append(f"FAIL [{pr['id']}] {name} doesn't name {code}#{number}")
                elif set(refs) != {str(number)}:
                    lines.append(f"FAIL [{pr['id']}] {name} names another issue alongside {code}#{number}")
    return lines


def upstream_checks(t: Target, task: Path, m: dict) -> list[str]:
    """Upstream guidance is what it was when Khalil approved the text, so he approved it with the current rules in view."""
    if not m.get("approval"):
        return []
    seen = m["approval"].get("upstream")
    if not seen:  # approvals from before the rules watch, scheduled publishes included
        return [f"FAIL the approval doesn't record which upstream guidance Khalil saw. To approve again: run `python3 "
                f"swarms.py rules --target {t.name}`, add its output to the end of {task / GATE_QUESTION}, ask "
                f"Khalil that question again, then run `python3 swarms.py publish approve {task} --question "
                f"{task / GATE_QUESTION} --answer <his reply, word for word>`"]
    lines = []
    for repo, sha in seen.items():
        _, block = TARGETS.owning(repo)
        if not block:
            lines.append(f"FAIL {repo} is in no profile, so its guidance can't be checked; approve again")
            continue
        try:
            changed = [path for path, _ in guidance_diff(repo, list(block.guidance), sha, branch_head(repo, block.base))]
        except GhError as e:
            lines.append(f"FAIL could not read the upstream guidance of {repo}: {e}")
            continue
        lines.append(f"FAIL {repo} changed its guidance ({', '.join(changed)}) after Khalil approved the text; run `swarms.py rules "
                     f"--target {t.name}`, ask the text gate question again with its output, and approve again"
                     if changed else f"PASS {repo} guidance unchanged since the approval")
    return lines


def publish_checks(t: Target, task: Path, m: dict, on: str | None) -> list[str]:
    lines: list[str] = []

    def say(status: str, text: str):
        lines.append(f"{status} {text}")

    if on and dt.date.today().isoformat() != on:
        say("FAIL", f"today is {dt.date.today()}, but this publish is for {on}; a missed T3 run moves to next week")
    owners = {pr["head"].split(":")[0] for pr in m["prs"]}
    try:
        login = gh("api", "user", "--jq", ".login", json_out=False).strip()
        say("PASS" if login in owners else "FAIL", f"gh logged in as {login}")
    except GhError as e:
        say("FAIL", f"gh auth: {e}")
    approved = task / "approved.sha256"
    approved_at = dt.datetime.fromtimestamp(approved.stat().st_mtime, dt.timezone.utc) if approved.exists() else now_utc()
    ids = {pr["id"] for pr in m["prs"]}
    order = [pr["id"] for pr in m["prs"]]
    for i, pr in enumerate(m["prs"]):
        title = (task / pr["title"]).read_text(encoding="utf-8") if (task / pr["title"]).exists() else ""
        later = sorted({ref for ref, _ in REF.findall(title)} & set(order[i:]))
        if later:
            say("FAIL", f"[{pr['id']}] {pr['title']} names {', '.join(later)}, which posts after it; "
                        "titles aren't edited after posting, so reorder publish.json")
    for pr in m["prs"]:
        for name in texts(pr):
            text = (task / name).read_text(encoding="utf-8") if (task / name).exists() else ""
            unknown = sorted({ref for ref, _ in REF.findall(text)} - ids)
            if unknown:
                say("FAIL", f"[{pr['id']}] {name} names unknown PR ids: {', '.join(unknown)}")
    if not approved.exists():
        say("FAIL", "no approved.sha256: run `publish approve` after Khalil approves the text")
    else:
        bad = approval_changes(task, m)
        say("FAIL" if bad else "PASS", f"approved text changed or missing: {', '.join(bad)}" if bad else "approved text and publish.json unchanged")
    if not (m.get("approval") or {}).get("answer"):  # only Khalil approves PR text; Sol's APPROVE is not an answer
        say("FAIL", "no record of Khalil's answer at the text gate; ask him, then run "
                    "`publish approve --question <file> --answer <his reply>`")
    lines += upstream_checks(t, task, m)
    item = {}
    try:
        item = publication_item(t, task, m)
        if "legacy" not in item:
            lines += issue_checks(t, task, m, item.get("number"))
    except (SystemExit, GhError) as e:
        say("FAIL", str(e).removeprefix("FAIL "))
    lines += docs_checks(t, task, m)
    for pr in m["prs"]:
        repo, (owner, branch) = pr["repo"], pr["head"].split(":", 1)
        fork = f"{owner}/{repo.split('/')[1]}"
        tag = f"[{pr['id']}]"
        title = (task / pr["title"]).read_text(encoding="utf-8") if (task / pr["title"]).exists() else ""
        for name in texts(pr):
            text = (task / name).read_text(encoding="utf-8") if (task / name).exists() else ""
            holes = sorted(set(PLACEHOLDER.findall(text)))
            if holes:
                say("FAIL", f"{tag} {name} still has placeholders: {' '.join(holes)}")
            problem = disclosure_problem(t, text) if name != pr["title"] else ""
            if problem:
                say("FAIL", f"{tag} {name} {problem}")
            closes = auto_close_problem(t.side(repo), text)
            if closes:
                say("FAIL", f"{tag} {name} {closes}")
        if repo == t.code.repo and marks_security(title, pr["labels"]) and not m.get("security"):
            say("FAIL", f'{tag} its title or labels mark a security fix, but publish.json doesn\'t: set "security": true, '
                        "so it gets no public issue and goes only to #management or product channel")
        if repo == t.code.repo and t.label_mode == "at-create":
            problem = labels_at_create_problem(t, title, pr["labels"])
            say("FAIL" if problem else "PASS", f"{tag} labels {problem or ', '.join(pr['labels'])}")
        elif pr["labels"]:
            say("FAIL", f"{tag} has labels to set at create, but {repo} takes them another way; remove them")
        try:
            live = gh("api", f"repos/{fork}/git/ref/heads/{branch}", "--jq", ".object.sha", json_out=False).strip()
        except GhError as e:
            live = f"missing ({str(e)[:80]})"
        say("PASS" if live == pr["sha"] else "FAIL", f"{tag} {fork}:{branch} is at {live[:8]}, expected {pr['sha'][:8]}")
        try:
            existing = posted_pr(pr)
            if not existing:
                say("PASS", f"{tag} no PR yet for {branch}")
            elif resumable(pr, existing):
                say("PASS", f"{tag} already posted from the approved head as {existing['url']}; post resumes after it")
            else:
                say("FAIL", f"{tag} PR already exists: {existing['url']}")
        except GhError as e:
            say("FAIL", f"{tag} could not list PRs for {branch}: {e}")
        try:
            cmp = gh("api", f"repos/{repo}/compare/{pr['base']}...{owner}:{pr['sha']}")
            say("INFO", f"{tag} ahead {cmp['ahead_by']}, behind {cmp['behind_by']} of {pr['base']}")
            commits = [(c["sha"], c["commit"]["message"], len(c["parents"])) for c in cmp.get("commits") or []]
            early = council.early_commits(item, cmp.get("commits") or [])
            if early:
                say("FAIL", f"{tag} {', '.join(sha[:8] for sha in early)} written before the council approved the spec at "
                            f"{item['approved_at']}; tell Khalil, then redo the change from the approved spec in a new commit")
            elif item.get("approved_at"):
                say("PASS", f"{tag} every commit was written after the council approved the spec")
            refused = models.commit_problems(commits, t.models)
            if len(commits) != cmp["ahead_by"]:
                refused.append(f"only {len(commits)} of {cmp['ahead_by']} commits could be read, so their models aren't checked")
            for name in texts(pr)[1:]:  # what the body itself names is disclosure_problem's, above
                text = (task / name).read_text(encoding="utf-8") if (task / name).exists() else ""
                refused += [f"{name} {p}" for p in models.body_problems(text, t.disclosure, commits, t.models) if "leaves out" in p]
            for p in refused:
                say("FAIL", f"{tag} {p}")
            if any(p.startswith("commit ") for p in refused):
                say("FAIL", f"{tag} {models.redo(t.models, t.start_model)}")
            if not refused:
                say("PASS", f"{tag} every commit credits only accepted models, and the body names each one")
            if repo == t.code.repo and t.label_mode == "body-line":
                paths = [f["filename"] for f in cmp.get("files") or []]
                for name in texts(pr):
                    text = (task / name).read_text(encoding="utf-8") if (task / name).exists() else ""
                    problem = labels_problem(t, title, text, paths) if name != pr["title"] else ""
                    if problem:
                        say("FAIL", f"{tag} {name} {problem}")
            if pr.get("commits") and cmp["ahead_by"] != pr["commits"]:
                say("FAIL", f"{tag} expected {pr['commits']} commit(s) ahead of {pr['base']}, found {cmp['ahead_by']}")
            if repo == t.code.repo:
                copies, broken = [], ""
                try:
                    patch = gh("api", f"repos/{repo}/compare/{pr['base']}...{owner}:{pr['sha']}", "-H",
                               "Accept: application/vnd.github.diff", json_out=False)
                    if added_defs(t, patch):  # only then does it need the clone
                        clone = t.code.clone()
                        remote = upstream_remote(clone, repo)
                        copies = copies_for(t, patch, clone, f"{remote}/{pr['base']}", set(pr.get("copies_allow") or []),
                                            fetch=(remote, pr["base"]))
                except (SystemExit, GhError) as e:
                    broken = str(e)
                    say("FAIL", f"{tag} the copies check could not run: {broken}")
                for line in copies:
                    say("FAIL", f"{tag} {line}; {COPY_ADVICE}")
                if not copies and not broken:
                    say("PASS", f"{tag} no new function repeats one on {pr['base']} or in another of my open PRs")
            mine = {f["filename"] for f in cmp.get("files") or []}
            if cmp["behind_by"]:
                since = gh("api", f"repos/{repo}/compare/{cmp['merge_base_commit']['sha']}...{pr['base']}")
                touched = sorted(mine & {f["filename"] for f in since.get("files") or []})
                if touched:
                    level = "FAIL" if pr["drift"] == "fail" else "WARN"
                    say(level, f"{tag} {pr['base']} changed {', '.join(touched)} since the branch point; rebase first")
                else:
                    say("PASS", f"{tag} nothing on {pr['base']} touched this PR's files since the branch point")
        except GhError as e:
            say("FAIL", f"{tag} compare failed: {e}")
        comp = pr.get("competition") or {}
        if comp.get("terms"):
            try:
                rows = [r for r in competition(repo, comp["terms"], comp.get("removed"), set(comp.get("allow") or []))
                        if r["author"].lower() != owner.lower()]
                blocking = []
                for r in rows:
                    if comp.get("removed") and r.get("removes_same") is None:
                        blocking.append((r, "its diff could not be read"))
                    elif comp.get("removed") and r.get("removes_same"):
                        blocking.append((r, "it removes the same lines"))
                    elif not comp.get("removed") and r["state"] != "CLOSED" and parse_ts(r["createdAt"]) > approved_at:
                        blocking.append((r, "it was opened after you approved, so nobody has judged it"))
                    else:
                        say("INFO", f"{tag} #{r['number']} by {r['author']} mentions {', '.join(r['terms'])} but doesn't compete")
                for r, why in blocking:
                    say("FAIL", f"{tag} #{r['number']} by {r['author']} ({r['state'].lower()}): {why} {r['url']}")
                if not blocking:
                    say("PASS", f"{tag} no competing PR")
            except GhError as e:
                say("FAIL", f"{tag} competition check failed: {e}")
        for check in pr.get("base_counts") or []:
            text = raw_file(repo, check["path"], pr["base"])
            have = text.count(check["needle"]) if text is not None else 0
            ok = have == check["count"]
            say("PASS" if ok else "FAIL", f"{tag} {check['path']} has {have} of '{check['needle']}' on {pr['base']}, expected {check['count']}")
    return lines


def wait_for_label(t: Target, url: str, seconds: int) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        try:
            labels = gh("pr", "view", url, "--json", "labels")["labels"]
            if any(label["name"] == t.ai_label for label in labels):
                return True
        except GhError:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(20)


def posted_pr(pr: dict) -> dict | None:
    """The PR already opened from this entry's fork branch, if any.

    Args:
        pr: One entry of publish.json.

    Returns:
        Its number, url, state, head SHA and base branch, or None.
    """
    owner, branch = pr["head"].split(":", 1)
    for found in gh("pr", "list", "--repo", pr["repo"], "--state", "all", "--head", branch, "--json",
                    "number,url,headRepositoryOwner,headRefOid,baseRefName,state") or []:
        if found["headRepositoryOwner"]["login"].lower() == owner.lower():
            return found
    return None


def resumable(pr: dict, found: dict) -> bool:
    """Whether an existing PR is this entry, posted from its approved SHA by a post that stopped partway."""
    return (found.get("state"), found.get("headRefOid"), found.get("baseRefName")) == ("OPEN", pr["sha"], pr["base"])


def add_labels(pr: dict, number: int | str) -> None:
    """Set the entry's labels over REST. gh pr create --label uses updatePullRequest, which Swarms-API refuses (#1263)."""
    if not pr["labels"]:
        return
    try:
        gh("api", "-X", "POST", f"repos/{pr['repo']}/issues/{number}/labels",
           *[arg for label in pr["labels"] for arg in ("-f", f"labels[]={label}")])
    except GhError:
        pass  # check_labels prints the WARN line with the command to add them


def create_pr(pr: dict, title: str, body_file: Path) -> str:
    try:
        url = gh("pr", "create", "--repo", pr["repo"], "--base", pr["base"], "--head", pr["head"],
                 "--title", title, "--body-file", body_file, json_out=False, tries=1).strip().splitlines()[-1]
    except GhError as e:
        if "rate limit" not in str(e).lower():
            raise
        # GraphQL is used up; REST has its own budget.
        url = gh("api", f"repos/{pr['repo']}/pulls", "-f", f"title={title}", "-f", f"head={pr['head']}",
                 "-f", f"base={pr['base']}", "-F", f"body=@{body_file}", tries=1)["html_url"]
    add_labels(pr, url.rstrip("/").split("/")[-1])
    return url


def check_labels(pr: dict, number: int) -> str:
    """The LABEL or WARN line for the labels a PR was meant to get at create."""
    try:
        have = {label["name"] for label in gh("api", f"repos/{pr['repo']}/issues/{number}")["labels"]}
    except GhError as e:
        return f"WARN [{pr['id']}] could not read its labels: {e}"
    missing = [label for label in pr["labels"] if label not in have]
    if missing:
        add = " ".join(f"-f 'labels[]={label}'" for label in missing)
        return (f"WARN [{pr['id']}] labels missing after create: {', '.join(missing)}. Add them with "
                f"gh api -X POST repos/{pr['repo']}/issues/{number}/labels {add}")
    return f"LABEL [{pr['id']}] {', '.join(pr['labels'])} set"


def publish_post(t: Target, task: Path, m: dict, label_wait: int) -> int:
    posted: dict[str, dict] = {}
    scratch = Path(tempfile.mkdtemp(prefix="swarms-publish-"))
    for pr in m["prs"]:
        title = render((task / pr["title"]).read_text(encoding="utf-8").strip(), posted)
        if "(linked in a moment)" in title:  # publish check refuses this order; kept as a guard
            if posted:
                record_post(m, posted)
            print(f"RESULT PARTIAL: [{pr['id']}] title refers to a PR posted after it; reorder publish.json")
            return 3
        found = posted_pr(pr)
        if found and resumable(pr, found):  # opened by an earlier post that stopped partway
            posted[pr["id"]] = {"url": found["url"], "number": found["number"], "title": title}
            print(f"RESUMED {pr['id']} {found['url']}", flush=True)
            if pr["labels"]:
                add_labels(pr, found["number"])
                print(check_labels(pr, found["number"]), flush=True)
            continue
        if (task / "item.json").exists() and existing_pr_legacy(council.load(task)):
            print("FAIL existing legacy PR cannot open a new PR")
            return 1
        body_file = scratch / f"{pr['id']}.md"
        body_file.write_text(render((task / pr["body"]).read_text(encoding="utf-8"), posted), encoding="utf-8")
        try:
            url = create_pr(pr, title, body_file)
        except GhError as e:
            done = ", ".join(p["url"] for p in posted.values()) or "nothing"
            left = ", ".join(p["id"] for p in m["prs"] if p["id"] not in posted)
            if posted:
                record_post(m, posted)
            print(f"RESULT PARTIAL: [{pr['id']}] gh pr create failed ({e}); already posted: {done}; "
                  f"not posted: {left}. Fix the error, then rerun publish post: it resumes after the PRs already posted.")
            return 3
        posted[pr["id"]] = {"url": url, "number": int(url.rstrip("/").split("/")[-1]), "title": title}
        print(f"OPENED {pr['id']} {url}", flush=True)
        if pr["labels"]:
            print(check_labels(pr, posted[pr["id"]]["number"]), flush=True)
        elif pr["repo"] == t.code.repo and t.label_mode == "body-line":  # Kye's #4343: the report says so
            print(f"LABEL [{pr['id']}] not set: no permission to label {pr['repo']}, so the body opens with its "
                  "Labels: line", flush=True)
    # Bodies that named a PR posted after them get the real link now.
    unfinished: dict[str, str] = {}
    for pr in m["prs"]:
        template = (task / pr["body"]).read_text(encoding="utf-8")
        if any(ref not in posted or list(posted).index(ref) > list(posted).index(pr["id"]) for ref, _ in REF.findall(template)):
            body_file = scratch / f"{pr['id']}.final.md"
            body_file.write_text(render(template, posted), encoding="utf-8")
            try:
                gh(*body_edit_args(pr["repo"], posted[pr["id"]]["url"], body_file), json_out=False)
                print(f"LINKED {pr['id']} body now names the other PRs")
            except GhError as e:
                keep = task / f"{pr['id']}.linked.md"
                keep.write_text(body_file.read_text(encoding="utf-8"), encoding="utf-8")
                print(f"WARN [{pr['id']}] could not fill the links: {e}")
                unfinished[pr["id"]] = "gh " + " ".join(body_edit_args(pr["repo"], posted[pr["id"]]["url"], keep))
    for pr in m["prs"]:
        if not pr["label"]:
            continue
        url = posted[pr["id"]]["url"]
        if wait_for_label(t, url, label_wait):
            print(f"LABEL [{pr['id']}] {t.ai_label} present")
        elif pr.get("relabel_body"):
            body_file = scratch / f"{pr['id']}.relabel.md"
            body_file.write_text(render((task / pr["relabel_body"]).read_text(encoding="utf-8"), posted), encoding="utf-8")
            try:
                gh(*body_edit_args(pr["repo"], url, body_file), json_out=False)
                if unfinished.pop(pr["id"], None):
                    print(f"LINKED {pr['id']} the wording edit filled the links")
                got = wait_for_label(t, url, label_wait)
                print(f"LABEL [{pr['id']}] {t.ai_label} {'present after the wording edit' if got else 'still missing after the wording edit'}")
            except GhError as e:
                print(f"WARN [{pr['id']}] relabel edit failed: {e}")
        else:
            print(f"WARN [{pr['id']}] {t.ai_label} missing and no relabel_body to re-run the labeler")
    shutil.rmtree(scratch, ignore_errors=True)
    record_post(m, posted)
    urls = " ".join(p["url"] for p in posted.values())
    if unfinished:
        print(f"RESULT PARTIAL: posted {urls}, but a body still says '(linked in a moment)'. "
              f"Fix it with the approved text, links filled: {'; '.join(unfinished.values())}")
    else:
        print(f"RESULT posted {urls}")
    lead = posted[m["prs"][0]["id"]]
    if m.get("security"):
        print("DISCORD #management or product channel only: this is a security PR")
    else:
        print("DISCORD")
    print(lead["title"])
    print(lead["url"])
    return 3 if unfinished else 0


def record_post(m: dict, posted: dict[str, dict]) -> None:
    """The ledger row for the lead PR, written as soon as it exists."""
    first = m["prs"][0]
    lead = posted[first["id"]]
    pr = f"{first['repo']}#{lead['number']}"
    try:
        with ledger_edit(f"Posted {pr}") as rows:
            ledger_upsert(rows, item=m.get("item") or lead["title"], pr=pr,
                          brief=m.get("brief"), source=m.get("source"), type=pr_type(lead["title"]),
                          est_lines=m.get("est_lines"), listed=m.get("listed"), state="open",
                          opened=local(now_utc()))
        print(f"LEDGER {ledger_path()}")
    except (OSError, TasksSyncError) as e:
        print(f"WARN ledger not written: {e}")


# ---------------------------------------------------------------- transcripts

CODEX_EXIT = re.compile(r'"exit_code"\s*:\s*(-?\d+)')


def summarize_claude(path: Path) -> dict:
    tools, errors, stamps, first = collections.Counter(), collections.Counter(), [], ""
    for line in path.open(encoding="utf-8", errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("timestamp"):
            stamps.append(d["timestamp"])
        msg = d.get("message") or {}
        content = msg.get("content")
        if d.get("type") == "user":
            if isinstance(content, str) and not first and not content.startswith("<"):
                first = content
            for b in content if isinstance(content, list) else []:
                if b.get("type") == "text" and not first and not b.get("text", "").startswith("<"):
                    first = b["text"]
                if b.get("type") == "tool_result" and b.get("is_error"):
                    text = b.get("content")
                    text = text if isinstance(text, str) else json.dumps(text)
                    errors[redact(clean_cell(text))[:120]] += 1
        elif d.get("type") == "assistant":
            for b in content if isinstance(content, list) else []:
                if b.get("type") == "tool_use":
                    tools[b.get("name", "?")] += 1
    return {"tools": tools, "errors": errors, "stamps": stamps, "first": first}


def summarize_codex(path: Path) -> dict:
    tools, errors, stamps, first, cwd = collections.Counter(), collections.Counter(), [], "", ""
    for line in path.open(encoding="utf-8", errors="replace"):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("timestamp"):
            stamps.append(d["timestamp"])
        p = d.get("payload") or {}
        if d.get("type") == "session_meta":
            cwd = p.get("cwd", "")
        if d.get("type") != "response_item":
            continue
        kind = p.get("type")
        if kind in ("function_call", "custom_tool_call"):
            tools[p.get("name", "?")] += 1
        elif kind in ("function_call_output", "custom_tool_call_output"):
            out = p.get("output")
            text = out if isinstance(out, str) else " ".join(o.get("text", "") for o in out or [] if isinstance(o, dict))
            # Codex wraps each command's result as JSON with an exit_code; a script error says "Script failed".
            if text.startswith("Script failed"):
                errors[redact(clean_cell(text))[:120]] += 1
            for m in CODEX_EXIT.finditer(text):
                if m.group(1) != "0":
                    rest = text[m.end():]
                    at = rest.find('"output":"')
                    found = rest[at + 10:at + 400] if at >= 0 else rest[:400]
                    errors[redact(clean_cell(f"exit {m.group(1)}: {found}"))[:130]] += 1
        elif kind == "message" and p.get("role") == "user" and not first:
            for c in p.get("content") or []:
                t = c.get("text", "") if isinstance(c, dict) else ""
                if t and not t.startswith("<") and "AGENTS.md" not in t[:200]:
                    first = t
                    break
    return {"tools": tools, "errors": errors, "stamps": stamps, "first": first, "cwd": cwd}


def transcripts(days: int, match: str, extra: list[str] = ()) -> list[dict]:
    """This machine's sessions, plus any other machine's saved with --json and passed in extra."""
    cutoff = time.time() - days * 86400
    out = []
    claude = Path.home() / ".claude" / "projects"
    for path in claude.glob("*/*.jsonl") if claude.exists() else []:
        if path.stat().st_mtime >= cutoff and match.lower() in path.parent.name.lower():
            out.append({"harness": "claude", "path": path, **summarize_claude(path)})
    codex = Path.home() / ".codex" / "sessions"
    for path in codex.rglob("*.jsonl") if codex.exists() else []:
        if path.stat().st_mtime >= cutoff:
            s = summarize_codex(path)
            if match.lower() in s.get("cwd", "").lower():
                out.append({"harness": "codex", "path": path, **s})
    for s in out:
        stamps = sorted(t for t in (parse_ts(x) for x in s.pop("stamps")) if t)
        s["start"] = local(stamps[0]) if stamps else ""
        # Active time: gaps over 10 minutes are a person away, not the agent working.
        gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
        s["minutes"] = round(sum(g for g in gaps if g <= 600) / 60)
        s["tool_calls"] = sum(s["tools"].values())
        s["error_count"] = sum(s["errors"].values())
        s["machine"] = platform.node().split(".")[0] or "this machine"
    for f in extra:
        for s in json.loads(Path(f).read_text(encoding="utf-8")):
            s.update(tools=collections.Counter(s["tools"]), errors=collections.Counter(s["errors"]))
            out.append(s)
    for s in out:  # a pasted key must not reach the report or another machine
        s["first"] = redact(clean_cell(s["first"]))[:300]
        merged = collections.Counter()
        for text, n in s["errors"].items():  # rows from another machine may predate redaction
            merged[redact(text)] += n
        s["errors"] = merged
    out.sort(key=lambda s: (-s["error_count"], -s["minutes"]))
    return out


def transcripts_json(rows: list[dict]) -> str:
    return json.dumps([{**s, "path": str(s["path"]), "tools": dict(s["tools"]), "errors": dict(s["errors"])}
                       for s in rows], indent=1)


# ---------------------------------------------------------------- commands


def cmd_today(a):
    start, end = day_range(parse_day(a.date))
    print(f"{start}..{end}")


MANAGEMENT = "management"  # the Discord channel security PRs go to, never a public one (RULES.md)


def cmd_discord(a):
    """One block per target, since each target has its own Discord channel: its code PRs and docs PRs. Every
    security PR goes in a last block for the management channel instead."""
    day = parse_day(a.date)
    groups = prs_on_day(day)
    if a.out:  # an earlier run's files at the same --out would read as today's list for a channel
        out = Path(a.out)
        names = "|".join(map(re.escape, [*TARGETS, MANAGEMENT]))
        mine = rf"{re.escape(out.stem)}-({names})(-\d+)?{re.escape(out.suffix)}"
        for f in out.parent.iterdir() if out.parent.is_dir() else ():
            if re.fullmatch(mine, f.name):
                f.unlink()
    security = {r: [p for p in prs if marks_security(p["title"], [label["name"] for label in p.get("labels") or []])]
                for r, prs in groups.items()}
    channels = []  # (file name, label, what it holds, its messages)
    for name in target_names():
        t = TARGETS[name]
        messages = discord_messages({r: [p for p in groups[r] if p not in security[r]] for r in (t.code.repo, t.docs.repo)})
        if messages:
            channels.append((t.name, t.label, " and ".join(side.label for side in t.repos), messages))
    messages = discord_messages(security)
    if messages:
        channels.append((MANAGEMENT, MANAGEMENT.capitalize(), "security PRs", messages))
    if not channels:
        print(f"No PRs opened on {day}.")
        return 0
    counts = ", ".join(f"{owner_repo(r).label}: {len(p)}" for r, p in groups.items() if p)
    mix = mix_text(code_mix(r for r, prs in groups.items() for _ in prs))
    sizes = []
    for c, (name, label, holds, messages) in enumerate(channels):
        print(("\n" if c else "") + f"===== {label} channel: {holds} =====")
        for i, message in enumerate(messages, 1):
            if a.out:  # <name>-<channel> at --out's folder, the next messages as <name>-<channel>-2, -3
                out = Path(a.out)
                suffix = f"-{name}" + (f"-{i}" if i > 1 else "")
                out.with_name(f"{out.stem}{suffix}{out.suffix}").write_text(message + "\n", encoding="utf-8")
            print(message if i == 1 else f"\n----- {label} message {i} of {len(messages)} -----\n{message}")
        split = f"{len(messages)} messages, " if len(messages) > 1 else ""
        sizes.append(f"{label} channel: {split}{' and '.join(str(len(m)) for m in messages)} characters")
    over = any(len(m) >= DISCORD_LIMIT for *_, messages in channels for m in messages)
    over = " OVER THE LIMIT, shorten the longest title." if over else ""
    print(f"\n# {'. '.join(sizes)}.{over} {counts}. Day's mix: {mix}", file=sys.stderr)
    return 0


def cmd_prs_today(a):
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    code = [TARGETS[n].code.repo for n in target_names()]  # the standup skips docs PRs
    groups = prs_on_day(parse_day(a.date), code)
    for repo, prs in groups.items():
        for p in prs:
            facts = gh("pr", "view", str(p["number"]), "--repo", repo, "--json", VIEW_FIELDS)
            path = out / f"{owner_repo(repo).short}-{p['number']}.json"
            path.write_text(json.dumps(facts, indent=1), encoding="utf-8")
            print(path)
    if not any(groups.values()):
        print(f"No PRs opened on {parse_day(a.date)}.")


def cmd_checkout(a):
    items = []
    for spec in a.targets:
        repo = a.t.repo_for("docs" if spec.startswith("docs#") else "code").repo  # a branch named docs is code
        ref = spec.split("#", 1)[1] if "#" in spec else spec
        items.append((repo, f"pr:{ref}" if ref.isdigit() else ref))
    if not items:  # every target's facts JSON in the run, as prs-today names them
        repos = {owner_repo(r).short: r for r in report_repos()}
        for path in sorted(Path(a.run).glob("*.json")):
            short, _, n = path.stem.rpartition("-")
            if n.isdigit() and short in repos:
                items.append((repos[short], f"pr:{n}"))
    print(json.dumps(checkout(Path(a.run), items, base_too=not a.no_base), indent=1))


def cmd_cleanup(a):
    for line in cleanup(Path(a.run)):
        print(line)


def cmd_prune(a):
    protect = load_protect(a.protect)
    login = (gh("api", "user", "--jq", ".login", json_out=False) or "").strip()
    if login.lower() != USER.lower():
        print(f"FAIL gh is logged in as {login or 'nobody'}, not {USER}; run gh auth switch -u {USER}")
        return 1
    fork_pass, local_pass = a.fork or not a.local, a.local or not a.fork
    repos = prune_repos(Path.home())
    mains, here = tuple(r.clone for r in repos), Path.cwd()
    shown = sys.stderr if a.json == "-" else sys.stdout  # stdout holds only the JSON then
    rows = []
    step = apply_repo if a.apply else plan_repo
    try:
        for r in repos:
            for x in step(r, protect, fork_pass, local_pass, a.days, here, mains):
                print(prune_line(x), file=shown, flush=True)
                rows.append(x)
    finally:  # what was deleted is recorded even when a later repo raises
        record = record_lines(rows) if a.apply else []
        if record and (problem := write_record(record)):
            rows.append(row("WARN", reason=problem))
            print(prune_line(rows[-1]), *record, sep="\n", file=shown)
    print(plan_result(rows, applied=a.apply), file=shown)
    if a.json == "-":
        print(json.dumps(rows, indent=1))
    elif a.json:
        Path(a.json).write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    return 1 if any(x["action"] == "WARN" for x in rows) else 0


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
LOG_STAMP = re.compile(r"^\S*\d{4}-\d\d-\d\dT[\d:.]+Z ")
MERGE_LINE = re.compile(r"Merge [0-9a-f]{40} into ([0-9a-f]{40})")
FAILURE_LINES = [
    (re.compile(r"^\./\S+\.pyi?:\d+:\d+: (?!E9|F63|F7|F82)[A-Z]+\d+ "), lambda m: None),  # flake8 --exit-zero warnings
    (re.compile(r"^(?:FAILED|ERROR) (\S+)"), lambda m: m.group(0).split(" - ")[0]),  # pytest
    (re.compile(r"^(\S+\.pyi?):\d+:\d+: ([A-Z]+\d+) (.*)"), lambda m: f"{m[1]}: {m[2]} {m[3]}"),  # ruff, no line numbers
    (re.compile(r"^would reformat (\S+)"), lambda m: m.group(0)),  # black
    (re.compile(r"^[\d-]+ [\d:]+ \| ERROR +\| (__main__:test_\w+):\d+"), lambda m: m[1]),  # tests/test_main_features.py
]


def log_failures(log: str) -> set[str]:
    """The failing tests and lint findings in a job log, without timestamps, colors or line numbers."""
    found = set()
    for raw in log.splitlines():
        line = LOG_STAMP.sub("", ANSI.sub("", raw)).strip()
        for pattern, key in FAILURE_LINES:
            m = pattern.match(line)
            if m:
                found.update(filter(None, [key(m)]))
                break
    return found


# gh 2.97.0 refuses to print a raw body with terminal escape sequences, as job logs have, unless given this
# flag, even into a pipe. Older gh has no such flag and prints them anyway, so the flag is dropped there.
ESCAPE_FLAG = "--allow-escape-sequences"
ESCAPE_GH = (2, 97, 0)
escape_flag = [ESCAPE_FLAG]


def job_log(repo: str, job_id) -> str:
    path = f"repos/{repo}/actions/jobs/{job_id}/logs"
    try:
        return gh("api", *escape_flag, path, json_out=False)
    except GhError as e:
        if not escape_flag or f"unknown flag: {ESCAPE_FLAG}" not in str(e):
            raise
    escape_flag.clear()  # this gh predates the flag: leave it off from now on
    return gh("api", path, json_out=False)


def base_jobs(repo: str, sha: str) -> dict[str, dict]:
    """The newest completed run of each check on the default branch, over the 10 commits up to sha."""
    jobs: dict[str, dict] = {}
    commits = gh("api", f"repos/{repo}/commits?sha={sha}&per_page=10") or []
    for c in commits:
        runs = gh("api", f"repos/{repo}/commits/{c['sha']}/check-runs?per_page=100") or {}
        for run in runs.get("check_runs", []):
            if run.get("status") == "completed" and run["name"] not in jobs:
                jobs[run["name"]] = run
    return jobs


def still_running(repo: str, check: dict) -> bool:
    """Whether a check in a PR's status rollup hasn't finished; status contexts and noise checks never count."""
    name = check.get("name") or check.get("context", "")
    return name not in noise_checks(repo) and (check.get("status") or "").upper() != "COMPLETED" and "context" not in check


def ci_report(repo: str, number: int) -> tuple[list[str], int]:
    """Each failing check on the PR, and its failures that the same job didn't have on the base the run tested against."""
    side = TARGETS.owning(repo)[1]
    base = side.base if side else "main"
    pr = gh("pr", "view", str(number), "--repo", repo, "--json", "statusCheckRollup,headRefOid")
    lines, bases, fork, new, unknown, pending = [], {}, None, False, False, False
    for check in pr.get("statusCheckRollup") or []:
        name = check.get("name") or check.get("context", "")
        if name in noise_checks(repo):
            continue
        if still_running(repo, check):
            lines.append(f"INFO {name}: still running")
            pending = True
            continue
        if (check.get("conclusion") or check.get("state") or "").upper() in ("SUCCESS", "NEUTRAL", "SKIPPED"):
            continue
        m = re.search(r"/job/(\d+)", check.get("detailsUrl") or "")
        if not m:
            lines.append(f"WARN {name}: failed, and it isn't a GitHub Actions job, so there is no log to compare")
            unknown = True
            continue
        log = job_log(repo, m.group(1))
        tested = MERGE_LINE.search(log)  # a pull_request run tests the PR merged into the base as it was then
        if not tested and fork is None:
            fork = gh("api", f"repos/{repo}/compare/{base}...{pr['headRefOid']}")["merge_base_commit"]["sha"]
        sha = tested[1] if tested else fork
        if sha not in bases:
            bases[sha] = base_jobs(repo, sha)
        on_base = bases[sha].get(name)
        if on_base is None:
            lines.append(f"WARN {name}: failed, and it hasn't run on {base} lately")
            unknown = True
            continue
        if on_base.get("conclusion") in ("success", "neutral", "skipped"):
            lines.append(f"FAIL {name}: fails here and passes on {base}")
            new = True
            continue
        here, there = log_failures(log), log_failures(job_log(repo, on_base["id"]))
        if not here:
            lines.append(f"WARN {name}: fails here and on {base}, and the log names no test or lint finding")
            unknown = True
            continue
        only = sorted(here - there)
        lines.append(f"{'FAIL' if only else 'PASS'} {name}: {len(here)} failures here, {len(only)} not on {base}")
        lines += [f"  {f}" for f in only]
        new = new or bool(only)
    verdict = "new failures" if new else "pending" if pending else "unknown" if unknown else "clean"
    lines.append(f"RESULT {verdict}")
    return lines, 0 if verdict == "clean" else 1


def cmd_ci(a):
    repo = a.t.repo_for(a.repo).repo
    deadline = time.monotonic() + a.wait * 60
    while a.wait and time.monotonic() < deadline and any(
        still_running(repo, c)
        for c in gh("pr", "view", str(a.number), "--repo", repo, "--json", "statusCheckRollup")["statusCheckRollup"] or []
    ):
        time.sleep(max(0, min(60, deadline - time.monotonic())))
    lines, code = ci_report(repo, a.number)
    print("\n".join(lines))
    return code


def cmd_status(a):
    data = collect_status()
    out = Path(a.out) if a.out else tasks_dir() / "pr-status" / f"{dt.date.today()}.json"
    with contextlib.nullcontext() if a.out else tasks_write(f"status {dt.date.today()}"):  # --out: no git
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"# {data.get('generated', '')}: {len(data['prs'])} open PRs -> {out}")
    if data.get("mix"):
        print(f"Code PRs opened in the last {MIX_DAYS} days: {mix_text(data['mix'])}")
    for e in data["errors"]:
        print(f"ERROR {e}")
    shared: dict[str, set] = {}
    for p in data["prs"]:
        shared.setdefault(p["repo"], set(p["ci"]["failing_also_on_base"]))
        shared[p["repo"]] &= set(p["ci"]["failing_also_on_base"])
    for repo, names in shared.items():
        if names:
            side = TARGETS.owning(repo)[1]
            print(f"{repo}: {', '.join(sorted(names))} fail on {side.base if side else 'the default branch'} too, on every PR")
    for p in data["prs"]:
        extra = sorted(set(p["ci"]["failing_also_on_base"]) - shared.get(p["repo"], set()))
        flags = p["signals"] + ([f"also failing on the base: {', '.join(extra)}"] if extra else [])
        print(f"{p['repo']}#{p['number']} [{p['hint']}{', ready' if p['ready'] else ''}] {p['title'][:70]} :: {'; '.join(flags) or 'nothing to act on'}")
    for m in data["merged_24h"]:
        print(f"merged in the last 24h: {m['pr']} {m['title'][:70]}")
    return 1 if data["errors"] and not data["prs"] else 0


def cmd_ledger(a):
    path = Path(a.ledger) if a.ledger else None  # --ledger: that one file, outside the tasks repo
    if a.action == "sync":
        added, updated, failed = ledger_sync(path, dt.date.fromisoformat(a.since) if a.since else None)
        print(f"{path or ledger_path()}: {added} rows added, {updated} updated")
        for problem in failed:
            print(f"WARN not synced, rows left as they were: {problem}")
        return 1 if failed else 0
    elif a.action == "add":
        if a.source and not source_form(a.source):
            raise SystemExit(f"FAIL source {a.source!r} isn't one of the swarms-picks forms: "
                             "issue #N, old issue #N, meeting YYYY-MM-DD, bounty, kye request, bug found by reading, "
                             "bug found by running, deletion, lint lead, sibling of #N, style rule, speed")
        with ledger_edit(f"Listed {a.item or a.pr}", path) as rows:
            dropped = None if a.pr else dropped_row(a.t, rows, a.source, a.brief)
            note = None if a.pr else dropped_note(a.brief)
            if dropped or note:
                why = f"{dropped.get('pr') or dropped['item']}: {dropped.get('reason')}" if dropped else f"the reason in {note}"
                raise SystemExit(f"FAIL this item was dropped before ({why}). "
                                 "Take it out of the report and delete its lead, unless that reason is gone.")
            row = ledger_upsert(rows, listed=a.listed or dt.date.today().isoformat(), item=a.item, source=a.source,
                                type=a.type or pr_type(a.item or ""), est_lines=a.est, pr=a.pr, brief=a.brief,
                                state="listed" if not a.pr else None)
            row["target"] = row.get("target") or a.t.name  # a pick has no PR to name its target yet
        print("\t".join(row.get(c, "") for c in LEDGER_COLUMNS))
    elif a.action == "unexplained":
        since = dt.date.fromisoformat(a.since) if a.since else REASONS_START
        found = unexplained(read_ledger(path) if path else ledger_rows(), since)
        print("\n".join(f"{r['pr']} closed {r['closed']}: {r.get('item', '')}" for r in found)
              or f"No PR closed without a reason since {since}.")
    elif a.action == "reason":
        with ledger_edit(f"Reason for {a.pr or a.brief}", path) as rows:
            if a.pr:
                row = next((r for r in rows if r.get("pr") == a.pr), None)
            else:  # an item dropped at the spec step: its DROPPED.md comes first
                row = pick_for(rows, a.brief) if dropped_note(a.brief) else None
            if row is None or not clean_cell(a.reason):
                raise SystemExit(f"FAIL give --reason, and --pr as the ledger names it, like {a.t.code.repo}#4077, "
                                 f"or --lead for a listed item whose DROPPED.md is written: {a.pr or a.brief!r}")
            if row.get("reason") not in ("", NO_COMMENT) and not a.force:
                raise SystemExit(f"FAIL {a.pr or row['item']} already has a reason: {row['reason']!r}. "
                                 "Add --force to replace it.")
            reason = clean_cell(a.reason)
            row["reason"] = "unknown" if reason.lower().rstrip(".") == "unknown" else reason
            if a.dropped or not a.pr:
                row["state"] = "dropped"
        print(f"{row.get('pr') or row['item']}: {row['reason']}")
    elif a.action == "stats":
        rows = read_ledger(path) if path else ledger_rows()
        for other in a.add or []:
            rows = merge_ledgers(rows, read_ledger(Path(other)))
        print(ledger_stats(rows, a.days, None if a.repo == "all" else a.t.repo_for(a.repo).repo))


def cmd_scan(a):
    tree, docs = Path(a.tree).resolve(), Path(a.docs).resolve() if a.docs else None
    for name, entry in scan_names(a.t, a.names, tree, docs).items():
        areas = ", ".join(f"{k} {v}" for k, v in sorted(entry["areas"].items())) or "none"
        print(f"{name}: {entry['total']} ({areas})")
        for hit in entry["hits"]:
            print(f"  {hit}")
    for reader in telemetry_readers(a.t, a.names, tree):
        print(f"WARN telemetry reads {reader}: capture_init reports every constructor parameter, "
              "so removing the attribute changes swarms.config")


def cmd_unused(a):
    tree, docs = Path(a.tree).resolve(), Path(a.docs).resolve() if a.docs else None
    found = find_unused([(tree / p).resolve() for p in a.paths], tree, docs)
    print(f"# {len(found)} names that nothing reads (static count over {tree.name}"
          f"{' and ' + docs.name if docs else ''}; getattr and string dispatch are invisible to it)")
    for d in found[: a.limit]:
        owner = f"{d['owner']}." if d["owner"] else ""
        notes = ", ".join(x for x in ("public" if d["public"] else "private", "decorated" if d["decorated"] else "") if x)
        print(f"{d['kind']:9} {owner}{d['name']}  {d['file']}:{d['line']}  ({d['lines']} lines, {notes})")


def cmd_leads(a):
    tree = Path(a.tree).resolve()
    rules = a.select.split(",") if a.select else list(LEAD_RULES)
    p = subprocess.run([*ruff_command(a.t), "check", "--isolated", "--no-cache", "--exit-zero", "--select", ",".join(rules),
                        "--output-format", "json", *a.paths], cwd=tree, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise SystemExit(f"FAIL ruff: {(p.stderr or p.stdout).strip()[-600:]}")
    found = parse_leads(p.stdout, tree)
    for rule in rules:
        hits = found.get(rule, [])
        print(f"{rule}: {len(hits)}" + (f" ({LEAD_RULES[rule]})" if rule in LEAD_RULES else ""))
        for hit in hits[: a.limit]:
            print(f"  {hit}")


def cmd_merged(a):
    repo = a.t.repo_for(a.repo).repo
    types = {kind.upper() for kind in a.type or []}
    prs = [p for p in merged_prs(repo, a.days) if not types or pr_type(p["title"]) in types]
    print(f"# {len(prs)} PRs merged into {repo} in the last {a.days} days, newest first; tests and examples left out of the files")
    for p in prs:
        paths = [f["path"] for f in p.get("files") or [] if not f["path"].startswith((f"{a.t.code.tests}/", f"{a.t.code.examples}/"))]
        print(f"#{p['number']} {p['mergedAt'][:10]} {p['author']['login']} {p['title']}")
        if paths:
            print(f"  {', '.join(paths[:6])}{' ...' if len(paths) > 6 else ''}")


def unclaimed_issues(t: Target, hours: float, now: dt.datetime) -> list[dict]:
    """Kye's issues in target t's code repo, opened in the hours before now, that no PR, open or closed,
    named by then."""
    repo, maintainer = t.code.repo, t.maintainer
    since = now - dt.timedelta(hours=hours)
    stamp = since.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    issues = gh("issue", "list", "--repo", repo, "--author", maintainer, "--state", "all", "--limit", "200",
                "--search", f"created:>={stamp}", "--json", "number,title,url,createdAt,closedAt") or []
    prs = gh("pr", "list", "--repo", repo, "--state", "all", "--limit", "500", "--search", f"created:>={stamp}",
             "--json", "number,title,body,createdAt") or []
    named = set().union(*(issue_refs(p) for p in prs if parse_ts(p["createdAt"]) <= now))
    out = []
    for issue in sorted(issues, key=lambda i: i["number"]):
        closed = parse_ts(issue.get("closedAt"))
        if parse_ts(issue["createdAt"]) > now or (closed and closed <= now):
            continue
        if issue["number"] not in named:
            out.append(issue)
    return out


def issue_refs(pr: dict) -> set[int]:
    """The issue numbers a PR's title or body names, as #N or an /issues/N link."""
    text = f"{pr['title']} {pr.get('body') or ''}"
    return {int(n) for n in re.findall(r"(?:#|/issues/)(\d+)\b", text)}


REGULAR_DAYS = 5  # merges on this many days in the last 30 make a daily contributor; outsiders had 3 at most in Nov 2026


def regulars(t: Target, days: int = 30, min_days: int = REGULAR_DAYS) -> set[str]:
    """The daily contributors to t's code repo: authors with merges on min_days separate days in the last N days,
    plus Kye and me."""
    merge_days: dict[str, set[str]] = collections.defaultdict(set)
    for p in merged_prs(t.code.repo, days, "author,mergedAt"):
        merge_days[p["author"]["login"]].add(p["mergedAt"][:10])
    return {a for a, d in merge_days.items() if len(d) >= min_days} | {t.maintainer, USER}


def outside_claims(t: Target, now: dt.datetime, min_age: float, team: set[str]) -> list[dict]:
    """Open, unassigned issues whose only open PRs are outside contributors' and min_age days old or more.

    Kye rarely merges those: of the 112 outside PRs that waited 7 days unmerged from 2026-09-07 to
    2026-11-26, 8 merged later. An issue that a merged PR names, or a daily contributor's open one, is left out.
    """
    repo = t.code.repo
    issues = gh("issue", "list", "--repo", repo, "--state", "open", "--limit", "500",
                "--json", "number,title,url,author,createdAt,assignees") or []
    prs = gh("pr", "list", "--repo", repo, "--state", "open", "--limit", "1000",
             "--json", "number,title,body,author,createdAt,additions,deletions") or []
    merged = set().union(*map(issue_refs, gh("pr", "list", "--repo", repo, "--state", "merged", "--limit", "5000",
                                             "--json", "number,title,body") or []))
    by_issue: dict[int, list[dict]] = collections.defaultdict(list)
    for p in prs:
        for n in issue_refs(p):
            by_issue[n].append(p)
    out = []
    for issue in issues:
        live = by_issue.get(issue["number"], [])
        if issue["assignees"] or not live or issue["number"] in merged:
            continue
        if all(p["author"]["login"] not in team and now - parse_ts(p["createdAt"]) >= dt.timedelta(days=min_age)
               for p in live):
            out.append({**issue, "prs": live})
    return sorted(out, key=lambda i: (i["author"]["login"] != t.maintainer, -i["number"]))


def open_kye_issues(t: Target) -> list[dict]:
    """The maintainer's open, unassigned issues in a target's code repo, newest first, each with the open PRs naming it.

    Picks takes API leads from these first (spec #43, section 5). A PR naming an issue doesn't drop it,
    since the smaller PR tends to win; the lead weighs it.
    """
    repo = t.code.repo
    issues = gh("issue", "list", "--repo", repo, "--author", t.maintainer, "--state", "open", "--limit", "200",
                "--json", "number,title,url,createdAt,labels,assignees") or []
    prs = gh("pr", "list", "--repo", repo, "--state", "open", "--limit", "500",
             "--json", "number,title,body,author,createdAt,additions,deletions") or []
    out = [{**i, "prs": [p for p in prs if i["number"] in issue_refs(p)]} for i in issues if not i["assignees"]]
    return sorted(out, key=lambda i: -i["number"])


def cmd_kye_open(a):
    now = now_utc()
    found = open_kye_issues(a.t)
    print(f"# {len(found)} open, unassigned issues by {a.t.maintainer} in {a.t.code.repo}, newest first")
    for i in found:
        labels = ", ".join(lab["name"] for lab in i["labels"])
        print(f"#{i['number']} {(now - parse_ts(i['createdAt'])).days} days old  {i['title']}"
              f"{f'  [{labels}]' if labels else ''}  <{i['url']}>")
        for p in i["prs"]:
            print(f"  named by #{p['number']} by {p['author']['login']}, opened {p['createdAt'][:10]} "
                  f"(+{p['additions']}/-{p['deletions']})")


MERGED_PRS = """query($q:String!,$endCursor:String){search(query:$q,type:ISSUE,first:50,after:$endCursor){
pageInfo{hasNextPage endCursor} nodes{... on PullRequest{number mergedAt commits(first:100){
nodes{commit{oid parents{totalCount} author{user{login}}}}}}}}}"""


def maintainer_edits(t: Target, days: int, paths: list[str]) -> list[dict]:
    """The maintainer's own commits on my PRs merged into t's code repo in the last N days, newest merge first, merges
    of the base branch left out. With paths, only those that touch a file in the same folder as one of them."""
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    pages = gh("api", "graphql", "--paginate", "--slurp", "-f", f"query={MERGED_PRS}",
               "-f", f"q=repo:{t.code.repo} is:pr is:merged author:{USER} merged:>={since}") or []
    found = [(pr, n["commit"]["oid"]) for page in pages for pr in page["data"]["search"]["nodes"]
             for n in pr["commits"]["nodes"]
             if (n["commit"]["author"]["user"] or {}).get("login") == t.maintainer and n["commit"]["parents"]["totalCount"] == 1]
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        commits = list(pool.map(lambda f: gh("api", f"repos/{t.code.repo}/commits/{f[1]}"), found))
    given = [PurePosixPath(p.replace("\\", "/")) for p in paths]
    folders = {p.parent if p.suffix else p for p in given}
    out = [{"number": pr["number"], "merged": pr["mergedAt"], **c} for (pr, _), c in zip(found, commits)
           if not folders or folders & {PurePosixPath(f["filename"]).parent for f in c["files"]}]
    return sorted(out, key=lambda c: c["merged"], reverse=True)


def cmd_kye_edits(a):
    found = maintainer_edits(a.t, a.days, a.paths)
    near = f", in the folders of {', '.join(a.paths)}" if a.paths else ""
    print(f"# {len(found)} commits by {a.t.maintainer} on my PRs merged into {a.t.code.repo} in the last {a.days} days{near}")
    for c in found:
        title, _, body = c["commit"]["message"].partition("\n")
        why = " ".join(line for line in body.splitlines() if not re.match(r"(?i)co-authored-by:", line)).strip()
        print(f"#{c['number']} {c['merged'][:10]} {c['sha'][:9]} +{c['stats']['additions']}/-{c['stats']['deletions']} {title}")
        if why:
            print(f"  {why}")
        for f in c["files"]:
            print(f"  {f['filename']} +{f['additions']}/-{f['deletions']}")
            if a.patch:
                print(f.get("patch", ""))


def cmd_slots(a):
    found = {}
    for pair in a.found:
        name, _, n = pair.partition("=")
        if name not in TARGETS or not n.isdigit():
            raise SystemExit(f"FAIL {pair!r} isn't TARGET=N with a known target ({', '.join(TARGETS)})")
        found[name] = int(n)
    slots, notes = lead_slots({**{name: 0 for name in TARGETS}, **found}, a.total)
    for name, n in slots.items():
        print(f"{name}: {n} slots")
    for note in notes:
        print(f"INFO {note}")


def cmd_kye_issues(a):
    now = parse_ts(a.now) if a.now else dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.astimezone()
    found = [(t.code.repo, i) for t in TARGETS.values() for i in unclaimed_issues(t, a.hours, now)]
    print(f"# {len(found)} of Kye's issues from the last {a.hours:g} hours that no PR names yet, "
          f"in {', '.join(t.code.repo for t in TARGETS.values())}")
    for repo, i in found:
        age = (now - parse_ts(i["createdAt"])).total_seconds() / 3600
        print(f"{repo}#{i['number']} {age:.1f} h old  {i['title']}  <{i['url']}>")


def cmd_outside_claims(a):
    now = dt.datetime.now(dt.timezone.utc)
    team = regulars(a.t)
    found = outside_claims(a.t, now, a.days, team)
    print(f"# {len(found)} open issues whose only open PRs are outside contributors' and {a.days:g}+ days old, Kye's first")
    print(f"# Daily contributors: {', '.join(sorted(team))}")
    for i in found:
        print(f"#{i['number']} {(now - parse_ts(i['createdAt'])).days} days old, by {i['author']['login']}  "
              f"{i['title']}  <{i['url']}>")
        for p in i["prs"]:
            print(f"  #{p['number']} by {p['author']['login']}, {(now - parse_ts(p['createdAt'])).days} days old "
                  f"(+{p['additions']}/-{p['deletions']})")


def cmd_competition(a):
    repo = a.t.repo_for(a.repo).repo
    rows = competition(repo, a.terms, a.removed, set(a.allow or []))
    if not rows:
        print("none")
        return
    team = regulars(a.t)
    for r in rows:
        same = {True: "removes the same lines", False: "doesn't remove these lines", None: "diff unread"}
        tail = f", {same[r['removes_same']]}" if "removes_same" in r else ""
        who = "daily" if r["author"] in team else "outside"
        print(f"#{r['number']} {r['state'].lower()} by {r['author']} ({who}, +{r['additions']}/-{r['deletions']}, "
              f"opened {r['createdAt'][:10]}, updated {r['updatedAt'][:10]}) {r['title'][:80]}{tail} <{r['url']}>")


def _unlock_and_retry(func, path, _exc):
    os.chmod(path, 0o700)
    func(path)


def remove_clone(path: Path) -> None:
    """Delete a folder that holds git clones. Windows won't delete git's read-only pack files until
    they're writable, and reaches a path past 260 characters only through the \\\\?\\ prefix."""
    long_path = str(path)
    if os.name == "nt" and not long_path.startswith("\\\\"):
        long_path = "\\\\?\\" + long_path
    hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(long_path, **{hook: _unlock_and_retry})


def cmd_snapshot(a):
    dest = Path(a.dest).resolve()
    marker = dest / ".swarms-snapshot"
    if dest.exists():
        if not marker.exists():
            raise SystemExit(f"FAIL {dest} exists and isn't a snapshot; pick another --dest")
        remove_clone(dest)
    dest.mkdir(parents=True)
    marker.write_text(local(now_utc()), encoding="utf-8")
    for side in a.t.repos:
        repo, folder = side.repo, dest / side.short
        # swarms has example paths near 180 characters, past Windows' 260 limit under a deep --dest.
        p = subprocess.run(["git", "clone", "--quiet", "--depth", "1", "-c", "core.longpaths=true",
                            f"https://github.com/{repo}.git", str(folder)], capture_output=True, text=True)
        if p.returncode != 0:
            raise SystemExit(f"FAIL clone {repo}: {p.stderr.strip()}")
        print(f"{repo} {git(folder, 'rev-parse', '--short', 'HEAD')} {folder}")


def cmd_run(a):
    python = Path(a.python) if a.python else venv_python(a.t)
    return run_pinned(a.t, Path(a.tree), a.cmd, python, Path(a.log) if a.log else None)


@contextlib.contextmanager
def copied_into(base: Path, head: Path, rels: list[str]):
    """Copy each file from head into base, and put base back afterwards, even when the run fails: a file base
    had gets its old copy back, and a new file and the folders made for it are deleted."""
    with tempfile.TemporaryDirectory() as keep:
        undo = []  # (dst, saved copy or None), newest last
        made = []  # folders made for new files, deepest last
        try:
            for n, rel in enumerate(rels):
                src, dst = head / rel, base / rel
                missing = [p for p in [dst.parent, *dst.parent.parents] if not p.exists()]
                dst.parent.mkdir(parents=True, exist_ok=True)
                made += reversed(missing)
                saved = None
                if dst.exists():
                    saved = Path(keep) / str(n)
                    shutil.copy2(dst, saved)
                undo.append((dst, saved))
                shutil.copy2(src, dst)
                print(f"copied {rel} from head into base")
            yield
        finally:
            for dst, saved in reversed(undo):
                if saved:
                    shutil.copy2(saved, dst)
                else:
                    dst.unlink(missing_ok=True)
            for folder in reversed(made):
                with contextlib.suppress(OSError):
                    folder.rmdir()  # only if empty: the run may have left files there
            if undo:
                print(f"put back {len(undo)} copied files in base")


def cmd_prove(a):
    python = Path(a.python) if a.python else venv_python(a.t)
    base, head = Path(a.base).resolve(), Path(a.head).resolve()
    evidence = Path(a.evidence).resolve() if a.evidence else None
    with copied_into(base, head, a.copy or []):
        print("== base")
        base_rc = run_pinned(a.t, base, list(a.cmd), python, evidence / "base.log" if evidence else None)
    print("== head")
    head_rc = run_pinned(a.t, head, list(a.cmd), python, evidence / "head.log" if evidence else None)
    if base_rc != 0 and head_rc == 0:
        print(f"PROOF red on base (exit {base_rc}), green on head")
        return 0
    print(f"NOT PROVEN base exit {base_rc}, head exit {head_rc}")
    return 1


def tasks_root_check(root: Path) -> tuple[str, str]:
    """doctor's line for the tasks root: PASS only for a writable clone of TASKS_REPO."""
    if not (is_clone(root) and names_tasks_repo(root)):
        return "FAIL", (f"tasks root {root} isn't a clone of {TASKS_REPO}. Clone it there "
                        f"(git clone https://github.com/{TASKS_REPO}.git \"{root}\"), or set SWARMS_TASKS to the clone.")
    if not os.access(root, os.W_OK):
        return "FAIL", f"tasks root {root} isn't writable"
    return "PASS", f"tasks root {root}, a clone of {TASKS_REPO}; this machine is {machine()!r}"


TASKS_SKIP = {".git", "__pycache__", ".venv", "node_modules", ".DS_Store", "Thumbs.db"}
TASKS_GITIGNORE = ".DS_Store\nThumbs.db\n__pycache__/\n*.pyc\n.swarms.lock\n"


def migrate_tasks(source: Path, ledger_only: bool) -> list[str]:
    """Copy an old tasks folder into the tasks root, and its outcomes.tsv into this machine's ledger file
    with each row's target filled. Files over TASKS_MAX_BYTES and git checkouts stay behind."""
    root, mine = tasks_dir(), ledger_path()
    old_ledger = source / "daily-opportunities" / "outcomes.tsv"
    if mine.exists():
        raise SystemExit(f"FAIL {mine} exists already; the migration runs once per machine")
    copy, big, checkouts = [], [], []
    for folder, dirs, files in ([] if ledger_only else os.walk(source)):
        folder = Path(folder)
        if folder != source and (folder / ".git").exists():
            checkouts.append(folder)
            dirs[:] = []
            continue
        dirs[:] = sorted(d for d in dirs if d not in TASKS_SKIP)
        for name in sorted(files):
            f = folder / name
            if f == old_ledger or name in TASKS_SKIP or name.endswith(".pyc") or name.startswith(".outcomes.") \
                    or f.is_symlink():
                continue
            if f.stat().st_size > TASKS_MAX_BYTES:
                big.append(f)
                continue
            copy.append((f, root / f.relative_to(source)))
    rows = read_ledger(old_ledger)
    if not rows:
        raise SystemExit(f"FAIL no ledger rows at {old_ledger}")
    with tasks_write(f"Move {'the ledger' if ledger_only else 'the tasks folder'} of {machine()} into the tasks repo"):
        # checked after the pull, so a file the other machine pushed isn't overwritten
        clash = [dest for f, dest in copy if dest.exists() and dest.read_bytes() != f.read_bytes()]
        if clash or mine.exists():
            raise SystemExit(f"FAIL {len(clash)} files in {root} differ from the old folder's, such as {clash[0]}"
                             if clash else f"FAIL {mine} exists already; the migration runs once per machine")
        for f, dest in copy:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest)
        if not (root / ".gitignore").exists():
            (root / ".gitignore").write_text(TASKS_GITIGNORE, encoding="utf-8")
        for row in rows:
            row["target"] = target_of(row)
        write_ledger(mine, rows)
    targets = collections.Counter(r["target"] for r in rows)
    out = [f"COPIED {len(copy)} files ({sum(f.stat().st_size for f, _ in copy) / 1e6:.0f} MB) to {root}",
           f"LEDGER {len(rows)} rows to {mine}: " + ", ".join(f"{t} {n}" for t, n in targets.most_common())]
    if big:
        out.append(f"LEFT {len(big)} files over {TASKS_MAX_BYTES // 1_000_000} MB "
                   f"({sum(f.stat().st_size for f in big) / 1e6:.0f} MB) in {source}, such as {big[0]}")
    if checkouts:
        out.append(f"LEFT {len(checkouts)} git checkouts in {source}: " + ", ".join(map(str, checkouts)))
    return out


def pending_seats(root: Path, key: str) -> list[tuple[dict, float]]:
    """The council seats of a lead's item that have no verdict yet, each with when the item's record last changed."""
    out = []
    for path in root.glob("*/item.json"):
        item = json.loads(path.read_text(encoding="utf-8"))
        runs = item.get("runs") or []
        if not runs or brief_key(item.get("source")) != key:
            continue
        # The commit time, since a pull stamps a file from another machine with this machine's clock.
        changed = tasks_git(root, "log", "-1", "--format=%ct", "--", f"{path.parent.name}/item.json").stdout.strip()
        out += [(r, float(changed or path.stat().st_mtime)) for r in runs
                if r["revision"] == runs[-1]["revision"] and "reply" not in r and not r.get("failed")]
    return out


def tasks_wait(root: Path, leads: list[str], stall: float, limit: float, every: float) -> int:
    """Wait for a running item to finish, for a council seat with no verdict in stall minutes, or for the limit."""
    keys = {brief_key(lead): lead for lead in leads}
    start = time.time()
    while True:
        tasks_pull(root, again=True)
        done = {brief_key(r.get("brief")): r.get("pr") or "dropped" for r in ledger_rows()
                if r.get("pr") or r.get("state") == "dropped"}
        finished = [f"{lead} {done[key]}" for key, lead in keys.items() if key in done]
        if finished:
            print("RESULT finished " + ", ".join(finished))
            return 0
        now = time.time()
        # Counted from this command's start at the earliest, so a restart after a stall gives the seat a full wait.
        stuck = [f"{lead} {run['seat']} ({run['model']})" for key, lead in keys.items()
                 for run, changed in pending_seats(root, key) if now - max(changed, start) >= stall * 60]
        if stuck:
            print(f"RESULT stalled no verdict in {stall:g} minutes: " + ", ".join(stuck))
            return 1
        if now - start >= limit * 60:
            print(f"RESULT pending after {limit:g} minutes: " + ", ".join(leads))
            return 1
        time.sleep(every)


def cmd_tasks(a):
    root = tasks_dir()
    if a.action == "migrate":
        if not a.source:
            raise SystemExit("FAIL give --source, the old tasks folder")
        print("\n".join(migrate_tasks(Path(a.source).expanduser().resolve(), a.ledger_only)))
        return 0
    if not (is_clone(root) and names_tasks_repo(root)):
        raise SystemExit(f"FAIL {root} isn't a clone of {TASKS_REPO}; run doctor")
    if a.action == "wait":
        if not a.leads:
            raise SystemExit("FAIL give the lead of each running item")
        return tasks_wait(root, a.leads, a.stall, a.limit, a.every)
    if a.action == "pull":
        tasks_pull(root, again=True)
    else:
        with tasks_lock(root):
            commit_all(root, a.message or f"Files written on {machine()}")
            with tasks_write(a.message or f"Files written on {machine()}"):
                pass
    print(tasks_git(root, "status", "-sb").stdout.splitlines()[0])
    return 0


def installed_clone(home: Path) -> Path:
    """The skills clone ~/.agents/skills/swarms-tools links into, wherever this copy of swarms.py runs from."""
    return (home / ".agents/skills/swarms-tools").resolve().parents[1]


def skills_clone_checks(home: Path) -> list[tuple[str, str]]:
    """doctor's lines about the installed skills clone, wherever this copy of swarms.py runs from, such as a worktree."""
    clone = installed_clone(home)
    if not (clone / "scripts/install.py").exists():
        return [("FAIL", f"{home / '.agents/skills'} isn't linked to a skills clone. Run scripts/install.py from one.")]
    import importlib.util
    spec = importlib.util.spec_from_file_location("install", clone / "scripts/install.py")
    install = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(install)
    out = [] if install.fetch(clone, 30) else [
        ("WARN", f"couldn't fetch origin main in {clone}, so the next line uses the last fetch")]
    out += [("FAIL", problem) for problem in install.problems(home, clone)] or [
        ("PASS", f"the installed skills are links to {clone}, at origin/main")]
    return out


def gh_version_check() -> tuple[str, str]:
    """gh's version, with a warning when it predates 2.97.0's escape-sequence fixes."""
    try:
        out = gh("--version", json_out=False)
    except GhError as e:
        return "FAIL", f"gh --version: {e}"
    m = re.search(r"gh version (\d+)\.(\d+)\.(\d+)", out or "")
    if not m:
        return "WARN", f"gh version unknown: {(out or '').strip()[:80]!r}"
    have, need = tuple(map(int, m.groups())), ".".join(map(str, ESCAPE_GH))
    if have >= ESCAPE_GH:
        return "PASS", f"gh {'.'.join(m.groups())}"
    return "WARN", (f"gh {'.'.join(m.groups())} is older than {need}, which fixed escape-sequence injection in gh api; "
                    f"ci still reads job logs, without {ESCAPE_FLAG}. Update gh.")


def cmd_doctor(a):
    fails = 0

    def say(status, text):
        nonlocal fails
        fails += status == "FAIL"
        print(f"{status} {text}")

    say(*gh_version_check())
    try:
        login = gh("api", "user", "--jq", ".login", json_out=False).strip()
        say("PASS" if login == USER else "FAIL", f"gh logged in as {login}")
        limits = gh("api", "rate_limit")["resources"]
        for name in ("core", "graphql"):
            left = limits[name]["remaining"]
            say("PASS" if left > 200 else "WARN", f"gh {name} rate limit: {left} left")
    except GhError as e:
        say("FAIL", f"gh: {e}")
    for t in TARGETS.values():  # every target, whichever one the command names
        for side in t.repos:
            repo, clone = side.repo, side.clone()
            if not clone.exists():
                say("FAIL", f"{repo}: no clone at {clone} (set {side.clone_env})")
                continue
            remotes: dict[str, str] = {}
            for name, url in target.remotes(clone):  # each remote's fetch URL, which git lists before its push URL
                remotes.setdefault(name, url)
            # The org's repo under any remote name: the API docs clone has only origin, and no fork.
            up = [n for n, u in remotes.items() if target.repo_of(u) == repo.lower()]
            say("PASS" if up else "FAIL", f"{repo}: clone {clone}, remotes {', '.join(f'{n}={redact(u)}' for n, u in remotes.items())}")
        py = venv_python(t)
        if py.exists():
            p = subprocess.run([str(py), "--version"], capture_output=True, text=True)
            say("PASS", f"{t.name} venv {py} ({(p.stdout or p.stderr).strip()})")
        else:
            say("FAIL", f"no {t.name} venv python at {py}")
    say(*tasks_root_check(tasks_dir()))
    say("PASS" if ledger_path().exists() else "WARN", f"this machine's ledger {ledger_path()}")
    say("PASS" if shutil.which("npx") else "WARN", "npx for the docs checks (mint)")
    say("PASS" if (SKILLS_DIR / "unslop" / "SKILL.md").exists() else "WARN", "unslop installed next to swarms-tools")
    for status, text in skills_clone_checks(Path.home()):
        say(status, text)
    return 1 if fails else 0


def manifest_prs(m):
    return [{k: pr[k] for k in ("id", "repo", "head", "base")} for pr in m["prs"]]


def mark_legacy(task, t, prs):
    council.require(not (task / "item.json").exists(), f"{task} already has an item or verdict")
    council.write(task, dict(target=t.name, legacy=prs))
    print(f"Marked {task} legacy")


def approval_changes(task, m):
    want = dict(line.split("  ", 1)[::-1] for line in council.read(task / "approved.sha256").splitlines()
                if "  " in line)
    return [f for f in approved_files(m) if f not in want or not (task / f).is_file() or not same_text(task / f, want[f])]


def task_access(task: Path, message=None):
    """Only folders inside the configured tasks root participate in sync."""
    root = tasks_dir().resolve()
    if task.resolve().is_relative_to(root):
        if message:
            return tasks_write(message)
        tasks_pull(root)
    return contextlib.nullcontext()


def cmd_council(a):
    message = None if a.action in ("status", "check") else f"Council {a.action} for {a.task.name}"
    with task_access(a.task, message):
        return run_council(a)


def run_council(a):
    if a.action == "migrate":
        council.require(a.task.is_dir(), "give an existing tasks root")
        conflicts = []
        for approval in a.task.rglob("approved.sha256"):
            task = approval.parent
            if not (task / "publish.json").exists():
                print(f"Skipped {task}, missing publish.json")
                continue
            m, t = load_manifest(task, a.t, a.target_given)
            if (m.get("approval") or {}).get("answer") and not approval_changes(task, m):
                try:
                    mark_legacy(task, t, manifest_prs(m))
                except SystemExit as conflict:
                    conflicts.append(str(conflict))
            else:
                print(f"Skipped {task}, invalid approval")
        if conflicts:
            raise SystemExit("\n".join(conflicts))
    elif a.action == "legacy":
        council.require(len(a.args) == 1 and a.args[0].isdigit(), "give PR number")
        repo = a.t.repo_for(a.repo).repo
        pr = gh("pr", "view", a.args[0], "--repo", repo, "--json", "state,author")
        council.require(pr["state"] == "OPEN" and pr["author"]["login"] == USER, "expected my open PR")
        mark_legacy(a.task, a.t, [dict(repo=repo, number=int(a.args[0]))])
    else:
        council.run(a)


def existing_pr_legacy(item):
    return any("number" in pr for pr in item.get("legacy", []))


def publication_item(t, task, m):
    item = council.load(task)
    council.require(item["target"] == t.name, "item target mismatch")
    if "legacy" in item:
        allowed = item["legacy"]
        if existing_pr_legacy(item):
            pr = m["prs"][0]
            found = posted_pr(pr) if len(m["prs"]) == 1 and pr["repo"] == allowed[0]["repo"] else None
            council.require(found and found["number"] == allowed[0]["number"] and found["state"] == "OPEN",
                            "legacy covers only the existing PR")
        else:
            council.require(allowed == manifest_prs(m), "legacy covers only the approved manifest PRs")
    else:
        council.check(item, council.revision(task, item), push=True)
        existing = item["mode"].isdecimal()  # Kye's own issue can be public before its security fix
        council.require((item["mode"] == "security") == bool(m.get("security")) or existing, "security exemption mismatch")
        council.require(item["repo"] == "code", "expected the code repo's issue")
    return item


def cmd_publish(a):
    task = Path(a.task).resolve()
    if a.action == "init":
        if (task / "publish.json").exists():
            raise SystemExit(f"FAIL {task}/publish.json exists already")
        t = a.t
        task.mkdir(parents=True, exist_ok=True)
        prs = []
        at_create = t.label_mode == "at-create"
        for repo, branch in ((t.code.repo, a.branch), (t.docs.repo, a.docs_branch)):
            if not branch:
                continue
            fork = f"{USER}/{repo.split('/')[1]}"
            sha = gh("api", f"repos/{fork}/git/ref/heads/{branch}", "--jq", ".object.sha", json_out=False).strip()
            code = repo == t.code.repo
            prs.append({"id": t.name if code else "docs", "repo": repo, "head": f"{USER}:{branch}", "sha": sha,
                        "title": "pr_title.txt" if code else "docs_title.txt",
                        "body": "pr_body.md" if code else "docs_body.md",
                        "relabel_body": "pr_body_relabel.md" if code and t.ai_label else None,
                        **({"labels": []} if code and at_create else {}),
                        "competition": {"terms": [], "removed": None, "allow": []}})
        manifest = {"target": t.name, "item": a.item or "", "brief": a.brief or "", "source": a.source or "",
                    "est_lines": a.est or "", "security": False, "prs": prs}
        (task / "publish.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {task / 'publish.json'}; fill in competition terms{' and labels' if at_create else ''}, "
              "then write the text files it names")
        return 0
    with task_access(task):
        m, t = load_manifest(task, a.t, a.target_given)
    if a.action == "approve":
        publication_item(t, task, m)
        missing = [f for f in approved_files(m) if f != GATE_QUESTION and not (task / f).exists()]
        if missing:
            raise SystemExit(f"FAIL missing {', '.join(missing)}")
        texts = {name: (task / name).read_text(encoding="utf-8") for pr in m["prs"] for name in (pr["title"], pr["body"])}
        for pr in m["prs"]:  # a claim that a change is internal rests on Khalil's reading of it, so the question says it
            if t.docs_linked and pr["repo"] == t.code.repo and pr.get("public_api") is False:
                texts[f"the claim public_api: false for [{pr['id']}]"] = "public_api: false"
        question, answer = khalils_answer(a.question, texts, a.answer)
        seen = dict(RULES_LINE.findall(question))  # the upstream heads whose guidance the question showed
        unshown = [side.repo for side in t.repos if side.repo not in seen]
        if unshown:
            raise SystemExit(f"FAIL the --question file doesn't show `swarms.py rules --target {t.name}` "
                             f"for {', '.join(unshown)}; paste its output into the question")
        (task / GATE_QUESTION).write_text(question, encoding="utf-8")
        raw = json.loads((task / "publish.json").read_text(encoding="utf-8"))
        raw.pop("approved_by", None)
        raw["approval"] = {"question": GATE_QUESTION, "answer": answer,  # hashed with the manifest
                           "upstream": {side.repo: seen[side.repo] for side in t.repos}}
        (task / "publish.json").write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        lines = [f"{sha256(task / f)}  {f}" for f in approved_files(load_manifest(task, t)[0])]
        (task / "approved.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        return 0
    lines = publish_checks(t, task, m, a.on)
    print("\n".join(lines), flush=True)
    if any(line.startswith("FAIL") for line in lines):
        print("RESULT checks failed, nothing posted")
        return 1
    if a.action == "check":
        print("RESULT checks passed, nothing posted (check only)")
        return 0
    return publish_post(t, task, m, a.label_wait)


def cmd_rules(a):
    path = Path(a.lock) if a.lock else RULES_LOCK
    if a.update and installed_clone(Path.home()) in path.resolve().parents:
        raise SystemExit(f"FAIL {path} is in the installed skills clone, which every session reads. Moving the lock "
                         "is a PR: run `swarms.py rules --update` in a worktree of the skills repo, commit the lock "
                         "there and open a PR")
    if a.days is not None:
        print("\n".join(lock_waits(SKILLS_DIR.parent, dt.date.today() - dt.timedelta(days=a.days)))
              or f"no guidance change reached the lock in the last {a.days} days")
        return 0
    lock = read_lock(path)
    for name in [a.t.name] if a.target_given else list(TARGETS):
        lines, heads = rules_report(name, lock)
        print("\n".join(lines), flush=True)
        if a.update:
            lock[name] = heads
    if a.update:
        path.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"moved the lock in {path} to the heads above; open a PR to the skills repo with it")
    return 0


def draft_problems(t: Target, text: str) -> list[str]:
    """What keeps an issue draft from opening: a placeholder, or a disclosure line the target refuses."""
    holes = sorted(set(PLACEHOLDER.findall(strip_code(text))))
    return [p for p in (disclosure_problem(t, text, line_start=True),
                        holes and f"still has placeholders: {' '.join(holes)}") if p]


def open_draft(t: Target, text: str, repo: str, labels: list[str]) -> tuple[list[str], str]:
    """Check an issue draft and open it on `repo`, unless I have an open issue with its title there.
    Returns (problems, "OPENED <url>" or "EXISTS <url>"); with problems, nothing is opened."""
    # A draft holds the title on its first line, after an optional "# ", then the body.
    title, _, body = text.partition("\n")
    title, body = title.removeprefix("# ").strip(), body.strip() + "\n"
    fails = ([] if title.startswith("[") else ["the first line must be the [TYPE][Symbol][Description] title"]) \
        + draft_problems(t, text) + [p for p in [auto_close_problem(t.side(repo), text)] if p]
    if labels and fails == []:
        # Without triage rights gh may drop a label without a word, so refuse rather than open it unlabeled.
        if not can_label(repo):
            fails.append(f"asks for {', '.join(labels)}, but you can't set labels on {repo} (no triage rights); "
                         "ask a maintainer to add them, or open it without --label and say so")
    if fails:
        return fails, ""
    mine = gh("issue", "list", "--repo", repo, "--author", USER, "--state", "open", "--limit", "300",
              "--json", "title,url,body") or []
    same = next((i for i in mine if i["title"].strip() == title), None)
    if same:  # a retry after a dropped connection, say
        if (same.get("body") or "").replace("\r\n", "\n").rstrip("\n") != body.rstrip("\n"):
            return ["open issue with same title has a different body"], ""
        return [], f"EXISTS {same['url']}"
    out = gh("issue", "create", "--repo", repo, "--title", title, "--body-file", "-",
             *(arg for label in labels for arg in ("--label", label)), input=body, json_out=False, tries=1)
    return [], f"OPENED {out.strip().splitlines()[-1]}"


def can_label(repo: str) -> bool:
    rights = gh("api", f"repos/{repo}").get("permissions") or {}
    return any(rights.get(p) for p in LABELERS)


class IssueRejected(Exception):
    """Leave the tasks write without committing a failed issue attempt."""


def cmd_open_issue(a):
    draft = Path(a.draft)
    task = draft.parent
    try:
        with task_access(task, f"Record issue for {task.name}"):
            return open_task_issue(a, task, draft)
    except IssueRejected as e:
        print(e)
        return 1


def open_task_issue(a, task, draft):
    item = council.load(task)
    t = recorded_target(item["target"], a.t, a.target_given, task / "item.json")
    council.require(item.get("mode") == "new" and not item.get("number") and item["repo"] == a.repo,
                    "item needs no new issue in this repo")
    council.check(item, council.revision(task, item))
    text = council.read(draft)
    revision = council.digest(text)
    council.require(council.answer(item, "issue", revision) == "approve", f"missing issue approval on {revision}")
    fails, done = open_draft(t, text, t.repo_for(a.repo).repo, a.label or [])
    if fails:
        raise IssueRejected("\n".join(f"FAIL {a.draft} {f}" for f in fails))
    item.update(number=int(done.rstrip("/").rsplit("/", 1)[1]), opened=revision)
    council.write(task, item)
    print(done)
    return 0


def change_under_review(a):
    """The diff of PR a.number in the target's code repo, or of a.tree's commits since a.base, and a reader for
    its files."""
    if a.number:
        repo = a.t.code.repo
        diff = gh("pr", "diff", str(a.number), "--repo", repo, json_out=False)
        return diff, lambda path: raw_file(repo, path, f"refs/pull/{a.number}/head")
    if not a.tree:
        raise SystemExit("FAIL give a PR number or --tree")
    tree = Path(a.tree).resolve()
    if git(tree, "status", "--porcelain", "--untracked-files=all"):
        print("WARN uncommitted changes aren't counted; commit first")
    base = git(tree, "merge-base", a.base, "HEAD")
    diff = git(tree, "diff", "--no-renames", "--unified=0", base, "HEAD")

    def read(path: str) -> str | None:  # from HEAD, like the diff: the working tree can hold later edits
        p = subprocess.run(["git", "-C", str(tree), "show", f"HEAD:{path}"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        return p.stdout if p.returncode == 0 else None

    return diff, read


def cmd_test_budget(a):
    diff, _ = change_under_review(a)
    source, tests, budget = budget_for(a.t, diff_files(diff))
    ok = tests <= budget
    print(f"{'PASS' if ok else 'FAIL'} tests add {tests} non-blank lines; the budget is {budget}, "
          f"the larger of {a.t.test_floor} and the {source} non-blank lines added under {a.t.code.source}/")
    return 0 if ok else 1


def cmd_copies(a):
    diff, _ = change_under_review(a)
    where = Path(a.tree).resolve() if a.tree else a.t.code.clone()
    found = copies_for(a.t, diff, where, a.base, set(a.allow or []), a.number)
    for line in found:
        print(line)
    if found:
        print(f"FAIL {len(found)} repeated functions: {COPY_ADVICE}")
        return 1
    print(f"PASS no new function under {a.t.code.source}/ repeats one on {a.base} or in another of my open PRs")
    return 0


def cmd_style(a):
    if a.all:
        if not a.tree:
            raise SystemExit("FAIL --all needs --tree")
        tree = Path(a.tree).resolve()
        files = sorted({f for arg in a.all for f in ([tree / arg] if (tree / arg).is_file() else (tree / arg).rglob("*.py"))})
        jobs = [(f.relative_to(tree).as_posix(), None, [], f.read_text(encoding="utf-8", errors="replace")) for f in files]
    else:
        diff, read = change_under_review(a)
        jobs = [(path, added, removed, read(path)) for path, (added, removed) in sorted(added_lines(diff).items())
                if added and path.endswith(".py")]
    total = 0
    for path, added, removed, text in jobs:
        if text is None:
            continue
        try:
            found = style_findings(a.t, path, text, added, removed)
        except (SyntaxError, tokenize.TokenError) as e:
            print(f"WARN {path} doesn't parse, so it wasn't checked: {e}")
            continue
        found = [(line, msg) for line, msg in found if not a.only or STYLE_KINDS[a.only] in msg]
        for line, msg in found:
            print(f"{path}:{line}: {msg}")
        total += len(found)
    where, fresh = ("every line of the paths given", "") if a.all else ("the lines this change adds", "new ")
    if total:
        print(f"FAIL {total} places break the swarms CLAUDE.md style rules, in {where}")
        return 1
    google = ", bare excepts, mutable defaults or non-PEP 8 names" if a.t.style_guide == "google" else ""
    print(f"PASS no docstring backticks, comment blocks or dividers{google}, and no {fresh}definition under {a.t.code.source}/ "
          f"without a docstring or type hints, in {where}")
    return 0


def cmd_lint(a):
    total = 0
    for name in a.files:
        text = sys.stdin.read() if name == "-" else Path(name).read_text(encoding="utf-8")
        found = lint_text(text, discord=a.discord)
        for line, msg in found:
            print(f"{name}:{line}: {msg}")
        total += len(found)
        if a.discord:
            print(f"{name}: {len(text)} characters")
    return 1 if total else 0


def cmd_transcripts(a):
    rows = transcripts(a.days, a.match, a.add or [])
    if a.json:
        data = transcripts_json(rows)  # every session: --limit only trims the printed list
        if a.json == "-":
            print(data)
        else:
            Path(a.json).write_text(data, encoding="utf-8")
            print(f"wrote {len(rows)} sessions to {a.json}")
        return
    machines = sorted({s["machine"] for s in rows})
    print(f"# {len(rows)} sessions in the last {a.days} days whose project matches '{a.match}', "
          f"from {', '.join(machines) or 'no machine'}, worst first")
    for s in rows[: a.limit]:
        top = ", ".join(f"{k} {v}" for k, v in s["tools"].most_common(4))
        print(f"\n{s['machine']} {s['harness']} {s['start']} {s['minutes']} active min, "
              f"{s['tool_calls']} tool calls, {s['error_count']} errors")
        print(f"  {s['path']}")
        print(f"  asked: {clean_cell(s['first'])[:160]}")
        print(f"  tools: {top}")
        for text, n in s["errors"].most_common(3):
            print(f"  error x{n}: {text}")


def add_lead_flag(p: argparse.ArgumentParser, text: str) -> None:
    """--lead, stored as the ledger's brief column; --brief is the older spelling, kept for callers not yet updated."""
    p.add_argument("--lead", dest="brief", metavar="LEAD", help=text)
    p.add_argument("--brief", dest="brief", help=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="swarms.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("today", help="print the local-midnight range gh search needs")
    p.add_argument("--date", help="today, yesterday or YYYY-MM-DD")
    p.set_defaults(func=cmd_today)

    p = sub.add_parser("discord", help="the Discord lists of PRs opened on a day, one per target's channel")
    p.add_argument("--date")
    p.add_argument("--out")
    p.set_defaults(func=cmd_discord)

    p = sub.add_parser("prs-today", help="save facts JSON for each code PR opened on a day")
    p.add_argument("--date")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_prs_today)

    p = sub.add_parser("checkout", help="detached worktrees for PR heads and merge bases, under --run")
    p.add_argument("--run", required=True)
    p.add_argument("--no-base", action="store_true")
    p.add_argument("targets", nargs="*", help="3166, docs#400, master or a SHA; default: every facts JSON in --run")
    p.set_defaults(func=cmd_checkout)

    p = sub.add_parser("cleanup", help="remove every worktree under --run, then the folder")
    p.add_argument("--run", required=True)
    p.set_defaults(func=cmd_cleanup)

    p = sub.add_parser("prune", help="delete merged branches and worktrees on the forks and this machine; dry run "
                                     "unless --apply")
    p.add_argument("--fork", action="store_true", help="only the remote branches on each fork and the skills repo")
    p.add_argument("--local", action="store_true", help="only this machine's clones and their worktrees")
    p.add_argument("--protect", metavar="FILE", help="JSON from the swarms-prune skill: worktrees and branches "
                                                     "that threads and scheduled tasks use")
    p.add_argument("--days", type=int, default=3, help="protect a worktree with a file changed in the last N days")
    p.add_argument("--json", metavar="FILE", help="save the plan as JSON; - prints it")
    p.add_argument("--apply", action="store_true", help="carry the plan out")
    p.set_defaults(func=cmd_prune)

    p = sub.add_parser("status", help="facts, signals and a verdict hint for every open PR")
    p.add_argument("--out")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("ci", help="the CI failures a PR has that the default branch's same jobs don't")
    p.add_argument("number", type=int)
    p.add_argument("--repo", choices=["swarms", "docs"], default="swarms")
    p.add_argument("--wait", type=int, nargs="?", const=20, default=0, metavar="MINUTES",
                   help="first wait for running jobs to finish, checking every minute, up to MINUTES (default 20)")
    p.set_defaults(func=cmd_ci)

    p = sub.add_parser("ledger", help="the outcomes ledger: sync, add, stats, unexplained or reason")
    p.add_argument("action", choices=["sync", "add", "stats", "unexplained", "reason"])
    p.add_argument("--ledger", help="one ledger file to use instead of the tasks repo's, with no git")
    p.add_argument("--since", help="sync: first day to include (backfill); unexplained: first day of closes "
                                   "(default: REASONS_START, the day the status started asking)")
    p.add_argument("--reason", help="reason: why the PR named by --pr was closed, or unknown; "
                                    "with --lead, why that item was dropped")
    p.add_argument("--days", type=int, help="stats: only rows listed in the last N days")
    p.add_argument("--add", nargs="+", metavar="FILE", help="stats: also count ledger files from outside the tasks repo")
    p.add_argument("--repo", choices=["swarms", "docs", "all"], default="swarms")
    p.add_argument("--force", action="store_true", help="reason: replace a reason the row already has")
    p.add_argument("--dropped", action="store_true", help="reason: with --pr, the owner thread dropped that PR's item")
    add_lead_flag(p, "add: the lead's path; reason: a dropped lead's path, in place of --pr")
    for flag in ("--item", "--source", "--type", "--est", "--pr", "--listed"):
        p.add_argument(flag)
    p.set_defaults(func=cmd_ledger)

    p = sub.add_parser("tasks", help="the tasks repo: pull, sync (commit and push what's written), wait or migrate")
    p.add_argument("action", choices=["pull", "sync", "wait", "migrate"])
    p.add_argument("leads", nargs="*", help="wait: the lead of each running item, leads/<date>/<file>")
    p.add_argument("--stall", type=float, default=15, help="wait: minutes a council seat may go without a verdict")
    p.add_argument("--limit", type=float, default=60, help="wait: minutes before it gives up")
    p.add_argument("--every", type=float, default=300, help="wait: seconds between checks")
    p.add_argument("-m", "--message", help="sync: the commit message")
    p.add_argument("--source", help="migrate: the old tasks folder, such as ~/Documents/Programming/swarms/tasks")
    p.add_argument("--ledger-only", action="store_true", help="migrate: move only the ledger, as on a second machine")
    p.set_defaults(func=cmd_tasks)

    p = sub.add_parser("scan", help="where identifiers appear: swarms, tests, examples, docs")
    p.add_argument("names", nargs="+")
    p.add_argument("--tree", required=True)
    p.add_argument("--docs")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("unused", help="functions, classes, methods, constants and attributes that nothing reads")
    p.add_argument("paths", nargs="+", help="paths inside --tree, such as swarms/structs")
    p.add_argument("--tree", required=True)
    p.add_argument("--docs")
    p.add_argument("--limit", type=int, default=60)
    p.set_defaults(func=cmd_unused)

    p = sub.add_parser("leads", help="ruff findings from rules the swarms lint job doesn't run, as leads to read")
    p.add_argument("paths", nargs="+", help="paths inside --tree, such as swarms/structs")
    p.add_argument("--tree", required=True)
    p.add_argument("--select", help=f"ruff rules, comma-separated; default {','.join(LEAD_RULES)}")
    p.add_argument("--limit", type=int, default=40, help="hits to print per rule")
    p.set_defaults(func=cmd_leads)

    p = sub.add_parser("merged", help="every PR merged in the last N days, anyone's, with the files it touched")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--repo", choices=["swarms", "docs"], default="swarms")
    p.add_argument("--type", nargs="+", help="only these title types, such as FIX PERF")
    p.set_defaults(func=cmd_merged)

    p = sub.add_parser("kye-issues", help="Kye's issues from the last N hours that no PR names yet")
    p.add_argument("--hours", type=float, default=4)
    p.add_argument("--now", help="answer as of this ISO time instead, to replay a past day")
    p.set_defaults(func=cmd_kye_issues)

    p = sub.add_parser("kye-open", help="Kye's open, unassigned issues in the target's code repo, with the PRs naming them")
    p.set_defaults(func=cmd_kye_open)

    p = sub.add_parser("kye-edits", help="Kye's own commits on my merged PRs, near the files named")
    p.add_argument("paths", nargs="*", metavar="PATH", help="files the change touches; lists commits in the same folders")
    p.add_argument("--days", type=int, default=60)
    p.add_argument("--patch", action="store_true", help="print each commit's diff too")
    p.set_defaults(func=cmd_kye_edits)

    p = sub.add_parser("slots", help="shortlist slots per target by the mix, given each target's real leads")
    p.add_argument("found", nargs="+", metavar="TARGET=N", help="real leads found per target, such as api=2 framework=12")
    p.add_argument("--total", type=int, default=10, help="shortlist size")
    p.set_defaults(func=cmd_slots)

    p = sub.add_parser("outside-claims", help="open issues whose only open PRs are old ones from outside contributors")
    p.add_argument("--days", type=float, default=7, help="days an outside PR stays open before it stops counting")
    p.set_defaults(func=cmd_outside_claims)

    p = sub.add_parser("competition", help="PRs that mention these terms, and whether they remove the same lines")
    p.add_argument("terms", nargs="+")
    p.add_argument("--repo", choices=["swarms", "docs"], default="swarms")
    p.add_argument("--removed", help="regex for lines your PR removes")
    p.add_argument("--allow", type=int, nargs="*")
    p.set_defaults(func=cmd_competition)

    p = sub.add_parser("snapshot", help="fresh shallow clones of both repos' default branches")
    p.add_argument("--dest", required=True)
    p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("run", help="run a command against a tree with the pinned offline environment, keys blanked")
    p.add_argument("--tree", required=True)
    p.add_argument("--python")
    p.add_argument("--log")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("prove", help="run one command on base and head; proof is red on base, green on head")
    p.add_argument("--base", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--copy", nargs="*", help="files to copy from head into base first, such as the new test")
    p.add_argument("--evidence")
    p.add_argument("--python")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_prove)

    p = sub.add_parser("doctor", help="read-only checks: gh, clones, venv, tasks folder")
    p.set_defaults(func=cmd_doctor)

    council.parser(sub, cmd_council)

    p = sub.add_parser("publish", help="init, approve, check or post a task folder's PRs")
    p.add_argument("action", choices=["init", "approve", "check", "post"])
    p.add_argument("task")
    p.add_argument("--on", help="post only on this date (YYYY-MM-DD)")
    p.add_argument("--question", help="approve: the text gate question as Khalil saw it, with every title and body")
    p.add_argument("--answer", help="approve: Khalil's reply to that question, word for word")
    p.add_argument("--label-wait", type=int, default=120)
    p.add_argument("--branch")
    p.add_argument("--docs-branch")
    add_lead_flag(p, "init: the lead's path, for the ledger row")
    for flag in ("--item", "--source", "--est"):
        p.add_argument(flag)
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("rules", help="the diff of each target's upstream guidance since swarms/rules.lock")
    p.add_argument("--lock", help="a lock file other than swarms/rules.lock")
    p.add_argument("--update", action="store_true", help="move the lock to the heads it printed, in a worktree of the "
                                                          "skills repo, for a PR")
    p.add_argument("--days", type=int, help="instead, how long each guidance change waited for the lock to move, "
                                            "over lock moves in the last N days")
    p.set_defaults(func=cmd_rules)

    p = sub.add_parser("open-issue", help="open an issue from a draft, unless I have an open one with its title")
    p.add_argument("draft", help="the title on the first line, then the body")
    p.add_argument("--repo", choices=["code", "docs"], default="code", help="the target's code or docs repo")
    p.add_argument("--label", action="append", help="a label to set; fails when you can't set labels there")
    p.set_defaults(func=cmd_open_issue)

    p = sub.add_parser("test-budget", help="non-blank test lines added, against the larger of 20 and those added under the source folder")
    p.add_argument("number", type=int, nargs="?", help="a PR on the code repo; or use --tree for a local branch")
    p.add_argument("--tree", help="a worktree whose commits since --base to count")
    p.add_argument("--base", help="default: upstream/<the target's base branch>")
    p.set_defaults(func=cmd_test_budget)

    p = sub.add_parser("copies", help="new functions under swarms/ that the base or another of my open PRs already has")
    p.add_argument("number", type=int, nargs="?", help="a swarms PR; or use --tree for a local branch")
    p.add_argument("--tree", help="a worktree whose commits since --base to check")
    p.add_argument("--base", help="default: upstream/<the target's base branch>")
    p.add_argument("--allow", nargs="+", metavar="NAME", help="function names that two places should share")
    p.set_defaults(func=cmd_copies)

    p = sub.add_parser("style", help="the swarms CLAUDE.md style rules, checked on the lines a change adds")
    p.add_argument("number", type=int, nargs="?", help="a swarms PR; or use --tree for a local branch")
    p.add_argument("--tree", help="a worktree whose commits since --base to check")
    p.add_argument("--base", help="default: upstream/<the target's base branch>")
    p.add_argument("--all", nargs="+", metavar="PATH", help="check every line of these paths inside --tree, not a diff")
    p.add_argument("--only", choices=sorted(STYLE_KINDS), help="print one kind of finding")
    p.set_defaults(func=cmd_style)

    p = sub.add_parser("models", help="refused, unnamed or left-out models in a PR's commits and body")
    p.add_argument("number", type=int, nargs="?", help="a PR on the code repo, or the docs repo with --repo docs")
    p.add_argument("--repo", choices=["code", "docs"], default="code")
    p.add_argument("--tree", help="a worktree whose commits since the upstream base branch to check")
    p.add_argument("--commit", default="HEAD", help="with --tree: the commit to check up to")
    p.add_argument("--head-branch", metavar="OWNER:BRANCH", help="with --tree: also check the body of this branch's open PR")
    p.add_argument("--open", action="store_true", help="every open PR of mine on every target's repos")
    p.add_argument("--start", action="store_true", help="print the model a thread that works on the target starts on")
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("lint", help="em dashes, curly quotes, unslop vocabulary; --discord adds the 2,000 limit")
    p.add_argument("files", nargs="+", help="files, or - for stdin")
    p.add_argument("--discord", action="store_true")
    p.set_defaults(func=cmd_lint)

    p = sub.add_parser("transcripts", help="Claude and Codex sessions from the last N days, worst first")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--match", default="swarms")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--json", metavar="FILE", help="save the sessions as JSON for another machine's --add; - prints it")
    p.add_argument("--add", nargs="+", metavar="FILE", help="sessions another machine saved with --json")
    p.set_defaults(func=cmd_transcripts)

    for p in sub.choices.values():
        p.add_argument("--target", help=f"{', '.join(TARGETS)}; default: the target the working tree "
                                        f"(--tree when given) belongs to, else {DEFAULT_TARGET}")
    return parser


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a cp1252 Windows console can't print the robot in a FAIL line
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    a = build_parser().parse_args(argv)
    tree = getattr(a, "tree", None) or getattr(a, "head", None)  # prove names its trees --base and --head
    a.target_given = a.target is not None  # rules covers every target unless one is named
    if a.target_given and a.target not in TARGETS:
        raise SystemExit(f"FAIL unknown target {a.target!r}; the known targets are {', '.join(TARGETS)}")
    a.t = TARGETS[a.target] if a.target_given else (
        TARGETS.of_tree(Path(tree) if tree else Path.cwd())[0] or TARGETS[DEFAULT_TARGET])
    if hasattr(a, "base") and a.command in ("test-budget", "copies", "style"):
        a.base = a.base or f"upstream/{a.t.code.base}"
    if getattr(a, "cmd", None) and a.cmd[:1] == ["--"]:
        a.cmd = a.cmd[1:]
    try:
        return a.func(a) or 0
    except GhError as e:
        print(f"FAIL gh: {e}", file=sys.stderr)
        return 2
    except TasksSyncError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout):  # Windows defaults to its code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
