"""Offline proof for the API target: run, prove, test-budget and checkout read the api profile."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import swarms
from _repos import MainClone, git

API = swarms.TARGETS["api"]


def api_tree(path: Path, answer: int) -> Path:
    """A git tree whose remote is the API repo, with api/thing.py returning `answer`."""
    (path / "api").mkdir(parents=True)
    (path / "api/thing.py").write_text(f"def f():\n    return {answer}\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "upstream",
                    "https://github.com/The-Swarm-Corporation/Swarms-API.git"], check=True)
    return path


def cli(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = swarms.main(list(argv))
    return rc, out.getvalue()


class ApiRun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()

    def test_refuses_when_a_dotenv_would_be_loaded(self):
        tree = api_tree(self.tmp / "tree", 1)
        (tree / ".env").write_text("SUPABASE_KEY=sb-live-7731\n", encoding="utf-8")
        with self.assertRaises(SystemExit) as e:
            cli("run", "--tree", str(tree), "--python", sys.executable, "--", "python", "-c", "print(1)")
        self.assertIn(str(tree / ".env"), str(e.exception))
        self.assertNotIn("sb-live-7731", str(e.exception))


    def test_blanks_provider_keys_and_runs_the_trees_package(self):
        tree = api_tree(self.tmp / "tree", 1)
        code = "import os, api.thing; print([os.environ[k] for k in ('SUPABASE_KEY', 'SENTRY_DSN', 'PLAIN')])"
        with mock.patch.dict(os.environ, {"SUPABASE_KEY": "sb", "SENTRY_DSN": "https://x", "PLAIN": "kept"}):
            rc, out = cli("run", "--tree", str(tree), "--python", sys.executable, "--", "python", "-c", code)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"api from {tree / 'api'}", out)
        self.assertIn("['', '', 'kept']", out)

    def test_warns_when_the_venv_is_not_at_the_trees_lock(self):
        tree = api_tree(self.tmp / "tree", 1)
        (tree / "uv.lock").write_text("", encoding="utf-8")
        (self.tmp / "venv/bin").mkdir(parents=True)
        (self.tmp / "venv/pyvenv.cfg").write_text("", encoding="utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.tmp)
        python = Path("venv/bin/python")  # relative to here, while uv runs in the tree
        old = "Would install 2 packages\n - black==25.9.0\n + black==26.10.1\n + mcp==2.3.0\nerror: The environment is outdated\n"
        for uv, rc, err, want in (("uv", 1, old, "black 25.9.0 (uv.lock 26.10.1), mcp missing (uv.lock 2.3.0)"),
                                  ("uv", 0, "Would make no changes\n", ""),
                                  ("uv", 2, "error: bad lock\n", "could not compare"),
                                  (None, 0, "", "uv isn't installed")):
            done = subprocess.CompletedProcess([], rc, "", err)
            with mock.patch.object(swarms.shutil, "which", return_value=uv), \
                    mock.patch.object(swarms.subprocess, "run", return_value=done) as run:
                line = swarms.lock_drift(API, tree, python)
            self.assertIn(want, line)
            self.assertEqual(bool(line), bool(want), line)
            if uv:
                self.assertIn("--check", run.call_args.args[0])  # without it, uv would change the venv
                self.assertEqual(run.call_args.kwargs["env"]["UV_PROJECT_ENVIRONMENT"], str(self.tmp / "venv"))
                self.assertIn(str(self.tmp / python), run.call_args.args[0])
        self.assertEqual(swarms.lock_drift(swarms.TARGETS["framework"], tree, python), "")

    def test_prove_needs_red_on_base_and_green_on_head(self):
        base, head = api_tree(self.tmp / "base", 1), api_tree(self.tmp / "head", 2)
        check = ["--", "python", "-c", "import api.thing as t; assert t.f() == 2"]
        rc, out = cli("prove", "--base", str(base), "--head", str(head), "--python", sys.executable, *check)
        self.assertEqual(rc, 0, out)
        self.assertIn("PROOF red on base", out)
        rc, out = cli("prove", "--base", str(head), "--head", str(head), "--python", sys.executable, *check)
        self.assertEqual(rc, 1)
        self.assertIn("NOT PROVEN", out)

    def test_prove_copy_puts_the_base_back_after_each_run(self):
        base, head = api_tree(self.tmp / "base", 1), api_tree(self.tmp / "head", 2)
        (head / "tests/unit").mkdir(parents=True)
        (head / "tests/unit/test_new.py").write_text("new\n", encoding="utf-8")
        (head / "api/thing.py").write_text("def f():\n    return 2  # head\n", encoding="utf-8")
        before = (base / "api/thing.py").read_bytes()
        copy = ["--copy", "api/thing.py", "tests/unit/test_new.py"]
        check = ["--", "python", "-c", "import api.thing as t; assert t.f() == 2"]
        for _ in range(2):  # a second prove on the same base starts from the same tree
            rc, out = cli("prove", "--base", str(base), "--head", str(head), "--python", sys.executable, *copy, *check)
            self.assertEqual(rc, 1, out)  # the copied thing.py makes the base green too
            self.assertEqual((base / "api/thing.py").read_bytes(), before)
            self.assertFalse((base / "tests").exists())
        with mock.patch.object(swarms, "run_pinned", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            cli("prove", "--base", str(base), "--head", str(head), "--python", sys.executable, *copy, *check)
        self.assertEqual((base / "api/thing.py").read_bytes(), before)
        self.assertFalse((base / "tests").exists())

    def test_budget_counts_lines_under_the_api_source_folder(self):
        tree = api_tree(self.tmp / "tree", 1)
        git = ["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "base"], check=True)
        for path, n in (("api/new.py", 21), ("tests/test_new.py", 22), ("swarms/other.py", 40)):
            (tree / path).parent.mkdir(exist_ok=True)
            (tree / path).write_text("x = 1\n" * n, encoding="utf-8")
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-qm", "head"], check=True)
        rc, out = cli("test-budget", "--tree", str(tree), "--base", "HEAD~1")
        self.assertEqual(rc, 1)
        self.assertIn("tests add 22 non-blank lines; the budget is 21", out)

    def checkout_pr_7(self, c: MainClone, head: str) -> dict:
        run = self.tmp / "run"
        run.mkdir()
        (run / "swarms-api-7.json").write_text(json.dumps({"baseRefName": "main", "headRefOid": head}))
        with mock.patch.dict(os.environ, {API.code.clone_env: str(c.path)}):
            return swarms.checkout(swarms.github.Memory(), run, [(API.code.repo, "pr:7")])[0]

    def test_checkout_makes_head_and_base_trees_for_an_api_pr(self):
        c = MainClone(self.tmp, API.code.repo, "main")
        forked_at = git(c.up, "rev-parse", "main")
        head = c.pr(7)
        tip = c.advance()  # main moved on after the PR branched
        made = self.checkout_pr_7(c, head)
        self.assertEqual(git(c.path, "rev-parse", "upstream/main"), tip)
        self.assertEqual((Path(made["head"]).name, Path(made["base"]).name), ("wt-swarms-api-7", "base-swarms-api-7"))
        self.assertEqual((git(made["head"], "rev-parse", "HEAD"), git(made["base"], "rev-parse", "HEAD")),
                         (head, forked_at))
        self.assertEqual(made["base_sha"], forked_at)

    def test_checkout_bases_a_merged_pr_on_the_main_it_merged_into(self):
        """A merged PR's head is in main, so its merge base with main is the head itself."""
        c = MainClone(self.tmp, API.code.repo, "main")
        head = c.pr(7)
        before_merge = c.advance()
        c.advance(head)  # the merge commit
        c.advance()
        made = self.checkout_pr_7(c, head)
        self.assertEqual(made["base_sha"], git(c.path, "merge-base", head, before_merge))
        self.assertNotEqual(made["base_sha"], head)
        self.assertEqual(git(made["base"], "rev-parse", "HEAD"), made["base_sha"])

if __name__ == "__main__":
    unittest.main()
