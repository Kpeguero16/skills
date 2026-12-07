"""Targets and profiles: swarms.py and both hooks read each target's facts from swarms/profiles/ through target.py."""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _load import ROOT, script, swarms
from test_target import tree

SCRIPT = ROOT / "skills/swarms-tools/scripts/swarms.py"
guard = script("guard", ROOT / "claude/hooks/guard.py")
session = script("session_hook", ROOT / "claude/hooks/session.py")


def cli_target(where: Path) -> str:
    """The target swarms.py picks for a tree, read off the style check's PASS line, which names its source folder."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        swarms.main(["style", "--tree", str(where), "--all", "."])
    return next(t.name for t in swarms.TARGETS.values() if f"definition under {t.code.source}/" in out.getvalue())


class Targets(unittest.TestCase):
    def test_unknown_target_names_the_known_ones(self):
        with self.assertRaises(SystemExit) as e:
            swarms.main(["today", "--target", "nope"])
        self.assertIn("framework", str(e.exception))

    def test_swarms_py_and_both_hooks_agree_on_a_trees_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            trees = {"remote": tree(Path(tmp, "a"), "https://github.com/The-Swarm-Corporation/Swarms-API.git"),
                     "marker": tree(Path(tmp, "b"), "https://github.com/x/copy", "swarms/structs/__init__.py"),
                     "neither": tree(Path(tmp, "c"), "https://github.com/kyegomez/swarms-foo")}
            found = {kind: (cli_target(path), session.target_name(path), getattr(guard.code_tree(path), "name", ""))
                     for kind, path in trees.items()}
        self.assertEqual(found, {"remote": ("api", "api", "api"), "marker": ("framework", "framework", "framework"),
                                 "neither": ("framework", "", "")})  # swarms.py falls back to the Framework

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

    def test_guard_with_a_broken_profile_still_blocks_stash_and_names_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rel in ("claude/hooks/guard.py", "skills/swarms-tools/scripts/target.py"):
                (Path(tmp) / rel).parent.mkdir(parents=True)
                shutil.copy(ROOT / rel, Path(tmp) / rel)
            (Path(tmp) / "swarms/profiles").mkdir(parents=True)
            (Path(tmp) / "swarms/profiles/api.json").write_text("{", encoding="utf-8")
            run = lambda cmd: subprocess.run([sys.executable, str(Path(tmp) / "claude/hooks/guard.py")], capture_output=True,
                                             text=True, input=json.dumps({"tool_input": {"command": cmd}, "cwd": tmp}))
            stash, ls = run("git stash"), run("ls")
        self.assertEqual((stash.returncode, ls.returncode), (2, 1))
        self.assertIn("api.json", ls.stderr)

    def test_guard_matches_a_profile_repo_whatever_its_case(self):
        cmd = "gh pr create --repo The-Swarm-Corporation/swarms-framework-docs --fill"
        self.assertIn("swarms.py publish", guard.check(cmd, Path(tempfile.gettempdir())))


if __name__ == "__main__":
    unittest.main()
