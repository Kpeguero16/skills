"""The Ledger through its interface: record picks and posts, take outcomes, then read back the rows or a report.

A test seeds the Ledger the way a caller would. The two exceptions are files from before a rule existed, which
no call can write any more: those are spelled out as text by old_file.
"""
from __future__ import annotations

import datetime as dt
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from _load import swarms
from _repos import TasksRemote

import ledger  # noqa: E402  (_load puts the scripts folder on sys.path)

FW, API_TARGET = swarms.TARGETS["framework"], swarms.TARGETS["api"]
SWARMS, DOCS, API = FW.code.repo, FW.docs.repo, API_TARGET.code.repo
MIX = lambda repos: swarms.mix_text(swarms.code_mix(repos))  # noqa: E731
# The file's first line, spelled out: the format on disk is a contract with the files already in the tasks repo.
HEADER = "listed\titem\tsource\ttype\test_lines\tpr\topened\tlines\tstate\tmerged\thours\treason\tbrief\tlater\tclosed\ttarget\tupdated"


def outcome(n, state="open", title=None, opened="2026-12-01T10:00:00Z", merged=None, closed=None, lines=3, body="",
            later="", said="", changes_requested=False) -> ledger.Outcome:
    """What GitHub holds for PR n, as the sync's caller hands it over."""
    title = title or f"x{n}"
    return ledger.Outcome(number=n, title=title, kind=swarms.pr_type(title), body=body, state=state,
                          opened=swarms.parse_ts(opened), merged=swarms.parse_ts(merged), closed=swarms.parse_ts(closed),
                          lines=lines, changes_requested=changes_requested, later=later, said=lambda: said)


def noon(day: str) -> str:
    """Midday on that day by this machine's clock, which is the clock the Ledger writes its dates in."""
    return dt.datetime.fromisoformat(f"{day}T12:00:00").astimezone().isoformat()


def take(by_repo, taken=None, since=dt.date(2026, 1, 1), file=None, unread=RuntimeError):
    """Sync the Ledger with these outcomes per repo, as if GitHub held them."""
    def outcomes(t, repo, follow_from):
        found = by_repo.get(repo, [])
        if isinstance(found, Exception):
            raise found
        return found
    return ledger.sync(outcomes, taken or (lambda t, issue: None), unread, since, file)


def old_file(file: Path, header: str, *lines: str) -> None:
    """A Ledger file as an older swarms.py left it."""
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8", newline="\n")


