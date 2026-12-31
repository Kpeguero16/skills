"""The Tasks root through its interface: pull, write, sync and access, on real clones of a local bare repo."""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import ROOT, swarms
from _repos import TasksRemote, git

import gitrun  # noqa: E402  (_load puts the scripts folder on sys.path)
import ledger  # noqa: E402
import tasks_root  # noqa: E402

SCRIPT = ROOT / "skills/swarms-tools/scripts/swarms.py"


class TasksRoot(unittest.TestCase):
    """This machine is "mac" and its Tasks root is the clone named mac, made by the test that wants one."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                                           "SWARMS_MACHINE": "mac", "SWARMS_TASKS": str(self.base / "mac")})
        env.start()
        self.addCleanup(env.stop)
        self.remote = TasksRemote(self.base)
        self.clone = self.remote.clone

    def pushed(self, name: str = "check") -> Path:
        """A fresh clone of the remote, to read what was pushed."""
        return self.clone(name)

    def other_machine_pushes(self, file: str, text: str = "pc\n", name: str = "pc") -> None:
        pc = self.base / name
        if pc.exists():
            git(pc, "pull", "-q", "--rebase")
        else:
            self.clone(name)
        (pc / file).parent.mkdir(parents=True, exist_ok=True)
        (pc / file).write_text(text, encoding="utf-8")
        git(pc, "add", "-A")
        git(pc, "commit", "-qm", f"{name} wrote {file}")
        git(pc, "push", "-q", "origin", "HEAD")

    def test_swarms_tasks_names_the_root_and_a_missing_default_root_fails_reads_and_writes(self):
        self.assertEqual(tasks_root.root(), self.base / "mac")
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": "", "HOME": str(self.base), "USERPROFILE": str(self.base)}):
            self.assertEqual(tasks_root.root(), self.base / "Documents/Programming/swarms-tasks")
            with self.assertRaisesRegex(tasks_root.SyncError, "no tasks root"):
                tasks_root.pull()
            with self.assertRaisesRegex(tasks_root.SyncError, "no tasks root"), tasks_root.write("x"):
                self.fail("a write went ahead with no Tasks root")
            with mock.patch("sys.stdout"), mock.patch("sys.stderr", io.StringIO()) as err:
                self.assertEqual(swarms.main(["ledger", "add", "--item", "x"]), 1)  # the command says so
                self.assertEqual(swarms.main(["ledger", "stats", "--repo", "all"]), 1)  # reads fail too, not an empty ledger
            self.assertEqual(err.getvalue().count("FAIL no tasks root at"), 2)
            with self.assertRaisesRegex(tasks_root.SyncError, "no tasks root"):
                tasks_root.sync("x")
            self.assertFalse(tasks_root.root().exists())  # and no plain folder was made where the clone belongs

    def test_a_write_pulls_first_then_commits_under_its_message_and_pushes(self):
        self.clone("mac")
        self.other_machine_pushes("pc.md")
        with tasks_root.write("mac's note") as root:
            self.assertEqual((root / "pc.md").read_text(encoding="utf-8"), "pc\n")  # pulled before the writing
            (root / "note.md").write_text("mac\n", encoding="utf-8")
        check = self.pushed()
        self.assertEqual((check / "note.md").read_text(encoding="utf-8"), "mac\n")
        self.assertEqual(self.remote.subjects()[0], "mac's note")

    def test_a_pull_commits_what_is_lying_in_the_root_and_brings_the_other_machines_files(self):
        mac = self.clone("mac")
        (mac / "spec.md").write_text("one\n", encoding="utf-8")
        self.other_machine_pushes("pc.md")
        tasks_root.pull()
        self.assertEqual(git(mac, "status", "--porcelain"), "")
        self.assertEqual(git(mac, "log", "-1", "--format=%s", "--", "spec.md"), "Files written on mac")
        self.assertEqual((mac / "pc.md").read_text(encoding="utf-8"), "pc\n")
        self.other_machine_pushes("later.md")
        tasks_root.pull()  # once per process
        self.assertFalse((mac / "later.md").exists())
        tasks_root.pull(again=True)
        self.assertTrue((mac / "later.md").exists())

    def test_a_pull_leaves_loose_files_alone_until_the_remote_has_something_new(self):
        mac = self.clone("mac")
        (mac / "spec.md").write_text("one\n", encoding="utf-8")
        (mac / "README.md").write_text("edited\n", encoding="utf-8")
        before = git(mac, "rev-parse", "HEAD")
        tasks_root.pull(again=True)
        self.assertEqual(git(mac, "rev-parse", "HEAD"), before)
        self.assertEqual((mac / "README.md").read_text(encoding="utf-8"), "edited\n")
        self.other_machine_pushes("pc.md")
        tasks_root.pull(again=True)
        self.assertEqual(git(mac, "log", "-1", "--format=%s"), "Files written on mac")
        self.assertEqual(git(mac, "status", "--porcelain"), "")
        self.assertTrue((mac / "pc.md").exists())

    def test_a_write_whose_message_comes_out_empty_stays_on_disk_for_the_next_write(self):
        mac = self.clone("mac")
        before = self.remote.head()
        with tasks_root.write(lambda: None) as root:
            (root / "first.md").write_text("1\n", encoding="utf-8")
        self.assertEqual(self.remote.head(), before)
        self.assertEqual(git(mac, "status", "--porcelain"), "?? first.md")
        with tasks_root.write(lambda: "both") as root:
            (root / "second.md").write_text("2\n", encoding="utf-8")
        self.assertEqual(self.remote.subjects(), ["both", "seed"])
        self.assertTrue((self.pushed() / "first.md").exists())

    def test_two_clones_writing_at_once_both_keep_their_rows(self):
        runs = [subprocess.Popen(
            [sys.executable, str(SCRIPT), "ledger", "add", "--item", f"[FIX][{who}{n}][Fix it]", "--source", "speed"],
            env={**os.environ, "SWARMS_TASKS": str(self.clone(who) if n == 0 else self.base / who),
                 "SWARMS_MACHINE": who}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for n in range(3) for who in ("mac", "pc")]
        for run in runs:
            out = run.communicate(timeout=60)[0]
            self.assertEqual(run.returncode, 0, out)
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": str(self.pushed())}):
            items = sorted(r["item"] for r in ledger.rows())
        self.assertEqual(items, sorted(f"[FIX][{w}{n}][Fix it]" for n in range(3) for w in ("mac", "pc")))
        self.assertEqual(sorted(p.name for p in (self.base / "check" / "ledger").iterdir()), ["mac.tsv", "pc.tsv"])

    def test_a_push_rejected_by_the_other_machines_write_is_rebased_and_sent(self):
        self.clone("mac")
        with tasks_root.write("mac's note") as root:
            (root / "note.md").write_text("mac\n", encoding="utf-8")
            self.other_machine_pushes("pc.md")  # after this write's pull, before its push
        check = self.pushed()
        self.assertEqual(sorted(p.name for p in check.glob("*.md")), ["README.md", "note.md", "pc.md"])

    def test_a_push_that_loses_a_race_for_the_remote_branch_waits_through_the_roots_own_retry_only(self):
        self.clone("mac")
        # The remote turns the first push away in the words git before 2.5x gives the loser of two pushes at
        # once. Newer git words it without "cannot lock ref", so a hook says it here on any version.
        hook = self.remote.bare / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nif [ -f lost-once ]; then exit 0; fi\ntouch lost-once\n"
                        "echo \"error: cannot lock ref 'refs/heads/main': is at 1111111 but expected 2222222\" >&2\n"
                        "exit 1\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        waits = []
        with mock.patch.object(tasks_root, "sleep", waits.append), \
                mock.patch.object(gitrun, "sleep", side_effect=AssertionError("the runner's lock retry is off for a push")):
            with tasks_root.write("mac's note") as root:
                (root / "note.md").write_text("mac\n", encoding="utf-8")
        self.assertEqual(len(waits), 1)
        self.assertLess(waits[0], gitrun.LOCK_WAIT)  # and shorter than the runner's wait would have been
        self.assertTrue((self.remote.bare / "lost-once").exists())
        self.assertEqual(self.remote.subjects()[0], "mac's note")

    def test_a_push_that_fails_for_another_reason_is_left_for_the_next_write(self):
        mac = self.clone("mac")
        gone = self.base / "gone" / "Kpeguero16" / "swarms-tasks.git"  # names the tasks repo, and isn't there
        git(mac, "remote", "set-url", "--push", "origin", gone)
        waits = []
        with mock.patch.object(tasks_root, "sleep", waits.append), mock.patch("sys.stderr", io.StringIO()) as err:
            with tasks_root.write("mac's note") as root:
                (root / "note.md").write_text("mac\n", encoding="utf-8")
        self.assertIn("committed in", err.getvalue())
        self.assertIn("the next write sends it", err.getvalue())
        self.assertEqual(waits, [])  # nothing a rebase could fix, so no second push
        self.assertEqual(git(mac, "log", "-1", "--format=%s"), "mac's note")
        self.assertNotIn("mac's note", self.remote.subjects())

    def test_a_file_another_session_writes_between_the_commit_and_the_rebase_is_committed_and_rebased(self):
        mac = self.clone("mac")
        (mac / "spec.md").write_text("one\n", encoding="utf-8")
        git(mac, "add", "-A")
        git(mac, "commit", "-qm", "spec")
        git(mac, "push", "-q", "origin", "HEAD")
        self.other_machine_pushes("pc.md")
        real = tasks_root.git

        def racing(root, *args, **kw):  # the real git, with another session's write right before the rebase
            if args[:1] == ("rebase",) and (mac / "spec.md").read_text(encoding="utf-8") == "one\n":
                (mac / "spec.md").write_text("two\n", encoding="utf-8")
            return real(root, *args, **kw)
        with mock.patch.object(tasks_root, "git", racing):
            tasks_root.pull(again=True)
        self.assertEqual(git(mac, "status", "--porcelain"), "")
        self.assertEqual(git(mac, "show", "HEAD:spec.md"), "two")
        self.assertEqual((mac / "pc.md").read_text(encoding="utf-8"), "pc\n")

    def test_a_write_waits_out_another_sessions_index_lock(self):
        mac = self.clone("mac")
        (mac / "spec.md").write_text("one\n", encoding="utf-8")
        self.other_machine_pushes("pc.md")  # so the pull has to commit
        lock = mac / ".git" / "index.lock"
        lock.write_text("")  # another session's git is in the middle of a command
        with mock.patch.object(gitrun, "sleep", lambda s: lock.unlink()):
            tasks_root.pull(again=True)
        self.assertEqual(git(mac, "status", "--porcelain"), "")
        self.assertEqual(git(mac, "show", "HEAD:spec.md"), "one")

    def test_a_rebase_that_cant_start_says_so_instead_of_naming_a_conflict(self):
        mac = self.clone("mac")
        self.other_machine_pushes("pc.md")
        real = tasks_root.git
        writes = []

        def busy(root, *args, **kw):  # the real git, with another session that writes before every rebase
            if args[:1] == ("rebase",):
                writes.append(len(writes))
                (mac / "README.md").write_text(f"theirs {len(writes)}\n", encoding="utf-8")
            return real(root, *args, **kw)
        with mock.patch.object(tasks_root, "git", busy), \
                self.assertRaisesRegex(tasks_root.SyncError, "didn't start") as caught:
            tasks_root.pull(again=True)
        self.assertNotIn("same file", str(caught.exception))
        self.assertEqual(len(writes), 2)  # it committed the first write and tried once more
        self.assertEqual((mac / "README.md").read_text(encoding="utf-8"), "theirs 2\n")  # nothing discarded
        self.assertEqual(git(mac, "show", "HEAD:README.md"), "theirs 1")

    def test_a_real_conflict_is_named_and_the_rebase_aborted(self):
        mac = self.clone("mac")
        self.other_machine_pushes("README.md", "pc\n")
        (mac / "README.md").write_text("mac\n", encoding="utf-8")
        with self.assertRaisesRegex(tasks_root.SyncError, "same file"):
            tasks_root.pull(again=True)
        self.assertEqual(git(mac, "status", "--porcelain"), "")
        self.assertEqual(git(mac, "status").splitlines()[0], "On branch main")  # no rebase left in progress
        self.assertEqual((mac / "README.md").read_text(encoding="utf-8"), "mac\n")

    def test_a_tracked_file_that_grows_past_the_cap_keeps_its_committed_copy(self):
        mac = self.clone("mac")
        with mock.patch.object(tasks_root, "MAX_BYTES", 10), mock.patch("sys.stderr", io.StringIO()) as err:
            with tasks_root.write("log") as root:
                (root / "run.log").write_text("small", encoding="utf-8")
                (root / "new.log").write_text("y" * 50, encoding="utf-8")  # too big from the start
            for message in ("grew", "again"):
                with tasks_root.write(message) as root:
                    (root / "run.log").write_text("x" * 50, encoding="utf-8")
        self.assertIn("stay on mac only", err.getvalue())
        self.assertEqual(self.remote.subjects()[0], "log")  # neither later write had anything to commit
        check = self.pushed()
        self.assertEqual((check / "run.log").read_text(encoding="utf-8"), "small")
        self.assertFalse((check / "new.log").exists())
        self.assertEqual(git(mac, "status", "--porcelain"), "")  # so a rebase isn't blocked
        self.assertEqual((mac / "run.log").read_text(encoding="utf-8"), "x" * 50)  # this machine keeps its copy

    def test_a_root_that_is_a_clone_of_another_repo_is_never_committed_or_pushed(self):
        seed = self.base / "seed"
        self.assertTrue(tasks_root.is_tasks_clone(seed))
        self.assertFalse(tasks_root.is_tasks_clone(self.base / "nowhere"))
        git(seed, "remote", "set-url", "--push", "origin", r"C:\x\Kpeguero16\swarms-tasks.git")
        self.assertTrue(tasks_root.is_tasks_clone(seed))  # a Windows path
        git(seed, "remote", "set-url", "--push", "origin", "git@github.com:Kpeguero16/swarms.git")
        self.assertFalse(tasks_root.is_tasks_clone(seed))
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": str(seed)}):
            with self.assertRaisesRegex(tasks_root.SyncError, "origin isn't Kpeguero16/swarms-tasks"):
                tasks_root.pull()
            with self.assertRaises(tasks_root.SyncError), tasks_root.write("x") as root:
                (root / "x.md").write_text("x", encoding="utf-8")
            with mock.patch("sys.stderr"):
                self.assertEqual(swarms.main(["ledger", "add", "--item", "x"]), 1)
        self.assertEqual(git(seed, "status", "--porcelain"), "")

    def test_a_plain_folder_named_by_swarms_tasks_is_written_without_git(self):
        plain = self.base / "plain"
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": str(plain)}):
            tasks_root.pull()
            with tasks_root.write("x") as root:
                (root / "x.md").write_text("x", encoding="utf-8")
        self.assertEqual(sorted(p.name for p in plain.iterdir()), ["x.md"])  # and the lock file is gone

    def test_access_writes_or_pulls_for_a_task_folder_in_the_root_and_leaves_any_other_alone(self):
        mac = self.clone("mac")
        self.other_machine_pushes("item/pc.md")
        with tasks_root.access(mac / "item"):
            self.assertTrue((mac / "item" / "pc.md").exists())  # a read pulls first
        with tasks_root.access(mac / "item", "Council dispatch for item"):
            (mac / "item" / "item.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.remote.subjects()[0], "Council dispatch for item")
        before = self.remote.head()
        self.other_machine_pushes("item/later.md")
        elsewhere = self.base / "private" / "item"
        elsewhere.mkdir(parents=True)
        with tasks_root.access(elsewhere, "Council dispatch for item"):
            (elsewhere / "item.json").write_text("{}", encoding="utf-8")
            (mac / "stray.md").write_text("not this command's\n", encoding="utf-8")
        self.assertFalse((mac / "item" / "later.md").exists())  # no pull
        self.assertEqual(git(mac, "status", "--porcelain"), "?? stray.md")  # and no commit
        self.assertNotEqual(self.remote.head(), before)  # only the other machine's push moved the remote
        self.assertEqual(self.remote.subjects()[0], "pc wrote item/later.md")

    def test_tasks_sync_commits_what_is_lying_there_under_the_message_and_pushes(self):
        mac = self.clone("mac")
        (mac / "spec.md").write_text("one\n", encoding="utf-8")
        with mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(swarms.main(["tasks", "sync", "-m", "the spec"]), 0)
        self.assertEqual(self.remote.subjects()[0], "the spec")
        self.assertEqual(out.getvalue().strip(), "## main...origin/main")
        self.other_machine_pushes("pc.md")
        with mock.patch("sys.stdout"):
            self.assertEqual(swarms.main(["tasks", "pull"]), 0)
        self.assertTrue((mac / "pc.md").exists())
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": str(self.base / "nowhere")}), \
                self.assertRaisesRegex(SystemExit, "isn't a clone of Kpeguero16/swarms-tasks; run doctor"):
            swarms.main(["tasks", "pull"])

    def test_status_pushes_its_json_to_the_tasks_repo(self):
        self.clone("mac")
        data = {"generated": "now", "prs": [], "errors": [], "merged_24h": []}
        with mock.patch.object(swarms, "collect_status", lambda hub: data), mock.patch("sys.stdout"):
            self.assertEqual(swarms.main(["status"]), 0)
        check = self.pushed()
        self.assertEqual(json.loads((check / "pr-status" / f"{dt.date.today()}.json").read_text()), data)

    def test_doctor_fails_a_tasks_root_that_isnt_a_clone_of_the_tasks_repo(self):
        self.assertEqual(swarms.tasks_root_check(self.base / "nowhere")[0], "FAIL")
        self.assertEqual(swarms.tasks_root_check(self.base / "seed")[0], "PASS")
        git(self.base / "seed", "remote", "set-url", "--push", "origin", "git@github.com:Kpeguero16/swarms.git")
        self.assertEqual(swarms.tasks_root_check(self.base / "seed")[0], "FAIL")

    def test_wait_ends_on_a_finished_item_a_stalled_seat_or_its_limit(self):
        mac = self.clone("mac")
        lead, other = "leads/2026-12-27/19-pin.md", "leads/2026-12-27/20-page.md"
        old = {"seat": "proof", "model": "sol", "revision": "a"}
        seat = {"seat": "proof", "model": "sol", "revision": "b"}

        def wait(runs, *flags):
            (mac / "pin").mkdir(exist_ok=True)
            (mac / "pin/item.json").write_text(json.dumps({"source": f"C:/tasks/{lead}", "runs": runs}), encoding="utf-8")
            with mock.patch("sys.stdout", io.StringIO()) as out:
                code = swarms.main(["tasks", "wait", lead, other, "--every", "0", "--limit", "0", *flags])
            return code, out.getvalue().strip()
        stalled = (1, f"RESULT stalled no verdict in 0 minutes: {lead} proof (sol)")
        pending = (1, f"RESULT pending after 0 minutes: {lead}, {other}")
        for runs, flags, want in (
            ([seat], ["--stall", "0"], stalled),
            ([seat], [], pending),  # dispatched a moment ago
            ([{**seat, "reply": "APPROVE"}], ["--stall", "0"], pending),
            ([{**seat, "failed": True}, {**seat, "reply": "APPROVE"}], ["--stall", "0"], pending),
            ([old, {**seat, "reply": "APPROVE"}], ["--stall", "0"], pending),  # a spec edit replaced its round
        ):
            self.assertEqual(wait(runs, *flags), want, runs)
        ledger.record_post("o/r#1", "x", kind="", lead=f"/home/me/tasks/{other}")
        self.assertEqual(wait([seat], "--stall", "0"), (0, f"RESULT finished {other} o/r#1"))

    def test_wait_times_a_seat_from_its_dispatch_even_when_a_pull_commits_the_record_later(self):
        mac = self.clone("mac")
        lead = "leads/2026-12-27/19-pin.md"
        record = mac / "pin/item.json"
        record.parent.mkdir()
        run = {"seat": "proof", "model": "sol", "revision": "b", "at": "2026-12-27T10:00:00+00:00"}
        old = {k: v for k, v in run.items() if k != "at"}  # a dispatch from before the time was kept
        dispatched = dt.datetime.fromisoformat(run["at"]).timestamp()
        record.write_text(json.dumps({"source": lead, "runs": [run]}), encoding="utf-8")
        self.other_machine_pushes("pc.md")
        tasks_root.pull(again=True)  # commits the record now, long after the dispatch
        self.assertEqual(swarms.pending_seats(mac, ledger.lead_key(lead)), [("proof", "sol", dispatched)])
        record.write_text(json.dumps({"source": lead, "runs": [old]}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": "@5000 +0000"}):
            tasks_root.sync("old")
        self.assertEqual(swarms.pending_seats(mac, ledger.lead_key(lead)), [("proof", "sol", 5000.0)])

    def test_a_write_that_stays_on_disk_still_sends_what_an_earlier_push_left(self):
        mac = self.clone("mac")
        gone = self.base / "gone" / "Kpeguero16" / "swarms-tasks.git"
        git(mac, "remote", "set-url", "--push", "origin", gone)
        with mock.patch("sys.stderr", io.StringIO()), tasks_root.write("closed") as root:
            (root / "note.md").write_text("mac\n", encoding="utf-8")
        self.assertEqual(self.remote.subjects(), ["seed"])
        git(mac, "remote", "set-url", "--push", "origin", self.remote.bare)
        with tasks_root.write(lambda: None):
            pass
        self.assertEqual(self.remote.subjects(), ["closed", "seed"])

    def test_the_council_commits_a_round_when_it_opens_and_closes(self):
        mac = self.clone("mac")
        task = mac / "fix"
        task.mkdir()
        spec, reply, question = task / "spec.md", self.base / "reply", self.base / "question"
        spec.write_text("Issue: new\nFix lookup", encoding="utf-8")
        seats = dict(proof="sol", kye="opus", minimalist="hydrogen", portfolio="sonnet")
        count = len(self.remote.subjects())

        def council(action, *args):
            with mock.patch("sys.stdout", io.StringIO()) as out:
                self.assertEqual(swarms.main(["council", action, str(task), *args]), 0)
            return out.getvalue().strip()

        def committed(*want):
            """The commits pushed since the last call, oldest first."""
            nonlocal count
            subjects = self.remote.subjects()
            new, count = subjects[:len(subjects) - count][::-1], len(subjects)
            self.assertEqual(new, list(want))

        def dispatch(number, *names):
            return {seat: council("dispatch", seat, number, seats[seat]) for seat in names}

        def save(header, verdict="APPROVE"):
            reply.write_text(f"{header}\n{verdict}", encoding="utf-8")
            council("save", str(reply))

        should, blocker = "CHANGES\nshould fix `x`", "CHANGES\nblocker broken `x`"
        council("init", "--source", "lead", "--owner", "astra", "--issue", "new")
        council("update", "--changes", "smaller")
        first = dispatch("1", "proof", "kye", "minimalist")
        save(first["proof"])  # a quick reply, before the last dispatch
        committed()
        first |= dispatch("1", "portfolio")
        committed("Council round 1 opened for fix: proof, kye, minimalist, portfolio")
        first["minimalist"] = council("retry", "minimalist", "hydrogen")
        committed("Council retry for fix")
        save(first["kye"], should)
        save(first["minimalist"], should)
        committed()
        save(first["portfolio"])
        committed("Council round 1 closed for fix: 2 APPROVE, 2 CHANGES (kye, minimalist)")

        second = dispatch("2", "kye")  # only the seats with open findings rerun
        committed()
        second |= dispatch("2", "minimalist")
        committed("Council round 2 opened for fix: kye, minimalist")
        save(second["kye"])
        committed()
        save(second["minimalist"], should)
        committed("Council round 2 closed for fix: 1 APPROVE, 1 CHANGES (minimalist)")

        spec.write_text("Issue: new\nFix lookup, smaller", encoding="utf-8")
        third = dispatch("3", *seats)
        committed("Council round 3 opened for fix: proof, kye, minimalist, portfolio")
        for seat, header in third.items():
            save(header, blocker if seat == "kye" else should if seat == "proof" else "APPROVE")
        committed("Council round 3 closed for fix: 2 APPROVE, 2 CHANGES (proof, kye)")
        header = council("dispatch", "kye", "ruling", "opus")
        committed("Council round 3 ruling opened for fix: kye")
        save(header, "APPROVE\nnote resolved blocker broken `x`")
        committed("Council round 3 ruling closed for fix: 1 APPROVE")

        question.write_text(council("status"), encoding="utf-8")
        council("decide", "split", "approve", "--question", str(question), "--answer", "Yes")
        council("check")
        committed("Council decide for fix")
        self.assertEqual(git(mac, "status", "--porcelain"), "")
        record = json.loads((self.pushed() / "fix/item.json").read_text(encoding="utf-8"))
        self.assertEqual(len(record["runs"]), 12)  # every dispatch and retry is still in the record


if __name__ == "__main__":
    unittest.main()
