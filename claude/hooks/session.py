#!/usr/bin/env python3
"""SessionStart hook: keep the skills clone current, and in a Swarms target print the house rules and any warnings.

Every session first fast-forwards the installed skills clone (scripts/install.py's update(), at most a few
seconds of network time). Claude Code adds what a SessionStart hook prints to the session's context, up to
10,000 characters. Outside a target the hook prints nothing, so other projects see no Swarms text. It never
blocks a session: a failure prints nothing and exits 0.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "swarms/RULES.md"
PROFILES_DIR = ROOT / "swarms/profiles"
# The API's repos until #51 adds swarms/profiles/api.json; a profile named api replaces this.
API_REPOS = ("the-swarm-corporation/swarms-api", "the-swarm-corporation/swarms-api-docs")


def load_targets() -> dict[str, tuple[str, ...]]:
    """The code repo and docs repo of each target, lower-cased, from swarms/profiles/ as guard.py reads them."""
    targets = {f.stem: tuple(json.loads(f.read_text(encoding="utf-8"))[part]["repo"].lower() for part in ("code", "docs"))
               for f in sorted(PROFILES_DIR.glob("*.json"))}
    targets.setdefault("api", API_REPOS)
    return targets


def target(cwd: Path) -> str:
    """The target whose repo is one of cwd's git remotes, or "" when none is."""
    try:
        p = subprocess.run(["git", "-C", str(cwd), "remote", "-v"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    remotes = p.stdout.lower() if p.returncode == 0 else ""
    for name, repos in load_targets().items():
        if any(re.search(rf"[/:]{re.escape(r)}(\.git)?(\s|$)", remotes) for r in repos):
            return name
    return ""


def installer():
    spec = importlib.util.spec_from_file_location("install", ROOT / "scripts/install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def warnings(cwd: Path) -> list[str]:
    """Lines to show above the house rules: why the skills may not be the clone's origin/main."""
    return [f"Warning: {p}" for p in installer().problems(Path.home(), ROOT)]


def context(cwd: Path) -> str:
    if not target(cwd):
        return ""
    return "\n".join([*warnings(cwd), RULES.read_text(encoding="utf-8")])


def main() -> int:
    try:
        event = json.loads(sys.stdin.read() or "{}")
        installer().update(Path.home(), ROOT)
        text = context(Path(event.get("cwd") or Path.cwd()))
    except Exception:  # a broken hook must not stop the session
        return 0
    sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
