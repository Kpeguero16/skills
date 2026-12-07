"""Targets and profiles: swarms.py reads each target's facts from swarms/profiles/."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills/swarms-tools/scripts/swarms.py"
spec = importlib.util.spec_from_file_location("swarms_profiles_cli", SCRIPT)
swarms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(swarms)


def repo_with_remote(path: Path, url: str) -> Path:
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "upstream", url], check=True)
    return path


class Targets(unittest.TestCase):
    def test_unknown_target_names_the_known_ones(self):
        with self.assertRaises(SystemExit) as e:
            swarms.main(["today", "--target", "nope"])
        self.assertIn("framework", str(e.exception))

    def test_target_comes_from_the_trees_remotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = repo_with_remote(Path(tmp, "a"), "https://github.com/kyegomez/swarms.git")
            other = repo_with_remote(Path(tmp, "b"), "git@github.com:someone/else.git")
            (tree / "swarms").mkdir()
            self.assertEqual(swarms.detect_target(tree / "swarms"), "framework")
            self.assertIsNone(swarms.detect_target(other))

    def test_api_profile_loads_and_its_trees_are_found(self):
        self.addCleanup(swarms.use_target, "framework")
        self.assertEqual(swarms.use_target("api")["code"]["source"], "api")
        swarms.use_target("framework")
        with tempfile.TemporaryDirectory() as tmp:
            code = repo_with_remote(Path(tmp, "a"), "https://github.com/The-Swarm-Corporation/Swarms-API.git")
            docs = repo_with_remote(Path(tmp, "b"), "git@github.com:The-Swarm-Corporation/swarms-api-docs.git")
            self.assertEqual([swarms.detect_target(code), swarms.detect_target(docs)], ["api", "api"])

    def test_missing_profiles_folder_fails_clearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp, "swarms.py")
            shutil.copy(SCRIPT, copy)
            p = subprocess.run([sys.executable, str(copy), "today"], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("swarms/profiles", p.stderr)

    def test_guard_without_profiles_still_blocks_stash_and_says_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = Path(tmp, "claude/hooks")
            hooks.mkdir(parents=True)
            shutil.copy(ROOT / "claude/hooks/guard.py", hooks)
            run = lambda cmd: subprocess.run([sys.executable, str(hooks / "guard.py")], capture_output=True, text=True,
                                             input=json.dumps({"tool_input": {"command": cmd}, "cwd": tmp}))
            stash, ls = run("git stash"), run("ls")
        self.assertEqual(stash.returncode, 2)
        self.assertEqual(ls.returncode, 1)
        self.assertIn("swarms/profiles", ls.stderr.replace("\\", "/"))

    def test_guard_matches_a_profile_repo_whatever_its_case(self):
        spec = importlib.util.spec_from_file_location("guard_profiles", ROOT / "claude/hooks/guard.py")
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        cmd = "gh pr create --repo The-Swarm-Corporation/swarms-framework-docs --fill"
        self.assertIn("swarms.py publish", guard.check(cmd, Path(tempfile.gettempdir())))


if __name__ == "__main__":
    unittest.main()
