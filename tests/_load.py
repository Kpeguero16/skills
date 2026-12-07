"""The scripts under test, each loaded once, so every test file shares one copy of each module.

unittest's discover puts this folder on sys.path, so a test file starts with `from _load import swarms, target`.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills/swarms-tools/scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import target  # noqa: E402  (the path above makes it importable)


def script(name: str, path: Path):
    """The module at path, loaded under name the first time and shared after that."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


swarms = script("swarms_cli", SCRIPTS / "swarms.py")
__all__ = ["ROOT", "script", "swarms", "target"]