class Rows(unittest.TestCase):
    """One machine, whose Tasks root is a plain folder: nothing to pull or push."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "tasks"
        env = mock.patch.dict(os.environ, {"SWARMS_TASKS": str(self.root), "SWARMS_MACHINE": "mac"})
        env.start()
        self.addCleanup(env.stop)

    def drop_note(self, name: str) -> None:
        (self.root / name).mkdir(parents=True)
        (self.root / name / "DROPPED.md").write_text("why", encoding="utf-8")

    def by_pr(self, file=None) -> dict:
        return {r["pr"]: r for r in ledger.rows(file)}

    def test_a_pick_is_refused_once_its_task_folder_holds_a_dropped_note(self):
        lead = "handoffs/2026-11-14/5-some-item.md"
        self.drop_note("some-item")
        with self.assertRaises(SystemExit) as stop:
            swarms.main(["ledger", "add", "--item", "x", "--brief", lead])
        self.assertIn("DROPPED.md", str(stop.exception))
        self.assertEqual(ledger.rows(), [])
        with redirect_stdout(io.StringIO()):
            swarms.main(["ledger", "add", "--item", "y", "--brief", "handoffs/2026-11-14/6-other-item.md"])
        self.assertEqual([r["item"] for r in ledger.rows()], ["y"])

    def test_a_dropped_item_keeps_its_reason_and_is_refused_under_any_other_name(self):
        lead = "leads/2026-12-06/2-some-item.md"
        with redirect_stdout(io.StringIO()):
            swarms.main(["ledger", "add", "--item", "x", "--source", "issue #5", "--lead", lead])
            with self.assertRaises(SystemExit):  # no DROPPED.md yet
                swarms.main(["ledger", "reason", "--lead", lead, "--reason", "can't reproduce"])
            self.drop_note("some-item")
            swarms.main(["ledger", "reason", "--lead", lead, "--reason", "can't reproduce"])
        row, = ledger.rows()
        self.assertEqual((row["state"], row["reason"]), ("dropped", "can't reproduce"))
        self.assertEqual(ledger.finished([lead]), {lead: "dropped"})

        def never(t, issue):
            raise AssertionError("a dropped item isn't looked up")
        self.assertEqual(take({}, taken=never), (0, 0, []))
        stats = ledger.stats(None, SWARMS, MIX)
        self.assertIn("Listed but never opened: 0.", stats)
        self.assertIn("Dropped at the spec step: 1.\n- x: can't reproduce", stats)
        # Found again under another lead name: by its issue, or by the same slug in another spelling or on Windows.
        for source, other in (("issue #5", "leads/2026-12-07/3-other-name.md"),
                              ("bug found by reading", "leads/2026-12-07/1-Some_Item.md"),
                              ("bug found by reading", r"C:\tasks\leads\2026-12-07\4-some item.md")):
            with self.assertRaises(SystemExit) as stop:
                swarms.main(["ledger", "add", "--item", "y", "--source", source, "--lead", other])
            self.assertIn("can't reproduce", str(stop.exception))
        with self.assertRaises(SystemExit):  # the same issue number on the other target is another issue
            ledger.add_pick(FW, "z", source="issue #5")
        ledger.add_pick(API_TARGET, "z", source="issue #5")

    def test_an_owner_thread_on_a_pr_records_a_drop(self):
        ledger.record_post(f"{SWARMS}#7", "x", kind="", source="issue #8")
        with redirect_stdout(io.StringIO()) as out:
            swarms.main(["ledger", "reason", "--pr", f"{SWARMS}#7", "--reason", "wrong direction", "--dropped"])
        self.assertEqual(out.getvalue().strip(), f"{SWARMS}#7: wrong direction")
        self.assertEqual(ledger.rows()[0]["state"], "dropped")
        with self.assertRaises(SystemExit):
            swarms.main(["ledger", "add", "--item", "y", "--source", "issue #8"])

    def test_a_pick_its_pr_and_a_close_come_back_as_rows_and_in_the_stats(self):
        file = self.root.parent / "outcomes.tsv"  # --ledger: one file, outside the Tasks root
        line = ledger.add_pick(FW, "[CHORE][a][Delete a]", kind="CHORE", source="deletion", est_lines="6",
                               listed="2026-11-01", file=file)
        self.assertEqual(line.split("\t")[:5], ["2026-11-01", "[CHORE][a][Delete a]", "deletion", "CHORE", "6"])
        counts = take({SWARMS: [
            outcome(1, "merged", "[CHORE][a][Delete a]", "2026-11-01T10:00:00Z", merged="2026-11-01T11:30:00Z", lines=6),
            outcome(2, "closed", "[FIX][b][Fix b]\twith a tab", "2026-11-01T10:00:00Z", closed="2026-11-02T10:00:00Z",
                    lines=140, said="Not needed.\nThanks")]}, file=file)
        self.assertEqual(counts, (1, 1, []))  # the close is new, the merge landed on the pick
        back = ledger.rows(file)
        self.assertEqual(len(back), 2)
        self.assertEqual((back[0]["source"], back[0]["pr"], back[0]["est_lines"], back[0]["hours"]),
                         ("deletion", f"{SWARMS}#1", "6", "1.5"))
        self.assertEqual(back[1]["item"], "[FIX][b][Fix b] with a tab")
        self.assertEqual(back[1]["reason"], "Not needed. Thanks")
        self.assertEqual(file.read_text(encoding="utf-8").splitlines()[0], HEADER)
        stats = ledger.stats(None, SWARMS, MIX, file)
        self.assertIn("| CHORE | 1 | 1 | 0 | 0 | 1.5 |", stats)
        self.assertIn("| 100 to 299 | 1 | 0 | 0 | 1 |  |", stats)
        self.assertIn(f"{SWARMS}#2 [FIX][b][Fix b] with a tab: Not needed. Thanks", stats)
        self.assertFalse(self.root.exists())  # the Tasks root took no part

    def test_a_failed_write_leaves_no_temp_file(self):
        file = self.root.parent / "outcomes.tsv"
        with mock.patch.object(os, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                ledger.add_pick(FW, "x", file=file)
        self.assertEqual(list(file.parent.iterdir()), [])

    def test_empty_values_never_overwrite(self):
        ledger.add_pick(FW, "x", source="issue #1")
        ledger.add_pick(FW, "x", source="", est_lines="5")
        row, = ledger.rows()
        self.assertEqual((row["source"], row["est_lines"]), ("issue #1", "5"))
        ledger.record_post(f"{SWARMS}#3", "x", kind="", source=" \t\n ", est_lines="  ")  # whitespace is empty too
        row, = ledger.rows()
        self.assertEqual((row["pr"], row["source"], row["est_lines"]), (f"{SWARMS}#3", "issue #1", "5"))

    def test_a_post_under_another_item_name_lands_on_the_pick_with_the_same_lead(self):
        clone = Path(tempfile.gettempdir()) / "swarms-clone"
        lead = "tasks/handoffs/2026-11-05/3-dead-test.md"
        want = (f"{SWARMS}#9", "[TEST][t][Delete the dead test]", "deletion", "55")
        with mock.patch.dict(os.environ, {"SWARMS_REPO": str(clone)}):
            ledger.add_pick(FW, "[TEST][t][Delete the dead test]", source="deletion", est_lines="55", lead=lead,
                            listed="2026-11-05")
            # Posted later under a reworded item and the absolute path.
            where = ledger.record_post(f"{SWARMS}#9", "Delete the dead test", kind="", source="daily-opportunities",
                                       est_lines="57", lead=str(clone / lead))
            self.assertEqual(where, self.root / "ledger" / "mac.tsv")
            row, = ledger.rows()
            self.assertEqual((row["pr"], row["item"], row["source"], row["est_lines"]), want)
            self.assertEqual(row["state"], "open")
            # Rows an older swarms.py split in two: sync folds them back into one.
            split = self.root.parent / "split.tsv"
            old_file(split, "listed\titem\tsource\test_lines\tpr\tbrief\tstate",
                     f"2026-11-05\t[TEST][t][Delete the dead test]\tdeletion\t55\t\t{lead}\tlisted",
                     f"2026-11-05\tDelete the dead test\tdaily-opportunities\t\t{SWARMS}#9\t{clone / lead}\tmerged")
            self.assertEqual(take({}, file=split), (0, 1, []))
            row, = ledger.rows(split)
            self.assertEqual((row["pr"], row["item"], row["source"], row["est_lines"]), want)

    def test_a_lead_listed_on_one_machine_matches_its_path_on_another(self):
        name = "leads/2026-12-26/2-uv-cache.md"
        listed = f"C:/Users/me/Documents/Programming/swarms-tasks/{name}"
        for i, here in enumerate((name, f"/home/me/swarms-tasks/{name}", listed.replace("/", "\\"))):
            with self.subTest(here=here), mock.patch.dict(os.environ, {"SWARMS_TASKS": str(self.root / str(i))}):
                ledger.add_pick(FW, "[FIX][a][b]", source="issue #9", lead=listed)
                self.assertEqual(ledger.finished([here]), {})
                ledger.record_post("o/r#1", "Fix b", kind="FIX", lead=here)
                row, = ledger.rows()
                self.assertEqual((row["item"], row["state"], row["pr"]), ("[FIX][a][b]", "open", "o/r#1"))
                self.assertEqual(ledger.finished([here, "leads/2026-12-25/2-uv-cache.md"]), {here: "o/r#1"})

    def test_stats_count_the_merges_someone_undid_later(self):
        take({SWARMS: [outcome(2, "merged", "x", merged="2026-12-01T12:00:00Z", later="changed by fix #11"),
                       outcome(6, "merged", "y", merged="2026-12-01T12:00:00Z")]})
        self.assertIn(f"1 of 2 merged.\n- {SWARMS}#2 x: changed by fix #11", ledger.stats(None, SWARMS, MIX))
        take({SWARMS: [outcome(2, "merged", "x", merged="2026-12-01T12:00:00Z")]})  # a sync that finds nothing new
        self.assertEqual(self.by_pr()[f"{SWARMS}#2"]["later"], "changed by fix #11")

    def test_each_close_is_unexplained_until_it_has_an_answer_and_unknown_is_one(self):
        before = (ledger.REASONS_START - dt.timedelta(days=1)).isoformat()
        closes = [outcome(1, "closed", closed=noon(before)),
                  outcome(2, "closed", closed=noon("2026-12-05"), said="not needed"),
                  outcome(3, "closed", closed=noon("2026-12-05"))]
        take({SWARMS: closes})
        asked = ledger.unexplained()
        self.assertTrue(asked.startswith(f"{SWARMS}#3 closed 2026-12-05"), asked)
        self.assertTrue(asked.endswith(": x3"), asked)
        self.assertEqual(len(asked.splitlines()), 1)
        self.assertEqual(len(ledger.unexplained(dt.date(2026, 12, 1)).splitlines()), 2)  # --since reaches further back
        with redirect_stdout(io.StringIO()):
            swarms.main(["ledger", "reason", "--pr", f"{SWARMS}#3", "--reason", "Unknown"])
        self.assertEqual(self.by_pr()[f"{SWARMS}#3"]["reason"], "unknown")
        self.assertEqual(ledger.unexplained(), "No PR closed without a reason since 2026-12-05.")
        take({SWARMS: closes + [outcome(4, changes_requested=True, said="split it")]})
        stats = ledger.stats(None, SWARMS, MIX)
        self.assertIn(f"Closed, with the reason:\n- {SWARMS}#1 x1: closed with no comment from Kye", stats)
        self.assertIn(f"- {SWARMS}#3 x3: unknown\n\nChanges requested:\n- {SWARMS}#4 x4: split it", stats)
        with self.assertRaises(SystemExit):
            swarms.main(["ledger", "reason", "--pr", f"{SWARMS}#9", "--reason", "dup"])
        with self.assertRaises(SystemExit) as stop:  # Kye's own words stay unless --force
            swarms.main(["ledger", "reason", "--pr", f"{SWARMS}#2", "--reason", "dup"])
        self.assertIn("not needed", str(stop.exception))
        with redirect_stdout(io.StringIO()):
            swarms.main(["ledger", "reason", "--pr", f"{SWARMS}#2", "--reason", "dup", "--force"])
        self.assertEqual(self.by_pr()[f"{SWARMS}#2"]["reason"], "dup")

    def test_sync_keeps_a_stored_reason_and_an_owner_threads_drop_until_the_pr_merges(self):
        closed = [outcome(1, "closed", closed=noon("2026-12-01"), said="Kye's later words"),
                  outcome(2, "closed", "[FIX][a][Fix 2]", closed=noon("2026-12-05"), said="Kye's later words")]
        take({SWARMS: [outcome(1), outcome(2, title="[FIX][a][Fix 2]")]})
        ledger.set_reason(FW, "unknown", pr=f"{SWARMS}#1")
        ledger.set_reason(FW, "wrong", pr=f"{SWARMS}#2", dropped=True)
        take({SWARMS: closed})
        self.assertEqual([(r["state"], r["reason"], r["closed"][:10]) for r in ledger.rows()],
                         [("closed", "unknown", "2026-12-01"), ("dropped", "wrong", "2026-12-05")])
        self.assertIn(f"Dropped at the spec step: 1.\n- {SWARMS}#2 [FIX][a][Fix 2]: wrong", ledger.stats(None, SWARMS, MIX))
        take({SWARMS: [outcome(2, "merged", "[FIX][a][Fix 2]", merged="2026-12-06T12:00:00Z")]})
        self.assertEqual(self.by_pr()[f"{SWARMS}#2"]["state"], "merged")

    def test_a_pick_someone_else_took_and_another_files_rows(self):
        today = dt.date.today()
        long_ago = today - dt.timedelta(days=2)
        now = swarms.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
        ledger.add_pick(FW, "[FEAT][ReasoningDuo.usage][Add it]", source="issue #3676")
        ledger.add_pick(FW, "[FEAT][old][Listed before the sync's first day]", source="issue #3000",
                        listed=(long_ago - dt.timedelta(days=30)).isoformat())
        asked = []

        def taken(t, issue):
            asked.append((t.name, issue))
            return ledger.Taken(by="Steve-Dusty", number=3696, hours=19.1)
        merged = outcome(1, "merged", "[FIX][a][Fix a]", opened=now, merged=now, lines=5)
        self.assertEqual(take({SWARMS: [merged]}, taken, since=long_ago), (1, 1, []))
        self.assertEqual(asked, [("framework", 3676)])
        pick = next(r for r in ledger.rows() if r["source"] == "issue #3676")
        self.assertEqual((pick["state"], pick["hours"], pick["reason"]), ("taken", "19.1", "taken by Steve-Dusty in #3696"))
        asked.clear()
        take({SWARMS: [merged]}, taken, since=long_ago)
        self.assertEqual(asked, [])  # a taken pick is settled
        # Another machine's file, merged in for the report: the same pick under another title, the planning row
        # of the merged PR, and a PR this machine never saw.
        pc = self.root.parent / "pc.tsv"
        ledger.add_pick(FW, "[FEAT][ReasoningDuo.usage][Same issue, other title]", source="issue #3676", file=pc)
        ledger.add_pick(FW, "[FIX][a][Fix a]", source="issue #9", lead="b.md", file=pc)
        take({SWARMS: [outcome(2, title="[FIX][c][Fix c]", opened=now)]}, since=long_ago, file=pc)
        stats = ledger.stats(40, SWARMS, MIX, add=[pc])
        self.assertIn("2 PRs, 1 merged.", stats)
        self.assertIn("| issue | 1 | 1 | 0 | 0 | 0.0 |", stats)  # the merged PR took its source from the other file
        self.assertIn("| unknown | 1 | 0 | 1 | 0 |  |", stats)
        self.assertIn("Listed but never opened: 1.", stats)  # the old pick, and not the taken one twice
        self.assertIn("Taken by others first: 1, a median 19.1 hours after the issue opened.", stats)

    def test_sources_take_one_spelling_per_kind(self):
        cases = {"Kye issue #3780": "issue #3780", "kye-issue #3794": "issue #3794", "Kye's issue #3549": "issue #3549",
                 "kyegomez/swarms#3786": "issue #3786", "issue #3787": "issue #3787", "Speed": "speed",
                 "sibling of #3497": "sibling of #3497", "meeting 2026-11-25": "meeting 2026-11-25",
                 "Kye at the 2026-11-25 daily call": "", "fuzz": "", "issue #3347 follow-up from #3356": ""}
        file = self.root.parent / "outcomes.tsv"
        for i, (typed, want) in enumerate(cases.items()):
            with self.subTest(typed=typed):
                if want:
                    ledger.add_pick(FW, f"item {i}", source=typed, file=file)
                    self.assertEqual(ledger.rows(file)[-1]["source"], want)
                else:
                    with self.assertRaises(SystemExit) as stop:
                        swarms.main(["ledger", "add", "--item", "x", "--source", typed, "--ledger", str(file)])
                    self.assertIn("isn't one of the swarms-picks forms", str(stop.exception))
        with redirect_stdout(io.StringIO()):  # --since belongs to sync and unexplained; add doesn't read it
            self.assertEqual(swarms.main(["ledger", "add", "--item", "y", "--since", "not a day", "--ledger", str(file)]), 0)
        early = self.root.parent / "early.tsv"  # a pick written before this rule
        old_file(early, "item\tsource\tbrief\tpr", "x\tKye issue #5\t\t")
        ledger.add_pick(FW, "x", pr=f"{SWARMS}#9", file=early)
        self.assertEqual([(r["pr"], r["source"]) for r in ledger.rows(early)], [(f"{SWARMS}#9", "issue #5")])

    def test_a_pr_nobody_picked_takes_its_source_from_the_issue_its_body_closes(self):
        take({SWARMS: [outcome(1, body="Closes #3157.\n\nDeletes it."), outcome(2, body="No issue.")]})
        self.assertEqual([r["source"] for r in ledger.rows()], ["issue #3157", "unknown"])

    def test_stats_group_prs_by_lines_changed(self):
        sizes = (0, 29, 30, 99, 100, 299, 300)
        take({SWARMS: [outcome(n, lines=lines) for n, lines in enumerate(sizes, 1)]})
        stats = ledger.stats(None, SWARMS, MIX)
        self.assertIn("| under 30 | 2 | 0 | 2 | 0 |  |\n| 30 to 99 | 2 | 0 | 2 | 0 |  |\n"
                      "| 100 to 299 | 2 | 0 | 2 | 0 |  |\n| 300 and up | 1 | 0 | 1 | 0 |  |", stats)

    def test_stats_give_merge_rate_and_hours_per_target_and_the_drops_per_target(self):
        def merged(n, hours):
            return outcome(n, "merged", merged=f"2026-12-01T{10 + hours}:00:00Z")
        take({SWARMS: [merged(1, 1), merged(2, 3), merged(3, 2), outcome(4, "closed", closed="2026-12-02T10:00:00Z")],
              DOCS: [merged(5, 5)], API: [merged(6, 10), outcome(7)]})
        for t, name, why, day in ((API_TARGET, "a", "no repro", "2026-12-01"), (FW, "b", "already fixed", "2026-12-02")):
            lead = f"leads/{day}/1-{name}.md"
            ledger.add_pick(t, name, lead=lead, listed=day)
            self.drop_note(name)
            ledger.set_reason(t, why, lead=lead)
        stats = ledger.stats(None, SWARMS, MIX)  # the repo picks the rows of the other tables only
        self.assertIn("| Repo | PRs | merged | open | closed | merge rate | median hours to merge |\n"
                      "| --- | --- | --- | --- | --- | --- | --- |\n"
                      "| Swarms | 4 | 3 | 0 | 1 | 75% | 2.0 |\n"
                      "| Swarms docs | 1 | 1 | 0 | 0 | 100% | 5.0 |\n"
                      "| Swarms API | 2 | 1 | 1 | 0 | 50% | 10.0 |", stats)
        self.assertIn("4 PRs, 3 merged.", stats)
        self.assertIn("Dropped at the spec step: 2 (api 1, framework 1).\n- a: no repro\n- b: already fixed", stats)

    def test_stats_report_the_mix_of_code_prs_over_every_target_without_docs_prs(self):
        repos = [SWARMS] * 3 + [API, DOCS, API_TARGET.docs.repo, "Kpeguero16/skills"]
        for i, repo in enumerate(repos):
            ledger.add_pick(FW, f"x{i}", pr=f"{repo}#{i}")
        self.assertIn("Code PRs opened: api 1 (25%), framework 3 (75%).", ledger.stats(7, SWARMS, MIX))
        targets = {r["pr"].split("#")[0]: r["target"] for r in ledger.rows()}
        self.assertEqual((targets[SWARMS], targets[API], targets[DOCS]), ("framework", "api", "framework"))

    def test_a_repo_github_cant_show_keeps_its_rows_and_the_others_still_sync(self):
        take({SWARMS: [outcome(1)], API: [outcome(2)]})
        counts = take({SWARMS: RuntimeError("HTTP 502"), API: [outcome(2, "merged", merged="2026-12-01T12:00:00Z")]})
        self.assertEqual(counts, (0, 1, [f"{SWARMS}: HTTP 502"]))
        rows = self.by_pr()
        self.assertEqual((rows[f"{SWARMS}#1"]["state"], rows[f"{API}#2"]["state"]), ("open", "merged"))
        with self.assertRaises(KeyError):  # any other error is a bug, and stops the sync
            take({SWARMS: KeyError("state")})

    def test_an_empty_ledger_wants_a_first_day_before_it_syncs(self):
        with self.assertRaisesRegex(SystemExit, "Backfill it first with --since"):
            take({SWARMS: [outcome(1)]}, since=None)
        self.assertEqual(ledger.rows(), [])
        take({SWARMS: [outcome(1, opened="2026-12-03T10:00:00Z"), outcome(2, opened="2026-11-20T10:00:00Z")]},
             since=dt.date(2026, 12, 1))
        self.assertEqual([r["pr"] for r in ledger.rows()], [f"{SWARMS}#1"])  # opened before the first day: left out
        take({SWARMS: [outcome(1, "closed", opened="2026-12-03T10:00:00Z", closed="2026-12-04T10:00:00Z")]}, since=None)
        self.assertEqual(ledger.rows()[0]["state"], "closed")  # by default, from the oldest row on


class Machines(unittest.TestCase):
    """Two machines, each with its own clone of the tasks repo and its own Ledger file."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.remote = TasksRemote(self.base)
        self.reads = 0

    def on(self, machine: str, clone: str | None = None):
        """Be that machine until the block ends."""
        root = self.base / (clone or machine)
        if not root.exists():
            self.remote.clone(root.name)
        return mock.patch.dict(os.environ, {"SWARMS_TASKS": str(root), "SWARMS_MACHINE": machine})

    def pushed(self) -> list[dict]:
        """The Ledger as a machine that has only just cloned the tasks repo reads it."""
        self.reads += 1
        with self.on("reader", f"read{self.reads}"):
            return ledger.rows()

    def test_a_row_without_a_pr_or_a_target_is_the_frameworks_and_a_new_pick_keeps_the_commands(self):
        with self.on("mac"):
            # A file from before the API was a target: no target column, and none of the later ones.
            old_file(self.base / "mac" / "ledger" / "mac.tsv",
                     "listed\titem\tsource\ttype\test_lines\tpr\topened\tlines\tstate\tmerged\thours\treason\tbrief",
                     "2026-11-01\told pick")
            with mock.patch("sys.stdout"):
                self.assertEqual(swarms.main(["ledger", "add", "--target", "api", "--item", "new pick"]), 0)
        self.assertEqual(sorted((r["item"], r["target"]) for r in self.pushed()),
                         [("new pick", "api"), ("old pick", "framework")])
        written = (self.base / "read1" / "ledger" / "mac.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(written[0], HEADER)  # rewritten with today's columns, in the same order
        self.assertEqual(written[1].split("\t")[:2], ["2026-11-01", "old pick"])

    def test_every_machines_rows_read_as_one_ledger_with_each_rows_newest_copy(self):
        with self.on("pc"):
            take({SWARMS: [outcome(5, title="a", changes_requested=True, said="split it")]})
            ledger.add_pick(FW, "pc pick", listed="2026-12-01")
        with self.on("mac"):
            take({SWARMS: [outcome(5, "merged", "a", merged="2026-12-02T10:00:00Z")]})
        rows = self.pushed()
        self.assertEqual(sorted((r["item"], r["state"], r["reason"]) for r in rows),
                         [("a", "merged", "split it"), ("pc pick", "listed", "")])
        stamps = {r["item"]: r["updated"] for r in rows}
        self.assertTrue(all(stamps.values()))
        with self.on("mac"):
            ledger.record_post(f"{API}#7", "b", kind="")
            ledger.record_post(f"{API}#8", "pc pick", kind="")  # listed for the framework before its API PR existed
        rows = {r["item"]: r for r in self.pushed()}
        self.assertEqual({item: r["target"] for item, r in rows.items()}, {"a": "framework", "pc pick": "api", "b": "api"})
        self.assertEqual(rows["a"]["updated"], stamps["a"])  # an unchanged row keeps its stamp
        self.assertGreater(rows["pc pick"]["updated"], stamps["pc pick"])
        self.assertEqual(self.remote.subjects()[0], f"Posted {API}#8")
        self.assertEqual(sorted(p.name for p in (self.base / "read2" / "ledger").iterdir()), ["mac.tsv", "pc.tsv"])

    def test_between_copies_with_no_stamp_the_later_state_wins(self):
        header = "pr\tstate\tclosed\treason"
        copies = [[f"{SWARMS}#5\topen\t\t", f"{SWARMS}#6\tclosed\t2026-12-01\told"],
                  [f"{SWARMS}#5\tclosed\t2026-12-03\t", f"{SWARMS}#6\tclosed\t2026-12-04\tnew"]]
        for mine, theirs in ((0, 1), (1, 0)):  # whichever file is this machine's, and so read first
            with self.subTest(mine=mine), self.on("mac", f"mac{mine}"):
                folder = self.base / f"mac{mine}" / "ledger"
                old_file(folder / "mac.tsv", header, *copies[mine])
                old_file(folder / "pc.tsv", header, *copies[theirs])
                self.assertEqual([(r["pr"], r["state"], r["closed"], r["reason"]) for r in ledger.rows()],
                                 [(f"{SWARMS}#5", "closed", "2026-12-03", ""), (f"{SWARMS}#6", "closed", "2026-12-04", "new")])

    def test_picks_of_the_same_issue_number_on_two_targets_stay_apart(self):
        with self.on("pc"):
            ledger.add_pick(API_TARGET, "api pick", source="issue #12")
        with self.on("mac"):
            ledger.add_pick(FW, "fw pick", source="issue #12")
        self.assertEqual(sorted((r["item"], r["target"]) for r in self.pushed()),
                         [("api pick", "api"), ("fw pick", "framework")])

    def test_ledger_sync_reads_github_and_pushes_this_machines_file_with_target_and_stamp(self):
        pr = {"number": 5, "title": "[FIX][a][Fix it]", "state": "OPEN", "createdAt": "2026-12-01T10:00:00Z",
              "mergedAt": None, "closedAt": None, "additions": 2, "deletions": 1, "reviewDecision": "", "body": ""}
        fake = lambda *args, **kw: [pr] if "--author" in args and SWARMS in args else []  # noqa: E731
        with self.on("mac"), mock.patch.object(swarms, "gh", fake), mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(swarms.main(["ledger", "sync", "--since", "2026-12-01"]), 0)
        self.assertEqual(out.getvalue().strip(), f"{self.base / 'mac' / 'ledger' / 'mac.tsv'}: 1 rows added, 0 updated")
        row, = self.pushed()
        self.assertEqual((row["pr"], row["type"], row["lines"], row["state"], row["target"], bool(row["updated"])),
                         (f"{SWARMS}#5", "FIX", "3", "open", "framework", True))
        self.assertEqual(self.remote.subjects()[0], "ledger sync")


if __name__ == "__main__":
    unittest.main()
