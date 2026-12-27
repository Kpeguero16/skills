"""The tasks root as a git clone: SWARMS_TASKS, one ledger file per machine, and sync, on local bare repos."""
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

SCRIPT = ROOT / "skills/swarms-tools/scripts/swarms.py"


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


class TasksRepo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                                           "SWARMS_MACHINE": "mac", "SWARMS_TASKS": str(self.base / "mac")})
        env.start()
        self.addCleanup(env.stop)
        self.bare = self.base / "Kpeguero16/swarms-tasks.git"  # sync refuses a clone of any other repo
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        seed = self.clone("seed")
        (seed / "README.md").write_text("records\n", encoding="utf-8")
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", "HEAD")

    def clone(self, name: str) -> Path:
        path = self.base / name
        subprocess.run(["git", "clone", "-q", str(self.bare), str(path)], check=True, capture_output=True)
        git(path, "config", "user.name", "t")
        git(path, "config", "user.email", "t@t")
        return path

    def test_swarms_tasks_overrides_the_clone_path(self):
        self.assertEqual(swarms.tasks_dir(), self.base / "mac")
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": "", "HOME": str(self.base), "USERPROFILE": str(self.base)}):
            self.assertEqual(swarms.tasks_dir(), self.base / "Documents/Programming/swarms-tasks")
            self.assertEqual(swarms.main(["ledger", "add", "--item", "x"]), 1)  # no clone there, and none made
            with mock.patch("sys.stdout"), mock.patch("sys.stderr"):  # reads fail too, not an empty ledger
                self.assertEqual(swarms.main(["ledger", "stats", "--repo", "all"]), 1)
            self.assertFalse(swarms.tasks_dir().exists())

    def test_two_clones_writing_at_once_both_keep_their_rows(self):
        runs = [subprocess.Popen(
            [sys.executable, str(SCRIPT), "ledger", "add", "--item", f"[FIX][{who}{n}][Fix it]", "--source", "speed"],
            env={**os.environ, "SWARMS_TASKS": str(self.clone(who) if n == 0 else self.base / who),
                 "SWARMS_MACHINE": who}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for n in range(3) for who in ("mac", "pc")]
        for run in runs:
            out = run.communicate(timeout=60)[0]
            self.assertEqual(run.returncode, 0, out)
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": str(self.clone("check"))}):
            items = sorted(r["item"] for r in swarms.ledger_rows())
        self.assertEqual(items, sorted(f"[FIX][{w}{n}][Fix it]" for n in range(3) for w in ("mac", "pc")))
        self.assertEqual(sorted(p.name for p in (self.base / "check" / "ledger").iterdir()), ["mac.tsv", "pc.tsv"])

    def test_a_push_rejected_by_the_other_machines_write_is_rebased_and_sent(self):
        self.clone("mac")
        pc = {**os.environ, "SWARMS_TASKS": str(self.clone("pc")), "SWARMS_MACHINE": "pc"}
        with swarms.ledger_edit("mac row") as rows:
            swarms.ledger_upsert(rows, item="mac row")
            subprocess.run([sys.executable, str(SCRIPT), "ledger", "add", "--item", "pc row"], env=pc, check=True,
                           capture_output=True)
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": str(self.clone("check"))}):
            self.assertEqual(sorted(r["item"] for r in swarms.ledger_rows()), ["mac row", "pc row"])

    def test_a_file_another_session_writes_between_the_commit_and_the_rebase_is_committed_and_rebased(self):
        mac = self.clone("mac")
        (mac / "spec.md").write_text("one\n", encoding="utf-8")
        git(mac, "add", "-A")
        git(mac, "commit", "-qm", "spec")
        git(mac, "push", "-q", "origin", "HEAD")
        pc = self.clone("pc")
        (pc / "pc.md").write_text("pc\n", encoding="utf-8")
        git(pc, "add", "-A")
        git(pc, "commit", "-qm", "pc")
        git(pc, "push", "-q", "origin", "HEAD")
        real = swarms.tasks_git
        def racing(root, *args):
            if args[:1] == ("rebase",) and (mac / "spec.md").read_text(encoding="utf-8") == "one\n":
                (mac / "spec.md").write_text("two\n", encoding="utf-8")  # the other session's write
            return real(root, *args)
        with mock.patch.object(swarms, "tasks_git", racing):
            swarms.tasks_pull(mac, again=True)
        self.assertEqual(git(mac, "status", "--porcelain"), "")
        self.assertEqual(git(mac, "show", "HEAD:spec.md"), "two\n")
        self.assertEqual((mac / "pc.md").read_text(encoding="utf-8"), "pc\n")

    def test_a_rebase_that_cant_start_says_so_instead_of_naming_a_conflict(self):
        mac = self.clone("mac")
        pc = self.clone("pc")
        (pc / "pc.md").write_text("pc\n", encoding="utf-8")
        git(pc, "add", "-A")
        git(pc, "commit", "-qm", "pc")
        git(pc, "push", "-q", "origin", "HEAD")
        git(mac, "fetch", "-q", "origin")
        (mac / "README.md").write_text("mine\n", encoding="utf-8")  # never committed: commit_all is skipped below
        with mock.patch.object(swarms, "commit_all", return_value=False), \
                self.assertRaisesRegex(swarms.TasksSyncError, "didn't start") as caught:
            swarms.rebase_on_remote(mac)
        self.assertNotIn("same file", str(caught.exception))
        self.assertEqual((mac / "README.md").read_text(encoding="utf-8"), "mine\n")  # nothing discarded

    def test_a_real_conflict_is_named_and_the_rebase_aborted(self):
        mac, pc = self.clone("mac"), self.clone("pc")
        for clone in (pc, mac):
            (clone / "README.md").write_text(f"{clone.name}\n", encoding="utf-8")
            git(clone, "commit", "-qam", clone.name)
        git(pc, "push", "-q", "origin", "HEAD")
        git(mac, "fetch", "-q", "origin")
        with self.assertRaisesRegex(swarms.TasksSyncError, "same file"):
            swarms.rebase_on_remote(mac)
        self.assertFalse(swarms.rebase_started(mac))
        self.assertEqual(git(mac, "status", "--porcelain"), "")

    def test_a_row_without_a_pr_or_a_target_is_the_frameworks_and_a_new_pick_keeps_the_commands(self):
        root = self.clone("mac")
        swarms.write_ledger(root / "ledger/mac.tsv", [{"item": "old pick", "listed": "2026-11-01"}])
        with mock.patch("sys.stdout"):
            self.assertEqual(swarms.main(["ledger", "add", "--target", "api", "--item", "new pick"]), 0)
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": str(self.clone("check"))}):
            self.assertEqual(sorted((r["item"], r["target"]) for r in swarms.ledger_rows()),
                             [("new pick", "api"), ("old pick", "framework")])

    def test_the_union_keeps_each_rows_newest_copy_and_fills_the_target(self):
        root = self.clone("mac")
        swarms.write_ledger(root / "ledger/pc.tsv", [
            {"pr": "kyegomez/swarms#5", "item": "a", "state": "open", "reason": "split it", "updated": "2026-12-01T00:00Z"},
            {"item": "pc pick", "listed": "2026-12-01", "updated": "2026-12-01T00:00Z"}])
        swarms.write_ledger(root / "ledger/mac.tsv", [
            {"pr": "kyegomez/swarms#5", "item": "a", "state": "merged", "updated": "2026-12-02T00:00Z"}])
        with swarms.ledger_edit("test") as rows:
            self.assertEqual([(r["item"], r["state"], r["reason"]) for r in rows],
                             [("a", "merged", "split it"), ("pc pick", "", "")])
            swarms.ledger_upsert(rows, pr="The-Swarm-Corporation/swarms-api#7", item="b")
            rows[1]["target"] = "framework"  # stamped before its API PR existed
            rows[1]["pr"] = "The-Swarm-Corporation/swarms-api#8"
        mine = swarms.read_ledger(root / "ledger/mac.tsv")
        self.assertEqual([(r["item"], r["target"]) for r in mine], [("a", "framework"), ("pc pick", "api"), ("b", "api")])
        self.assertEqual(mine[0]["updated"], "2026-12-02T00:00Z")  # unchanged rows keep their stamp
        self.assertEqual(git(self.clone("check"), "log", "-1", "--format=%s").strip(), "test")

    def test_the_union_prefers_the_later_state_between_unstamped_copies(self):
        for first, second in ((0, 1), (1, 0)):  # in either read order
            copies = [[{"pr": "kyegomez/swarms#5", "state": "open"}],
                      [{"pr": "kyegomez/swarms#5", "state": "closed", "closed": "2026-12-03"}]]
            row, = swarms.ledger_union([copies[first], copies[second]])
            self.assertEqual((row["state"], row["closed"]), ("closed", "2026-12-03"))
        old = [{"pr": "kyegomez/swarms#6", "state": "closed", "closed": "2026-12-01", "reason": "old"}]
        new = [{"pr": "kyegomez/swarms#6", "state": "closed", "closed": "2026-12-04", "reason": "new"}]
        self.assertEqual(swarms.ledger_union([new, old])[0]["reason"], "new")
        self.assertEqual(swarms.ledger_union([old, new])[0]["reason"], "new")

    def test_the_union_keeps_picks_of_the_same_issue_number_on_two_targets_apart(self):
        root = self.clone("mac")
        swarms.write_ledger(root / "ledger/pc.tsv", [{"item": "api pick", "source": "issue #12", "target": "api"}])
        swarms.write_ledger(root / "ledger/mac.tsv", [{"item": "fw pick", "source": "issue #12", "target": "framework"}])
        self.assertEqual(sorted(r["item"] for r in swarms.ledger_rows()), ["api pick", "fw pick"])

    def test_a_tracked_file_that_grows_past_the_cap_keeps_its_committed_copy(self):
        root = self.clone("mac")
        (root / "run.log").write_text("small", encoding="utf-8")
        swarms.commit_all(root, "log")
        (root / "run.log").write_text("x" * 50, encoding="utf-8")
        with mock.patch.object(swarms, "TASKS_MAX_BYTES", 10), mock.patch("sys.stderr"):
            self.assertFalse(swarms.commit_all(root, "grew"))
            self.assertFalse(swarms.commit_all(root, "again"))
        self.assertEqual(git(root, "show", "HEAD:run.log"), "small")
        self.assertEqual(git(root, "status", "--porcelain"), "")  # so a rebase isn't blocked

    def test_status_pushes_its_json_to_the_tasks_repo(self):
        self.clone("mac")
        data = {"generated": "now", "prs": [], "errors": [], "merged_24h": []}
        with mock.patch.object(swarms, "collect_status", lambda: data), mock.patch("sys.stdout"):
            self.assertEqual(swarms.main(["status"]), 0)
        check = self.clone("check")
        self.assertEqual(json.loads((check / "pr-status" / f"{dt.date.today()}.json").read_text()), data)

    def test_ledger_sync_pushes_this_machines_file_with_target_and_stamp(self):
        self.clone("mac")
        pr = {"number": 5, "title": "[FIX][a][Fix it]", "state": "OPEN", "createdAt": "2026-12-01T10:00:00Z",
              "mergedAt": None, "closedAt": None, "additions": 2, "deletions": 1, "reviewDecision": "", "body": ""}
        fake = lambda *args, **kw: [pr] if "--author" in args and "kyegomez/swarms" in args else []
        with mock.patch.object(swarms, "gh", fake), mock.patch("sys.stdout"):
            self.assertEqual(swarms.main(["ledger", "sync", "--since", "2026-12-01"]), 0)
        [row] = swarms.read_ledger(self.clone("check") / "ledger/mac.tsv")
        self.assertEqual((row["pr"], row["target"], bool(row["updated"])), ("kyegomez/swarms#5", "framework", True))

    def test_doctor_fails_a_tasks_root_that_isnt_a_clone_of_the_tasks_repo(self):
        self.assertEqual(swarms.tasks_root_check(self.base / "nowhere")[0], "FAIL")
        self.assertEqual(swarms.tasks_root_check(self.base / "seed")[0], "PASS")
        git(self.base / "seed", "remote", "set-url", "--push", "origin", r"C:\x\Kpeguero16\swarms-tasks.git")
        self.assertEqual(swarms.tasks_root_check(self.base / "seed")[0], "PASS")  # a Windows path
        git(self.base / "seed", "remote", "set-url", "--push", "origin", "git@github.com:Kpeguero16/swarms.git")
        self.assertEqual(swarms.tasks_root_check(self.base / "seed")[0], "FAIL")
        with mock.patch.dict(os.environ, {"SWARMS_TASKS": str(self.base / "seed")}):  # and nothing is pushed there
            self.assertEqual(swarms.main(["ledger", "add", "--item", "x"]), 1)
        self.assertEqual(git(self.base / "seed", "status", "--porcelain"), "")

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
        with swarms.ledger_edit("a PR") as rows:
            swarms.ledger_upsert(rows, item="x", pr="o/r#1", brief=f"/home/me/tasks/{other}", state="open")
        self.assertEqual(wait([seat], "--stall", "0"), (0, f"RESULT finished {other} o/r#1"))

    def test_migrate_moves_the_old_folder_and_fills_each_rows_target(self):
        old = self.base / "old"
        swarms.write_ledger(old / "daily-opportunities/outcomes.tsv", [
            {"pr": "kyegomez/swarms#1", "item": "a"}, {"pr": "The-Swarm-Corporation/swarms-api#2", "item": "b"},
            {"item": "pick"}])
        (old / "item/evidence").mkdir(parents=True)
        (old / "item/pr_body.md").write_text("body", encoding="utf-8")
        (old / "item/evidence/suite.log").write_bytes(b"x" * (swarms.TASKS_MAX_BYTES + 1))
        (old / "item/wt-swarms-master").mkdir()
        (old / "item/wt-swarms-master/.git").write_text("gitdir: elsewhere", encoding="utf-8")
        self.clone("mac")
        swarms.main(["tasks", "migrate", "--source", str(old)])
        with self.assertRaises(SystemExit):  # once per machine
            swarms.main(["tasks", "migrate", "--source", str(old)])
        check = self.clone("check")
        self.assertEqual(sorted(p.relative_to(check).as_posix() for p in check.rglob("*")
                                if p.is_file() and ".git" not in p.parts),
                         [".gitignore", "README.md", "item/pr_body.md", "ledger/mac.tsv"])
        self.assertEqual([(r["item"], r["target"]) for r in swarms.read_ledger(check / "ledger/mac.tsv")],
                         [("a", "framework"), ("b", "api"), ("pick", "framework")])
