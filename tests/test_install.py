"""Tests for scripts/install.py and the session hook's fast-forward, in a fake home against a throwaway clone."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("install", ROOT / "scripts/install.py")
install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(install)


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        seed = self.tmp / "seed"  # this repo's files as they are now, committed or not
        for part in ("skills", "scripts", "claude", "global", "swarms"):
            shutil.copytree(ROOT / part, seed / part, ignore=shutil.ignore_patterns("__pycache__"))
        git(seed.parent, "init", "-q", "-b", "main", str(seed))
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "seed")
        git(self.tmp, "clone", "-q", "--bare", str(seed), "origin.git")
        self.home = self.tmp / "home"
        self.clone = self.home / "skills"
        git(self.tmp, "clone", "-q", str(self.tmp / "origin.git"), str(self.clone))
        # The old install: copies from npx, symlinks to them for Claude, an import of the repo's AGENTS.md.
        agents = self.home / ".agents/skills"
        shutil.copytree(seed / "skills/unslop", agents / "unslop")
        (self.home / ".claude/skills").mkdir(parents=True)
        os.symlink(agents / "unslop", self.home / ".claude/skills/unslop", target_is_directory=True)
        (self.home / ".claude/CLAUDE.md").write_text("Be brief.\n@~/skills/AGENTS.md\n", encoding="utf-8")
        (self.home / ".agents/.skill-lock.json").write_text(json.dumps({"skills": {
            "unslop": {"source": "Kpeguero16/skills"}, "other": {"source": "x/y"}}}), encoding="utf-8")

    def push_a_commit(self):
        other = self.tmp / "other"
        git(self.tmp, "clone", "-q", str(self.tmp / "origin.git"), str(other))
        (other / "new.txt").write_text("x\n", encoding="utf-8")
        git(other, "add", ".")
        git(other, "commit", "-q", "-m", "merged PR")
        git(other, "push", "-q", "origin", "main")
        return git(other, "rev-parse", "HEAD")

    def test_install_links_every_skill_and_is_idempotent(self):
        install.install(self.home, self.clone)
        names = sorted(p.name for p in (self.clone / "skills").iterdir())
        for root in (".agents/skills", ".claude/skills"):
            for name in names:
                self.assertEqual((self.home / root / name).resolve(), (self.clone / "skills" / name).resolve())
        self.assertTrue(any((self.home / ".agents").glob("replaced-*/agents/unslop/SKILL.md")))  # the copy is kept
        claude_md = (self.home / ".claude/CLAUDE.md").read_text(encoding="utf-8")
        self.assertEqual(claude_md, "Be brief.\n@~/skills/global/AGENTS.md\n")
        self.assertEqual((self.home / ".codex/AGENTS.md").read_text(encoding="utf-8"),
                         (self.clone / "global/AGENTS.md").read_text(encoding="utf-8"))
        lock = json.loads((self.home / ".agents/.skill-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(list(lock["skills"]), ["other"])  # npx update no longer writes into the clone
        settings = (self.home / ".claude/settings.json").read_text(encoding="utf-8")
        self.assertIn((self.clone / "claude/hooks/session.py").as_posix(), settings)
        self.assertEqual(install.problems(self.home, self.clone), [])
        install.install(self.home, self.clone)
        self.assertEqual((self.home / ".claude/CLAUDE.md").read_text(encoding="utf-8"), claude_md)
        self.assertEqual(install.problems(self.home, self.clone), [])

    def test_session_fast_forwards_a_clean_clone(self):
        install.install(self.home, self.clone)
        head = self.push_a_commit()
        event = json.dumps({"cwd": str(self.tmp)})
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        hook = self.clone / "claude/hooks/session.py"
        p = subprocess.run([sys.executable, str(hook)], input=event, capture_output=True, text=True, env=env)
        self.assertEqual((p.returncode, p.stdout), (0, ""))  # not a target: nothing printed
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), head)

    def test_a_dirty_or_diverged_clone_is_left_alone_and_reported(self):
        install.install(self.home, self.clone)
        (self.clone / "README.md").write_text("local edit\n", encoding="utf-8")
        git(self.clone, "add", "README.md")
        before = git(self.clone, "rev-parse", "HEAD")
        self.push_a_commit()
        install.update(self.home, self.clone)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), before)
        self.assertIn("uncommitted", " ".join(install.problems(self.home, self.clone)))
        git(self.clone, "commit", "-q", "-m", "local")
        install.update(self.home, self.clone)
        self.assertIn("diverged", " ".join(install.problems(self.home, self.clone)))

    def test_problems_name_a_clone_that_is_behind(self):
        install.install(self.home, self.clone)
        git(self.clone, "checkout", "-q", "-b", "work")
        self.push_a_commit()
        install.update(self.home, self.clone)
        self.assertIn("1 commit behind origin/main", " ".join(install.problems(self.home, self.clone)))

    def test_settings_merge_without_duplicates(self):
        fragment = json.loads((ROOT / "claude/settings.json").read_text(encoding="utf-8"))
        mine = {"model": "opus", "permissions": {"deny": ["Bash(rm -rf /)"]},
                "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "lint"}]}]}}
        once = install.merge(mine, fragment, ROOT)
        self.assertEqual(install.merge(once, fragment, ROOT), once)
        self.assertEqual(once["model"], "opus")
        self.assertEqual(once["permissions"]["deny"][0], "Bash(rm -rf /)")
        self.assertEqual(len(once["hooks"]["PreToolUse"]), 2)
        mine["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "other/guard.py"})
        twice = install.merge(install.merge(mine, fragment, ROOT), fragment, ROOT)
        self.assertEqual(len(twice["hooks"]["PreToolUse"][0]["hooks"]), 2)
