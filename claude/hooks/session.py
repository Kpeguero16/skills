#!/usr/bin/env python3
"""SessionStart hook: in a clone or worktree of a Swarms target, print the house rules and any warnings.

Claude Code adds what a SessionStart hook prints to the session's context, up to 10,000 characters.
Anywhere else the hook prints nothing, so other projects see no Swarms text. It never blocks a
session: a failure prints nothing and exits 0.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "swarms/RULES.md"
# The code repo and docs repo of each target, lower-cased. Until swarms/profiles/ exists, these are the
# only place the hook learns what a target is.
TARGETS = {
    "framework": ("kyegomez/swarms", "the-swarm-corporation/swarms-framework-docs"),
    "api": ("the-swarm-corporation/swarms-api", "the-swarm-corporation/swarms-api-docs"),
}


def target(cwd: Path) -> str:
    """The target whose repo is one of cwd's git remotes, or "" when none is."""
    try:
        p = subprocess.run(["git", "-C", str(cwd), "remote", "-v"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    remotes = p.stdout.lower() if p.returncode == 0 else ""
    for name, repos in TARGETS.items():
        if any(re.search(rf"[/:]{re.escape(r)}(\.git)?(\s|$)", remotes) for r in repos):
            return name
    return ""


def warnings(cwd: Path) -> list[str]:
    """Lines to show above the house rules, such as an install or rules watch warning. None yet."""
    return []


def context(cwd: Path) -> str:
    if not target(cwd):
        return ""
    return "\n".join([*warnings(cwd), RULES.read_text(encoding="utf-8")])


def main() -> int:
    try:
        event = json.loads(sys.stdin.read() or "{}")
        text = context(Path(event.get("cwd") or Path.cwd()))
    except Exception:  # a broken hook must not stop the session
        return 0
    sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
