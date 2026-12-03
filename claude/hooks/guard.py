#!/usr/bin/env python3
"""PreToolUse hook for Bash and PowerShell: turns the AGENTS.md rules that can't be undone into blocks.

- `git stash` anywhere. Other sessions share the stash.
- In a swarms main clone, any git but `fetch`, `worktree` and read-only commands.
- `gh pr merge` on swarms or swarms docs. Kye merges.
- `gh pr create` and `gh issue create` on those repos. They go out through `swarms.py publish` and `open-issue`.
- python, pytest or uv inside a swarms tree, except running `swarms.py` (or `$T`), whose `run` keeps
  telemetry off and the model keys blank. On Windows, where Claude Code has no sandbox, this is the only
  enforcement.
- `git push` from a swarms worktree whose commits fail `swarms.py test-budget` or `style`. A guarded push
  sends `HEAD`, the commits the checks saw. A comment `# budget-override: <reason>` at the end of the push
  skips the checks, for a full stop run that will explain the failure in the approval question.

Exit 2 blocks the call and sends stderr back to Claude; exit 0 lets it through. It reads the command
text, so it is a guard against mistakes, not a sandbox: a script that runs git on its own isn't seen.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

SWARMS_TOOLS = Path(__file__).resolve().parents[2] / "skills/swarms-tools/scripts/swarms.py"
SWARMS = "kyegomez/swarms"
DOCS = "the-swarm-corporation/swarms-framework-docs"
# git that only reads, allowed in a main clone next to fetch and worktree.
READ_ONLY = {"fetch", "worktree", "status", "log", "show", "diff", "rev-parse", "rev-list", "ls-files",
             "ls-remote", "grep", "blame", "cat-file", "merge-base", "describe", "for-each-ref", "show-ref",
             "shortlog", "check-ignore", "version", "help", ""}
READ_ONLY_ARGS = {"branch": {"--list", "-l", "-a", "-r", "-v", "-vv", "--show-current", "--all", "--remotes"},
                  "remote": {"-v", "--verbose", "get-url", "show"},
                  "config": {"--get", "--get-all", "--list", "-l", "--get-regexp"}}
PYTHONS = {"python", "python3", "py", "pytest", "uv", "uvx"}
PUNCT = "();&|\n"  # command separators
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\s*(?=\n|$)", re.S)
OVERRIDE = re.compile(r"(?m)\bgit\s+push\b[^\n#]*\s#\s*budget-override:\s*[^\s\"']+[^\"'\n]*$")
HERESTRING = re.compile(r"@(['\"])\r?\n.*?\r?\n\1@", re.S)


def segments(command: str) -> list[list[str]]:
    """Each simple command's words. Quoted text and heredoc bodies stay inside their word, so a commit
    message that mentions `git stash` isn't a command. Backslashes become slashes first, which keeps
    Windows paths whole."""
    command = HERESTRING.sub("''", HEREDOC.sub("''", command)).replace("\\", "/")
    lex = shlex.shlex(command, posix=True, punctuation_chars=PUNCT)
    lex.whitespace = " \t\r"
    lex.wordchars += "~-./:$={}[]@%+,*?!^"
    out, words = [], []
    try:
        toks = list(lex)
    except ValueError:  # an unclosed quote: fall back to whitespace
        toks = command.split()
    for tok in toks:
        if tok and set(tok) <= set(PUNCT):
            out.append(words)
            words = []
        else:
            words.append(tok)
    out.append(words)
    return [w for w in out if w]


def local_path(base: Path, raw: str) -> Path:
    raw = os.path.expanduser(raw)
    if os.name == "nt":  # Git Bash spells C:\x as /c/x
        raw = re.sub(r"^/([a-zA-Z])(/|$)", lambda m: m.group(1) + ":/", raw)
    return (base / raw).resolve()


def strip_env(words: list[str]) -> tuple[dict[str, str], list[str]]:
    """Leading VAR=value assignments, and the words after them and PowerShell's `&`."""
    env = {}
    while words and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]) or words[0] == "&"):
        if words[0] != "&":
            k, v = words[0].split("=", 1)
            env[k] = v
        words = words[1:]
    return env, words


