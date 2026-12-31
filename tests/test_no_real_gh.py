"""No test reaches the real gh: `_load` sets a switch that the one way to gh obeys, and a child process inherits it."""
from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import ROOT, swarms

import github

SCRIPT = ROOT / "skills/swarms-tools/scripts/swarms.py"
INIT = ["publish", "init", "--branch", "fix", "--target", "framework"]  # reads a fork branch's head first


class NoRealGh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        started = mock.patch.object(subprocess, "run", side_effect=AssertionError("a test started a process"))
        self.started = started.start()
        self.addCleanup(started.stop)

    def test_loading_the_scripts_sets_the_switch(self):
        self.assertEqual(os.environ.get(github.NO_REAL_GH), "1")

    def test_main_with_no_hub_is_refused_before_any_process_starts(self):
        with self.assertRaises(github.RealGhRefused):
            swarms.main([*INIT, self.tmp.name])
        self.started.assert_not_called()
        self.assertFalse(list(Path(self.tmp.name).iterdir()))

    def test_a_refusal_is_not_taken_for_githubs_answer(self):
        self.assertFalse(issubclass(github.RealGhRefused, github.GhError))

    def test_a_stand_in_program_still_runs(self):
        self.started.side_effect = None
        self.started.return_value = subprocess.CompletedProcess([], 0, "me\n", "")
        self.assertEqual(github.Gh(program=(sys.executable, "stand_in.py")).login(), "me")

    def test_without_the_switch_the_real_gh_would_run(self):
        self.started.side_effect = None
        self.started.return_value = subprocess.CompletedProcess([], 0, "me\n", "")
        with mock.patch.dict(os.environ):
            del os.environ[github.NO_REAL_GH]
            self.assertEqual(github.Gh().login(), "me")
        self.assertEqual(self.started.call_args.args[0][0], "gh")


class ChildProcess(unittest.TestCase):
    def test_a_swarms_py_a_test_starts_is_refused_as_well(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = subprocess.run([sys.executable, str(SCRIPT), *INIT, tmp], capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("RealGhRefused", run.stderr)


class OneWayToGh(unittest.TestCase):
    """github.Gh is the only code that starts gh, so the switch it obeys covers every script."""

    def test_swarms_has_no_gh_function_of_its_own(self):
        for name in ("gh", "gh_pages", "raw_file"):
            self.assertFalse(hasattr(swarms, name), name)

    def test_no_other_script_starts_gh(self):
        """A command line that starts gh has the word "gh" as a string of its own, or begins a string with it
        where a process is started. Only github.py may."""
        scripts = sorted(SCRIPT.parent.glob("*.py"))
        self.assertIn(SCRIPT, scripts)
        for path in scripts:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            # "gh" as a word of its own or a path to it, and any call that starts a process and names gh.
            words = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                     and re.fullmatch(r"(?:\S*[/\\])?gh(?:\.exe)?", n.value)]
            starts = re.compile(r"subprocess|os\.(?:system|popen|spawn\w*|exec\w*)|^(?:run|Popen|call|check_output|check_call|system|popen)$")
            started = [ast.unparse(call) for call in ast.walk(tree)
                       if isinstance(call, ast.Call) and starts.search(ast.unparse(call.func))
                       and re.search(r"""['"](?:\S*[/\\])?gh(?:\.exe)?[ '"]""", ast.unparse(call))]
            if path.name == "github.py":
                self.assertTrue(words, "the check finds nothing where gh is started")
            else:
                self.assertEqual((path.name, words, started), (path.name, [], []))


class EveryTestFile(unittest.TestCase):
    def test_a_file_that_uses_the_scripts_loads_them_through_load(self):
        """`_load` is what sets the switch, so a test file that reached the scripts another way would run without it."""
        uses = re.compile(r"^\s*(?:import|from)\s+(?:swarms|github|council|ledger|tasks_root|text_gate|gitrun|models|target)\b", re.M)
        for path in sorted((ROOT / "tests").glob("test_*.py")):
            text = path.read_text(encoding="utf-8")
            if uses.search(text) or "swarms.py" in text:
                self.assertRegex(text, r"(?m)^from _load import", path.name)


if __name__ == "__main__":
    unittest.main()
