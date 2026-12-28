"""Tests for claude/hooks/guard.py, against throwaway git repos with swarms-like remotes."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import ROOT, script

guard = script("guard", ROOT / "claude/hooks/guard.py")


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

    def test_git_runs_in_the_tasks_repo_even_inside_a_main_clone(self):
        tasks = self.main / "tasks"
        tasks.mkdir()
        self.addCleanup(__import__("shutil").rmtree, tasks)
        git(tasks, "init", "-q")
        git(tasks, "remote", "add", "origin", "https://github.com/Kpeguero16/swarms-tasks.git")
        for command in ("git add -A", "git commit -qm x", "git pull --rebase", "git push origin main"):
            self.assertEqual(guard.check(command, tasks), "")
        self.assertIn("main clone", guard.check("git -C .. add -A", tasks))
        self.assertIn("stash", guard.check("git stash", tasks))

    def test_gh_merge_and_create_on_swarms(self):
        self.assertIn("Kye", guard.check("gh pr merge 3900 --repo kyegomez/swarms", self.other))
        self.assertIn("publish", guard.check("gh pr create --fill", self.wt))
        self.assertIn("open-issue", guard.check("gh issue create -R kyegomez/swarms -t x", self.other))
        self.assertIn("Kye", guard.check("gh pr merge https://github.com/kyegomez/swarms/pull/1", self.other))
        self.assertIn("open-issue", guard.check("GH_REPO=kyegomez/swarms gh issue create -t x", self.other))
        self.assertIn("open-issue", guard.check("$env:GH_REPO = 'kyegomez/swarms'; gh issue create -t x", self.other))
        self.assertIn("open-issue", guard.check("export GH_REPO=kyegomez/swarms; gh issue create -t x", self.other))
        with mock.patch.dict(os.environ, {"GH_REPO": "kyegomez/swarms"}):  # inherited, and --repo wins over it
            self.assertIn("open-issue", guard.check("gh issue create -t x", self.other))
            self.assertEqual(guard.check("gh issue create -R Kpeguero16/skills -t x", self.other), "")
            self.assertEqual(guard.check("gh issue create -RKpeguero16/skills -t x", self.other), "")
            self.assertIn("open-issue", guard.check("gh issue create -t x -b -R", self.other))  # -R is the body
            self.assertEqual(guard.check("gh issue create --body=x --repo Kpeguero16/skills", self.other), "")
        self.assertIn("open-issue", guard.check(
            "$env:GH_REPO='kyegomez/swarms'; gh issue create -t x; $env:GH_REPO='Kpeguero16/skills'", self.other))
        self.assertEqual(guard.check(
            "gh issue create -R Kpeguero16/skills --body=https://github.com/kyegomez/swarms/pull/1", self.other), "")
        self.assertEqual(guard.check("gh pr merge 34 --repo Kpeguero16/skills", self.other), "")
        self.assertEqual(guard.check(
            "gh issue create -R Kpeguero16/skills -b https://github.com/kyegomez/swarms/pull/1", self.other), "")

    def test_python_in_a_swarms_tree_goes_through_run(self):
        self.assertIn("swarms.py run", guard.check("python -m pytest tests -q", self.wt))
        self.assertEqual(guard.check("python3 --version", self.wt), "")
        self.assertEqual(guard.check("py -3 -V", self.wt), "")
        self.assertIn("swarms.py run", guard.check("python3 -V script.py", self.wt))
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

    @mock.patch.object(guard, "model_gate", return_value="")  # test_model_hooks.py covers it
    def test_push_runs_the_checks_unless_overridden(self, _):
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
        self.assertIn("default branch", guard.check("git push upstream HEAD:master  # budget-override: why", self.wt))


class ApiGuard(unittest.TestCase):
    """The same rules on throwaway repos with Swarms-API and swarms-api-docs remotes."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name).resolve()
        cls.main, cls.docs, cls.wt, cls.bare = root / "api", root / "docs", root / "wt", root / "bare"
        for d, remote, url in ((cls.main, "upstream", "git@github.com:The-Swarm-Corporation/Swarms-API.git"),
                               (cls.docs, "origin", "https://github.com/The-Swarm-Corporation/swarms-api-docs"),
                               (cls.bare, "", "")):
            d.mkdir()
            git(d, "init", "-q", "-b", "main")
            if remote:
                git(d, "remote", "add", remote, url)
            git(d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        git(cls.main, "worktree", "add", "-q", "-b", "fix", str(cls.wt))
        cls.docs_wt = root / "docs-wt"
        git(cls.docs, "branch", "-q", "dev")
        git(cls.docs, "worktree", "add", "-q", str(cls.docs_wt), "dev")
        (cls.bare / "api").mkdir()
        (cls.bare / "api/deductions_utils.py").write_text("", encoding="utf-8")  # the marker, with no remote

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_main_clones_allow_only_fetch_and_worktree(self):
        self.assertIn("main clone", guard.check("git checkout -b fix", self.main))
        self.assertIn("main clone", guard.check("git pull", self.docs))
        self.assertEqual(guard.check("git fetch upstream main", self.main), "")
        for read in ("git ls-tree upstream/master swarms/structs", "git merge-tree --write-tree --name-only a b",
                     'git tag -l "18.0.0"', "git tag"):
            self.assertEqual(guard.check(read, self.main), "", read)
        self.assertIn("main clone", guard.check("git tag v18.0.1", self.main))
        self.assertEqual(guard.check("git log -1", self.docs), "")
        self.assertEqual(guard.check("git commit -m x", self.wt), "")

    def test_gh_create_on_either_repo(self):
        self.assertIn("publish", guard.check("gh pr create -R The-Swarm-Corporation/Swarms-API --fill", self.bare))
        self.assertIn("open-issue", guard.check("gh issue create -t x", self.docs))
        self.assertIn("publish", guard.check("gh pr create --fill", self.wt))
        api = "repos/The-Swarm-Corporation/Swarms-API"
        self.assertIn("publish", guard.check(f"gh api -X POST {api}/pulls -f title=x", self.bare))
        self.assertIn("open-issue", guard.check(f"gh api /{api}/issues -f title=x", self.bare))  # -f means POST
        self.assertIn("merges", guard.check(f"gh api --method=PUT {api}/pulls/3/merge", self.bare))
        self.assertEqual(guard.check(f"gh api -X PATCH {api}/pulls/3 -F body=@b.md", self.bare), "")
        self.assertEqual(guard.check(f"gh api {api}/issues", self.bare), "")

    @mock.patch.object(guard, "model_gate", return_value="")
    def test_push_to_the_default_branch(self, _):
        override, blocked = "  # budget-override: why", "default branch"
        self.assertIn(blocked, guard.check("git push upstream HEAD:main" + override, self.wt))
        self.assertIn(blocked, guard.check("git push -o ci.skip upstream +HEAD:refs/heads/main" + override, self.wt))
        self.assertIn(blocked, guard.check("git -C wt push git@github.com:The-Swarm-Corporation/Swarms-API main",
                                           self.wt.parent))
        for spec in ("HEAD:heads/main", ":main", "+HEAD:heads/main"):  # git resolves each to main
            self.assertIn(blocked, guard.check(f"git push upstream {spec}" + override, self.wt), spec)
        self.assertIn(blocked, guard.check("git push origin --delete main", self.docs_wt))
        self.assertIn(blocked, guard.check("git push --all origin", self.docs_wt))
        self.assertEqual(guard.check("git push origin dev", self.docs_wt), "")
        self.assertEqual(guard.check("git push upstream HEAD:refs/heads/fix" + override, self.wt), "")

    def test_python_in_an_api_tree_goes_through_run(self):
        for tree in (self.wt, self.bare):
            self.assertIn("swarms.py run", guard.check("python3 -m pytest tests/unit -q", tree))
            self.assertIn("swarms.py run", guard.check("pytest -q", tree))
            self.assertIn("swarms.py run", guard.check('python -c "from api.api import app"', tree))
            self.assertIn("swarms.py run", guard.check("python -m uvicorn api.api:app", tree))
            self.assertEqual(guard.check('python -c "import apispec, json"', tree), "")
            self.assertEqual(guard.check(f"python3 /x/swarms.py run --tree {tree} -- pytest tests/unit", tree), "")
            for command in ("python3.12 -m pytest tests/unit", "env -u X python -m pytest", "timeout 600 pytest -q",
                            "bash -c 'pytest -q'", "nice -n 5 pytest", "fastapi run api/api.py",
                            "gunicorn api.api:app", "python api/deductions_utils.py"):
                self.assertIn("swarms.py run", guard.check(command, tree), command)
        for command in (f"pytest {self.bare}/api", f"uv run --directory {self.bare} pytest", f"pytest --rootdir={self.bare}"):
            self.assertIn("swarms.py run", guard.check(command, self.docs), command)
        self.assertEqual(guard.check(f"python3 -m json.tool {self.bare}/api/deductions_utils.py", self.docs), "")
        for command in ("uv pip list", f"uv pip install --python {self.bare}/.venv/bin/python --dry-run swarms==18.0.1"):
            self.assertEqual(guard.check(command, self.bare), "", command)
        for command in ("uv run pytest", "uv run pip list", "uv run --with pip pytest", "uvx pip", "uv pip list; uv run pytest"):
            self.assertIn("swarms.py run", guard.check(command, self.bare), command)


if __name__ == "__main__":
    unittest.main()
