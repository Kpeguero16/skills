#!/usr/bin/env python3
"""Merge claude/settings.json into ~/.claude/settings.json. Run once per machine, and again after it changes.

- permissions.deny and the autoMode lists: adds the entries that aren't there yet, keeps everything else.
- hooks: replaces this repo's guard hook (any hook whose command names guard.py) and keeps the rest.
- sandbox: only on macOS and Linux. Claude Code doesn't sandbox on native Windows.

    python3 scripts/install_claude.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRAGMENT = ROOT / "claude/settings.json"
GUARD = ROOT / "claude/hooks/guard.py"


def union(have: list, add: list) -> list:
    return have + [x for x in add if x not in have]


def merge(settings: dict, fragment: dict, platform: str) -> dict:
    out = json.loads(json.dumps(settings))
    perms = out.setdefault("permissions", {})
    perms["deny"] = union(perms.get("deny", []), fragment["permissions"]["deny"])
    auto = out.setdefault("autoMode", {})
    for key, entries in fragment["autoMode"].items():
        auto[key] = union(auto.get(key, []), entries)
    command = f'"{Path(sys.executable).as_posix()}" "{GUARD.as_posix()}"'
    hooks = out.setdefault("hooks", {})
    for event, groups in fragment["hooks"].items():
        kept = [g for g in hooks.get(event, [])
                if not any("guard.py" in h.get("command", "") for h in g.get("hooks", []))]
        for g in groups:
            kept.append({**g, "hooks": [{**h, "command": h["command"].replace("{guard}", command)}
                                        for h in g["hooks"]]})
        hooks[event] = kept
    if platform != "win32":
        out["sandbox"] = {**out.get("sandbox", {}), **fragment["sandbox_macos_linux"]}
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the merged settings instead of writing them")
    parser.add_argument("--settings", default=str(Path.home() / ".claude/settings.json"))
    a = parser.parse_args()
    path = Path(a.settings)
    current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    merged = merge(current, json.loads(FRAGMENT.read_text(encoding="utf-8")), sys.platform)
    text = json.dumps(merged, indent=2) + "\n"
    if a.dry_run:
        print(text)
        return 0
    if path.exists():
        path.with_suffix(".json.bak").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(f"wrote {path}" + (" (backup in settings.json.bak)" if path.with_suffix(".json.bak").exists() else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
