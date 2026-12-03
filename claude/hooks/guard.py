#!/usr/bin/env python3
"""PreToolUse hook for Bash and PowerShell: turns the AGENTS.md rules that can't be undone into blocks.

- `git stash` anywhere. Other sessions share the stash.
- In a swarms main clone, git that changes the checkout: checkout, switch, reset, rebase and the like.
- `gh pr merge` on swarms or swarms docs. Kye merges.
- `gh pr create` and `gh issue create` on those repos. They go out through `swarms.py publish` and `open-issue`.
- python, pytest or uv inside a swarms tree, except through `swarms.py`, whose `run` keeps telemetry off
  and the model keys blank. On Windows, where Claude Code has no sandbox, this is the only enforcement.
- `git push` from a swarms worktree whose commits fail `swarms.py test-budget` or `style`.
  A command holding the comment `# budget-override: <reason>` skips this check, for a full stop run
  that will explain the failure in the approval question.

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
SWARMS_REPOS = ("kyegomez/swarms", "the-swarm-corporation/swarms-framework-docs")
# git subcommands that change the main clone's checkout, index or refs. fetch and worktree stay allowed.
MAIN_CLONE_BLOCKED = {"checkout", "switch", "reset", "rebase", "merge", "pull", "commit", "cherry-pick",
                      "revert", "restore", "clean", "am", "apply", "rm", "mv", "push", "tag"}
PYTHONS = {"python", "python3", "py", "pytest", "uv", "uvx"}
SEPARATORS =re.compile(r"&&|\|\||[;|\n]")
OVERRIDE = re.compile(r"#\s*budget-override:\s*\S")


def tokens(part: str) -> list[str]:
    # Non-POSIX mode keeps Windows backslashes; it leaves quotes on, so strip them here.
    try:
        words = shlex.split(part, posix=False)
    except ValueError:
        words = part.split()
    return [w[1:-1] if len(w) >= 2 and w[0] == w[-1] and w[0] in "\"'" else w for w in words]


def strip_env(words: list[str]) -> list[str]:
    """Drop leading VAR=value assignments and `&` (PowerShell's call operator)."""
    while words and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]) or words[0] == "&"):
        words = words[1:]
    return words


def git_parts(words: list[str], cwd: Path) -> tuple[Path, str, list[str]]:
    """The directory git runs in, its subcommand and the arguments after it."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        if words[i] == "-C" and i + 1 < len(words):
            cwd = (cwd / os.path.expanduser(words[i + 1])).resolve()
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


def swarms_remote(cwd: Path) -> bool:
    remotes = run_git(cwd, "remote", "-v").lower()
    return any(repo in remotes for repo in SWARMS_REPOS)


def is_main_clone(cwd: Path) -> bool:
    """A swarms clone's main working tree, as opposed to a linked worktree."""
    dirs = run_git(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir").splitlines()
    return len(dirs) == 2 and Path(dirs[0]) == Path(dirs[1]) and swarms_remote(cwd)


def swarms_tree(cwd: Path) -> bool:
    """A clone or worktree of kyegomez/swarms, where python would import swarms from the tree."""
    return "kyegomez/swarms.git" in run_git(cwd, "remote", "-v").lower() or (cwd / "swarms/structs").is_dir()


def gh_repo(words: list[str]) -> str:
    for i, w in enumerate(words):
        if w in ("-R", "--repo") and i + 1 < len(words):
            return words[i + 1].lower()
        if w.startswith("--repo="):
            return w.split("=", 1)[1].lower()
    return ""


def targets_swarms(words: list[str], cwd: Path) -> bool:
    repo = gh_repo(words)
    if repo:
        return any(repo.endswith(r) for r in SWARMS_REPOS)
    return swarms_remote(cwd)


def push_gate(cwd: Path) -> str:
    """Run test-budget and style on a swarms worktree's commits; return the failures, or ''."""
    if "kyegomez/swarms" not in run_git(cwd, "remote", "-v").lower() or not SWARMS_TOOLS.exists():
        return ""
    top = run_git(cwd, "rev-parse", "--show-toplevel") or str(cwd)
    failed = []
    for check in ("test-budget", "style"):
        p = subprocess.run([sys.executable, str(SWARMS_TOOLS), check, "--tree", top],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode != 0:
            failed.append(f"$ swarms.py {check} --tree {top}\n{(p.stdout + p.stderr).strip()}")
    return "\n\n".join(failed)


def check(command: str, cwd: Path) -> str:
    """The reason to block this command, or '' to allow it."""
    for part in SEPARATORS.split(command):
        words = strip_env(tokens(part.strip()))
        if not words:
            continue
        exe = Path(words[0]).name.lower().removesuffix(".exe")
        if exe in ("cd", "set-location", "pushd", "sl") and len(words) > 1:
            cwd = (cwd / os.path.expanduser(words[1])).resolve()
            continue
        if exe == "git":
            where, sub, rest = git_parts(words, cwd)
            if sub == "stash":
                return "git stash is shared with other sessions (AGENTS.md). Commit to a temporary branch instead."
            if sub in MAIN_CLONE_BLOCKED and is_main_clone(where):
                return (f"git {sub} in the swarms main clone {where}. Other sessions and scheduled jobs share it; "
                        "run only fetch and worktree there, and work in a worktree (AGENTS.md).")
            if sub == "push" and not OVERRIDE.search(command):
                failures = push_gate(where)
                if failures:
                    return ("The commits fail the swarms checks, so this push is blocked. Fix the lines named "
                            "below, commit and push again. In a full stop run that will explain a test-budget "
                            "failure in the approval question, add `# budget-override: <reason>` to the command.\n\n"
                            + failures)
        elif exe in PYTHONS and not any(w.endswith("swarms.py") for w in words) and swarms_tree(cwd):
            return ("Run swarms code through `swarms.py run --tree <tree> -- <command>` (verify-swarms). It turns "
                    "telemetry off, blanks the API keys and checks swarms imports from the tree under test.")
        elif exe == "gh" and len(words) >= 3:
            area, verb = words[1], words[2]
            if (area, verb) == ("pr", "merge") and targets_swarms(words, cwd):
                return "Kye is the only one who merges swarms and swarms docs PRs (AGENTS.md)."
            if (area, verb) in (("pr", "create"), ("issue", "create")) and targets_swarms(words, cwd):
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
