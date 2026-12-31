"""gitrun.git, the one way swarms.py runs git, against real temp repos and real lock files."""
from __future__ import annotations

import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _load import swarms
from _repos import git as plain

import gitrun  # noqa: E402  (_load puts the scripts folder on sys.path)


class Git(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        self.repo.mkdir()
        plain(self.repo, "init", "-q", "-b", "main")
        plain(self.repo, "commit", "-q", "--allow-empty", "-m", "first")
        self.lock = self.repo / ".git" / "index.lock"

    def add_a_file(self, **kw) -> subprocess.CompletedProcess:
        (self.repo / "a.txt").write_text("a\n", encoding="utf-8")
        return gitrun.git(self.repo, "add", "a.txt", **kw)

    def test_it_returns_the_finished_process_and_takes_paths_as_arguments(self):
        p = gitrun.git(self.repo, "rev-parse", "--show-toplevel")
        self.assertEqual((p.returncode, Path(p.stdout.strip())), (0, self.repo))
        self.assertEqual(gitrun.git(self.repo, "ls-files", "--", self.repo).stdout, "")

    def test_a_failure_stops_the_command_with_a_fail_line_unless_the_caller_reads_the_exit_code(self):
        with self.assertRaises(SystemExit) as stop:
            gitrun.git(self.repo, "rev-parse", "--verify", "gone")
        self.assertTrue(str(stop.exception).startswith(f"FAIL git rev-parse --verify gone in {self.repo}: fatal:"),
                        str(stop.exception))
        p = gitrun.git(self.repo, "rev-parse", "--verify", "gone", check=False)
        self.assertEqual((p.returncode, p.stdout), (128, ""))
        self.assertIn("fatal:", p.stderr)

    def test_without_a_folder_the_arguments_run_alone(self):
        copy = self.repo.parent / "copy"
        gitrun.git(None, "clone", "--quiet", self.repo, copy)
        self.assertEqual(plain(copy, "rev-parse", "HEAD"), plain(self.repo, "rev-parse", "HEAD"))
        with self.assertRaises(SystemExit) as stop:
            gitrun.git(None, "clone", "--quiet", self.repo.parent / "gone", self.repo.parent / "copy2")
        self.assertTrue(str(stop.exception).startswith("FAIL git clone --quiet"), str(stop.exception))
        self.assertNotIn(" in None", str(stop.exception))

    def test_a_lock_another_git_lets_go_of_is_waited_out_and_the_command_runs(self):
        self.lock.write_text("")
        waits = []

        def other_git_finishes(seconds):
            waits.append(seconds)
            self.lock.unlink()
        with mock.patch.object(gitrun, "sleep", other_git_finishes):
            self.add_a_file()
        self.assertEqual(waits, [gitrun.LOCK_WAIT])
        self.assertEqual(plain(self.repo, "ls-files"), "a.txt")

    def test_a_lock_that_stays_is_tried_once_more_and_then_fails_like_any_other_error(self):
        self.lock.write_text("")
        waits = []
        with mock.patch.object(gitrun, "sleep", waits.append):
            p = self.add_a_file(check=False)
            with self.assertRaises(SystemExit) as stop:
                self.add_a_file()
        self.assertEqual(waits, [gitrun.LOCK_WAIT] * 2)  # one wait for each of the two commands
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("index.lock", str(stop.exception))
        self.assertTrue(self.lock.exists())
        self.assertEqual(plain(self.repo, "ls-files"), "")

    def test_a_caller_with_a_retry_of_its_own_turns_the_lock_retry_off(self):
        self.lock.write_text("")
        waits = []
        with mock.patch.object(gitrun, "sleep", waits.append):
            p = self.add_a_file(check=False, lock_retry=False)
        self.assertEqual(waits, [])
        self.assertIn("index.lock", p.stderr)

    def test_an_error_that_isnt_a_lock_is_not_tried_again(self):
        waits = []
        with mock.patch.object(gitrun, "sleep", waits.append):
            gitrun.git(self.repo, "rev-parse", "--verify", "gone", check=False)
        self.assertEqual(waits, [])

    def test_a_missing_file_whose_name_ends_in_lock_is_not_a_lock_error(self):
        (self.repo / "rules.lock").write_text("{}\n", encoding="utf-8")  # on disk, in no commit
        waits = []
        with mock.patch.object(gitrun, "sleep", waits.append):
            p = gitrun.git(self.repo, "show", "HEAD:rules.lock", check=False)
        self.assertIn("exists on disk, but not in", p.stderr)
        self.assertEqual(waits, [])

    def test_the_check_before_runs_before_each_try_and_stops_the_command(self):
        self.lock.write_text("")
        looked = []
        with mock.patch.object(gitrun, "sleep", lambda s: None):
            self.add_a_file(check=False, before=lambda: looked.append(1))
        self.assertEqual(len(looked), 2)

        def changed():
            raise gitrun.Stale("moved since the plan")
        self.lock.unlink()
        with self.assertRaises(gitrun.Stale):
            self.add_a_file(before=changed)
        self.assertEqual(plain(self.repo, "ls-files"), "")

    def test_only_the_runners_own_wait_is_counted_not_every_sleep_in_the_process(self):
        """subprocess polls a child that is slow to exit with time.sleep, so a test that replaced time.sleep to
        count the retry's wait counted those polls too, thousands on a bad run."""
        self.lock.write_text("")
        waits = []
        with mock.patch.object(gitrun, "sleep", waits.append):
            time.sleep(0)  # as subprocess would, somewhere else in the process
            self.add_a_file(check=False)
        self.assertEqual(waits, [gitrun.LOCK_WAIT])

    def test_swarms_py_and_its_modules_have_no_other_way_to_run_git(self):
        self.assertIs(swarms.git, gitrun.git)
        self.assertIs(swarms.tasks_root.git, gitrun.git)
        for module in (swarms, swarms.tasks_root, swarms.ledger):
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn('["git"', source, module.__name__)  # a git command line built for subprocess
        for module in (swarms.tasks_root, swarms.ledger):  # and the modules beside it start no process at all
            self.assertNotIn("import subprocess", Path(module.__file__).read_text(encoding="utf-8"), module.__name__)


if __name__ == "__main__":
    unittest.main()
