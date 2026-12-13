"""cleanup removes every git worktree under a run folder, whichever repo owns it, and no other."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import swarms


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


def repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / "f.txt").write_text("x\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")
    return path


def listed(clone: Path) -> list[Path]:
    return [Path(line[9:]).resolve() for line in git(clone, "worktree", "list", "--porcelain").splitlines()
            if line.startswith("worktree ")]


class Cleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.known, self.foreign = repo(self.base / "known"), repo(self.base / "foreign")
        self.run_dir = self.base / "run"
        clones = mock.patch.object(swarms, "every_clone", return_value=[self.known])
        clones.start()
        self.addCleanup(clones.stop)

    def test_a_foreign_repos_worktree_in_the_run_is_removed_and_one_outside_it_kept(self):
        git(self.known, "worktree", "add", "-q", "--detach", str(self.run_dir / "pr-1"))
        git(self.foreign, "worktree", "add", "-q", "--detach", str(self.run_dir / "by-hand"))
        git(self.foreign, "worktree", "add", "-q", "--detach", str(self.run_dir / "nested/deeper"))
        outside = self.base / "other-session"
        git(self.foreign, "worktree", "add", "-q", "--detach", str(outside))
        lines = swarms.cleanup(self.run_dir)
        self.assertEqual(lines, [f"removed 3 worktrees and {self.run_dir}"])
        self.assertFalse(self.run_dir.exists())
        self.assertEqual(listed(self.known), [self.known])
        self.assertEqual(listed(self.foreign), [self.foreign, outside])
        self.assertTrue(outside.exists())

    def test_a_worktree_it_cant_remove_keeps_the_folder_and_is_named(self):
        broken = self.run_dir / "broken"
        broken.mkdir(parents=True)
        (broken / ".git").write_text("gitdir: " + str(self.base / "gone" / "worktrees" / "broken") + "\n",
                                     encoding="utf-8")
        lines = swarms.cleanup(self.run_dir)
        self.assertTrue(self.run_dir.exists())
        self.assertTrue(any(str(broken) in line for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
