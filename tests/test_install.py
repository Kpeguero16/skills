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
from _load import swarms  # noqa: E402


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
        (self.home / ".codex").mkdir()
        (self.home / ".codex/AGENTS.md").write_text("PC notes\n", encoding="utf-8")
        install.install(self.home, self.clone)
        names = sorted(p.name for p in (self.clone / "skills").iterdir())
        for root in (".agents/skills", ".claude/skills"):
            for name in names:
                self.assertEqual((self.home / root / name).resolve(), (self.clone / "skills" / name).resolve())
        self.assertTrue(any((self.home / ".agents").glob("replaced-*/agents/unslop/SKILL.md")))  # the copy is kept
        old = (self.home / ".agents").glob("replaced-*/codex/AGENTS.md")
        self.assertEqual([p.read_text(encoding="utf-8") for p in old], ["PC notes\n"])  # the PC's own file is kept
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

    def test_antigravity_gets_links_only_where_it_is_installed(self):
        install.install(self.home, self.clone)
        self.assertFalse((self.home / ".gemini").exists())  # no Antigravity, so no folder for it
        (self.home / ".gemini/config").mkdir(parents=True)
        self.assertIn("~/.gemini/config/skills/", install.problems(self.home, self.clone)[0])
        install.install(self.home, self.clone)
        for name in install.skills(self.clone):
            self.assertEqual((self.home / ".gemini/config/skills" / name).resolve(),
                             (self.clone / "skills" / name).resolve())
        self.assertEqual(install.problems(self.home, self.clone), [])

    def test_installer_refuses_a_worktree_or_temp_clone_without_force(self):
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        worktree = self.tmp / "worktree"
        git(self.clone, "worktree", "add", "-q", "--detach", str(worktree))
        run = lambda clone, *args: subprocess.run([sys.executable, str(clone / "scripts/install.py"), *args],
                                                  capture_output=True, text=True, env=env)
        self.assertIn("worktree", run(worktree).stderr)
        self.assertIn("temp", run(self.clone).stderr)  # the test's clone is in the temp folder
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())
        self.assertEqual(run(self.clone, "--force").returncode, 0)
        self.assertTrue((self.home / ".codex/AGENTS.md").exists())

    def session(self, cwd):
        event = json.dumps({"cwd": str(cwd)})
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        hook = self.clone / "claude/hooks/session.py"
        p = subprocess.run([sys.executable, str(hook)], input=event, capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0)
        return p.stdout

    def test_session_fast_forwards_a_clean_clone(self):
        install.install(self.home, self.clone)
        head = self.push_a_commit()
        self.assertEqual(self.session(self.tmp), "")  # not a target: nothing printed
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), head)

    def test_the_installer_reads_git_through_the_target_module_without_importing_it_as_target(self):
        """The session hook imports target after update(), so it reads the file the fast-forward left."""
        code = ("import sys, importlib.util as u; from pathlib import Path\n"
                f"spec = u.spec_from_file_location('install', {str(self.clone / 'scripts/install.py')!r})\n"
                "install = u.module_from_spec(spec); spec.loader.exec_module(install)\n"
                f"print(install.state(Path({str(self.clone)!r}))['branch'], 'target' in sys.modules, "
                "any(m in sys.modules for m in ('swarms', 'gitrun')))")
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(p.stdout.split(), ["main", "False", "False"], p.stderr)

    def test_a_dirty_or_diverged_clone_is_left_alone_and_reported(self):
        install.install(self.home, self.clone)
        (self.clone / "README.md").write_text("local edit\n", encoding="utf-8")
        git(self.clone, "add", "README.md")
        before = git(self.clone, "rev-parse", "HEAD")
        self.push_a_commit()
        install.update(self.home, self.clone)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), before)
        self.assertIn("uncommitted", " ".join(install.problems(self.home, self.clone)))
        framework = self.tmp / "swarms"
        git(self.tmp, "init", "-q", str(framework))
        git(framework, "remote", "add", "upstream", "https://github.com/kyegomez/swarms")
        self.assertIn("Warning: The skills clone", self.session(framework))  # said in a target, not elsewhere
        self.assertEqual(self.session(self.tmp), "")
        git(self.clone, "commit", "-q", "-m", "local")
        install.update(self.home, self.clone)
        self.assertIn("diverged", " ".join(install.problems(self.home, self.clone)))

    def test_problems_name_a_clone_that_is_behind(self):
        install.install(self.home, self.clone)
        git(self.clone, "checkout", "-q", "-b", "work")
        self.push_a_commit()
        install.update(self.home, self.clone)
        self.assertIn("1 commit behind origin/main", " ".join(install.problems(self.home, self.clone)))

    def test_doctor_fails_on_the_installed_clone_when_it_is_behind(self):
        install.install(self.home, self.clone)
        self.push_a_commit()
        # This file runs from a worktree that isn't the installed clone; doctor checks the installed one.
        lines = swarms.skills_clone_checks(self.home)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0][0], "FAIL")
        self.assertIn(f"{self.clone.as_posix()} is 1 commit behind origin/main", lines[0][1])

    def test_settings_merge_without_duplicates(self):
        fragment = json.loads((ROOT / "claude/settings.json").read_text(encoding="utf-8"))
        mine = {"model": "opus", "permissions": {"deny": ["Bash(rm -rf /)"]},
                "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "lint"}]}]}}
        once = install.merge(mine, fragment, ROOT)
        self.assertEqual(install.merge(once, fragment, ROOT), once)
        self.assertEqual(once["model"], "opus")
        self.assertEqual(once["permissions"]["deny"][0], "Bash(rm -rf /)")
        self.assertEqual(len(once["hooks"]["PreToolUse"]), 3)  # mine, the shell guard and the thread launch guard
        mine["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "other/guard.py"})
        twice = install.merge(install.merge(mine, fragment, ROOT), fragment, ROOT)
        self.assertEqual(len(twice["hooks"]["PreToolUse"][0]["hooks"]), 2)
