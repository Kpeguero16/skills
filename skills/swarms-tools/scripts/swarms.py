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
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
import dataclasses
from dataclasses import dataclass
from pathlib import Path

USER = "Kpeguero16"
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
    import github
    import ledger
    import tasks_root
    import text_gate
    from gitrun import Stale, git
    TARGETS = target.load()
except ImportError as e:
    raise SystemExit(f"FAIL swarms.py can't import target.py, council.py, github.py, text_gate.py, gitrun.py, tasks_root.py or "
                     f"ledger.py from {SCRIPT_DIR} ({e}); "
                     "it reads swarms/profiles/ of the skills clone. Install the skills as links to the clone, not copies.")
except target.ProfileError as e:
    raise SystemExit(f"FAIL {e}")
import models  # noqa: E402
from github import GhError  # noqa: E402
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


def venv_python(t: Target) -> Path:
    venv = t.code.clone() / ".venv"
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


# ---------------------------------------------------------------- gh


# Every command reaches GitHub through github.py, as the `hub` main() passes down, and judges its named values.
# Nothing here starts gh. The one record that stays gh's is hub.view()'s, which prs-today and checkout write to
# the standup's facts files as it is.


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


def discord_messages(groups: dict[str, list[github.PR]], limit: float = DISCORD_LIMIT) -> list[str]:
    """The list as messages under the limit, split at line breaks. A section that goes on in the next
    message repeats its heading there. A repo with no PRs gets no heading."""
    messages: list[str] = []
    lines: list[str] = []
    for repo, prs in groups.items():
        side = TARGETS.owning(repo)[1]
        heading = f"**{side.label if side else repo}**"
        for i, pr in enumerate(sorted(prs, key=lambda p: p.created)):
            item = f"- {discord_escape(pr.title)} - <{pr.url}>"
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

def report_repos() -> list[str]:
    """Every target's code and docs repo, the default target first: the standup's and the Discord list's repos."""
    return [side.repo for n in target_names() for side in TARGETS[n].repos]


def target_names() -> list[str]:
    """Every target's name, the default target first."""
    return [DEFAULT_TARGET] + [n for n in TARGETS if n != DEFAULT_TARGET]


def prs_on_day(hub: github.GitHub, day: dt.date, repos: list[str] | None = None) -> dict[str, list[github.PR]]:
    """My PRs created on day, per repo: every target's repo that report_repos names, unless repos says."""
    start, end = day_range(day)
    return {repo: hub.search(author="@me", repo=repo, created=f"{start}..{end}")
            for repo in (report_repos() if repos is None else repos)}


def noise_checks(repo: str) -> frozenset[str]:
    """Checks that fail on every PR in a target's repo without starting a step; they never block readiness."""
    side = TARGETS.owning(repo)[1]
    return side.noise_checks if side else frozenset()


def check_results(checks, repo: str) -> list[dict]:
    """A PR's checks as name/result pairs: pass, fail, pending, skip or noise."""
    results: dict[str, str] = {}
    for check in checks:
        result = "noise" if check.name in noise_checks(repo) else check.outcome
        # A rerun shows up twice; any pass among them wins over an older failure.
        if results.get(check.name) != "pass":
            results[check.name] = result
    return [{"name": n, "result": r} for n, r in sorted(results.items())]


RAN_CLEAN = ("success", "neutral", "skipped")  # a check run's conclusions that aren't a failure


def default_branch_checks(hub: github.GitHub, repo: str) -> dict[str, str]:
    """Check results on the default branch: the newest result per check name over the last 10 commits. What was
    read before GitHub refused a call is kept."""
    seen: dict[str, str] = {}
    try:
        side = TARGETS.owning(repo)[1]
        for c in hub.commits(repo, side.base if side else "main"):
            for run in hub.check_runs(repo, c.sha):
                if run.status == "completed" and run.name not in seen:
                    seen[run.name] = "pass" if run.conclusion in RAN_CLEAN else "fail"
    except GhError as e:
        seen["__error__"] = str(e)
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
    for line in git(where, "grep", "-E", pattern, ref, "--", t.code.source, check=False).stdout.splitlines():
        path, _, text = line[len(ref) + 1:].partition(":")
        m = DEF_CHANGE.match("+" + text)
        if m and path.endswith(".py"):
            out[m.group(3)].add(path)
    return out


def defs_in_open_prs(hub: github.GitHub, t: Target, skip: int | None = None) -> dict[int, dict[str, set[str]]]:
    """The functions each of my open PRs in the target's code repo adds, as name -> files."""
    repo = t.code.repo
    numbers = [p.number for p in hub.prs(repo, author=USER, state="open", limit=100) if p.number != skip]
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        diffs = list(pool.map(lambda n: hub.diff(repo, n), numbers))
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


def copies_for(hub: github.GitHub, t: Target, diff: str, where: Path, ref: str, allow: set[str],
               skip: int | None = None, fetch: tuple[str, str] | None = None) -> list[str]:
    added = {name: entry for name, entry in added_defs(t, diff).items() if name not in allow}
    if not added:
        return []
    if fetch:
        git(where, "fetch", "--quiet", *fetch)
    return copy_findings(added, defs_on_base(t, where, ref, sorted(added)), defs_in_open_prs(hub, t, skip))


def worth_comparing(removed: dict[str, list[str]]) -> bool:
    """Whether a PR removes enough lines, in few enough files, for their absence from the base to mean anything."""
    return sum(len(v) for v in removed.values()) >= 3 and len(removed) <= 10


def gone_from_base(removed: dict[str, list[str]], texts: dict[str, str | None], base: str) -> str | None:
    """A reason when none of the lines a PR removes are still on the base branch. `texts` is each file it
    removes from as the base has it, None for a file the base doesn't have."""
    if not worth_comparing(removed):
        return None
    still = 0
    for path, lines in removed.items():
        text = texts.get(path)
        if text is None:
            continue
        have = {line.strip() for line in text.splitlines()}
        still += sum(1 for line in lines if line in have)
    if still == 0:
        return f"{base} no longer has any of the {sum(len(v) for v in removed.values())} lines this PR removes"
    return None


def superseded(hub: github.GitHub, repo: str, number: int, base: str) -> str | None:
    """Return a reason when none of the lines the PR removes are still on the base branch."""
    removed = removed_lines_by_file(hub.diff(repo, number))
    texts = {path: hub.file(repo, path, base) for path in removed} if worth_comparing(removed) else {}
    return gone_from_base(removed, texts, base)


# A PR's status is two halves, like the publish check: status_facts reads GitHub and the clock, and status_row
# turns what it found into the row the status file holds and reads nothing.


@dataclass(frozen=True)
class StatusFacts:
    """What GitHub holds about one open PR, fetched once.

    `seen` is the PR with where it stands and its activity. `inline` is the comments on lines of its
    diff, `compared` its head against its base and `since` what the base gained after the branch point, None
    when it gained nothing. `base_checks` is default_branch_checks' answer, None when no counted check fails.
    `waits` is each code PR a docs PR's body names, by number, without the numbers that are issues. `gone` is
    superseded's answer, None too when the PR removes too little to ask.
    """

    url: str
    seen: github.Activity
    now: dt.datetime
    inline: tuple[github.Comment, ...] | Failed = ()
    compared: github.Comparison | Failed = github.Comparison()
    since: github.Comparison | Failed | None = None
    base_checks: dict[str, str] | None = None
    waits: tuple[tuple[str, github.PR | Failed], ...] = ()
    gone: str | Failed | None = None


def url_repo(url: str) -> str:
    return "/".join(url.split("/")[3:5])


def counted_checks(owner: Target | None, checks: list[dict], result: str) -> list[str]:
    """The names of the checks with a result. A target whose profile says ci "none" has no CI that runs, so its
    checks count neither for nor against a PR."""
    return [c["name"] for c in checks if c["result"] == result and (not owner or owner.ci != "none")]


def code_prs_named(owner: Target, body: str) -> list[str]:
    """The numbers a docs PR's body names in the target's code repo, by link or in short form, lowest first."""
    code_repo = owner.code.repo
    nums = set(re.findall(rf"github\.com/{re.escape(code_repo)}/pull/(\d+)", body))
    nums |= set(re.findall(rf"\b{re.escape(code_repo)}#(\d+)", body))  # "Merge after kyegomez/swarms#3124"
    return sorted(nums, key=int)


def status_facts(hub: github.GitHub, url: str, base_checks=None) -> StatusFacts:
    """Fetch one open PR's facts. `base_checks` answers default_branch_checks for a repo; a status run gives one
    that asks GitHub once per repo."""
    seen = hub.activity(url)
    repo = url_repo(url)
    owner, side = TARGETS.owning(repo)
    n, base = seen.pr.number, seen.pr.base
    inline = fetched(hub.review_comments, repo, n)
    on_base = None
    if side and counted_checks(owner, check_results(seen.checks, repo), "fail"):
        on_base = base_checks(repo) if base_checks else default_branch_checks(hub, repo)
    compared = fetched(hub.compare, repo, base, seen.pr.sha)
    since = None
    if not isinstance(compared, Failed) and compared.behind:
        since = fetched(hub.compare, repo, compared.merge_base, base)
    waits = []
    if owner and side is owner.docs:  # a docs PR waits for the code PR it documents
        for num in code_prs_named(owner, seen.pr.body):
            try:
                waits.append((num, hub.pr(owner.code.repo, num)))
            except GhError as e:
                if "Could not resolve to a PullRequest" in str(e):
                    continue  # an issue, such as the one the framework PR closes; nothing waits on it
                waits.append((num, Failed(str(e))))
    gone = fetched(superseded, hub, repo, n, base) if seen.pr.deletions >= 3 and side else None
    return StatusFacts(url, seen, now_utc(), inline, compared, since, on_base, tuple(waits), gone)


def status_row(f: StatusFacts) -> dict:
    """Judge the facts: everything the status skill needs about one open PR, plus mechanical signals and a
    verdict hint. It reads nothing."""
    seen, p = f.seen, f.seen.pr
    repo = url_repo(f.url)
    me = USER.lower()
    owner, side = TARGETS.owning(repo)
    review_row = lambda r: {"author": {"login": r.author}, "state": r.state, "submittedAt": r.at, "body": r.body}
    # The row is the status file's format. Its first keys are named and ordered as gh pr view printed them
    # when the row was gh's own record, and the skills read them by those names.
    pr = {
        "additions": p.additions, "author": {"login": p.author}, "baseRefName": p.base,
        "changedFiles": seen.changed_files, "closedAt": p.closed or None, "createdAt": p.created,
        "deletions": p.deletions, "headRefName": p.branch, "headRefOid": p.sha,
        "headRepositoryOwner": {"login": p.head_owner}, "isDraft": p.draft, "labels": [{"name": name} for name in p.labels],
        "latestReviews": [review_row(r) for r in seen.latest_reviews], "mergeStateStatus": seen.merge_state,
        "mergeable": seen.mergeable, "mergedAt": p.merged or None, "number": p.number,
        "reviewDecision": seen.review_decision, "reviewRequests": [{"login": who} for who in seen.review_requests],
        "state": p.state, "title": p.title, "updatedAt": p.updated, "url": p.url,
    }
    pr["repo"], pr["target"] = repo, owner.name if owner else ""
    pr["checks"] = check_results(seen.checks, repo)
    signals: list[str] = []
    hint = "wait"

    failing = counted_checks(owner, pr["checks"], "fail")
    pending = counted_checks(owner, pr["checks"], "pending")
    pr_caused, also_on_base = [], []
    if failing and side:
        for name in failing:
            (also_on_base if (f.base_checks or {}).get(name) == "fail" else pr_caused).append(name)
    else:
        pr_caused = failing
    pr["ci"] = {"failing_pr_caused": pr_caused, "failing_also_on_base": also_on_base, "pending": pending}

    # Activity: who said what, and whether the last word belongs to someone other than me.
    events = [("comment", c.author, c.at, c.body) for c in seen.comments]
    events += [(f"review {r.state.lower()}", r.author, r.at, r.body) for r in seen.reviews]
    if isinstance(f.inline, Failed):
        signals.append(f"inline comments unread: {f.inline.error}")
    else:
        events += [("inline comment", c.author, c.at, c.body) for c in f.inline]
    events += [("commit", c.author, c.at, c.headline) for c in seen.commits]
    events = [e for e in events if e[2]]
    events.sort(key=lambda e: e[2])
    cutoff = f.now - dt.timedelta(hours=24)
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
    last = parse_ts(humans[-1][2]) if humans else parse_ts(p.updated)
    pr["age_days"] = round((f.now - parse_ts(p.created)).total_seconds() / 86400, 1)
    pr["idle_days"] = round((f.now - last).total_seconds() / 86400, 1)
    ai_label = owner.ai_label if owner else ""  # empty when the repo has no AI label
    pr["has_ai_label"] = ai_label in p.labels if ai_label else None

    # Drift: commits on the base since the branch point that touch this PR's files.
    base = p.base
    pr["behind_by"], pr["base_touched_files"] = None, []
    for cmp in (f.compared, f.since):
        if isinstance(cmp, Failed):
            signals.append(f"compare failed: {cmp.error}")
    if not isinstance(f.compared, Failed):
        pr["behind_by"] = f.compared.behind
        if f.since and not isinstance(f.since, Failed):
            pr["base_touched_files"] = sorted(set(f.compared.files) & set(f.since.files))

    # A docs PR waits for the swarms PR it documents.
    pr["waits_on"], security_fixes = [], []  # code PRs it waits on; those that are security fixes get no docs PR
    code_repo = owner.code.repo if owner else None
    for num, code_pr in f.waits:
        state = "UNKNOWN"
        if not isinstance(code_pr, Failed):
            state = code_pr.state
            if owner.security_docs and marks_security(code_pr.title, list(code_pr.labels)):
                security_fixes.append(f"{code_repo}#{num}")
        pr["waits_on"].append({"pr": f"{code_repo}#{num}", "state": state})

    if owner and side is owner.code and owner.docs_linked:  # the target's rule asks a Docs: line of every PR
        said = docs_line(p.body)
        security = marks_security(p.title, list(p.labels))
        if security and owner.security_docs and not says_security_docs(owner, said):
            signals.append(f"security fix, which gets no docs PR, but its Docs: line says "
                           f"{'nothing' if said is None else repr(said[:100])} instead of '{owner.security_docs}'")
        elif not security and says_security_docs(owner, said):
            signals.append(f"Docs: {said}, but neither its title nor its labels mark it a security fix")
        else:
            signals.append("no Docs: line, which the target's rule asks of every PR" if said is None else f"Docs: {said[:100]}")

    gone = None
    if isinstance(f.gone, Failed):
        signals.append(f"superseded check failed: {f.gone.error}")
    else:
        gone = f.gone

    conflicting = seen.mergeable == "CONFLICTING" or seen.merge_state == "DIRTY"
    if gone:
        hint, signals = "close", signals + [f"superseded: {gone}"]
    elif security_fixes:
        hint, signals = "close", signals + [f"documents a security fix, which gets no docs PR: {', '.join(security_fixes)}"]
    elif pr["waits_on"] and all(w["state"] == "CLOSED" for w in pr["waits_on"]):  # it documents code that never ships
        hint, signals = "close", signals + [f"closed without merging: {', '.join(w['pr'] for w in pr['waits_on'])}"]
    elif conflicting:
        hint, signals = "rebase", signals + ["conflicts with the base branch"]
    elif seen.review_decision == "CHANGES_REQUESTED" or pr["unanswered"]:
        hint = "rework"
        if seen.review_decision == "CHANGES_REQUESTED":
            signals.append("changes requested")
        for u in pr["unanswered"]:
            signals.append(f"unanswered {u['kind']} by {u['who']} at {u['at']}")
    elif pr_caused:
        hint, signals = "rework", signals + [f"failing here but not on {base}: {', '.join(pr_caused)}"]
    elif [w for w in pr["waits_on"] if w["state"] == "OPEN"]:
        hint, signals = "wait", signals + [f"waits on {', '.join(w['pr'] for w in pr['waits_on'])}"]
    elif pending:
        hint, signals = "wait", signals + [f"checks pending: {', '.join(pending)}"]
    elif pr["idle_days"] >= 3 and not p.draft:
        hint, signals = "nudge", signals + [f"no human activity for {pr['idle_days']} days"]
    if pr["base_touched_files"]:
        # Master moves daily, so this alone isn't a rebase; GitHub's mergeable state decides that.
        signals.append(f"{base} changed {', '.join(pr['base_touched_files'])} since the branch point")
    if owner and side is owner.code and pr["has_ai_label"] is False:
        signals.append(f"missing the {ai_label} label")
    pr["ready"] = (
        not p.draft and seen.mergeable == "MERGEABLE"
        and seen.merge_state not in ("BLOCKED", "DIRTY")
        and seen.review_decision not in ("CHANGES_REQUESTED", "REVIEW_REQUIRED")
        and not pending and not pr_caused and not pr["unanswered"] and not gone
        and not any(w["state"] != "MERGED" for w in pr["waits_on"])
    )
    pr["hint"], pr["signals"] = hint, signals
    return pr