def git_parts(words: list[str], cwd: Path) -> tuple[Path, str, list[str]]:
    """The directory git runs in, its subcommand and the arguments after it."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C" and i + 1 < len(words):
            cwd = local_path(cwd, words[i + 1])
            i += 2
        elif words[i] in ("-c", "--git-dir", "--work-tree") and i + 1 < len(words):
            i += 2
        else:
            i += 1
    return cwd, (words[i] if i < len(words) else ""), words[i + 1:]


def run_git(cwd: Path, *args: str) -> str:
    try:
        p = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def names(text: str, repo: str) -> bool:
    """Whether a remote list, URL or OWNER/REPO names this repo exactly, with or without .git."""
    return re.search(rf"(^|[/:\s]){re.escape(repo)}(\.git)?(/|\s|$)", text.lower()) is not None


def remotes(cwd: Path) -> str:
    return run_git(cwd, "remote", "-v")


def is_main_clone(cwd: Path) -> bool:
    """A swarms clone's main working tree, as opposed to a linked worktree."""
    dirs = run_git(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir").splitlines()
    r = remotes(cwd)
    return len(dirs) == 2 and Path(dirs[0]) == Path(dirs[1]) and (names(r, SWARMS) or names(r, DOCS))


def swarms_tree(cwd: Path) -> bool:
    """A clone or worktree of kyegomez/swarms, where python would import swarms from the tree."""
    top = run_git(cwd, "rev-parse", "--show-toplevel")
    return names(remotes(cwd), SWARMS) or bool(top and (Path(top) / "swarms/structs").is_dir())


def read_only(sub: str, rest: list[str]) -> bool:
    if sub in READ_ONLY:
        return True
    if sub in READ_ONLY_ARGS:
        return not rest or rest[0] in READ_ONLY_ARGS[sub] or (sub == "branch" and rest[0] == "--contains")
    return False


def targets_swarms(words: list[str], env: dict[str, str], cwd: Path) -> bool:
    """gh's target: --repo, GH_REPO, a PR or issue URL, else the repo in cwd."""
    explicit = [env.get("GH_REPO", "")]
    for i, w in enumerate(words):
        if w in ("-R", "--repo") and i + 1 < len(words):
            explicit.append(words[i + 1])
        elif w.startswith("--repo="):
            explicit.append(w.split("=", 1)[1])
        elif "github.com/" in w:
            explicit.append(w.split("github.com/", 1)[1])
    explicit = [e for e in explicit if e]
    if explicit:
        return any(names(e, SWARMS) or names(e, DOCS) for e in explicit)
    r = remotes(cwd)
    return names(r, SWARMS) or names(r, DOCS)


def push_sources(rest: list[str]) -> list[str]:
    """The source side of each refspec in `git push <args>`, '' for a delete."""
    args = [a for a in rest if not a.startswith("-")]
    return [spec.lstrip("+").split(":", 1)[0] for spec in args[1:]]


def push_gate(cwd: Path) -> str:
    """Run test-budget and style on a swarms worktree's commits; return the failures, or ''."""
    top = run_git(cwd, "rev-parse", "--show-toplevel") or str(cwd)
    failed = []
    for check in ("test-budget", "style"):
        p = subprocess.run([sys.executable, str(SWARMS_TOOLS), check, "--tree", top],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode != 0:
            failed.append(f"$ swarms.py {check} --tree {top}\n{(p.stdout + p.stderr).strip()}")
    return "\n\n".join(failed)


def python_script(words: list[str]) -> str:
    """The script a python command runs: the first argument that isn't an option (`-m` counts as none)."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        if words[i] in ("-m", "-c"):
            return ""
        i += 1
    return words[i] if i < len(words) else ""


def check(command: str, cwd: Path) -> str:
    """The reason to block this command, or '' to allow it."""
    for words in segments(command):
        env, words = strip_env(words)
        if not words:
            continue
        exe = Path(words[0]).name.lower().removesuffix(".exe")
        if exe in ("cd", "set-location", "pushd", "sl") and len(words) > 1:
            cwd = local_path(cwd, words[1])
            continue
        if exe == "git":
            where, sub, rest = git_parts(words, cwd)
            if sub == "stash":
                return "git stash is shared with other sessions (AGENTS.md). Commit to a temporary branch instead."
            if not read_only(sub, rest) and is_main_clone(where):
                return (f"git {sub} in the swarms main clone {where}. Other sessions and scheduled jobs share it; "
                        "run only fetch and worktree there, and work in a worktree (AGENTS.md).")
            if sub == "push" and names(remotes(where), SWARMS) and SWARMS_TOOLS.exists():
                if any(src not in ("", "HEAD") for src in push_sources(rest)):
                    return ("Push `HEAD` from the worktree (`git push origin HEAD:refs/heads/<branch>`), so the "
                            "test-budget and style checks see the commits that go out.")
                if not OVERRIDE.search(command):
                    failures = push_gate(where)
                    if failures:
                        return ("The commits fail the swarms checks, so this push is blocked. Fix the lines named "
                                "below, commit and push again. In a full stop run that will explain a test-budget "
                                "failure in the approval question, end the push with "
                                "`# budget-override: <reason>`.\n\n" + failures)
        elif exe in PYTHONS and swarms_tree(cwd):
            script = python_script(words) if exe in ("python", "python3", "py") else ""
            if not (script.endswith("swarms.py") or script in ("$T", "${T}")):
                return ("Run swarms code through `swarms.py run --tree <tree> -- <command>` (verify-swarms). It "
                        "turns telemetry off, blanks the API keys and checks swarms imports from the tree under test.")
        elif exe == "gh" and len(words) >= 3:
            area, verb = words[1], words[2]
            if (area, verb) == ("pr", "merge") and targets_swarms(words, env, cwd):
                return "Kye is the only one who merges swarms and swarms docs PRs (AGENTS.md)."
            if (area, verb) in (("pr", "create"), ("issue", "create")) and targets_swarms(words, env, cwd):
                return (f"gh {area} create on a swarms repo skips the approval checks. Use "
                        "`swarms.py publish` for PRs and `swarms.py open-issue` for issues.")
    return ""


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    command = (event.get("tool_input") or {}).get("command") or ""
    reason = check(command, Path(event.get("cwd") or os.getcwd()))
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
