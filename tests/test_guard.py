"""Tests for claude/hooks/guard.py, against throwaway git repos with swarms-like remotes."""
from __future__ import annotations

import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("guard", ROOT / "claude/hooks/guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


class Guard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.main = Path(cls.tmp.name, "swarms").resolve()
        cls.main.mkdir()
        git(cls.main, "init", "-q")
        git(cls.main, "remote", "add", "upstream", "https://github.com/kyegomez/swarms.git")
        git(cls.main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        cls.wt = Path(cls.tmp.name, "wt").resolve()
        git(cls.main, "worktree", "add", "-q", "--detach", str(cls.wt))
        cls.other = Path(cls.tmp.name, "other").resolve()
        cls.other.mkdir()
        git(cls.other, "init", "-q")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_stash_is_blocked_everywhere(self):
        self.assertIn("stash", guard.check("git stash push -m wip", self.other))
        self.assertEqual(guard.check("git stash list >/dev/null", self.other), "")
        self.assertIn("stash", guard.check("cd x && git -C . stash", self.other))
        self.assertEqual(guard.check('git commit -m "Mention work; git stash is shared"', self.other), "")
        self.assertEqual(guard.check("cat <<'EOF'\ngit stash list\nEOF\necho hi", self.other), "")
        self.assertIn("stash", guard.check("cat <<EOF; git stash\nbody\nEOF", self.other))
        self.assertIn("stash", guard.check("echo hello # don't stash\ngit stash", self.other))
        self.assertIn("stash", guard.check("(echo hello)# don't stash\ngit stash", self.other))
        self.assertIn("stash", guard.check('git commit -m "#123"; git stash', self.other))

    def test_main_clone_allows_only_fetch_and_worktree(self):
        self.assertIn("main clone", guard.check("git checkout master", self.main))
        self.assertIn("main clone", guard.check(f'cd "{self.main}"; git reset --hard', self.other))
        self.assertIn("main clone", guard.check("git add -A", self.main))
        self.assertIn("main clone", guard.check("git branch -D fix", self.main))
        self.assertIn("main clone", guard.check("git branch -r -D origin/fix", self.main))
        self.assertEqual(guard.check("git fetch upstream master", self.main), "")
        self.assertEqual(guard.check("git branch --show-current", self.main), "")
        self.assertEqual(guard.check("git checkout -b fix", self.wt), "")
        self.assertEqual(guard.check("git checkout main", self.other), "")

    def test_gh_merge_and_create_on_swarms(self):
        self.assertIn("Kye", guard.check("gh pr merge 3900 --repo kyegomez/swarms", self.other))
        self.assertIn("publish", guard.check("gh pr create --fill", self.wt))
        self.assertIn("open-issue", guard.check("gh issue create -R kyegomez/swarms -t x", self.other))
        self.assertIn("Kye", guard.check("gh pr merge https://github.com/kyegomez/swarms/pull/1", self.other))
        self.assertIn("open-issue", guard.check("GH_REPO=kyegomez/swarms gh issue create -t x", self.other))
        self.assertIn("open-issue", guard.check("$env:GH_REPO = 'kyegomez/swarms'; gh issue create -t x", self.other))
        self.assertIn("open-issue", guard.check(
            "$env:GH_REPO='kyegomez/swarms'; gh issue create -t x; $env:GH_REPO='Kpeguero16/skills'", self.other))
        self.assertEqual(guard.check(
            "gh issue create -R Kpeguero16/skills --body=https://github.com/kyegomez/swarms/pull/1", self.other), "")
        self.assertEqual(guard.check("gh pr merge 34 --repo Kpeguero16/skills", self.other), "")
        self.assertEqual(guard.check(
            "gh issue create -R Kpeguero16/skills -b https://github.com/kyegomez/swarms/pull/1", self.other), "")

    def test_python_in_a_swarms_tree_goes_through_run(self):
        self.assertIn("swarms.py run", guard.check("python -m pytest tests -q", self.wt))
        self.assertIn("swarms.py run", guard.check('.venv/Scripts/python.exe -c "import swarms"', self.wt))
        self.assertEqual(guard.check(f"python3 /x/swarms.py run --tree {self.wt} -- pytest -q", self.wt), "")
        self.assertIn("swarms.py run", guard.check('python -c "import swarms" swarms.py', self.wt))
        self.assertIn("swarms.py run", guard.check("python3 - <<'EOF'\nfrom swarms import Agent\nEOF", self.wt))
        self.assertIn("swarms.py run", guard.check('python3 "$S" transcripts', self.wt))
        # Python that doesn't import swarms is fine: edits, reads and one-liners.
        self.assertEqual(guard.check("python3 - <<'EOF'\ns = open('pr_body.md').read()\nEOF", self.wt), "")
        self.assertEqual(guard.check('python3 -c "import tempfile; print(tempfile.mkdtemp())"', self.wt), "")
        self.assertEqual(guard.check("python -m json.tool out.json", self.wt), "")
        self.assertEqual(guard.check('S=/x/swarms.py; python3 "$S" transcripts --days 7', self.wt), "")
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "edit.py").write_text("print(open('x').read())\n", encoding="utf-8")
            Path(tmp, "repro.py").write_text("from swarms import Agent\n", encoding="utf-8")
            self.assertEqual(guard.check(f"S={tmp}; python3 $S/edit.py", self.wt), "")
            self.assertIn("swarms.py run", guard.check(f"python3 {tmp}/repro.py", self.wt))
        self.assertIn("swarms.py run", guard.check("python utils/not_swarms.py", self.wt))
        self.assertEqual(guard.check('py -3 "$T" test-budget --tree .', self.wt), "")
        self.assertEqual(guard.check("python -m pytest", self.other), "")

    def test_installer_merges_without_duplicates(self):
        spec = importlib.util.spec_from_file_location("install", ROOT / "scripts/install_claude.py")
        install = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(install)
        fragment = install.json.loads(install.FRAGMENT.read_text(encoding="utf-8"))
        mine = {"model": "opus", "permissions": {"deny": ["Bash(rm -rf /)"]},
                "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "lint"}]}]}}
        once = install.merge(mine, fragment)
        self.assertEqual(install.merge(once, fragment), once)
        self.assertEqual(once["model"], "opus")
        self.assertEqual(once["permissions"]["deny"][0], "Bash(rm -rf /)")
        self.assertEqual(len(once["hooks"]["PreToolUse"]), 2)
        mine["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "other/guard.py"})
        twice = install.merge(install.merge(mine, fragment), fragment)
        self.assertEqual(len(twice["hooks"]["PreToolUse"][0]["hooks"]), 2)
        self.assertNotIn("sandbox", twice)

    def test_push_runs_the_checks_unless_overridden(self):
        # This repo has no upstream/master, so test-budget fails, which is enough to see the gate run.
        self.assertIn("test-budget", guard.check("git push origin HEAD:refs/heads/fix", self.wt))
        self.assertEqual(guard.check("git push origin HEAD:refs/heads/fix  # budget-override: why", self.wt), "")
        self.assertIn("test-budget", guard.check('git push origin HEAD:x "# budget-override: demo"', self.wt))
        self.assertIn("Push `HEAD`", guard.check("git push origin other:refs/heads/fix", self.wt))
        for redirected in ("git push -q origin HEAD:refs/heads/x 2>&1 | tail -2", "git push origin HEAD:x 2>/dev/null"):
            self.assertIn("test-budget", guard.check(redirected, self.wt))  # the gate runs, not the HEAD refusal
        self.assertIn("Push `HEAD`", guard.check("git push --all origin", self.wt))
        self.assertIn("Push `HEAD`", guard.check("git push origin", self.wt))
        two = "git push origin HEAD:a  # budget-override: why\ngit push origin HEAD:b"
        self.assertIn("test-budget", guard.check(two, self.wt))
        two = "git -C . push origin HEAD:b\ngit push origin HEAD:a  # budget-override: why"
        self.assertIn("test-budget", guard.check(two, self.wt))
        self.assertEqual(guard.check("git push origin main", self.other), "")


if __name__ == "__main__":
    unittest.main()