def pr_facts(hub: github.GitHub, url: str, base_checks=None) -> dict:
    """Everything the status skill needs about one open PR: its facts fetched, then judged."""
    return status_row(status_facts(hub, url, base_checks))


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


def collect_status(hub: github.GitHub, workers: int = 4) -> dict:
    errors: list[str] = []
    try:
        mine = hub.search(author="@me", state="open")
    except GhError as e:
        return {"errors": [f"listing your open PRs failed, so this report is empty: {e}"], "prs": []}
    try:
        theirs = [p for p in hub.search(owner=USER, state="open") if p.url not in {m.url for m in mine}]
    except GhError as e:
        theirs, errors = [], errors + [f"listing others' PRs on your repos failed: {e}"]
    since = (now_utc() - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        merged = hub.search(author="@me", merged=f">={since}")
    except GhError as e:
        merged, errors = [], errors + [f"listing merged PRs failed: {e}"]
    week = (dt.date.today() - dt.timedelta(days=MIX_DAYS)).isoformat()
    try:
        mix = code_mix(p.repo for p in hub.search(author="@me", created=f">={week}"))
    except GhError as e:
        mix, errors = None, errors + [f"listing this week's PRs for the mix failed: {e}"]
    urls = [(p.url, "mine") for p in mine] + [(p.url, "theirs") for p in theirs]
    on_base: dict[str, dict[str, str]] = {}  # the default branch's checks, read once per repo by whichever PR asks first

    def base_checks(repo: str) -> dict[str, str]:
        if repo not in on_base:
            on_base[repo] = default_branch_checks(hub, repo)
        return on_base[repo]

    prs = []
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(pr_facts, hub, url, base_checks): (url, whose) for url, whose in urls}
        for fut in cf.as_completed(futures):
            url, whose = futures[fut]
            try:
                facts = fut.result()
                facts["whose"] = whose
                prs.append(facts)
            except GhError as e:
                errors.append(f"{url}: {e}")
        # GitHub works out mergeability only once asked, so after a merge on the base the first answer is UNKNOWN.
        again = {pool.submit(pr_facts, hub, p["url"], base_checks): i for i, p in enumerate(prs)
                 if p.get("mergeable") == "UNKNOWN"}
        for fut, i in again.items():
            try:
                prs[i] = {**fut.result(), "whose": prs[i]["whose"]}
            except GhError as e:
                errors.append(f"{prs[i]['url']}: {e}")
    unknown = [f"{p['repo']}#{p['number']}" for p in prs if p.get("mergeable") == "UNKNOWN"]
    if unknown:
        errors.append(f"GitHub hasn't worked out whether these conflict: {', '.join(unknown)}")
    prs.sort(key=lambda p: (p["whose"], p["repo"], p["number"]))
    return {
        "generated": local(now_utc()),
        "counts": {"open": len(prs), "repos": len({p["repo"] for p in prs})},
        "mix": mix,
        "merged_24h": [{"pr": f"{p.repo}#{p.number}", "title": p.title, "url": p.url} for p in merged],
        "errors": errors,
        "prs": prs,
    }


# ---------------------------------------------------------------- text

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


# ---------------------------------------------------------------- what the ledger's sync reads from GitHub


def maintainer_words(maintainer: str, said: github.Activity) -> str:
    """The last thing the maintainer wrote on a PR, in a comment or a review, as the ledger's reason. It reads
    nothing."""
    words = [(c.at, c.body) for c in said.comments if c.author == maintainer]
    words += [(r.at, r.body) for r in said.reviews if r.author == maintainer]
    words = [w for w in words if w[1].strip()]
    return clean_cell(sorted(words)[-1][1])[:300] if words else ""


# Kye reverts with GitHub's Revert button, which opens a PR whose body is "Reverts <repo>#N".
REVERTS = re.compile(r"\bReverts (?:[\w.-]+/[\w.-]+)?#(\d+)")


def undone_later(t: Target, mine: list[github.PR], merged: list[github.Merged], diffs_of) -> dict[int, str]:
    """What became of my merged PRs: {number: "reverted by #N" or "changed by fix #N"}.

    merged is every PR merged in the repo since the oldest of mine, with its author and files, and
    diffs_of maps PR numbers to their diffs. A later
    [FIX] counts when someone else wrote it, it merged within ledger.FOLLOW_UP_DAYS, and it removes a line mine
    added outside tests and examples. Over two weeks of merges that rule paired 7 PRs, 3 of them a real
    rework, so the result is a lead to read. Counting lines put back, or my own later fixes, added only
    coincidences.
    """
    tests, examples = t.code.tests, t.code.examples
    out: dict[int, str] = {}
    for m in merged:
        revert = REVERTS.search(m.pr.body)
        if revert and m.pr.title.startswith("Revert"):
            out[int(revert.group(1))] = f"reverted by #{m.pr.number}"
    files = {m.pr.number: {f for f in m.files if not f.startswith((f"{tests}/", f"{examples}/"))} for m in merged}
    fix_types = {kind for kind, labels in t.title_types.items() if "bug" in labels}  # FIX on the framework, BUGF on the API
    fixes = sorted((m.pr for m in merged if pr_type(m.pr.title) in fix_types and m.pr.author != USER),
                   key=lambda p: p.merged)
    pairs = []
    for pr in mine:
        number, start = pr.number, parse_ts(pr.merged)
        for fix in fixes:
            shared = files.get(number, set()) & files[fix.number]
            gap = parse_ts(fix.merged) - start
            if number not in out and shared and dt.timedelta(0) < gap <= dt.timedelta(days=ledger.FOLLOW_UP_DAYS):
                pairs.append((number, fix.number, shared))
    diffs = diffs_of(sorted({n for mine_n, fix_n, _ in pairs for n in (mine_n, fix_n)}))
    for number, fix, shared in pairs:  # fixes are in merge order, so the first match is the earliest
        added, removed = changed_lines(diffs[number], "+"), changed_lines(diffs[fix], "-")
        if number not in out and any(set(added.get(f, [])) & set(removed.get(f, [])) for f in shared):
            out[number] = f"changed by fix #{fix}"
    return out


