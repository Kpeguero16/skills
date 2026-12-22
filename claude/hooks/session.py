#!/usr/bin/env python3
"""SessionStart hook: keep the skills clone current, and in a Swarms target print the house rules and any warnings.

Every session first fast-forwards the installed skills clone (scripts/install.py's update(), at most a few
seconds of network time). Claude Code adds what a SessionStart hook prints to the session's context, up to
10,000 characters. Outside a target the hook prints nothing, so other projects see no Swarms text. That includes
the warning that the skills clone is dirty, diverged or off main and so wasn't updated: it shows in the next
session in a target, and `swarms.py doctor` fails on it. It never blocks a session: a failure prints nothing and
exits 0.
"""
from __future__ import annotations

import functools
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "swarms/RULES.md"
SCRIPTS = ROOT / "skills/swarms-tools/scripts"


def target_of(cwd: Path):
    """The Target of the git tree holding cwd, as swarms.py and guard.py find it, or None."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    import target

    found, _ = target.load().of_tree(cwd)
    return found


def target_name(cwd: Path) -> str:
    """That Target's name, or "" when the tree has none."""
    found = target_of(cwd)
    return found.name if found else ""


def model_warning(t, model: str) -> list[str]:
    """A line for a session on a model the target's maintainer refuses, so it stops before it does the work."""
    import models

    why = next((w for c in models.named(model) if (w := models.refusal(c, t.models))), "")
    return [f"Warning: this session runs on {why}. Don't edit, commit, rebase or push a Swarms branch from it: Kye closes the "
            f"PR, and the guard hook blocks the push. Tell Khalil to start the thread on `{t.start_model}`."] if why else []


@functools.cache
def installer():
    spec = importlib.util.spec_from_file_location("install", ROOT / "scripts/install.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def warnings() -> list[str]:
    """Lines to show above the house rules: why the skills may not be the clone's origin/main."""
    return [f"Warning: {p}" for p in installer().problems(Path.home(), ROOT)]


def context(cwd: Path, model: str = "") -> str:
    found = target_of(cwd)
    if not found:
        return ""
    return "\n".join([*model_warning(found, model), *warnings(), RULES.read_text(encoding="utf-8")])


def main() -> int:
    try:
        event = json.loads(sys.stdin.read() or "{}")
        installer().update(Path.home(), ROOT)
        text = context(Path(event.get("cwd") or Path.cwd()), event.get("model") or "")
    except Exception:  # a broken hook must not stop the session
        return 0
    sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
