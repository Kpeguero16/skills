"""Tests for claude/hooks/session.py, run the way Claude Code runs it, against throwaway git repos."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "claude/hooks/session.py"
RULES = (ROOT / "swarms/RULES.md").read_text(encoding="utf-8")


def repo(path: Path, remote: str = "") -> Path:
    path.mkdir()
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    if remote:
        subprocess.run(["git", "-C", str(path), "remote", "add", "upstream", remote], check=True)
    return path


def session(cwd: Path) -> str:
    event = json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(cwd)})
    p = subprocess.run([sys.executable, str(HOOK)], input=event.encode(), capture_output=True, check=True)
    return p.stdout.decode("utf-8")


class Session(unittest.TestCase):
    def test_house_rules_load_only_in_a_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            framework = repo(Path(tmp, "swarms"), "https://github.com/kyegomez/swarms.git")
            api = repo(Path(tmp, "api"), "git@github.com:The-Swarm-Corporation/Swarms-API.git")
            self.assertIn(RULES, session(framework))
            self.assertIn(RULES, session(api))
            self.assertEqual(session(repo(Path(tmp, "car-manager"), "https://github.com/x/car-manager")), "")
            self.assertEqual(session(repo(Path(tmp, "fork"), "https://github.com/x/kyegomez-swarms")), "")
            self.assertEqual(session(Path(tmp)), "")  # not a git repo

    def test_house_rules_fit_a_session_hook(self):
        self.assertLess(len(RULES), 10_000)