def outcome(seen: github.Activity, later: str, said) -> ledger.Outcome:
    """One PR of mine as the ledger's sync takes it. `said` is asked for the maintainer's last words only when
    the ledger wants them. It reads nothing itself."""
    p = seen.pr
    return ledger.Outcome(
        number=p.number, title=p.title, kind=pr_type(p.title), body=p.body,
        state={"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}[p.state],
        opened=parse_ts(p.created), merged=parse_ts(p.merged), closed=parse_ts(p.closed),
        lines=p.additions + p.deletions, changes_requested=seen.review_decision == "CHANGES_REQUESTED",
        later=later, said=said)


def pr_outcomes(hub: github.GitHub, t: Target, repo: str, follow_from: dt.date) -> list[ledger.Outcome]:
    """What GitHub holds for each PR of mine in one of a target's repos, as the ledger's sync takes it."""
    prs = hub.authored(repo, USER)
    # Every sync asks: a revert that merged this fortnight can undo a PR of any age.
    merged = hub.merged_since(repo, follow_from.isoformat())
    mine = [a.pr for a in prs if a.pr.merged and parse_ts(a.pr.merged).astimezone().date() >= follow_from]

    def diffs_of(numbers: list[int]) -> dict[int, str]:
        with cf.ThreadPoolExecutor(max_workers=4) as pool:
            return dict(zip(numbers, pool.map(lambda n: hub.diff(repo, n), numbers)))

    later = undone_later(t, mine, merged, diffs_of)
    return [outcome(a, later.get(a.pr.number) or "",
                    lambda n=a.pr.number: maintainer_words(t.maintainer, hub.said(repo, n))) for a in prs]


def first_taker(opened: str, prs: list[github.PR]) -> ledger.Taken | None:
    """Someone else's first PR among those that close an issue opened at `opened`. None when no PR closes it or
    one of mine does. It reads nothing."""
    if not prs or any(p.author == USER for p in prs):
        return None
    first = min(prs, key=lambda p: p.created)
    hours = (parse_ts(first.created) - parse_ts(opened)).total_seconds() / 3600
    return ledger.Taken(by=first.author or "ghost", number=first.number, hours=hours)  # GitHub's name for a deleted account


def issue_taker(hub: github.GitHub, t: Target, number: int) -> ledger.Taken | None:
    """Someone else's first PR that closes an issue of t's code repo. None when no PR closes it, when one of
    mine does, or when GitHub can't be read."""
    try:
        seen = hub.closers(t.code.repo, number)
        prs = [hub.pr(url) for url in seen.prs]
    except GhError:
        return None
    return first_taker(seen.opened, prs)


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


def merged_prs(hub: github.GitHub, repo: str, days: int) -> list[github.Merged]:
    """Every PR merged into the repo in the last N days, anyone's, newest first, with its files."""
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    return sorted(hub.merged_since(repo, since), key=lambda m: m.pr.merged, reverse=True)


# ---------------------------------------------------------------- competition


def rival_rows(found: dict[str, list[github.PR]], diffs: dict[int, str | Failed], removed: str | None,
               allow: set[int]) -> list[dict]:
    """One row per PR that a search for one of the terms found, newest first, with the terms that found it.
    With `removed`, a pattern, each row says whether its diff removes a line that matches: None, with the
    error, for a diff that couldn't be read. It reads nothing."""
    seen: dict[int, dict] = {}
    for term, prs in found.items():
        for p in prs:
            if p.number in allow:
                continue
            entry = seen.setdefault(p.number, {
                "number": p.number, "title": p.title, "state": p.state, "author": p.author, "additions": p.additions,
                "deletions": p.deletions, "url": p.url, "updatedAt": p.updated, "createdAt": p.created, "terms": []})
            entry["terms"].append(term)
    if removed:
        pattern = re.compile(removed)
        for entry in seen.values():
            diff = diffs[entry["number"]]
            if isinstance(diff, Failed):
                entry["removes_same"] = None
                entry["error"] = diff.error
            else:
                entry["removes_same"] = any(
                    line.startswith("-") and not line.startswith("---") and pattern.search(line)
                    for line in diff.splitlines()
                )
    return sorted(seen.values(), key=lambda e: -e["number"])


def competition(hub: github.GitHub, repo: str, terms: list[str], removed: str | None, allow: set[int]) -> list[dict]:
    """Fetch what rival_rows judges: the PRs each term finds, and their diffs when a pattern is given."""
    found = {term: hub.prs(repo, state="all", search=term, limit=50) for term in terms}
    numbers = dict.fromkeys(p.number for prs in found.values() for p in prs if p.number not in allow)
    diffs = {n: fetched(hub.diff, repo, n) for n in numbers} if removed else {}
    return rival_rows(found, diffs, removed, allow)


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


def lock_drift(t: Target, tree: Path, python: Path) -> str:
    """A WARN line when python's venv has other versions than the API tree's uv.lock, or an empty string. It changes nothing."""
    python = python.absolute()  # uv runs in the tree; resolve() would follow the venv's link to the base python
    venv = python.parent.parent
    if t.proof != "api-tests" or not (tree / "uv.lock").is_file() or not (venv / "pyvenv.cfg").is_file():
        return ""
    uv = shutil.which("uv")
    if not uv:
        return f"WARN uv isn't installed, so {venv} wasn't compared with the tree's uv.lock"
    # --inexact ignores packages uv.lock doesn't have, as `uv run` does.
    p = subprocess.run([uv, "sync", "--frozen", "--check", "--inexact", "--offline", "--no-python-downloads", "--python", str(python)],
                       cwd=tree, env={**pinned_env(t, tree), "UV_PROJECT_ENVIRONMENT": str(venv)},
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode == 0:
        return ""
    have, want = (dict(re.findall(rf"^ {re.escape(sign)} (\S+)==(\S+)", p.stderr, re.M)) for sign in "-+")
    drift = ", ".join(f"{name} {have.get(name, 'missing')} (uv.lock {version})" for name, version in want.items())
    return (f"WARN {venv} isn't at the tree's uv.lock: {drift}. verify-swarms says how to sync it" if drift
            else f"WARN could not compare {venv} with the tree's uv.lock: {p.stderr.strip()[-300:]}")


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
    drift = lock_drift(t, tree, python)
    if drift:
        print(drift, flush=True)
    full = resolve_command(cmd, python)
    p = subprocess.run(full, cwd=tree, env=pinned_env(t, tree), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    output = p.stdout + p.stderr
    if log:
        note = f"# {drift}\n" if drift else ""
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(f"$ {' '.join(full)}\n# cwd {tree}\n# {package} from {origin}\n{note}{output}\n# exit {p.returncode}\n", encoding="utf-8")
    sys.stdout.write(output[-6000:])
    print(f"exit {p.returncode}")
    return p.returncode


# ---------------------------------------------------------------- git (worktrees only, never the main checkout)

# The one exception is prune, which deletes merged branches, linked worktrees and stale tracking refs in the main
# clones. Every git call goes through git() in gitrun.py.


def remote_for(clone: Path, repo: str) -> str | None:
    """The clone's remote whose URL names `repo`, or None."""
    return next((name for name, url in target.remotes(clone) if target.repo_of(url) == repo.lower()), None)


def upstream_remote(clone: Path, repo: str) -> str:
    """The name of the clone's remote for `repo` itself, not a fork of it."""
    if name := remote_for(clone, repo):
        return name
    raise SystemExit(f"FAIL no remote for {repo} in {clone}. Add it: git remote add upstream https://github.com/{repo}.git, "
                     "then git fetch upstream")


def checkout(hub: github.GitHub, run: Path, items: list[tuple[str, str]], base_too: bool = True) -> list[dict]:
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
                    facts[ref] = hub.view(repo, n)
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
                    mb = git(wt, "merge-base", "HEAD", on).stdout.strip()
                    if mb == head:  # merged: the base is the branch as it was before the merge commit
                        merges = git(wt, "rev-list", "--ancestry-path", "--merges", "--reverse",
                                     f"HEAD..{on}").stdout.split()
                        mb = git(wt, "merge-base", "HEAD", f"{merges[0]}^1").stdout.strip() if merges else mb
                    bwt = run / f"base-{short}-{n}"
                    git(clone, "worktree", "add", "--detach", "--quiet", bwt, mb)
                    entry.update(base=str(bwt), base_sha=mb)
            else:
                wt = run / f"wt-{short}-{re.sub(r'[^A-Za-z0-9._-]', '-', ref)}"
                start = ref if re.fullmatch(r"[0-9a-f]{7,40}", ref) else f"{remote}/{ref}"
                git(clone, "worktree", "add", "--detach", "--quiet", wt, start)
                entry = {"repo": repo, "ref": ref, "head": str(wt), "head_sha": git(wt, "rev-parse", "HEAD").stdout.strip()}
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
        listing = git(clone, "worktree", "list", "--porcelain", check=False).stdout
        for line in listing.splitlines():
            if line.startswith("worktree "):
                path = Path(line[9:]).resolve()
                if path == run or run in path.parents:
                    out = git(clone, "worktree", "remove", "--force", path, check=False)
                    (removed if out.returncode == 0 else problems).append(str(path))
    tried = {Path(p) for p in removed + problems}
    for path in (p for p in foreign_worktrees(run) if p not in tried):  # from a repo that isn't a target's
        common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False).stdout.strip()
        out = git(None, "--git-dir", common, "worktree", "remove", "--force", path, check=False) if common else None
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
            for line in git(clone, "worktree", "list", "--porcelain", check=False).stdout.splitlines():
                if line.startswith("worktree ") and (run == Path(line[9:]).resolve() or run in Path(line[9:]).resolve().parents):
                    problems.append(f"still listed: {line[9:]}")
    if run.exists():
        problems.append(f"{run} still exists")
    return problems or [f"removed {len(removed)} worktrees and {run}"]


# ---------------------------------------------------------------- prune

# prune plans which merged branches and worktrees go, on the forks and on this machine. PRs are squash-merged on
# the targets, so it decides by PR head SHAs, never by `git branch --merged`. The classifiers take facts (a
# RepoFacts from GitHub, a clone on disk) and return rows; cmd_prune gathers the facts and prints the rows.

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


@dataclass(frozen=True)
class RepoFacts:
    """What GitHub says of one repo prune covers: my PRs in every state, everyone's open PRs, the fork's
    branches with the SHA each is at, the upstream repo's when F2 applies, and the fork's default branch."""

    mine: tuple[github.PR, ...] = ()
    open: tuple[github.PR, ...] = ()
    fork_branches: dict[str, str] = dataclasses.field(default_factory=dict)
    upstream_branches: dict[str, str] = dataclasses.field(default_factory=dict)
    default: str = ""


def is_mine(p: github.PR) -> bool:
    """Whether the PR's head branch lives on my fork."""
    return p.head_owner.lower() == USER.lower()


def closed_unmerged(named: list[github.PR]) -> bool:
    """Whether a branch's PRs (all with its name) include a closed one and no merged one."""
    return any(p.state == "CLOSED" for p in named) and not any(p.state == "MERGED" for p in named)


def fork_rows(r: PruneRepo, facts: RepoFacts, protect: Protect, keep: dict[str, str] | None = None) -> list[dict]:
    """The fork's branches by the remote-branch rules. keep names branches to keep, with the reason."""
    keep = keep or {}
    mine, open_prs = facts.mine, facts.open
    out = []
    for name, tip in sorted(facts.fork_branches.items()):
        if name == facts.default:
            continue
        if any((p.branch == name and is_mine(p)) or p.base == name for p in open_prs):
            continue  # an open PR's branch is silent
        named = [p for p in mine if p.branch == name]
        merged = next((p for p in named if p.state == "MERGED" and p.sha == tip and is_mine(p)), None)
        up = facts.upstream_branches.get(name)
        rule = pr_n = None
        if merged:
            rule, pr_n = "F1", merged.number
        elif r.is_target and not named and up == tip:
            rule = "F2"
        base = dict(scope="fork", repo=r.fork, name=name, sha=tip, rule=rule, pr=pr_n)
        if rule:
            why = PROTECTED if name in protect.branches else keep.get(name)
            out.append(row("KEEP", reason=why, kind="merged-kept", **base) if why else row("DELETE", **base))
            continue
        base.update(rule=None, pr=None)
        landed = [p for p in named if p.state == "MERGED"]
        if closed_unmerged(named):
            out.append(row("REPORT", kind="closed-unmerged", **base))
        elif elsewhere := next((p for p in landed if p.sha == tip), None):  # same tip, not my fork
            out.append(row("REPORT", kind="merged-kept", reason=f"#{elsewhere.number} merged from "
                                                                f"{elsewhere.head_owner}:{name}, not this fork", **base))
        elif landed:
            last = max(landed, key=lambda p: p.number)
            out.append(row("REPORT", kind="merged-kept", reason=f"the tip moved after #{last.number} merged", **base))
        else:
            moved = f"upstream {name} is at {up[:8]}" if r.is_target and up and up != tip else None
            out.append(row("REPORT", kind="no-pr", reason=moved, **base))
    return out


def repo_facts(hub: github.GitHub, r: PruneRepo, fork_pass: bool) -> RepoFacts:
    """My PRs, open PRs, the fork's branches and, for the fork pass, its default branch and (on a target) the
    upstream branches. Raises GhError when a query fails or a PR list comes back as long as its limit, so a
    cut-off list never passes for a whole one."""
    mine, open_prs = hub.every_pr(r.repo, author=USER, state="all"), hub.every_pr(r.repo, state="open")
    fork_branches, upstream_branches, default = hub.branches(r.fork), {}, r.base
    if fork_pass:
        default = hub.default_branch(r.fork) or r.base
        if r.is_target:
            upstream_branches = hub.branches(r.repo)
    return RepoFacts(tuple(mine), tuple(open_prs), fork_branches, upstream_branches, default)


def plan_repo(hub: github.GitHub, r: PruneRepo, protect: Protect, fork_pass: bool, local_pass: bool, days: int,
              here: Path, mains: tuple, apply: bool = False) -> collections.abc.Iterator[dict]:
    """One repo's rows, each yielded as soon as it's decided, or with apply as soon as it's carried out. The fork
    comes first, and its branches that go leave the fork's list before the local pass, so their tracking refs go
    in the same run. A failed gh query decides nothing in the repo: one WARN row."""
    has_clone = (r.clone / ".git").exists()
    no_clone = row("INFO", repo=r.repo, reason=f"no clone at {r.clone}, local steps skipped")
    if not fork_pass and not has_clone:
        yield no_clone
        return
    try:
        facts = repo_facts(hub, r, fork_pass)
    except GhError as e:
        yield row("WARN", repo=r.repo, reason=f"{SKIPPED}: {e}")
        return
    if apply and local_pass and has_clone:
        yield from prune_worktree_entries(r, protect)
    act = lambda x: apply_row(hub, r, x, days) if apply and x["action"] == "DELETE" else [x]
    if fork_pass:
        keep = {}
        if not r.is_target and has_clone:  # the branch the skills clone works on stays
            current = git(r.clone, "symbolic-ref", "--quiet", "--short", "HEAD", check=False).stdout.strip()
            keep = {current: f"checked out in {r.clone}"} if current else {}
        for x in (y for planned in fork_rows(r, facts, protect, keep) for y in act(planned)):
            if x["scope"] == "fork" and (x["action"] == "DELETE" or done_elsewhere(x)):
                facts.fork_branches.pop(x["name"], None)
            yield x
        if apply and r.is_target:
            try:
                hub.sync_fork(r.fork, source=r.repo, branch=r.base)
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


def worktrees(clone: Path) -> list[dict]:
    """`git worktree list --porcelain` as dicts: path, head, branch (None when detached), locked, prunable.
    The first is the main worktree."""
    out, cur = [], None
    for line in git(clone, "worktree", "list", "--porcelain", check=False).stdout.splitlines():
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
    p = git(wt, "status", "--porcelain=v1", "-z", "--ignored", check=False)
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


def local_rows(r: PruneRepo, facts: RepoFacts, protect: Protect, days: int = 3, here: Path | None = None,
               now: float | None = None, main_clones: tuple = ()) -> list[dict]:
    """The clone's branches, linked worktrees and tracking refs by the local rules. Fetches the base, and the
    head of any merged PR whose commits the clone lacks, from the upstream remote."""
    clone, base = r.clone, r.base
    remote = remote_for(clone, r.repo)
    if not remote:
        return [row("WARN", repo=r.repo, reason=f"no remote for {r.repo} in {clone}, local steps skipped")]
    p = git(clone, "fetch", "--quiet", remote, f"+refs/heads/{base}:refs/remotes/{remote}/{base}", check=False)
    if p.returncode != 0:
        return [row("WARN", repo=r.repo, reason=f"git fetch {remote} {base} failed in {clone}, local steps skipped: "
                                                f"{p.stderr.strip()[:300]}")]
    base_ref = f"refs/remotes/{remote}/{base}"
    branches = dict(line.split("\0") for line in git(
        clone, "for-each-ref", "refs/heads", "--format=%(refname:lstrip=2)%00%(objectname)",
        check=False).stdout.splitlines())
    in_base = set(git(clone, "for-each-ref", f"--merged={base_ref}", "refs/heads",
                      "--format=%(refname:lstrip=2)", check=False).stdout.splitlines())
    trees = worktrees(clone)
    mains = {same_path(m) for m in main_clones} | ({same_path(trees[0]["path"])} if trees else set())
    # A worktree whose folder is gone holds its branch until --apply prunes it, which needs a complete protect file
    # and no thread holding such a worktree.
    pruned = protect.complete and not prune_held(trees, protect)
    checked_out = {w["branch"]: w for w in trees if w["branch"] and not (w["prunable"] and pruned)}
    mine, open_prs = facts.mine, facts.open
    merged = sorted((p for p in mine if p.state == "MERGED"), key=lambda p: -p.number)
    by_oid = {p.sha: p for p in merged}
    out: list[dict] = []

    # B needs each candidate PR's head; fetch the ones the clone lacks in one go.
    wanted = {p.number: p.sha for name, tip in branches.items() if tip not in by_oid
              for p in merged if p.branch == name}
    missing = [n for n, oid in wanted.items() if git(clone, "cat-file", "-e", f"{oid}^{{commit}}", check=False).returncode]
    if missing:
        p = git(clone, "fetch", "--quiet", remote, *(f"refs/pull/{n}/head" for n in missing), check=False)
        if p.returncode != 0:
            out.append(row("WARN", repo=r.repo, reason=f"couldn't fetch the heads of {len(missing)} merged PRs in "
                                                       f"{clone}, so rule B skipped them: {p.stderr.strip()[:300]}"))

    def qualifies(name: str, tip: str) -> tuple[str, int | None] | None:
        if tip in by_oid:
            return "A", by_oid[tip].number
        for p in merged:
            if p.branch == name and git(clone, "merge-base", "--is-ancestor", tip, p.sha, check=False).returncode == 0:
                return "B", p.number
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
        same_name = [p for p in open_prs if p.branch == name]
        if same_name or any(p.sha == tip for p in open_prs):
            for p in same_name:
                if p.sha != tip:
                    out.append(row("REPORT", "branch", r.repo, name=name, sha=tip, kind="differs-from-open-pr",
                                   reason=f"#{p.number} is at {p.sha[:8]}"))
            continue
        q = qualifies(name, tip)
        w = checked_out.get(name)
        if not q:
            named = [p for p in mine if p.branch == name]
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
        elif work == [] and w["head"] and git(clone, "merge-base", "--is-ancestor", w["head"],
                                              base_ref, check=False).returncode == 0:
            free, free_size = free + 1, free_size + dir_size(w["path"])
    if free:
        out.append(row("REPORT", "worktree", r.repo, kind="commit-free", size_bytes=free_size,
                       reason=f"{free} worktrees, {free_size / 1e6:.1f} MB"))

    fork_remote = remote_for(clone, r.fork)  # the API docs clone has none
    if fork_remote:
        prefix = f"refs/remotes/{fork_remote}/"
        for line in git(clone, "for-each-ref", prefix,
                        "--format=%(refname)%00%(objectname)%00%(symref)", check=False).stdout.splitlines():
            ref, oid, symref = line.split("\0")
            b = ref[len(prefix):]
            if not symref and b not in ("HEAD", base) and b not in facts.fork_branches:  # an alias stays
                out.append(row("DELETE", "ref", r.repo, name=f"{fork_remote}/{b}", sha=oid))
    return out


# prune --apply plans each repo again from fresh facts, then carries out its DELETE rows one at a time. Each
# DELETE row comes back as what happened: DELETE (done), KEEP (the branch moved since the plan), an INFO with a
# scope (someone else deleted it first, which counts as done) or WARN (it failed; the rest goes on).


def apply_fork(hub: github.GitHub, r: PruneRepo, x: dict) -> dict:
    """Delete one fork branch, only while it is where the plan saw it (and, for F2, the upstream branch too).
    The reads and the delete are hub.drop_branch()'s; this turns how it ended into the row."""
    b = x["name"]
    done = hub.drop_branch(r.fork, b, x["sha"], source=r.repo if x["rule"] == "F2" else "")
    if done.outcome == github.DROPPED:
        return x
    if done.outcome == github.GONE:
        return dict(x, action="INFO", reason=f"{b} was already gone")
    if done.outcome == github.MOVED:
        return dict(x, action="KEEP", kind="merged-kept", reason=f"the tip moved to {done.now[:8]} after the plan")
    if done.outcome == github.SOURCE_MOVED:
        went = f"moved to {done.now[:8]}" if done.now else "is gone"
        return dict(x, action="KEEP", kind="merged-kept", reason=f"upstream {b} {went} after the plan")
    what = "read" if done.outcome == github.UNREAD else "delete"
    return row("WARN", repo=r.fork, reason=f"couldn't {what} {b}: {done.error}")


def apply_local(r: PruneRepo, x: dict, days: int = 3) -> list[dict]:
    """Delete one local branch, linked worktree (then its branch) or tracking ref, each only while it's where the
    plan saw it, and a worktree only while it holds no work. Both are checked again before each try: git()
    tries once more after a lock error, and a lock that stays is left alone. A worktree removed
    whose branch then can't go comes back as its DELETE and a WARN."""
    clone, name = r.clone, x["name"]
    keep = lambda why, **kw: dict(x, action="KEEP", kind="merged-kept", reason=why, **kw)

    def branch_unmoved():
        if git(clone, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False).stdout.strip() != x["sha"]:
            raise Stale("moved since the plan")

    def failed(what: str, p: subprocess.CompletedProcess, then: str = "") -> dict:
        return row("WARN", repo=r.repo, reason=f"{what} failed{then}: {(p.stderr or p.stdout).strip()[:300]}")

    if x["scope"] == "ref":
        # only if it hasn't moved; --no-deref deletes a symbolic ref itself, never the ref it points at
        p = git(clone, "update-ref", "--no-deref", "-d", f"refs/remotes/{name}", x["sha"], check=False)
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
            p = git(clone, "worktree", "remove", x["path"], before=still_clean, check=False)
        except Stale as e:
            return [keep(str(e))]
        if p.returncode:
            return [failed(f"git worktree remove {x['path']}", p, f", so {name} stays")]
        done = [x]
    try:
        p = git(clone, "branch", "-D", name, before=branch_unmoved, check=False)
    except Stale as e:  # after a removed worktree, the KEEP is the branch's alone
        return done + [keep(str(e), scope="branch", path=None, size_bytes=None) if done else keep(str(e))]
    return done + [failed(f"git branch -D {name}", p)] if p.returncode else [x]


def apply_row(hub: github.GitHub, r: PruneRepo, x: dict, days: int = 3) -> list[dict]:
    return [apply_fork(hub, r, x)] if x["scope"] == "fork" else apply_local(r, x, days)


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
    p = git(r.clone, "worktree", "prune", "--verbose", check=False)
    n = sum(line.startswith("Removing ") for line in (p.stdout + p.stderr).splitlines())
    if p.returncode:
        return [row("WARN", repo=r.repo, reason=f"git worktree prune failed in {r.clone}: {p.stderr.strip()[:300]}")]
    if n:
        return [row("INFO", repo=r.repo, reason=f"git worktree prune removed {n} "
                                                f"entr{'y' if n == 1 else 'ies'} whose folder was gone")]
    return []


def apply_repo(hub: github.GitHub, r: PruneRepo, protect: Protect, fork_pass: bool, local_pass: bool, days: int,
               here: Path, mains: tuple) -> collections.abc.Iterator[dict]:
    """One repo planned again and carried out. Its worktree entries are pruned once its gh queries succeed."""
    yield from plan_repo(hub, r, protect, fork_pass, local_pass, days, here, mains, apply=True)


RESTORE_NOTE = """\
# Branches, worktrees and tracking refs swarms.py prune deleted, one per line, tab separated:
# date, machine, scope, repo, name, full SHA, rule, PR.
# To restore a local branch: git branch <name> <sha> in that repo's clone (a worktree: then git worktree add).
# To restore a fork branch: Restore branch on its PR's page, or gh api repos/<fork>/git/refs -f ref=refs/heads/<name> -f sha=<sha>.
# To restore a tracking ref: git update-ref refs/remotes/<name> <sha> in that repo's clone.
"""


def record_lines(rows: list[dict]) -> list[str]:
    today = dt.date.today().isoformat()
    return ["\t".join([today, tasks_root.machine(), x["scope"], x["repo"], x["name"], x["sha"] or "", x["rule"] or "",
                       str(x["pr"] or "")]) for x in rows if x["action"] == "DELETE"]


def write_record(lines: list[str]) -> str | None:
    """Append the deletions to spring-cleaning/<date>-<machine>.txt in the tasks root. Returns a warning when
    they couldn't be written or pushed."""
    name = f"{dt.date.today().isoformat()}-{tasks_root.machine()}.txt"
    try:
        with tasks_root.write(f"prune on {tasks_root.machine()}: {len(lines)} deleted") as root:
            f = root / "spring-cleaning" / name
            f.parent.mkdir(parents=True, exist_ok=True)
            text = "" if f.exists() else RESTORE_NOTE
            with f.open("a", encoding="utf-8", newline="\n") as out:
                out.write(text + "".join(line + "\n" for line in lines))
    except (tasks_root.SyncError, OSError) as e:
        return f"the record of what was deleted wasn't written: {e} The rows follow."
    return None


# ---------------------------------------------------------------- rules watch

# swarms/rules.lock holds, per target, the commit of each repo at which Khalil last reviewed its guidance, the
# files each repo block of the profile lists under "guidance". Moving the lock is a PR to the skills repo.
RULES_LOCK = SKILLS_DIR.parent / "swarms" / "rules.lock"


def guidance_blobs(hub: github.GitHub, repo: str, ref: str, paths: list[str]) -> dict[str, tuple[str, str]]:
    """{lowercased path: (path, blob sha)} for the guidance files present at `ref`. GitHub reads template names in any case."""
    wanted = {p.lower() for p in paths}
    return {path.lower(): (path, sha) for path, sha in hub.tree(repo, ref).items() if path.lower() in wanted}


def guidance_diff(hub: github.GitHub, repo: str, paths: list[str], old: str, new: str) -> list[tuple[str, str]]:
    """(path, unified diff) for each guidance file that differs between two commits, in the profile's order."""
    if old == new:
        return []
    before, after = guidance_blobs(hub, repo, old, paths), guidance_blobs(hub, repo, new, paths)
    out = []
    for key in dict.fromkeys(p.lower() for p in paths):
        a, b = before.get(key), after.get(key)
        if (a and b and a[1] == b[1]) or not (a or b):
            continue
        old_text = (hub.file(repo, a[0], old) or "") if a else ""
        new_text = (hub.file(repo, b[0], new) or "") if b else ""
        diff = difflib.unified_diff(old_text.splitlines(), new_text.splitlines(),
                                    f"{repo}/{a[0]} @ {old[:12]}" if a else "/dev/null",
                                    f"{repo}/{b[0]} @ {new[:12]}" if b else "/dev/null", lineterm="")
        out.append(((b or a)[0], "\n".join(diff)))
    return out


def read_lock(path: Path = RULES_LOCK) -> dict[str, dict[str, str]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


# Parses the lines rules_lines prints, for publish approve. A repo that isn't in the lock ("lock none") doesn't match.
RULES_LINE = re.compile(r"^rules \S+ (\S+/\S+): lock [0-9a-f]{12} -> \S+ ([0-9a-f]{40}),", re.M)


@dataclass(frozen=True)
class Watched:
    """One repo as the rules watch found it: the commit its base branch is at, the commit the Lock holds for
    it, None when it isn't in the Lock, and each guidance file that changed between the two with its diff."""

    repo: str
    base: str
    head: str
    locked: str | None = None
    changes: tuple[tuple[str, str], ...] = ()


def rules_facts(hub: github.GitHub, name: str, lock: dict) -> list[Watched]:
    """Fetch what the rules watch reports for one target: a Watched per repo, in the profile's order."""
    found = []
    for block in TARGETS[name].repos:
        repo = block.repo
        head, locked = hub.commit_sha(repo, block.base), lock.get(name, {}).get(repo)
        changes = guidance_diff(hub, repo, list(block.guidance), locked, head) if locked else []
        found.append(Watched(repo, block.base, head, locked, tuple(changes)))
    return found


def rules_lines(name: str, found: list[Watched]) -> list[str]:
    """The `rules` lines for one target. It reads nothing."""
    lines = []
    for w in found:
        if not w.locked:
            lines.append(f"rules {name} {w.repo}: lock none -> {w.base} {w.head}, not in the lock; "
                         "review its guidance and add it to swarms/rules.lock")
            continue
        count = f"{len(w.changes)} guidance file{'s' * (len(w.changes) != 1)} changed" if w.changes else "no change"
        lines.append(f"rules {name} {w.repo}: lock {w.locked[:12]} -> {w.base} {w.head}, {count}")
        lines += [diff for _, diff in w.changes]
    return lines


def lock_waits(hub: github.GitHub, root: Path, since: dt.date) -> list[str]:
    """How long each upstream guidance change waited for review: from its commit to the commit of `root`'s
    swarms/rules.lock that moved the lock past it, for each lock move since `since`."""
    lines = []
    # First parent: a lock PR counts when it merged, and each move compares with the lock before the merge.
    for entry in git(root, "log", "--first-parent", f"--since={since}", "--reverse", "--format=%H %cI", "--",
                     "swarms/rules.lock").stdout.splitlines():
        sha, moved = entry.split()
        moved_at = dt.datetime.fromisoformat(moved.replace("Z", "+00:00"))
        before = json.loads(git(root, "show", f"{sha}^:swarms/rules.lock", check=False).stdout.strip() or "{}")
        after = json.loads(git(root, "show", f"{sha}:swarms/rules.lock").stdout.strip())
        for name, repos in after.items():
            for repo, new in repos.items():
                old = before.get(name, {}).get(repo)
                side = TARGETS.owning(repo)[1]
                if not old or old == new or not side:
                    continue
                # The commits the move added, so a change merged after `old` counts whatever its commit date.
                added = set(hub.added_commits(repo, old, new))
                for path in side.guidance:
                    for c in hub.commits(repo, new, path=path, limit=100):
                        if c.sha not in added:
                            continue
                        at = dt.datetime.fromisoformat(c.committed.replace("Z", "+00:00"))
                        lines.append(f"waited {repo} {c.sha[:12]} {path}: committed {at.date()}, lock moved "
                                     f"{moved_at.date()}, {(moved_at - at).total_seconds() / 86400:.1f} days")
    return lines


# ---------------------------------------------------------------- publish

PLACEHOLDER = re.compile(r"<(?!https?://|!--)(?:[A-Z]|model|url|link|number|date|sha|n|m|[^<>\n]*\s[^<>\n]*)>")
REF = re.compile(r"\{\{(\w+)\.(url|number)\}\}")
# Kye asked on 2026-11-20 for an issue behind every PR, so people can see what's being worked on.
# A disclosure line that names the model ends with "(<model name>, <model id>)".
MODEL_ID = re.compile(r"\([^(),]+,\s*[a-z0-9][a-z0-9._-]*\)\s*$")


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


def credits(commits) -> list[tuple[str, str, int]]:
    """Commits as the models checks read them: (sha, message, parent count)."""
    return [(c.sha, c.message, c.parents) for c in commits]


def tree_commits(tree: Path, side: Repo, ref: str) -> tuple[str, list[tuple[str, str, int]]]:
    """The base a tree's branch is compared with, and the commits `ref` has that the base doesn't."""
    base = f"{upstream_remote(tree, side.repo)}/{side.base}"
    out = []
    for entry in git(tree, "log", "--format=%H%x00%P%x00%B%x01", f"{base}..{ref}", "--").stdout.strip().split("\x01"):
        if entry.strip():
            sha, parents, message = entry.strip().split("\x00", 2)
            out.append((sha, message, len(parents.split())))
    return base, out


def pr_model_problems(t: Target, body: str | None, commits: list[tuple[str, str, int]]) -> list[str]:
    """Every refused, unnamed or left-out model in a PR's commits and body. A body of None isn't checked."""
    return models.commit_problems(commits, t.models) + (
        [f"the PR body {p}" for p in models.body_problems(body, t.disclosure, commits, t.models)] if body is not None else [])


def scan_open_models(hub: github.GitHub) -> int:
    """Check every open PR of mine on every target's repos, one request chain per repo at a time. Read-only."""
    jobs = [(t, side.repo) for t in TARGETS.values() for side in t.repos]
    with cf.ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        found = list(pool.map(lambda repo: hub.open_pr_commits(repo, USER), [repo for _, repo in jobs]))
    bad = total = 0
    for (t, _), prs in zip(jobs, found):
        for mine in prs:
            commits = credits(mine.commits)
            problems = pr_model_problems(t, mine.pr.body, commits)
            if len(commits) != mine.total:
                problems.append(f"only {len(commits)} of its {mine.total} commits were read")
            total += 1
            bad += bool(problems)
            print("".join(f"FAIL {mine.pr.url} {p}\n" for p in problems), end="")
    print(f"RESULT {bad} of {total} open PRs name a refused, unnamed or left-out model. Only credits are read, so a PR "
          "that leaves a model out of both its commits and its body passes")
    return 1 if bad else 0


def cmd_models(a):
    t = a.t
    if a.start:
        print(t.start_model)
        return 0
    if a.open:
        return scan_open_models(a.hub)
    if a.number:
        repo = t.repo_for(a.repo).repo
        pr = a.hub.pr_over_rest(repo, a.number)
        commits, body, where = credits(a.hub.pr_commits(repo, a.number)), pr.body, pr.url
    elif a.tree:
        tree = Path(a.tree).resolve()
        side = TARGETS.of_tree(tree)[1] or t.code
        base, commits = tree_commits(tree, side, a.commit)
        pr = a.hub.open_pr_from(side.repo, a.head_branch) if a.head_branch else None
        body, where = pr.body if pr else None, f"{a.commit} since {base}"
        where += f" and {pr.url}" if pr else ""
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


def body_edit_how(repo: str) -> str:
    """The way the repo's target allows a posted PR's body to be replaced: its profile's `body_edit`."""
    owner = TARGETS.owning(repo)[0]
    return owner.body_edit if owner else "gh-pr-edit"


def body_edit_command(repo: str, url: str, body_file: Path) -> str:
    """The gh command that replaces a posted PR's body from a file, for a line that says how to finish by hand."""
    if body_edit_how(repo) == github.API_PATCH:  # gh pr edit fails there
        return f"gh api -X PATCH repos/{repo}/pulls/{url.rstrip('/').split('/')[-1]} -F body=@{body_file}"
    return f"gh pr edit {url} --body-file {body_file}"


def load_manifest(task: Path, t: Target, typed: bool = False) -> tuple[dict, Target]:
    """The Text gate record's manifest and its target. The target init recorded, and Khalil approved with
    the text, wins over the command's t; a --target typed that names another fails."""
    t = recorded_target(text_gate.target_name(task), t, typed, task / text_gate.MANIFEST)
    return text_gate.load(task, t), t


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


# The publish check is two halves. The first fetches: it reads GitHub, the task folder and the clock, and keeps
# what it found as frozen facts. The second judges: it turns those facts into PASS and FAIL lines and reads
# nothing. A fetch that GitHub refused is a fact too, a Failed, so the judge still prints its line.


@dataclass(frozen=True)
class Failed:
    """A fact that couldn't be fetched: the error's text, for the line that reports it."""

    error: str


def fetched(fetch, *args, **kwargs):
    """What a fetch returns, or a Failed with the error's text when GitHub refuses it."""
    try:
        return fetch(*args, **kwargs)
    except GhError as e:
        return Failed(str(e))


def manifest_texts(task: Path, m: dict) -> dict[str, str]:
    """The text of every title and body file the manifest names, "" for one that's missing."""
    return {name: (task / name).read_text(encoding="utf-8") if (task / name).exists() else ""
            for pr in text_gate.prs(m) for name in text_gate.texts(pr)}


def docs_pr_link(t: Target, body: str, security: bool) -> str | None:
    """The docs PR a code body's `Docs:` line links by URL, which the check looks up on GitHub. None for a
    security fix, whose line is never judged as a link."""
    value = docs_line(body)
    if value is None or (security and t.security_docs):
        return None
    return value if re.fullmatch(rf"https://github\.com/{re.escape(t.docs.repo)}/pull/\d+", value, re.I) else None


def docs_facts(hub: github.GitHub, t: Target, m: dict, texts: dict[str, str]) -> dict[str, str | Failed]:
    """The state of each docs PR that a code body links by URL, under a linked docs rule."""
    states: dict[str, str | Failed] = {}
    for pr in text_gate.prs(m) if t.docs_linked else []:
        if pr["repo"] == t.code.repo:
            security = marks_security(texts[pr["title"]], pr["labels"])
            for name in text_gate.texts(pr)[1:]:
                url = docs_pr_link(t, texts[name], security)
                if url and url not in states:
                    states[url] = fetched(lambda: hub.pr(url).state)
    return states


def docs_line_checks(t: Target, m: dict, pr: dict, name: str, body: str, security: bool = False,
                     states: dict[str, str | Failed] | None = None) -> list[str]:
    """PASS and FAIL lines for a code PR body's `Docs:` line under a linked docs rule: it links a docs PR that
    publish.json holds or that exists, or says none is needed, which a public API change never gets. A security
    fix, by its title or labels, gets no docs PR, and its line says what the profile's `security_docs_line` gives.
    `states` is what docs_facts found."""
    tag, value = f"[{pr['id']}] {name}", docs_line(body)
    docs_prs = [p for p in text_gate.prs(m) if p["repo"] == t.docs.repo]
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
    if ref and any(p["id"] == ref.group(1) for p in docs_prs):
        return [f"PASS {tag} Docs: links the docs PR [{ref.group(1)}]"]
    if docs_pr_link(t, body, security):
        state = (states or {})[value]
        if isinstance(state, Failed):
            return [f"FAIL {tag} Docs: link {value} could not be read: {state.error}"]
        return [f"PASS {tag} Docs: links {value}, which is open" if state == "OPEN" else
                f"FAIL {tag} Docs: link {value} is {state.lower()}; a docs PR merges after its API PR, "
                "so a linked one is open and never closed without merging"]
    return [f"FAIL {tag} Docs: says '{value}'; write a {t.docs.repo} PR URL, `{{{{<docs PR id>.url}}}}` for a docs PR in "
            "publish.json, or `checked, no update needed`"]


def docs_lines(t: Target, m: dict, texts: dict[str, str], states: dict[str, str | Failed] | None = None) -> list[str]:
    """What a linked docs rule asks of a manifest's PRs: each code body follows the PR template and has its
    `Docs:` line, and each docs PR opens by naming the code PR it documents. `texts` is manifest_texts' and
    `states` docs_facts'."""
    if not t.docs_linked:
        return []
    lines = []
    code_ids = sorted(p["id"] for p in text_gate.prs(m) if p["repo"] == t.code.repo)
    security = any(marks_security(texts[p["title"]], p["labels"]) for p in text_gate.prs(m) if p["repo"] == t.code.repo)
    if text_gate.security(m) and t.security_docs and not security:
        lines.append(f"FAIL publish.json marks a security fix, but no {t.code.label} title or label does; give it a "
                     "`[SECURITY]` title, which takes the security label, so reviewers see why it has no docs PR")
    for pr in text_gate.prs(m):
        if pr["repo"] == t.code.repo:
            for name in text_gate.texts(pr)[1:]:
                problem = sections_problem(t, texts[name])
                lines.append(f"FAIL [{pr['id']}] {name} {problem}" if problem
                             else f"PASS [{pr['id']}] {name} follows the PR template")
                lines += docs_line_checks(t, m, pr, name, texts[name], marks_security(texts[pr["title"]], pr["labels"]), states)
        elif pr["repo"] == t.docs.repo and security and t.security_docs:
            lines.append(f"FAIL [{pr['id']}] a security fix gets no {t.docs.repo} PR, even for a status code, an error "
                         "body or a limit a client can see; take this PR out of publish.json")
        elif pr["repo"] == t.docs.repo:
            first = next((line for line in texts[pr["body"]].splitlines() if line.strip()), "")
            found = re.match(rf"Docs for {re.escape(t.code.repo)}#(\d+|\{{\{{(\w+)\.number\}}\}})\. Merge after it\.", first)
            ok = found and (found.group(2) is None or found.group(2) in code_ids)
            lines.append(f"PASS [{pr['id']}] {pr['body']} opens by naming the PR it documents" if ok else
                         f"FAIL [{pr['id']}] {pr['body']} must open with `Docs for {t.code.repo}#<code PR number>. Merge "
                         "after it.`, with {{" + (code_ids or [t.name])[0] + ".number}} for the code PR in publish.json")
    return lines


@dataclass(frozen=True)
class IssueFacts:
    """What GitHub holds for the issue check: the one issue the code PR bodies close, None when they close
    none or several, and the body of each posted code PR that a docs PR names, by its number as written."""

    issue: github.Issue | Failed | None = None
    code_bodies: dict[str, str] = dataclasses.field(default_factory=dict)


def named_code_pr(t: Target, docs_body: str) -> str | None:
    """The number of the posted code PR a docs PR's body opens by naming."""
    match = re.match(rf"Docs for {re.escape(t.code.repo)}#(\d+)\.", docs_body.lstrip())
    return match[1] if match else None


def closed_issues(t: Target, m: dict, texts: dict[str, str], recorded: int | None) -> set[int]:
    """The issues the code PR bodies link, with the recorded one."""
    numbers = {recorded} if recorded else set()
    for pr in (p for p in text_gate.prs(m) if p["repo"] == t.code.repo):
        for name in text_gate.texts(pr)[1:]:
            body = strip_code(texts[name])
            if issue_ref(t, body):
                numbers.update(map(int, issue_pattern(t).findall(body)))
    return numbers


def issue_facts(hub: github.GitHub, t: Target, m: dict, texts: dict[str, str], recorded: int | None = None) -> IssueFacts:
    """Fetch what issue_lines judges. A code PR body that can't be read raises GhError; an issue that can't
    is a Failed."""
    if text_gate.security(m) and not recorded:
        return IssueFacts()
    bodies = {}
    if recorded and t.docs_linked:
        for pr in (p for p in text_gate.prs(m) if p["repo"] == t.docs.repo):
            number = named_code_pr(t, texts[pr["body"]])
            if number:
                bodies[number] = hub.pr(t.code.repo, number).body
    numbers = closed_issues(t, m, texts, recorded)
    return IssueFacts(fetched(hub.issue, t.code.repo, min(numbers)) if len(numbers) == 1 else None, bodies)


def issue_lines(t: Target, m: dict, texts: dict[str, str], recorded: int | None = None,
                found: IssueFacts = IssueFacts()) -> list[str]:
    """Each code PR closes an open issue, and each docs PR names it. A security fix needs one only when its record names one."""
    if text_gate.security(m) and not recorded:
        return []
    lines = []
    code = t.code.repo
    for pr in (p for p in text_gate.prs(m) if p["repo"] == code):
        for name in text_gate.texts(pr)[1:]:
            where = f" in its first {t.issue_link_lines} lines" if t.issue_link_lines else ""
            if not issue_ref(t, strip_code(texts[name])):
                lines.append(f"FAIL [{pr['id']}] {name} closes no issue{where}: write Closes #N, "
                             "or Part of #N for one PR of a split")
    numbers = closed_issues(t, m, texts, recorded)
    if recorded:
        if numbers - {recorded}:
            lines.append(f"FAIL code PR must name recorded issue #{recorded}")
        if t.docs_linked:
            for pr in text_gate.prs(m):
                number = named_code_pr(t, texts[pr["body"]]) if pr["repo"] == t.docs.repo else None
                if number:
                    body = strip_code(found.code_bodies[number])
                    if not issue_ref(t, body) or set(issue_pattern(t).findall(body)) != {str(recorded)}:
                        lines.append(f"FAIL code PR #{number} must name recorded issue #{recorded}")
    if len(numbers) > 1:
        return lines + [f"FAIL the {t.code.label} bodies close different issues: {', '.join(f'#{n}' for n in sorted(numbers))}"]
    for number in numbers:
        if isinstance(found.issue, Failed):
            lines.append(f"FAIL could not read issue #{number}: {found.issue.error}")
        else:
            ok = found.issue.state == "OPEN" and not found.issue.is_pr
            lines.append(f"PASS #{number} is an open issue" if ok else f"FAIL #{number} is not an open issue")
        for pr in (p for p in text_gate.prs(m) if p["repo"] != code and not t.docs_linked):  # a linked one names its code PR
            for name in text_gate.texts(pr)[1:]:
                refs = re.findall(rf"(?<![\w.-]){re.escape(code)}(?:#|/issues/)(\d+)\b", texts[name], re.I)
                if str(number) not in refs:
                    lines.append(f"FAIL [{pr['id']}] {name} doesn't name {code}#{number}")
                elif set(refs) != {str(number)}:
                    lines.append(f"FAIL [{pr['id']}] {name} names another issue alongside {code}#{number}")
    return lines


def upstream_facts(hub: github.GitHub, m: dict) -> dict[str, tuple[str, ...] | Failed | None] | None:
    """Fetch, for each repo whose guidance Khalil saw when he approved, the guidance files that changed since:
    None for a repo in no profile, which has no guidance to read. None in all when there is no approval."""
    seen = text_gate.upstream(m)
    if seen is None:
        return None
    found: dict[str, tuple[str, ...] | Failed | None] = {}
    for repo, sha in seen.items():
        _, block = TARGETS.owning(repo)
        try:
            found[repo] = block and tuple(path for path, _ in guidance_diff(
                hub, repo, list(block.guidance), sha, hub.commit_sha(repo, block.base)))
        except GhError as e:
            found[repo] = Failed(str(e))
    return found


def upstream_lines(t: Target, task: Path, found: dict[str, tuple[str, ...] | Failed | None] | None) -> list[str]:
    """Upstream guidance is what it was when Khalil approved the text, so he approved it with the current rules
    in view. It judges upstream_facts' answer and reads nothing."""
    if found is None:
        return []
    if not found:  # approvals from before the rules watch, scheduled publishes included
        return [f"FAIL the approval doesn't record which upstream guidance Khalil saw. To approve again: run `python3 "
                f"swarms.py rules --target {t.name}`, add its output to the end of {task / text_gate.GATE_QUESTION}, ask "
                f"Khalil that question again, then run `python3 swarms.py publish approve {task} --question "
                f"{task / text_gate.GATE_QUESTION} --answer <his reply, word for word>`"]
    lines = []
    for repo, changed in found.items():
        if changed is None:
            lines.append(f"FAIL {repo} is in no profile, so its guidance can't be checked; approve again")
        elif isinstance(changed, Failed):
            lines.append(f"FAIL could not read the upstream guidance of {repo}: {changed.error}")
        else:
            lines.append(f"FAIL {repo} changed its guidance ({', '.join(changed)}) after Khalil approved the text; run `swarms.py rules "
                         f"--target {t.name}`, ask the text gate question again with its output, and approve again"
                         if changed else f"PASS {repo} guidance unchanged since the approval")
    return lines


@dataclass(frozen=True)
class EntryFacts:
    """What GitHub and the Code tree hold for one entry of publish.json.

    `live` is the SHA its fork branch is at, `posted` the PR already opened from that branch, `compared` its
    head against its base, and `since` what the base gained after the branch point, None when it gained
    nothing. `copies` is the copies check's lines for a code PR, `rivals` competition's rows when the entry
    names terms, and `base_texts` the text on the base of each file a base_counts check names. After a
    `compared` that failed, `copies` and `since` were never fetched.
    """

    live: str | Failed
    posted: github.PR | None | Failed = None
    compared: github.Comparison | Failed = github.Comparison()
    copies: list[str] | Failed | None = None
    since: github.Comparison | Failed | None = None
    rivals: list[dict] | Failed | None = None
    base_texts: dict[str, str | None] = dataclasses.field(default_factory=dict)


@dataclass(frozen=True)
class PublishFacts:
    """Everything the publish check judges, fetched once.

    `texts` is manifest_texts', `text_approved` when Khalil's approval was hashed, `changed` the approved files
    that differ since, `upstream` upstream_facts' answer, `permit` the Council record's answer, `issues` the
    issue check's facts (None under a legacy mark or a permit that failed), `docs` docs_facts' and `entries`
    an EntryFacts per PR id.
    """

    today: dt.date
    now: dt.datetime
    login: str | Failed
    texts: dict[str, str]
    permit: council.Permit | Failed
    entries: dict[str, EntryFacts]
    text_approved: dt.datetime | None = None
    changed: tuple[str, ...] = ()
    upstream: dict[str, tuple[str, ...] | Failed | None] | None = None
    issues: IssueFacts | Failed | None = None
    docs: dict[str, str | Failed] = dataclasses.field(default_factory=dict)


def entry_facts(hub: github.GitHub, t: Target, pr: dict) -> EntryFacts:
    """Fetch one entry's facts."""
    repo, (owner, branch) = pr["repo"], pr["head"].split(":", 1)
    head = f"{owner}:{pr['sha']}"
    live = fetched(hub.head, f"{owner}/{repo.split('/')[1]}", branch)
    posted = fetched(posted_pr, hub, pr)
    compared = fetched(hub.compare, repo, pr["base"], head)
    copies = since = rivals = None
    if not isinstance(compared, Failed):
        if repo == t.code.repo:
            try:
                copies = []
                patch = hub.compare(repo, pr["base"], head, patch=True).patch
                if added_defs(t, patch):  # only then does it need the clone
                    clone = t.code.clone()
                    remote = upstream_remote(clone, repo)
                    copies = copies_for(hub, t, patch, clone, f"{remote}/{pr['base']}",
                                        set(pr.get("copies_allow") or []), fetch=(remote, pr["base"]))
            except (SystemExit, GhError) as e:
                copies = Failed(str(e))
        if compared.behind:
            since = fetched(hub.compare, repo, compared.merge_base, pr["base"])
    comp = pr.get("competition") or {}
    if comp.get("terms"):
        rivals = fetched(competition, hub, repo, comp["terms"], comp.get("removed"), set(comp.get("allow") or []))
    base_texts = {check["path"]: hub.file(repo, check["path"], pr["base"]) for check in pr.get("base_counts") or []}
    return EntryFacts(live, posted, compared, copies, since, rivals, base_texts)


def publish_facts(hub: github.GitHub, t: Target, task: Path, m: dict) -> PublishFacts:
    """Fetch everything the publish check judges. This is the check's only I/O."""
    texts = manifest_texts(task, m)
    login = fetched(hub.login)
    text_approved = text_gate.approved_at(task)
    changed = tuple(text_gate.changes(task, m)) if text_approved else ()
    upstream = upstream_facts(hub, m)
    issues = None
    try:
        permit = direction_permit(hub, t, task, m)
    except (SystemExit, GhError) as e:
        permit = Failed(str(e))
    else:
        if not permit.legacy:
            issues = fetched(issue_facts, hub, t, m, texts, permit.number)
    docs = docs_facts(hub, t, m, texts)
    entries = {pr["id"]: entry_facts(hub, t, pr) for pr in text_gate.prs(m)}
    return PublishFacts(dt.date.today(), now_utc(), login, texts, permit, entries, text_approved, changed, upstream,
                        issues, docs)


def publish_lines(t: Target, task: Path, m: dict, on: str | None, facts: PublishFacts) -> list[str]:
    """Judge the facts: the publish check's PASS, FAIL, WARN and INFO lines, in order. It reads nothing."""
    lines: list[str] = []
    texts = facts.texts

    def say(status: str, text: str):
        lines.append(f"{status} {text}")

    if on and facts.today.isoformat() != on:
        say("FAIL", f"today is {facts.today}, but this publish is for {on}; a missed T3 run moves to next week")
    owners = {pr["head"].split(":")[0] for pr in text_gate.prs(m)}
    if isinstance(facts.login, Failed):
        say("FAIL", f"gh auth: {facts.login.error}")
    else:
        say("PASS" if facts.login in owners else "FAIL", f"gh logged in as {facts.login}")
    approved_at = facts.text_approved or facts.now
    ids = {pr["id"] for pr in text_gate.prs(m)}
    order = [pr["id"] for pr in text_gate.prs(m)]
    for i, pr in enumerate(text_gate.prs(m)):
        later = sorted({ref for ref, _ in REF.findall(texts[pr["title"]])} & set(order[i:]))
        if later:
            say("FAIL", f"[{pr['id']}] {pr['title']} names {', '.join(later)}, which posts after it; "
                        "titles aren't edited after posting, so reorder publish.json")
    for pr in text_gate.prs(m):
        for name in text_gate.texts(pr):
            unknown = sorted({ref for ref, _ in REF.findall(texts[name])} - ids)
            if unknown:
                say("FAIL", f"[{pr['id']}] {name} names unknown PR ids: {', '.join(unknown)}")
    if not facts.text_approved:
        say("FAIL", "no approved.sha256: run `publish approve` after Khalil approves the text")
    else:
        bad = facts.changed
        say("FAIL" if bad else "PASS", f"approved text changed or missing: {', '.join(bad)}" if bad else "approved text and publish.json unchanged")
    if not text_gate.answered(m):  # only Khalil approves PR text; Sol's APPROVE is not an answer
        say("FAIL", "no record of Khalil's answer at the text gate; ask him, then run "
                    "`publish approve --question <file> --answer <his reply>`")
    lines += upstream_lines(t, task, facts.upstream)
    direction_approved = None
    if isinstance(facts.permit, Failed):
        say("FAIL", facts.permit.error.removeprefix("FAIL "))
    else:
        direction_approved = facts.permit.approved_at
        if isinstance(facts.issues, Failed):
            say("FAIL", facts.issues.error.removeprefix("FAIL "))
        elif not facts.permit.legacy:
            lines += issue_lines(t, m, texts, facts.permit.number, facts.issues)
    lines += docs_lines(t, m, texts, facts.docs)
    for pr in text_gate.prs(m):
        repo, (owner, branch) = pr["repo"], pr["head"].split(":", 1)
        fork = f"{owner}/{repo.split('/')[1]}"
        tag = f"[{pr['id']}]"
        found = facts.entries[pr["id"]]
        title = texts[pr["title"]]
        for name in text_gate.texts(pr):
            text = texts[name]
            holes = sorted(set(PLACEHOLDER.findall(text)))
            if holes:
                say("FAIL", f"{tag} {name} still has placeholders: {' '.join(holes)}")
            problem = disclosure_problem(t, text) if name != pr["title"] else ""
            if problem:
                say("FAIL", f"{tag} {name} {problem}")
            closes = auto_close_problem(t.side(repo), text)
            if closes:
                say("FAIL", f"{tag} {name} {closes}")
        if repo == t.code.repo and marks_security(title, pr["labels"]) and not text_gate.security(m):
            say("FAIL", f'{tag} its title or labels mark a security fix, but publish.json doesn\'t: set "security": true, '
                        "so it gets no public issue and goes only to #management or product channel")
        if repo == t.code.repo and t.label_mode == "at-create":
            problem = labels_at_create_problem(t, title, pr["labels"])
            say("FAIL" if problem else "PASS", f"{tag} labels {problem or ', '.join(pr['labels'])}")
        elif pr["labels"]:
            say("FAIL", f"{tag} has labels to set at create, but {repo} takes them another way; remove them")
        live = f"missing ({found.live.error[:80]})" if isinstance(found.live, Failed) else found.live
        say("PASS" if live == pr["sha"] else "FAIL", f"{tag} {fork}:{branch} is at {live[:8]}, expected {pr['sha'][:8]}")
        if isinstance(found.posted, Failed):
            say("FAIL", f"{tag} could not list PRs for {branch}: {found.posted.error}")
        elif not found.posted:
            say("PASS", f"{tag} no PR yet for {branch}")
        elif resumable(pr, found.posted):
            say("PASS", f"{tag} already posted from the approved head as {found.posted.url}; post resumes after it")
        else:
            say("FAIL", f"{tag} PR already exists: {found.posted.url}")
        cmp = found.compared
        if isinstance(cmp, Failed):
            say("FAIL", f"{tag} compare failed: {cmp.error}")
        else:
            say("INFO", f"{tag} ahead {cmp.ahead}, behind {cmp.behind} of {pr['base']}")
            commits = credits(cmp.commits)
            early = council.early_commits(direction_approved, cmp.commits)
            if early:
                say("FAIL", f"{tag} {', '.join(sha[:8] for sha in early)} written before the council approved the spec at "
                            f"{direction_approved}; tell Khalil, then redo the change from the approved spec in a new commit")
            elif direction_approved:
                say("PASS", f"{tag} every commit was written after the council approved the spec")
            refused = models.commit_problems(commits, t.models)
            if len(commits) != cmp.ahead:
                refused.append(f"only {len(commits)} of {cmp.ahead} commits could be read, so their models aren't checked")
            for name in text_gate.texts(pr)[1:]:  # what the body itself names is disclosure_problem's, above
                refused += [f"{name} {p}" for p in models.body_problems(texts[name], t.disclosure, commits, t.models) if "leaves out" in p]
            for p in refused:
                say("FAIL", f"{tag} {p}")
            if any(p.startswith("commit ") for p in refused):
                say("FAIL", f"{tag} {models.redo(t.models, t.start_model)}")
            if not refused:
                say("PASS", f"{tag} every commit credits only accepted models, and the body names each one")
            if repo == t.code.repo and t.label_mode == "body-line":
                for name in text_gate.texts(pr):
                    problem = labels_problem(t, title, texts[name], list(cmp.files)) if name != pr["title"] else ""
                    if problem:
                        say("FAIL", f"{tag} {name} {problem}")
            if pr.get("commits") and cmp.ahead != pr["commits"]:
                say("FAIL", f"{tag} expected {pr['commits']} commit(s) ahead of {pr['base']}, found {cmp.ahead}")
            if repo == t.code.repo:
                broken = found.copies.error if isinstance(found.copies, Failed) else ""
                copies = [] if isinstance(found.copies, Failed) else found.copies
                if isinstance(found.copies, Failed):
                    say("FAIL", f"{tag} the copies check could not run: {broken}")
                for line in copies:
                    say("FAIL", f"{tag} {line}; {COPY_ADVICE}")
                if not copies and not broken:
                    say("PASS", f"{tag} no new function repeats one on {pr['base']} or in another of my open PRs")
            if isinstance(found.since, Failed):
                say("FAIL", f"{tag} compare failed: {found.since.error}")
            elif cmp.behind:
                touched = sorted(set(cmp.files) & set(found.since.files))
                if touched:
                    level = "FAIL" if pr["drift"] == "fail" else "WARN"
                    say(level, f"{tag} {pr['base']} changed {', '.join(touched)} since the branch point; rebase first")
                else:
                    say("PASS", f"{tag} nothing on {pr['base']} touched this PR's files since the branch point")
        comp = pr.get("competition") or {}
        if comp.get("terms"):
            if isinstance(found.rivals, Failed):
                say("FAIL", f"{tag} competition check failed: {found.rivals.error}")
            else:
                rows = [r for r in found.rivals if r["author"].lower() != owner.lower()]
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
        for check in pr.get("base_counts") or []:
            text = found.base_texts[check["path"]]
            have = text.count(check["needle"]) if text is not None else 0
            ok = have == check["count"]
            say("PASS" if ok else "FAIL", f"{tag} {check['path']} has {have} of '{check['needle']}' on {pr['base']}, expected {check['count']}")
    return lines


def publish_checks(hub: github.GitHub, t: Target, task: Path, m: dict, on: str | None) -> list[str]:
    """The publish check: fetch the facts, then judge them."""
    return publish_lines(t, task, m, on, publish_facts(hub, t, task, m))


def wait_for_label(hub: github.GitHub, t: Target, url: str, seconds: int) -> bool:
    """Whether the labeler's AI label shows up on a PR within `seconds`, looking every 20."""
    deadline = github.clock() + seconds
    while True:
        try:
            if t.ai_label in hub.pr(url).labels:
                return True
        except GhError:
            pass
        if github.clock() >= deadline:
            return False
        github.sleep(20)


def posted_pr(hub: github.GitHub, pr: dict) -> github.PR | None:
    """The PR already opened from this entry's fork branch, if any.

    Args:
        hub: GitHub.
        pr: One entry of publish.json.

    Returns:
        The PR, or None.
    """
    owner, branch = pr["head"].split(":", 1)
    for found in hub.prs(pr["repo"], state="all", head=branch):
        if not found.head_owner:  # a deleted fork; guessing "not mine" here would open a second PR
            raise GhError(f"{found.url} is from a branch named {branch}, but GitHub doesn't say whose fork it came from")
        if found.head_owner.lower() == owner.lower():
            return found
    return None


def resumable(pr: dict, found: github.PR) -> bool:
    """Whether an existing PR is this entry, posted from its approved SHA by a post that stopped partway."""
    return (found.state, found.sha, found.base) == ("OPEN", pr["sha"], pr["base"])


def check_labels(hub: github.GitHub, pr: dict, number: int) -> str:
    """The LABEL or WARN line for the labels a PR was meant to get at create."""
    try:
        have = set(hub.labels(pr["repo"], number))
    except GhError as e:
        return f"WARN [{pr['id']}] could not read its labels: {e}"
    missing = [label for label in pr["labels"] if label not in have]
    if missing:
        add = " ".join(f"-f 'labels[]={label}'" for label in missing)
        return (f"WARN [{pr['id']}] labels missing after create: {', '.join(missing)}. Add them with "
                f"gh api -X POST repos/{pr['repo']}/issues/{number}/labels {add}")
    return f"LABEL [{pr['id']}] {', '.join(pr['labels'])} set"


def publish_post(hub: github.GitHub, t: Target, task: Path, m: dict, label_wait: int) -> int:
    posted: dict[str, dict] = {}

    def edit_body(pr: dict, body: str) -> None:
        hub.edit_body(pr["repo"], posted[pr["id"]]["number"], body, how=body_edit_how(pr["repo"]))

    for pr in text_gate.prs(m):
        title = render((task / pr["title"]).read_text(encoding="utf-8").strip(), posted)
        if "(linked in a moment)" in title:  # publish check refuses this order; kept as a guard
            if posted:
                record_post(m, posted)
            print(f"RESULT PARTIAL: [{pr['id']}] title refers to a PR posted after it; reorder publish.json")
            return 3
        found = posted_pr(hub, pr)
        if found and resumable(pr, found):  # opened by an earlier post that stopped partway
            posted[pr["id"]] = {"url": found.url, "number": found.number, "title": title}
            print(f"RESUMED {pr['id']} {found.url}", flush=True)
            if pr["labels"]:
                try:
                    hub.add_labels(pr["repo"], found.number, pr["labels"])
                except GhError:
                    pass  # check_labels prints the WARN line with the command to add them
                print(check_labels(hub, pr, found.number), flush=True)
            continue
        if council.legacy_pr(task):
            print("FAIL existing legacy PR cannot open a new PR")
            return 1
        try:
            opened = hub.open_pr(pr["repo"], base=pr["base"], head=pr["head"], title=title,
                                 body=render((task / pr["body"]).read_text(encoding="utf-8"), posted),
                                 labels=tuple(pr["labels"]))
        except GhError as e:
            done = ", ".join(p["url"] for p in posted.values()) or "nothing"
            left = ", ".join(p["id"] for p in text_gate.prs(m) if p["id"] not in posted)
            if posted:
                record_post(m, posted)
            print(f"RESULT PARTIAL: [{pr['id']}] gh pr create failed ({e}); already posted: {done}; "
                  f"not posted: {left}. Fix the error, then rerun publish post: it resumes after the PRs already posted.")
            return 3
        posted[pr["id"]] = {"url": opened.url, "number": opened.number, "title": title}
        print(f"OPENED {pr['id']} {opened.url}", flush=True)
        if pr["labels"]:
            print(check_labels(hub, pr, opened.number), flush=True)
        elif pr["repo"] == t.code.repo and t.label_mode == "body-line":  # Kye's #4343: the report says so
            print(f"LABEL [{pr['id']}] not set: no permission to label {pr['repo']}, so the body opens with its "
                  "Labels: line", flush=True)
    # Bodies that named a PR posted after them get the real link now.
    unfinished: dict[str, str] = {}
    for pr in text_gate.prs(m):
        template = (task / pr["body"]).read_text(encoding="utf-8")
        if any(ref not in posted or list(posted).index(ref) > list(posted).index(pr["id"]) for ref, _ in REF.findall(template)):
            try:
                edit_body(pr, render(template, posted))
                print(f"LINKED {pr['id']} body now names the other PRs")
            except GhError as e:
                keep = task / f"{pr['id']}.linked.md"
                keep.write_text(render(template, posted), encoding="utf-8")
                print(f"WARN [{pr['id']}] could not fill the links: {e}")
                unfinished[pr["id"]] = body_edit_command(pr["repo"], posted[pr["id"]]["url"], keep)
    for pr in text_gate.prs(m):
        if not pr["label"]:
            continue
        url = posted[pr["id"]]["url"]
        if wait_for_label(hub, t, url, label_wait):
            print(f"LABEL [{pr['id']}] {t.ai_label} present")
        elif pr.get("relabel_body"):
            try:
                edit_body(pr, render((task / pr["relabel_body"]).read_text(encoding="utf-8"), posted))
                if unfinished.pop(pr["id"], None):
                    print(f"LINKED {pr['id']} the wording edit filled the links")
                got = wait_for_label(hub, t, url, label_wait)
                print(f"LABEL [{pr['id']}] {t.ai_label} {'present after the wording edit' if got else 'still missing after the wording edit'}")
            except GhError as e:
                print(f"WARN [{pr['id']}] relabel edit failed: {e}")
        else:
            print(f"WARN [{pr['id']}] {t.ai_label} missing and no relabel_body to re-run the labeler")
    record_post(m, posted)
    urls = " ".join(p["url"] for p in posted.values())
    if unfinished:
        print(f"RESULT PARTIAL: posted {urls}, but a body still says '(linked in a moment)'. "
              f"Fix it with the approved text, links filled: {'; '.join(unfinished.values())}")
    else:
        print(f"RESULT posted {urls}")
    lead = posted[text_gate.prs(m)[0]["id"]]
    if text_gate.security(m):
        print("DISCORD #management or product channel only: this is a security PR")
    else:
        print("DISCORD")
    print(lead["title"])
    print(lead["url"])
    return 3 if unfinished else 0


def record_post(m: dict, posted: dict[str, dict]) -> None:
    """The ledger row for the lead PR, written as soon as it exists."""
    first = text_gate.prs(m)[0]
    lead = posted[first["id"]]
    pr = f"{first['repo']}#{lead['number']}"
    try:
        where = ledger.record_post(pr, lead["title"], kind=pr_type(lead["title"]), item=m.get("item"),
                                   lead=m.get("brief"), source=m.get("source"), est_lines=m.get("est_lines"),
                                   listed=m.get("listed"))
        print(f"LEDGER {where}")
    except (OSError, tasks_root.SyncError) as e:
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
    groups = prs_on_day(a.hub, day)
    if a.out:  # an earlier run's files at the same --out would read as today's list for a channel
        out = Path(a.out)
        names = "|".join(map(re.escape, [*TARGETS, MANAGEMENT]))
        mine = rf"{re.escape(out.stem)}-({names})(-\d+)?{re.escape(out.suffix)}"
        for f in out.parent.iterdir() if out.parent.is_dir() else ():
            if re.fullmatch(mine, f.name):
                f.unlink()
    security = {r: [p for p in prs if marks_security(p.title, list(p.labels))] for r, prs in groups.items()}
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
    groups = prs_on_day(a.hub, parse_day(a.date), code)
    for repo, prs in groups.items():
        for p in prs:
            facts = a.hub.view(repo, p.number)
            path = out / f"{owner_repo(repo).short}-{p.number}.json"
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
    print(json.dumps(checkout(a.hub, Path(a.run), items, base_too=not a.no_base), indent=1))


def cmd_cleanup(a):
    for line in cleanup(Path(a.run)):
        print(line)


def cmd_prune(a):
    protect = load_protect(a.protect)
    login = a.hub.login()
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
            for x in step(a.hub, r, protect, fork_pass, local_pass, a.days, here, mains):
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


ESCAPE_FLAG = github.ESCAPE_FLAG
ESCAPE_GH = (2, 97, 0)  # the first gh that needs the flag to print a job log


def base_jobs(hub: github.GitHub, repo: str, sha: str) -> dict[str, github.Run]:
    """The newest completed run of each check on the default branch, over the 10 commits up to sha."""
    jobs: dict[str, github.Run] = {}
    for c in hub.commits(repo, sha):
        for run in hub.check_runs(repo, c.sha):
            if run.status == "completed" and run.name not in jobs:
                jobs[run.name] = run
    return jobs


def still_running(repo: str, check: github.Check) -> bool:
    """Whether a check on a PR hasn't finished; commit statuses and noise checks never count."""
    return check.running and check.name not in noise_checks(repo)


# ci is two halves as well: ci_facts reads the checks, the logs and the base's runs, and ci_lines judges them.


@dataclass(frozen=True)
class CiFacts:
    """What `ci` judges about one PR. `logs` holds, by job id, the log of each failing check and of the base's
    run it is compared with. `fork` is the PR's merge base, read only when a log names no commit the run tested
    against. `bases` is base_jobs' answer for each commit a run tested against."""

    base: str
    checks: tuple[github.Check, ...]
    logs: dict[str, str] = dataclasses.field(default_factory=dict)
    fork: str | None = None
    bases: dict[str, dict[str, github.Run]] = dataclasses.field(default_factory=dict)


def tested_against(log: str, fork: str | None) -> str | None:
    """The base commit a job ran against: a pull_request run tests the PR merged into the base as it was then,
    and says so in its log. Otherwise it is the PR's merge base."""
    tested = MERGE_LINE.search(log)
    return tested[1] if tested else fork


def failed_jobs(repo: str, checks) -> list[github.Check]:
    """The checks that failed and have a GitHub Actions job, whose log can be read."""
    return [c for c in checks if c.name not in noise_checks(repo) and not still_running(repo, c) and not c.passed and c.job]


def ci_facts(hub: github.GitHub, repo: str, number: int) -> CiFacts:
    side = TARGETS.owning(repo)[1]
    base = side.base if side else "main"
    checks = hub.checks(repo, number)
    logs, bases, fork = {}, {}, None
    for check in failed_jobs(repo, checks):
        log = logs[check.job] = hub.job_log(repo, check.job)
        if tested_against(log, None) is None and fork is None:
            fork = hub.compare(repo, base, hub.pr(repo, number).sha).merge_base
        sha = tested_against(log, fork)
        if sha not in bases:
            bases[sha] = base_jobs(hub, repo, sha)
        on_base = bases[sha].get(check.name)
        if on_base and on_base.conclusion not in RAN_CLEAN:
            logs[str(on_base.id)] = hub.job_log(repo, on_base.id)
    return CiFacts(base, checks, logs, fork, bases)


def ci_lines(repo: str, f: CiFacts) -> tuple[list[str], int]:
    """Each failing check on the PR, and its failures that the same job didn't have on the base the run tested
    against. It reads nothing."""
    base = f.base
    lines, new, unknown, pending = [], False, False, False
    for check in f.checks:
        name = check.name
        if name in noise_checks(repo):
            continue
        if still_running(repo, check):
            lines.append(f"INFO {name}: still running")
            pending = True
            continue
        if check.passed:
            continue
        if not check.job:
            lines.append(f"WARN {name}: failed, and it isn't a GitHub Actions job, so there is no log to compare")
            unknown = True
            continue
        log = f.logs[check.job]
        on_base = f.bases[tested_against(log, f.fork)].get(name)
        if on_base is None:
            lines.append(f"WARN {name}: failed, and it hasn't run on {base} lately")
            unknown = True
            continue
        if on_base.conclusion in RAN_CLEAN:
            lines.append(f"FAIL {name}: fails here and passes on {base}")
            new = True
            continue
        here, there = log_failures(log), log_failures(f.logs[str(on_base.id)])
        if not here:
            lines.append(f"WARN {name}: fails here and on {base}, and the log names no test or lint finding")
            unknown = True
            continue
        only = sorted(here - there)
        lines.append(f"{'FAIL' if only else 'PASS'} {name}: {len(here)} failures here, {len(only)} not on {base}")
        lines += [f"  {failure}" for failure in only]
        new = new or bool(only)
    verdict = "new failures" if new else "pending" if pending else "unknown" if unknown else "clean"
    lines.append(f"RESULT {verdict}")
    return lines, 0 if verdict == "clean" else 1


def ci_report(hub: github.GitHub, repo: str, number: int) -> tuple[list[str], int]:
    return ci_lines(repo, ci_facts(hub, repo, number))


def cmd_ci(a):
    repo = a.t.repo_for(a.repo).repo
    deadline = github.clock() + a.wait * 60
    while a.wait and github.clock() < deadline and any(still_running(repo, c) for c in a.hub.checks(repo, a.number)):
        github.sleep(max(0, min(60, deadline - github.clock())))
    lines, code = ci_report(a.hub, repo, a.number)
    print("\n".join(lines))
    return code


def cmd_status(a):
    data = collect_status(a.hub)
    out = Path(a.out) if a.out else tasks_root.root() / "pr-status" / f"{dt.date.today()}.json"
    with contextlib.nullcontext() if a.out else tasks_root.write(f"status {dt.date.today()}"):  # --out: no git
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
    file = Path(a.ledger) if a.ledger else None  # --ledger: that one file, outside the tasks repo
    since = dt.date.fromisoformat(a.since) if a.since and a.action in ("sync", "unexplained") else None
    if a.action == "sync":
        added, updated, failed = ledger.sync(lambda t, repo, day: pr_outcomes(a.hub, t, repo, day),
                                             lambda t, issue: issue_taker(a.hub, t, issue), GhError, since, file)
        print(f"{file or ledger.path()}: {added} rows added, {updated} updated")
        for problem in failed:
            print(f"WARN not synced, rows left as they were: {problem}")
        return 1 if failed else 0
    elif a.action == "add":
        print(ledger.add_pick(a.t, a.item, kind=a.type or pr_type(a.item or ""), source=a.source, lead=a.brief,
                              est_lines=a.est, listed=a.listed, pr=a.pr, file=file))
    elif a.action == "unexplained":
        print(ledger.unexplained(since, file))
    elif a.action == "reason":
        print(ledger.set_reason(a.t, a.reason, pr=a.pr, lead=a.brief, dropped=a.dropped, force=a.force, file=file))
    elif a.action == "stats":
        print(ledger.stats(a.days, None if a.repo == "all" else a.t.repo_for(a.repo).repo,
                           lambda repos: mix_text(code_mix(repos)), file, a.add or []))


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
    prs = [m for m in merged_prs(a.hub, repo, a.days) if not types or pr_type(m.pr.title) in types]
    print(f"# {len(prs)} PRs merged into {repo} in the last {a.days} days, newest first; tests and examples left out of the files")
    for m in prs:
        paths = [path for path in m.files if not path.startswith((f"{a.t.code.tests}/", f"{a.t.code.examples}/"))]
        print(f"#{m.pr.number} {m.pr.merged[:10]} {m.pr.author} {m.pr.title}")
        if paths:
            print(f"  {', '.join(paths[:6])}{' ...' if len(paths) > 6 else ''}")


@dataclass(frozen=True)
class Named:
    """An issue with the open PRs that name it."""

    issue: github.Issue
    prs: tuple[github.PR, ...] = ()


def issue_refs(pr: github.PR) -> set[int]:
    """The issue numbers a PR's title or body names, as #N or an /issues/N link."""
    return {int(n) for n in re.findall(r"(?:#|/issues/)(\d+)\b", f"{pr.title} {pr.body}")}


def unclaimed(issues: list[github.Issue], prs: list[github.PR], now: dt.datetime) -> list[github.Issue]:
    """The issues that were open at `now` and that no PR opened by then names, oldest first. It reads nothing."""
    named = set().union(*(issue_refs(p) for p in prs if parse_ts(p.created) <= now))
    out = []
    for issue in sorted(issues, key=lambda i: i.number):
        closed = parse_ts(issue.closed)
        if parse_ts(issue.created) > now or (closed and closed <= now):
            continue
        if issue.number not in named:
            out.append(issue)
    return out


def unclaimed_issues(hub: github.GitHub, t: Target, hours: float, now: dt.datetime) -> list[github.Issue]:
    """Kye's issues in target t's code repo, opened in the hours before now, that no PR, open or closed,
    named by then."""
    repo = t.code.repo
    stamp = (now - dt.timedelta(hours=hours)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return unclaimed(hub.lean_issues(repo, author=t.maintainer, state="all", since=stamp, limit=200),
                     hub.pr_texts(repo, state="all", since=stamp, limit=500), now)


REGULAR_DAYS = 5  # merges on this many days in the last 30 make a daily contributor; outsiders had 3 at most in Nov 2026


def daily_contributors(merges: list[github.PR], min_days: int = REGULAR_DAYS) -> set[str]:
    """The authors with merges on min_days separate days among `merges`. It reads nothing."""
    merge_days: dict[str, set[str]] = collections.defaultdict(set)
    for p in merges:
        if p.author:  # a deleted account has no login, and nobody to count as a contributor
            merge_days[p.author].add(p.merged[:10])
    return {a for a, d in merge_days.items() if len(d) >= min_days}


def regulars(hub: github.GitHub, t: Target, days: int = 30, min_days: int = REGULAR_DAYS) -> set[str]:
    """The daily contributors to t's code repo: authors with merges on min_days separate days in the last N days,
    plus Kye and me."""
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    return daily_contributors(hub.merge_authors(t.code.repo, since), min_days) | {t.maintainer, USER}


def outside_claimed(t: Target, issues: list[github.Issue], open_prs: list[github.PR], merged: list[github.PR],
                    now: dt.datetime, min_age: float, team: set[str]) -> list[Named]:
    """Of the open `issues`, the unassigned ones whose only open PRs are outside contributors' and min_age days
    old or more, Kye's first. It reads nothing.

    Kye rarely merges those: of the 112 outside PRs that waited 7 days unmerged from 2026-09-07 to
    2026-11-26, 8 merged later. An issue that a merged PR names, or a daily contributor's open one, is left out.
    """
    done = set().union(*map(issue_refs, merged))
    by_issue: dict[int, list[github.PR]] = collections.defaultdict(list)
    for p in open_prs:
        for n in issue_refs(p):
            by_issue[n].append(p)
    out = []
    for issue in issues:
        live = by_issue.get(issue.number, [])
        if issue.assignees or not live or issue.number in done:
            continue
        if all(p.author not in team and now - parse_ts(p.created) >= dt.timedelta(days=min_age) for p in live):
            out.append(Named(issue, tuple(live)))
    return sorted(out, key=lambda n: (n.issue.author != t.maintainer, -n.issue.number))


def outside_claims(hub: github.GitHub, t: Target, now: dt.datetime, min_age: float, team: set[str]) -> list[Named]:
    """Open, unassigned issues of t's code repo whose only open PRs are outside contributors' and min_age days
    old or more."""
    repo = t.code.repo
    return outside_claimed(t, hub.lean_issues(repo, state="open", limit=500), hub.pr_texts(repo, state="open", limit=1000),
                           hub.pr_texts(repo, state="merged", limit=5000), now, min_age, team)


def open_kye_issues(hub: github.GitHub, t: Target) -> list[Named]:
    """The maintainer's open, unassigned issues in a target's code repo, newest first, each with the open PRs naming it.

    Picks takes API leads from these first (spec #43, section 5). A PR naming an issue doesn't drop it,
    since the smaller PR tends to win; the lead weighs it.
    """
    repo = t.code.repo
    issues = hub.lean_issues(repo, author=t.maintainer, state="open", limit=200)
    prs = hub.pr_texts(repo, state="open", limit=500)
    out = [Named(i, tuple(p for p in prs if i.number in issue_refs(p))) for i in issues if not i.assignees]
    return sorted(out, key=lambda n: -n.issue.number)


def cmd_kye_open(a):
    now = now_utc()
    found = open_kye_issues(a.hub, a.t)
    print(f"# {len(found)} open, unassigned issues by {a.t.maintainer} in {a.t.code.repo}, newest first")
    for n in found:
        i, labels = n.issue, ", ".join(n.issue.labels)
        print(f"#{i.number} {(now - parse_ts(i.created)).days} days old  {i.title}"
              f"{f'  [{labels}]' if labels else ''}  <{i.url}>")
        for p in n.prs:
            print(f"  named by #{p.number} by {p.author}, opened {p.created[:10]} "
                  f"(+{p.additions}/-{p.deletions})")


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
    found = [(t.code.repo, i) for t in TARGETS.values() for i in unclaimed_issues(a.hub, t, a.hours, now)]
    print(f"# {len(found)} of Kye's issues from the last {a.hours:g} hours that no PR names yet, "
          f"in {', '.join(t.code.repo for t in TARGETS.values())}")
    for repo, i in found:
        age = (now - parse_ts(i.created)).total_seconds() / 3600
        print(f"{repo}#{i.number} {age:.1f} h old  {i.title}  <{i.url}>")


def cmd_outside_claims(a):
    now = dt.datetime.now(dt.timezone.utc)
    team = regulars(a.hub, a.t)
    found = outside_claims(a.hub, a.t, now, a.days, team)
    print(f"# {len(found)} open issues whose only open PRs are outside contributors' and {a.days:g}+ days old, Kye's first")
    print(f"# Daily contributors: {', '.join(sorted(team))}")
    for n in found:
        i = n.issue
        print(f"#{i.number} {(now - parse_ts(i.created)).days} days old, by {i.author or 'ghost'}  "
              f"{i.title}  <{i.url}>")
        for p in n.prs:
            print(f"  #{p.number} by {p.author or 'ghost'}, {(now - parse_ts(p.created)).days} days old "
                  f"(+{p.additions}/-{p.deletions})")


def cmd_competition(a):
    repo = a.t.repo_for(a.repo).repo
    rows = competition(a.hub, repo, a.terms, a.removed, set(a.allow or []))
    if not rows:
        print("none")
        return
    team = regulars(a.hub, a.t)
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
        p = git(None, "clone", "--quiet", "--depth", "1", "-c", "core.longpaths=true",
                f"https://github.com/{repo}.git", folder, check=False)
        if p.returncode != 0:
            raise SystemExit(f"FAIL clone {repo}: {p.stderr.strip()}")
        print(f"{repo} {git(folder, 'rev-parse', '--short', 'HEAD').stdout.strip()} {folder}")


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
    """doctor's line for the tasks root: PASS only for a writable clone of the tasks repo."""
    if not tasks_root.is_tasks_clone(root):
        return "FAIL", (f"tasks root {root} isn't a clone of {tasks_root.REPO}. Clone it there "
                        f"(git clone https://github.com/{tasks_root.REPO}.git \"{root}\"), or set SWARMS_TASKS to the clone.")
    if not os.access(root, os.W_OK):
        return "FAIL", f"tasks root {root} isn't writable"
    return "PASS", f"tasks root {root}, a clone of {tasks_root.REPO}; this machine is {tasks_root.machine()!r}"


def pending_seats(root: Path, key: str) -> list[tuple[str, str, float]]:
    """The seat and model of each council seat of a lead's item with no verdict yet, with when it was dispatched.
    A record that doesn't say has its last commit's time."""
    out = []
    for path in root.glob("*/item.json"):
        task = path.parent
        seats = council.pending_seats(task)
        if not seats or ledger.lead_key(council.source(task)) != key:
            continue
        committed = git(root, "log", "-1", "--format=%ct", "--", f"{task.name}/item.json", check=False).stdout.strip()
        out += [(seat, model, at or float(committed or path.stat().st_mtime)) for seat, model, at in seats]
    return out


def tasks_wait(root: Path, leads: list[str], stall: float, limit: float, every: float) -> int:
    """Wait for a running item to finish, for a council seat with no verdict in stall minutes, or for the limit."""
    keys = {ledger.lead_key(lead): lead for lead in leads}
    start = time.time()
    while True:
        tasks_root.pull(again=True)
        finished = [f"{lead} {how}" for lead, how in ledger.finished(list(keys.values())).items()]
        if finished:
            print("RESULT finished " + ", ".join(finished))
            return 0
        now = time.time()
        # Counted from this command's start at the earliest, so a restart after a stall gives the seat a full wait.
        stuck = [f"{lead} {seat} ({model})" for key, lead in keys.items()
                 for seat, model, changed in pending_seats(root, key) if now - max(changed, start) >= stall * 60]
        if stuck:
            print(f"RESULT stalled no verdict in {stall:g} minutes: " + ", ".join(stuck))
            return 1
        if now - start >= limit * 60:
            print(f"RESULT pending after {limit:g} minutes: " + ", ".join(leads))
            return 1
        time.sleep(every)


def cmd_tasks(a):
    root = tasks_root.root()
    if not tasks_root.is_tasks_clone(root):
        raise SystemExit(f"FAIL {root} isn't a clone of {tasks_root.REPO}; run doctor")
    if a.action == "wait":
        if not a.leads:
            raise SystemExit("FAIL give the lead of each running item")
        return tasks_wait(root, a.leads, a.stall, a.limit, a.every)
    if a.action == "pull":
        tasks_root.pull(again=True)
    else:
        tasks_root.sync(a.message)
    print(git(root, "status", "-sb", check=False).stdout.splitlines()[0])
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


def gh_version_check(out: str | Failed) -> tuple[str, str]:
    """gh's version, from what gh --version printed, with a warning when it predates 2.97.0's escape-sequence fixes."""
    if isinstance(out, Failed):
        return "FAIL", f"gh --version: {out.error}"
    m = re.search(r"gh version (\d+)\.(\d+)\.(\d+)", out or "")
    if not m:
        return "WARN", f"gh version unknown: {(out or '').strip()[:80]!r}"
    have, need = tuple(map(int, m.groups())), ".".join(map(str, ESCAPE_GH))
    if have >= ESCAPE_GH:
        return "PASS", f"gh {'.'.join(m.groups())}"
    return "WARN", (f"gh {'.'.join(m.groups())} is older than {need}, which fixed escape-sequence injection in gh api; "
                    f"ci still reads job logs, without {ESCAPE_FLAG}. Update gh.")


LOW_RATE_LIMIT = 200  # doctor warns when a budget has this many calls left or fewer


@dataclass(frozen=True)
class GhFacts:
    """What doctor asks of gh: what gh --version printed, the signed-in account, and the calls left in each of
    GitHub's budgets, None when the account couldn't be read and they were never asked for."""

    version: str | Failed
    login: str | Failed
    limits: dict[str, int] | Failed | None = None


def gh_facts(hub: github.GitHub) -> GhFacts:
    """Fetch doctor's facts about gh."""
    version, login = fetched(hub.version), fetched(hub.login)
    return GhFacts(version, login, None if isinstance(login, Failed) else fetched(hub.rate_limits))


def gh_lines(facts: GhFacts) -> list[tuple[str, str]]:
    """Doctor's verdicts on gh, each a status and its text. It reads nothing."""
    lines = [gh_version_check(facts.version)]
    if isinstance(facts.login, Failed):
        return [*lines, ("FAIL", f"gh: {facts.login.error}")]
    lines.append(("PASS" if facts.login == USER else "FAIL", f"gh logged in as {facts.login}"))
    if isinstance(facts.limits, Failed):
        return [*lines, ("FAIL", f"gh: {facts.limits.error}")]
    for name in ("core", "graphql"):
        left = facts.limits[name]
        lines.append(("PASS" if left > LOW_RATE_LIMIT else "WARN", f"gh {name} rate limit: {left} left"))
    return lines


def cmd_doctor(a):
    fails = 0

    def say(status, text):
        nonlocal fails
        fails += status == "FAIL"
        print(f"{status} {text}")

    for status, text in gh_lines(gh_facts(a.hub)):
        say(status, text)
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
    say(*tasks_root_check(tasks_root.root()))
    say("PASS" if ledger.path().exists() else "WARN", f"this machine's ledger {ledger.path()}")
    say("PASS" if shutil.which("npx") else "WARN", "npx for the docs checks (mint)")
    say("PASS" if (SKILLS_DIR / "unslop" / "SKILL.md").exists() else "WARN", "unslop installed next to swarms-tools")
    for status, text in skills_clone_checks(Path.home()):
        say(status, text)
    return 1 if fails else 0


def cmd_council(a):
    message = None
    with tasks_root.access(a.task, None if a.action in ("status", "check") else lambda: message):
        message = run_council(a)


def run_council(a):
    """Run the action. Returns the message to commit it under, or None to leave it on disk: a round is committed
    when it opens and when it closes, and a retry, a decision or a legacy mark right away."""
    task, typed = a.task, a.t.name if a.target_given else None

    def given(count, what):
        if len(a.args) != count:
            raise SystemExit(f"FAIL give {what}")
        return a.args

    def text(path):
        if not Path(path).is_file():
            raise SystemExit(f"FAIL missing {path}")
        return Path(path).read_text(encoding="utf-8")

    if a.action == "legacy":
        number, = given(1, "PR number")
        if not number.isdigit():
            raise SystemExit("FAIL give PR number")
        repo = a.t.repo_for(a.repo).repo
        pr = a.hub.pr(repo, number)
        if pr.state != "OPEN" or pr.author != USER:
            raise SystemExit("FAIL expected my open PR")
        council.mark_legacy(task, a.t.name, [dict(repo=repo, number=int(number))])
        print(f"Marked {task} legacy")
    elif a.action == "init":
        if not (a.source and a.owner and a.issue):
            raise SystemExit("FAIL give --source --owner --issue")
        print(council.init(task, a.t.name, a.source, a.owner, a.issue, a.repo, a.ask_me, a.trigger or [], a.changes))
    elif a.action == "update":
        print(council.update(task, a.trigger or [], a.ask_me, a.changes, typed))
    elif a.action == "save":
        return council.save(task, text(given(1, "reply file")[0]), typed)
    elif a.action == "dispatch":
        print(council.dispatch(task, *given(3, "seat round model"), a.changes, typed))
        return council.opening_line(task)
    elif a.action == "retry":
        print(council.retry(task, *given(2, "seat model"), a.answer, a.unavailable, a.changes, typed))
    elif a.action == "decide":
        if len(a.args) != 2 or not a.question or not (a.answer or "").strip():
            raise SystemExit("FAIL give kind result --question --answer")
        council.decide(task, *a.args, text(a.question), a.answer, a.changes, typed)
    elif a.action == "status":
        print("\n".join(council.status(task, a.changes, typed)))
    else:
        print(council.check(task, a.push, a.changes, typed))
    return f"Council {a.action} for {task.name}" if a.action in ("legacy", "retry", "decide") else None


def direction_permit(hub, t, task, m):
    """The Council record's answer to whether the item may publish this manifest's PRs. A mark for an existing PR
    is judged against what GitHub holds for it, fetched here."""
    want, pr = council.legacy_pr(task), text_gate.prs(m)[0]
    found = posted_pr(hub, pr) if want and len(text_gate.prs(m)) == 1 and pr["repo"] == want["repo"] else None
    return council.may_publish(task, t.name, text_gate.destinations(m), text_gate.security(m),
                               found and {"number": found.number, "state": found.state})


def cmd_publish(a):
    task = Path(a.task).resolve()
    if a.action == "init":
        if text_gate.exists(task):
            raise SystemExit(f"FAIL {task}/publish.json exists already")
        t = a.t
        prs = []
        at_create = t.label_mode == "at-create"
        for repo, branch in ((t.code.repo, a.branch), (t.docs.repo, a.docs_branch)):
            if not branch:
                continue
            fork = f"{USER}/{repo.split('/')[1]}"
            sha = a.hub.head(fork, branch)
            code = repo == t.code.repo
            prs.append({"id": t.name if code else "docs", "repo": repo, "head": f"{USER}:{branch}", "sha": sha,
                        "title": "pr_title.txt" if code else "docs_title.txt",
                        "body": "pr_body.md" if code else "docs_body.md",
                        "relabel_body": "pr_body_relabel.md" if code and t.ai_label else None,
                        **({"labels": []} if code and at_create else {}),
                        "competition": {"terms": [], "removed": None, "allow": []}})
        manifest = {"target": t.name, "item": a.item or "", "brief": a.brief or "", "source": a.source or "",
                    "est_lines": a.est or "", "security": False, "prs": prs}
        print(f"wrote {text_gate.create(task, manifest)}; fill in competition terms{' and labels' if at_create else ''}, "
              "then write the text files it names")
        return 0
    with tasks_root.access(task):
        m, t = load_manifest(task, a.t, a.target_given)
    if a.action == "approve":
        direction_permit(a.hub, t, task, m)
        question = Path(a.question).read_text(encoding="utf-8") if a.question and Path(a.question).is_file() else ""
        seen = dict(RULES_LINE.findall(question))  # the upstream heads whose guidance the question showed
        print("\n".join(text_gate.approve(task, t, question, a.answer, seen)))
        return 0
    lines = publish_checks(a.hub, t, task, m, a.on)
    print("\n".join(lines), flush=True)
    if any(line.startswith("FAIL") for line in lines):
        print("RESULT checks failed, nothing posted")
        return 1
    if a.action == "check":
        print("RESULT checks passed, nothing posted (check only)")
        return 0
    return publish_post(a.hub, t, task, m, a.label_wait)


def cmd_rules(a):
    path = Path(a.lock) if a.lock else RULES_LOCK
    if a.update and installed_clone(Path.home()) in path.resolve().parents:
        raise SystemExit(f"FAIL {path} is in the installed skills clone, which every session reads. Moving the lock "
                         "is a PR: run `swarms.py rules --update` in a worktree of the skills repo, commit the lock "
                         "there and open a PR")
    if a.days is not None:
        print("\n".join(lock_waits(a.hub, SKILLS_DIR.parent, dt.date.today() - dt.timedelta(days=a.days)))
              or f"no guidance change reached the lock in the last {a.days} days")
        return 0
    lock = read_lock(path)
    for name in [a.t.name] if a.target_given else list(TARGETS):
        found = rules_facts(a.hub, name, lock)
        print("\n".join(rules_lines(name, found)), flush=True)
        if a.update:
            lock[name] = {w.repo: w.head for w in found}
    if a.update:
        path.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"moved the lock in {path} to the heads above; open a PR to the skills repo with it")
    return 0


def draft_problems(t: Target, text: str) -> list[str]:
    """What keeps an issue draft from opening: a placeholder, or a disclosure line the target refuses."""
    holes = sorted(set(PLACEHOLDER.findall(strip_code(text))))
    return [p for p in (disclosure_problem(t, text, line_start=True),
                        holes and f"still has placeholders: {' '.join(holes)}") if p]


def open_draft(hub: github.GitHub, t: Target, text: str, repo: str, labels: list[str]) -> tuple[list[str], str]:
    """Check an issue draft and open it on `repo`, unless I have an open issue with its title there.
    Returns (problems, "OPENED <url>" or "EXISTS <url>"); with problems, nothing is opened."""
    # A draft holds the title on its first line, after an optional "# ", then the body.
    title, _, body = text.partition("\n")
    title, body = title.removeprefix("# ").strip(), body.strip() + "\n"
    fails = ([] if title.startswith("[") else ["the first line must be the [TYPE][Symbol][Description] title"]) \
        + draft_problems(t, text) + [p for p in [auto_close_problem(t.side(repo), text)] if p]
    if labels and fails == []:
        # Without triage rights gh may drop a label without a word, so refuse rather than open it unlabeled.
        if not hub.can_label(repo):
            fails.append(f"asks for {', '.join(labels)}, but you can't set labels on {repo} (no triage rights); "
                         "ask a maintainer to add them, or open it without --label and say so")
    if fails:
        return fails, ""
    mine = hub.issues(repo, author=USER, state="open", limit=300)
    same = next((i for i in mine if i.title.strip() == title), None)
    if same:  # a retry after a dropped connection, say
        if same.body.replace("\r\n", "\n").rstrip("\n") != body.rstrip("\n"):
            return ["open issue with same title has a different body"], ""
        return [], f"EXISTS {same.url}"
    return [], f"OPENED {hub.open_issue(repo, title=title, body=body, labels=tuple(labels)).url}"


class IssueRejected(Exception):
    """Leave the tasks write without committing a failed issue attempt."""


def cmd_open_issue(a):
    draft = Path(a.draft)
    task = draft.parent
    try:
        with tasks_root.access(task, f"Record issue for {task.name}"):
            return open_task_issue(a, task, draft)
    except IssueRejected as e:
        print(e)
        return 1


def open_task_issue(a, task, draft):
    t = recorded_target(council.target_name(task), a.t, a.target_given, task / "item.json")
    text, revision = council.issue_to_open(task, a.repo, draft)
    fails, done = open_draft(a.hub, t, text, t.repo_for(a.repo).repo, a.label or [])
    if fails:
        raise IssueRejected("\n".join(f"FAIL {a.draft} {f}" for f in fails))
    council.record_issue(task, int(done.rstrip("/").rsplit("/", 1)[1]), revision)
    print(done)
    return 0


def change_under_review(a):
    """The diff of PR a.number in the target's code repo, or of a.tree's commits since a.base, and a reader for
    its files."""
    if a.number:
        repo = a.t.code.repo
        return a.hub.diff(repo, a.number), lambda path: a.hub.file(repo, path, f"refs/pull/{a.number}/head")
    if not a.tree:
        raise SystemExit("FAIL give a PR number or --tree")
    tree = Path(a.tree).resolve()
    if git(tree, "status", "--porcelain", "--untracked-files=all").stdout.strip():
        print("WARN uncommitted changes aren't counted; commit first")
    base = git(tree, "merge-base", a.base, "HEAD").stdout.strip()
    diff = git(tree, "diff", "--no-renames", "--unified=0", base, "HEAD").stdout.strip()

    def read(path: str) -> str | None:  # from HEAD, like the diff: the working tree can hold later edits
        p = git(tree, "show", f"HEAD:{path}", check=False)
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
    found = copies_for(a.hub, a.t, diff, where, a.base, set(a.allow or []), a.number)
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

    p = sub.add_parser("tasks", help="the tasks repo: pull, sync (commit and push what's written) or wait")
    p.add_argument("action", choices=["pull", "sync", "wait"])
    p.add_argument("leads", nargs="*", help="wait: the lead of each running item, leads/<date>/<file>")
    p.add_argument("--stall", type=float, default=30, help="wait: minutes a council seat may go without a verdict")
    p.add_argument("--limit", type=float, default=60, help="wait: minutes before it gives up")
    p.add_argument("--every", type=float, default=300, help="wait: seconds between checks")
    p.add_argument("-m", "--message", help="sync: the commit message")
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

    p = sub.add_parser("council", help="record and check direction in a task folder")
    p.add_argument("action", choices=["init", "dispatch", "save", "check", "update", "status",
                                      "decide", "retry", "legacy"])
    p.add_argument("task", type=Path)
    p.add_argument("args", nargs="*")
    p.add_argument("--source")
    p.add_argument("--owner")
    p.add_argument("--issue")
    p.add_argument("--repo", choices=["code", "docs"], default="code")
    p.add_argument("--ask-me", action="store_true")
    p.add_argument("--trigger", action="append", choices=council.TRIGGERS)
    p.add_argument("--question", type=Path)
    p.add_argument("--answer")
    p.add_argument("--unavailable", help="the usage limit or sign-in error that stopped the last model")
    p.add_argument("--push", action="store_true")
    p.add_argument("--changes", help="what the council changed in the spec")
    p.set_defaults(func=cmd_council)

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


def main(argv=None, hub: github.GitHub | None = None) -> int:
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
    a.hub = hub or github.Gh()  # GitHub, passed down beside the Target; a test gives its own
    if hasattr(a, "base") and a.command in ("test-budget", "copies", "style"):
        a.base = a.base or f"upstream/{a.t.code.base}"
    if getattr(a, "cmd", None) and a.cmd[:1] == ["--"]:
        a.cmd = a.cmd[1:]
    try:
        return a.func(a) or 0
    except GhError as e:
        print(f"FAIL gh: {e}", file=sys.stderr)
        return 2
    except tasks_root.SyncError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout):  # Windows defaults to its code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    sys.exit(main())
