"""Unit tests for skills/swarms-tools/scripts/swarms.py. Offline: nothing here calls gh or git."""
from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import ROOT, swarms
from _repos import MainClone, git

FW = swarms.TARGETS["framework"]
ME = "Kpeguero16"
github = swarms.github
# The one commit a fixture's branch holds.
COMMIT = github.Commit("a" * 40, "x\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")


class Dates(unittest.TestCase):
    def test_dst_days_get_an_offset_per_end(self):
        try:
            from zoneinfo import ZoneInfo
            eastern = ZoneInfo("America/New_York")
        except Exception:  # Windows without the tzdata package
            self.skipTest("no tz database")
        self.assertEqual(
            swarms.day_range(dt.date(2026, 11, 1), eastern),
            ("2026-11-01T00:00:00-04:00", "2026-11-01T23:59:59-05:00"),
        )
        self.assertEqual(
            swarms.day_range(dt.date(2026, 3, 8), eastern),
            ("2026-03-08T00:00:00-05:00", "2026-03-08T23:59:59-04:00"),
        )

    def test_local_range_covers_the_day(self):
        start, end = swarms.day_range(dt.date(2026, 11, 4))
        self.assertTrue(start.startswith("2026-11-04T00:00:00"))
        self.assertTrue(end.startswith("2026-11-04T23:59:59"))

    def test_parse_day(self):
        self.assertEqual(swarms.parse_day("2026-11-04"), dt.date(2026, 11, 4))
        self.assertEqual(swarms.parse_day("yesterday"), dt.date.today() - dt.timedelta(days=1))

    def test_github_timestamps_parse(self):
        self.assertEqual(swarms.parse_ts("2026-11-04T12:00:00Z").utcoffset(), dt.timedelta(0))
        self.assertIsNotNone(swarms.parse_ts("2026-11-04T20:12:01.123Z"))


class Discord(unittest.TestCase):
    def test_escapes_formatting_characters(self):
        self.assertEqual(swarms.discord_escape("[FIX][Agent.__init__][a*b~c`d|e]"),
                         "[FIX][Agent.\\_\\_init\\_\\_][a\\*b\\~c\\`d\\|e]")

    def test_message_groups_sorts_and_drops_empty_repos(self):
        groups = {
            FW.code.repo: [
                github.PR(title="[FIX][b][Second]", url="https://x/2", created="2026-11-04T15:00:00Z"),
                github.PR(title="[FIX][a_b][First]", url="https://x/1", created="2026-11-04T14:00:00Z"),
            ],
            FW.docs.repo: [],
        }
        self.assertEqual(swarms.discord_messages(groups),
                         ["**Swarms**\n- [FIX][a\\_b][First] - <https://x/1>\n- [FIX][b][Second] - <https://x/2>"])


class Titles(unittest.TestCase):
    def test_type(self):
        self.assertEqual(swarms.pr_type("[chore][x][y]"), "CHORE")
        self.assertEqual(swarms.pr_type("no prefix"), "")

    def test_budget_counts_non_blank_lines_in_swarms_and_tests_only(self):
        diff = ("diff --git a/swarms/a.py b/swarms/a.py\n--- a/swarms/a.py\n+++ b/swarms/a.py\n@@ -1 +1,2 @@\n-y\n+x = 1\n+\n"
                "diff --git a/tests/t.py b/tests/t.py\n@@ -0,0 +1,3 @@\n+++ counts\n+   \n+assert x\n"
                "diff --git a/examples/e.py b/examples/e.py\n@@ -0,0 +1 @@\n+print()\n")
        self.assertEqual(swarms.budget_for(FW, swarms.diff_files(diff)), (1, 2, 20))
        self.assertEqual(swarms.budget_for(FW, [("swarms/a.py", 108), ("tests/t.py", 57)]), (108, 57, 108))

    def test_copies_finds_a_function_the_base_or_another_open_pr_already_has(self):
        diff = ("diff --git a/swarms/structs/a.py b/swarms/structs/a.py\n@@ -1,2 +1,5 @@\n-    def _old(self):\n"
                "+    def _old(self, x):\n+    def _require_unique(self):\n+    def run(self):\n+    def __init__(self):\n"
                "diff --git a/swarms/structs/f.py b/swarms/structs/f.py\n@@ -1 +1 @@\n-def run():\n+def run(x):\n"
                "diff --git a/swarms/structs/d.py b/swarms/structs/d.py\n@@ -1 +1 @@\n-def _moved():\n+    def _old(self):\n"
                "diff --git a/swarms/structs/e.py b/swarms/structs/e.py\n@@ -0,0 +1 @@\n+def _moved():\n"
                "diff --git a/tests/t.py b/tests/t.py\n@@ -0,0 +1 @@\n+def _require_unique():\n")
        added = swarms.added_defs(FW, diff)
        self.assertEqual(added, {"_require_unique": {"files": {"swarms/structs/a.py"}, "helper": True},
                                 "_old": {"files": {"swarms/structs/d.py"}, "helper": True},
                                 "run": {"files": {"swarms/structs/a.py"}, "helper": False}})
        base = {"_require_unique": {"swarms/structs/b.py"}, "run": {"swarms/structs/b.py"}}
        prs = {7: {"run": {"swarms/structs/c.py"}, "_require_unique": {"swarms/structs/a.py"}}}
        self.assertEqual(swarms.copy_findings(added, base, prs), [
            "_require_unique is added in swarms/structs/a.py, and the base already defines it in swarms/structs/b.py",
            "run is added in swarms/structs/a.py, and my open PR #7 adds it in swarms/structs/c.py"])
        with tempfile.TemporaryDirectory() as tmp:
            c = MainClone(Path(tmp), FW.code.repo, "master", {
                "swarms/structs/b.py": "class B:\n    def _require_unique(self) -> None:\n        pass\n",
                "swarms/x.md": "def run(\n", "tests/test_b.py": "def run():\n    pass\n"})
            git(c.path, "fetch", "-q", "upstream")
            self.assertEqual(swarms.defs_on_base(FW, c.path, "upstream/master", ["_require_unique", "run"]),
                             {"_require_unique": {"swarms/structs/b.py"}})  # only Python under the source folder
            with self.assertRaises(SystemExit) as stop:
                swarms.defs_on_base(FW, c.path, "upstream/gone", ["run"])
            self.assertIn("FAIL git rev-parse --verify upstream/gone^{commit} in", str(stop.exception))


class Style(unittest.TestCase):
    def test_flags_only_what_the_added_lines_break(self):
        head = "\n".join([
            "def old(a):",                # 1  already there, so its backtick and missing types don't count
            '    """Return `a`."""',      # 2
            "    return a",               # 3
            "",                           # 4
            "def edited(a, b):",          # 5  added, but the diff removes the old first line too
            '    """Add `b` to a."""',    # 6  added: backtick
            "    # first",                # 7  added
            "    # second",               # 8  added: a block
            '    text = """',             # 9
            "# a heading in a prompt",    # 10 added: inside a string, so not a comment
            "# and another",              # 11 added
            '"""',                        # 12
            "    # ----------",           # 13 added: a divider
            "    return a + b  # inline",  # 14 added
            "",                           # 15
            "def fresh(x, *rest, y: int = 0):",  # 16 added: no docstring, no type on x, *rest or the return
            "    return x + y",           # 17
            "",                           # 18
            "def _typed(x: int) -> int:",  # 19 added: private and typed
            "    return x",               # 20
            "",                           # 21
            "class Worker:",              # 22 added, where a module-level run() stood
            '    """Run things."""',      # 23 added
            "    def run(self, x):",      # 24 added: a new method, one level deeper than the old run()
            "        return x",           # 25 added
        ]) + "\n"
        added = {5, 6, 7, 8, 10, 11, 13, 14, 16, 17, 19, 20, 22, 23, 24, 25}
        # edited()'s old first line stood at line 5. A fresh() removed elsewhere doesn't make line 16 an edit.
        removed = [(5, "def edited(a):"), (1, "def fresh(x):"), (22, "def run(x):")]
        found = swarms.style_findings(FW, "swarms/x.py", head, added, removed)
        self.assertEqual([(n, msg.split(";")[0]) for n, msg in found], [
            (6, "backtick in a docstring"),
            (7, "comment block of 2 lines"),
            (13, "divider comment"),
            (16, "new function fresh has no type on parameter x, parameter *rest, the return value"),
            (16, "new public function fresh has no docstring"),
            (24, "new function run has no type on parameter x, the return value"),
            (24, "new public function run has no docstring"),
        ])
        self.assertEqual([n for n, _ in swarms.style_findings(FW, "tests/x.py", head, added, [])], [6, 7, 13])
        whole = swarms.style_findings(FW, "swarms/x.py", head, None, [])  # --all: old code counts too
        self.assertIn((1, "function old has no type on parameter a, the return value"), whole)
        self.assertIn((2, "backtick in a docstring; write the name as plain words"), whole)

    def test_googles_guide_counts_on_added_lines_of_a_target_that_follows_it(self):
        text = "\n".join([
            "def oldName(a: list = []) -> None:",           # 1  not added
            '    """Do it."""',                              # 2
            "def newName(a: list = [], *, b: dict = dict(), c: tuple = ()) -> None:",  # 3
            '    """Do it."""',                              # 4
            "    try:",                                      # 5
            "        pass",                                  # 6
            "    except:",                                   # 7
            "        pass",                                  # 8
            "    except_ = ValueError",                      # 9
            "class bad_name:",                               # 10
            '    """Hold it."""',                            # 11
            "class _Good(Visitor):",                         # 12
            "    def visit_Name(self, node: str) -> None:",  # 13 an override
            '        """Visit it."""',                       # 14
        ]) + "\n"
        added = set(range(3, 15))
        found = swarms.style_findings(FW, "swarms/x.py", text, added, [])
        self.assertEqual([(n, msg.split(";")[0]) for n, msg in found], [
            (3, "mutable default argument"), (3, "mutable default argument"), (3, "newName isn't a PEP 8 name"),
            (7, "bare except"), (10, "bad_name isn't a PEP 8 name")])
        self.assertEqual([n for n, _ in swarms.style_findings(FW, "tests/x.py", text, added, [])], [3, 3, 7])
        self.assertEqual(swarms.style_findings(swarms.TARGETS["api"], "api/x.py", text, added, []), [])

    def test_added_lines_reads_new_line_numbers_and_removed_text(self):
        diff = ("diff --git a/swarms/a.py b/swarms/a.py\n--- a/swarms/a.py\n+++ b/swarms/a.py\n"
                "@@ -3,3 +3,4 @@ def f():\n keep\n-old line\n+new line\n+++ plus\n keep\n"
                "diff --git a/gone.py b/gone.py\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n")
        self.assertEqual(swarms.added_lines(diff), {"swarms/a.py": ({4, 5}, [(4, "old line")])})


class Lint(unittest.TestCase):
    def test_flags_dashes_quotes_and_vocabulary_outside_code(self):
        text = "A crucial fix — really.\nSay “done”.\n```\ncrucial = 1\n```\nUse `delve` here."
        found = swarms.lint_text(text, vocabulary=["crucial", "delve"])
        self.assertIn((1, "em dash (unslop rule 13)"), found)
        self.assertIn((2, "curly quote (unslop rule 19)"), found)
        self.assertIn((1, "'crucial' (unslop rule 7)"), found)
        self.assertEqual([f for f in found if "rule 7" in f[1]], [(1, "'crucial' (unslop rule 7)")])

    def test_discord_limit(self):
        self.assertTrue(swarms.lint_text("x" * 2000, discord=True, vocabulary=[]))
        self.assertFalse(swarms.lint_text("x" * 1999, discord=True, vocabulary=[]))

    def test_vocabulary_comes_from_unslop_rule_7(self):
        words = swarms.unslop_vocabulary()
        self.assertIn("delve", words)
        self.assertNotIn("landscape", " ".join(words))  # marked (abstract): context decides


class Checks(unittest.TestCase):
    def test_check_results_name_noise_and_let_a_rerun_that_passed_win(self):
        Check = github.Check
        checks = [Check("test", "fail"), Check("test", "pass"), Check("lint", "pending"), Check("Bounty guard", "fail", context=True)]
        self.assertEqual(swarms.check_results(checks, FW.docs.repo), [
            {"name": "Bounty guard", "result": "noise"},
            {"name": "lint", "result": "pending"},
            {"name": "test", "result": "pass"},
        ])

    def test_removed_lines_skip_headers_and_short_lines(self):
        diff = "\n".join([
            "diff --git a/x.py b/x.py", "--- a/x.py", "+++ b/x.py", "@@ -1,3 +0,0 @@",
            "-def helper_that_nobody_calls():", "-    )", "-    return compute_the_value(1)",
            "--- /dev/null", "+++ b/new.py", "+print('hi')",
        ])
        self.assertEqual(dict(swarms.removed_lines_by_file(diff)),
                         {"x.py": ["def helper_that_nobody_calls():", "return compute_the_value(1)"]})

    def seen(self, repo=FW.code.repo, body="", labels=(), **fields):
        """PR #358 as status reads it: mergeable, clean, a few days old, with no activity."""
        pr = {k: fields.pop(k) for k in ("title", "author", "deletions", "additions", "draft", "base") if k in fields}
        return github.Activity(
            pr=github.PR(**{**dict(repo=repo, number=358, url=f"https://github.com/{repo}/pull/358", body=body,
                                   labels=tuple(labels), base="main", sha="a" * 40, created="2026-11-01T00:00:00Z",
                                   updated="2026-11-04T00:00:00Z"), **pr}),
            **{**dict(mergeable="MERGEABLE", merge_state="CLEAN"), **fields})

    def row(self, repo=FW.code.repo, **facts):
        """The status row judged from facts alone, three days after the PR was last updated. What isn't a fact
        of StatusFacts describes the PR."""
        told = {k: facts.pop(k) for k in list(facts) if k not in ("inline", "compared", "since", "base_checks", "waits", "gone")}
        seen = self.seen(repo, **{"body": "Docs: checked, no update needed\n", "labels": (FW.ai_label,), **told})
        return swarms.status_row(swarms.StatusFacts(seen.pr.url, seen, swarms.parse_ts("2026-11-05T00:00:00Z"), **facts))

    def test_docs_pr_is_not_ready_while_its_framework_pr_is_open(self):
        url = f"https://github.com/{FW.docs.repo}/pull/358"

        def facts(body, state):  # #2606 is an issue, so GitHub has no PR of that number
            hub = github.Memory(activities={(FW.docs.repo, 358): self.seen(FW.docs.repo, body)},
                                prs=[github.PR(repo=FW.code.repo, number=3124, state=state)],
                                comparisons={(FW.docs.repo, "main", "a" * 40): github.Comparison()})
            return swarms.pr_facts(hub, url)

        body = "Tracks https://github.com/kyegomez/swarms/pull/3124."
        self.assertFalse(facts(body, "OPEN")["ready"])
        self.assertTrue(facts(body, "MERGED")["ready"])
        # Hand-written bodies name the PR in short form, next to the issue it closes.
        found = facts("Merge after kyegomez/swarms#3124. Closes kyegomez/swarms#2606.", "OPEN")
        self.assertEqual(found["waits_on"], [{"pr": "kyegomez/swarms#3124", "state": "OPEN"}])
        self.assertFalse(found["ready"])

    def test_a_status_row_is_the_status_files_format_under_the_names_it_has_always_had(self):
        review = github.Review("kyegomez", "APPROVED", "2026-11-03T00:00:00Z", "ok")
        row = self.row(title="[FIX][a][b]", author=ME, additions=5, deletions=2, changed_files=1, review_decision="APPROVED",
                       reviews=(review,), latest_reviews=(review,), review_requests=("other",),
                       checks=(github.Check("test", "pass"),), commits=(github.Push(ME, "2026-11-01T00:00:00Z", "Fix it"),))
        self.assertEqual(json.dumps(row), json.dumps({
            "additions": 5, "author": {"login": ME}, "baseRefName": "main", "changedFiles": 1, "closedAt": None,
            "createdAt": "2026-11-01T00:00:00Z", "deletions": 2, "headRefName": "", "headRefOid": "a" * 40,
            "headRepositoryOwner": {"login": ""}, "isDraft": False, "labels": [{"name": FW.ai_label}],
            "latestReviews": [{"author": {"login": "kyegomez"}, "state": "APPROVED", "submittedAt": "2026-11-03T00:00:00Z", "body": "ok"}],
            "mergeStateStatus": "CLEAN", "mergeable": "MERGEABLE", "mergedAt": None, "number": 358,
            "reviewDecision": "APPROVED", "reviewRequests": [{"login": "other"}], "state": "OPEN", "title": "[FIX][a][b]",
            "updatedAt": "2026-11-04T00:00:00Z", "url": f"https://github.com/{FW.code.repo}/pull/358",
            "repo": FW.code.repo, "target": "framework", "checks": [{"name": "test", "result": "pass"}],
            "ci": {"failing_pr_caused": [], "failing_also_on_base": [], "pending": []}, "activity_24h": [], "unanswered": [],
            "age_days": 4.0, "idle_days": 2.0, "has_ai_label": True, "behind_by": 0, "base_touched_files": [], "waits_on": [],
            "ready": True, "hint": "wait", "signals": []}))  # in this order too: an approval asks nothing of me

    def test_a_status_row_reads_conflicts_drafts_reviews_and_idle_days_off_the_pr(self):
        verdict = lambda **told: (lambda row: (row["hint"], row["ready"], row["signals"]))(self.row(**told))
        self.assertEqual(verdict(mergeable="CONFLICTING"), ("rebase", False, ["conflicts with the base branch"]))
        self.assertEqual(verdict(merge_state="DIRTY"), ("rebase", False, ["conflicts with the base branch"]))
        self.assertEqual(verdict(merge_state="BLOCKED"), ("wait", False, []))
        self.assertEqual(verdict(review_decision="CHANGES_REQUESTED"), ("rework", False, ["changes requested"]))
        self.assertEqual(verdict(review_decision="REVIEW_REQUIRED"), ("wait", False, []))
        self.assertEqual(verdict(checks=(github.Check("test", "pending"),)), ("wait", False, ["checks pending: test"]))
        self.assertEqual(verdict(labels=()), ("wait", True, [f"missing the {FW.ai_label} label"]))
        old = swarms.status_row(swarms.StatusFacts("https://github.com/kyegomez/swarms/pull/358", self.seen(labels=(FW.ai_label,)),
                                                   swarms.parse_ts("2026-11-08T00:00:00Z")))
        self.assertEqual((old["hint"], old["signals"]), ("nudge", ["no human activity for 4.0 days"]))
        draft = swarms.status_row(swarms.StatusFacts("https://github.com/kyegomez/swarms/pull/358", self.seen(labels=(FW.ai_label,), draft=True),
                                                     swarms.parse_ts("2026-11-08T00:00:00Z")))
        self.assertEqual((draft["hint"], draft["ready"]), ("wait", False))

    def test_a_status_row_tells_whose_word_is_last_and_which_failures_the_base_shares(self):
        said = github.Comment("kyegomez", "2026-11-04T12:00:00Z", "why this way?")
        inline = (github.Comment("kyegomez", "2026-11-04T13:00:00Z", "and here"), github.Comment("coderabbitai[bot]", "2026-11-04T14:00:00Z", "nit"))
        row = self.row(comments=(said,), inline=inline)
        self.assertEqual((row["hint"], [(u["kind"], u["who"]) for u in row["unanswered"]], row["ready"]),
                         ("rework", [("comment", "kyegomez"), ("inline comment", "kyegomez")], False))
        self.assertEqual([(a["kind"], a["who"], a["text"]) for a in row["activity_24h"]],
                         [("comment", "kyegomez", "why this way?"), ("inline comment", "kyegomez", "and here")])
        mine = github.Comment(ME, "2026-11-04T15:00:00Z", "because")
        self.assertEqual(self.row(comments=(said, mine), inline=inline)["unanswered"], [])
        pushed = github.Push(ME, "2026-11-04T15:00:00Z", "Answer the review")  # a commit of mine answers too
        self.assertEqual(self.row(comments=(said,), commits=(pushed,))["unanswered"], [])
        wordy = github.Review("kyegomez", "COMMENTED", "2026-11-04T16:00:00Z", "see above")
        silent = github.Review("kyegomez", "APPROVED", "2026-11-04T17:00:00Z", "fine")
        self.assertEqual([u["kind"] for u in self.row(reviews=(wordy, silent))["unanswered"]], ["review commented"])
        failing = tuple(github.Check(name, "fail") for name in ("lint", "test"))
        row = self.row(checks=failing, base_checks={"lint": "fail", "test": "pass"})
        self.assertEqual((row["ci"], row["hint"], row["signals"][-1]), (
            {"failing_pr_caused": ["test"], "failing_also_on_base": ["lint"], "pending": []}, "rework",
            "failing here but not on main: test"))

    def test_a_status_row_reports_each_fact_that_could_not_be_read_and_the_drift_and_a_superseded_pr(self):
        failed = swarms.Failed
        api = swarms.TARGETS["api"].code.repo  # the API's rule asks a Docs: line, which is a signal too
        row = self.row(repo=api, inline=failed("HTTP 502"), compared=failed("HTTP 500"), gone=failed("HTTP 503"))
        self.assertEqual(row["signals"], ["inline comments unread: HTTP 502", "compare failed: HTTP 500",
                                          "Docs: checked, no update needed", "superseded check failed: HTTP 503"])
        self.assertIsNone(row["behind_by"])
        behind = github.Comparison(behind=2, merge_base="c" * 40, files=("swarms/a.py", "swarms/b.py"))
        row = self.row(compared=behind, since=github.Comparison(files=("swarms/b.py", "swarms/c.py")))
        self.assertEqual((row["behind_by"], row["base_touched_files"], row["signals"][-1]),
                         (2, ["swarms/b.py"], "main changed swarms/b.py since the branch point"))
        row = self.row(compared=behind, since=failed("HTTP 500"))  # how far behind it is was read; what changed wasn't
        self.assertEqual((row["behind_by"], row["base_touched_files"], row["signals"][0]), (2, [], "compare failed: HTTP 500"))
        row = self.row(gone="main no longer has any of the 4 lines this PR removes")
        self.assertEqual((row["hint"], row["ready"], row["signals"][-1]),
                         ("close", False, "superseded: main no longer has any of the 4 lines this PR removes"))
        row = self.row(repo=FW.docs.repo, waits=(("3124", failed("HTTP 502")),))  # a code PR that couldn't be read
        self.assertEqual((row["waits_on"], row["ready"]), ([{"pr": "kyegomez/swarms#3124", "state": "UNKNOWN"}], False))

    def test_status_reads_the_base_checks_and_the_removed_lines_only_for_a_pr_that_needs_them(self):
        url = f"https://github.com/{FW.code.repo}/pull/358"
        diff = "--- a/swarms/a.py\n+++ b/swarms/a.py\n@@ -1,3 +0,0 @@\n" + "".join(f"-    value_{n} = compute_the_thing({n})\n" for n in range(3))
        seen = self.seen(base="master", deletions=3, checks=(github.Check("test", "fail"),))
        hub = github.Memory(activities={(FW.code.repo, 358): seen}, diffs={(FW.code.repo, 358): diff},
                            files={(FW.code.repo, "swarms/a.py", "master"): "x = 1\n"},
                            comparisons={(FW.code.repo, "master", "a" * 40): github.Comparison(behind=1, merge_base="c" * 40, files=("swarms/a.py",)),
                                         (FW.code.repo, "c" * 40, "master"): github.Comparison(files=("swarms/a.py",))},
                            history={(FW.code.repo, "master"): (github.Commit("f" * 40), github.Commit("e" * 40))},
                            runs={(FW.code.repo, "f" * 40): (github.Run(1, "test", "in_progress"),),
                                  (FW.code.repo, "e" * 40): (github.Run(2, "test", "completed", "failure"), github.Run(3, "lint", "completed", "success"))})
        facts = swarms.status_facts(hub, url)
        self.assertEqual((facts.base_checks, facts.gone, facts.since.files),  # the newest finished run of each check
                         ({"test": "fail", "lint": "pass"}, "master no longer has any of the 3 lines this PR removes", ("swarms/a.py",)))
        asked = []
        swarms.status_facts(hub, url, base_checks=lambda repo: asked.append(repo) or {})
        self.assertEqual(asked, [FW.code.repo])  # a status run answers for the repo itself, once
        hub.fail("commits", FW.code.repo, "HTTP 502")
        self.assertEqual(swarms.status_facts(hub, url).base_checks, {"__error__": "HTTP 502"})
        quiet = github.Memory(activities={(FW.code.repo, 358): self.seen(base="master")},
                              comparisons={(FW.code.repo, "master", "a" * 40): github.Comparison()})
        facts = swarms.status_facts(quiet, url)  # nothing failing, nothing removed: no history, diff or second compare is read
        self.assertEqual((facts.base_checks, facts.gone, facts.since), (None, None, None))

    def test_a_pr_is_superseded_when_the_base_has_none_of_the_lines_it_removes(self):
        removed = {"swarms/a.py": ["value_one = compute(1)", "value_two = compute(2)"], "swarms/b.py": ["value_three = compute(3)"]}
        gone = swarms.gone_from_base
        self.assertEqual(gone(removed, {"swarms/a.py": "x = 1\n", "swarms/b.py": None}, "master"),
                         "master no longer has any of the 3 lines this PR removes")
        self.assertIsNone(gone(removed, {"swarms/a.py": "    value_two = compute(2)\n", "swarms/b.py": None}, "master"))
        self.assertIsNone(gone({"swarms/a.py": removed["swarms/a.py"]}, {"swarms/a.py": ""}, "master"))  # too few lines to say
        self.assertIsNone(gone({f"swarms/{n}.py": ["value_one = compute(1)"] for n in range(11)}, {}, "master"))  # too many files

    def ci_hub(self, pr_log, base_conclusion="failure", running=False, **state):
        """PR #7 with a failing test job 11, whose base runs are job 22 at the merge base and job 33 at a newer commit."""
        repo, stamp = FW.code.repo, "2026-11-07T13:31:32.6984345Z "
        base_log = "\n".join([stamp + "\x1b[31mFAILED tests/a.py::test_old - boom\x1b[0m",
                              stamp + "swarms/p.py:4:8: F401 [*] `uuid` imported but unused"])
        checks = (github.Check("test", job="11"), github.Check("lint", "pass")) + (github.Check("build", "pending"),) * running
        return github.Memory(
            checks={(repo, 7): checks}, prs=[github.PR(repo=repo, number=7, sha="h" * 40)],
            comparisons={(repo, "master", "h" * 40): github.Comparison(merge_base="f" * 40)},
            history={(repo, sha * 40): (github.Commit(sha * 40),) for sha in "fe"},
            runs={(repo, sha * 40): (github.Run(job, "test", "completed", base_conclusion),) for sha, job in (("f", 22), ("e", 33))},
            logs={(repo, 11): pr_log.replace("BASE", base_log), (repo, 22): base_log,
                  (repo, 33): base_log + "\nFAILED tests/c.py::test_newer - x"}, **state)

    def test_ci_reports_only_failures_the_forked_base_did_not_have(self):
        newer = f"HEAD is now at 3a5968f Merge {'c' * 40} into {'e' * 40}\nFAILED tests/c.py::test_newer - x\n"
        cases = [  # (PR log, base conclusion, expected exit, expected line, a check still running)
            ("BASE", "failure", 0, "PASS test: 2 failures here, 0 not on master", False),
            ("BASE\nFAILED tests/b.py::test_new - x", "failure", 1, "  FAILED tests/b.py::test_new", False),
            ("BASE", "success", 1, "FAIL test: fails here and passes on master", False),
            ("no test names here", "failure", 1, "WARN test: fails here and on master, and the log names no test", False),
            ("BASE", "failure", 1, "RESULT pending", True),
            ("BASE\n./swarms/a.py:3:1: C901 'f' is too complex (12)", "failure", 0, "RESULT clean", False),
            (newer + "BASE", "failure", 0, "PASS test: 3 failures here, 0 not on master", False),
        ]
        for pr_log, base_conclusion, code, line, running in cases:
            with self.subTest(line=line):
                lines, got = swarms.ci_report(self.ci_hub(pr_log, base_conclusion, running), FW.code.repo, 7)
                self.assertEqual(got, code, lines)
                self.assertTrue(any(l.startswith(line) for l in lines), lines)

    def test_ci_ignores_line_numbers_when_it_compares_a_log_with_the_base(self):
        hub = self.ci_hub("BASE")
        hub.logs[FW.code.repo, "11"] = hub.logs[FW.code.repo, "11"].replace(":4:8:", ":9:8:")
        self.assertEqual(swarms.ci_report(hub, FW.code.repo, 7), (["PASS test: 2 failures here, 0 not on master", "RESULT clean"], 0))

    def test_ci_judges_a_check_with_no_job_a_noise_check_and_one_the_base_never_ran(self):
        Check = github.Check
        judged = lambda *checks, **facts: swarms.ci_lines(FW.docs.repo, swarms.CiFacts("main", checks, **facts))
        self.assertEqual(judged(Check("netlify", context=True), Check("Bounty guard", context=True), Check("build", "pending")), (
            ["WARN netlify: failed, and it isn't a GitHub Actions job, so there is no log to compare",
             "INFO build: still running", "RESULT pending"], 1))  # Bounty guard is noise on the docs repo
        self.assertEqual(judged(Check("links", job="11"), logs={"11": "x"}, fork="f" * 40, bases={"f" * 40: {}}),
                         (["WARN links: failed, and it hasn't run on main lately", "RESULT unknown"], 1))
        self.assertEqual(judged(Check("links", "pass")), (["RESULT clean"], 0))

    def test_ci_wait_reports_once_the_running_jobs_finish(self):
        running, done = (github.Check("build", "pending"),), (github.Check("build", "pass"),)
        hub = github.Memory(checks={(FW.code.repo, 7): github.InTurn(running, done)})
        out, waits = io.StringIO(), []
        with mock.patch.object(github, "sleep", waits.append), contextlib.redirect_stdout(out):
            self.assertEqual(swarms.main(["ci", "7", "--wait"], hub=hub), 0)
        self.assertEqual(len(waits), 1)  # it waited once, through github.sleep, and then the check had finished
        self.assertIn("RESULT clean", out.getvalue())

    def test_ci_passes_on_a_job_log_that_cannot_be_read(self):
        hub = self.ci_hub("BASE")
        hub.fail("job_log", FW.code.repo, "gh api repos/...: HTTP 404: Not Found")
        with self.assertRaisesRegex(swarms.GhError, "404"):
            swarms.ci_report(hub, FW.code.repo, 7)

    def test_the_copies_check_reads_my_newest_100_open_prs_and_nobody_elses(self):
        repo = FW.code.repo
        added = lambda n: f"diff --git a/swarms/f{n}.py b/swarms/f{n}.py\n@@ -0,0 +1 @@\n+def _helper_{n}():\n"
        mine = [github.PR(repo=repo, number=n, author=ME) for n in range(1, 102)]
        hub = github.Memory(prs=[*mine, github.PR(repo=repo, number=200, author="other")],
                            # no diff is stated for #1, the 101st of mine, nor for the other author's #200
                            diffs={(repo, n): added(n) for n in range(2, 102)})
        found = swarms.defs_in_open_prs(hub, FW, skip=50)
        self.assertEqual(sorted(found), [n for n in range(2, 102) if n != 50])
        self.assertEqual(found[101], {"_helper_101": {"swarms/f101.py"}})

    def test_competition_reads_the_first_50_prs_a_term_finds(self):
        repo = FW.code.repo
        hub = github.Memory(searches={github.query(repo=repo, search="arun"): [
            github.PR(repo=repo, number=n, author="other") for n in range(60, 0, -1)]})
        self.assertEqual([r["number"] for r in swarms.competition(hub, repo, ["arun"], None, set())], list(range(60, 10, -1)))

    def test_competition_lists_what_each_term_finds_and_whether_it_removes_the_same_lines(self):
        repo = FW.code.repo
        pr = lambda n, **f: github.PR(repo=repo, number=n, url=f"u/{n}", author="other", title=f"t{n}", **f)
        five, six, seven = pr(5, additions=3, deletions=1, created="2026-12-01T00:00:00Z", updated="2026-12-02T00:00:00Z"), pr(6, state="CLOSED"), pr(7)
        # "other" merged on five days of the last thirty, which makes a daily contributor, and "rare" on four
        ago = lambda days: f"{dt.date.today() - dt.timedelta(days=days)}T12:00:00Z"
        merges = [(who, day) for who, days in (("other", 5), ("rare", 4)) for day in range(1, days + 1)]
        merged = [github.PR(repo=repo, number=n, state="MERGED", author=who, merged=ago(day))
                  for n, (who, day) in enumerate([*merges, *[("old", day) for day in range(40, 46)]], 900)]
        hub = github.Memory(prs=merged,
                            searches={github.query(repo=repo, search="arun"): [seven, six, five],
                                      github.query(repo=repo, search="awaitable"): [five]},
                            diffs={(repo, 5): "--- a/x.py\n-    def run(self):\n", (repo, 6): "--- a/x.py\n+    def run(self):\n"})
        rows = swarms.competition(hub, repo, ["arun", "awaitable"], None, {7})
        self.assertEqual(rows, [
            {"number": 6, "title": "t6", "state": "CLOSED", "author": "other", "additions": 0, "deletions": 0, "url": "u/6",
             "updatedAt": "", "createdAt": "", "terms": ["arun"]},
            {"number": 5, "title": "t5", "state": "OPEN", "author": "other", "additions": 3, "deletions": 1, "url": "u/5",
             "updatedAt": "2026-12-02T00:00:00Z", "createdAt": "2026-12-01T00:00:00Z", "terms": ["arun", "awaitable"]}])
        hub.fail("diff", repo, "HTTP 502")  # the newest PR's diff, which is read first
        rows = swarms.competition(hub, repo, ["arun"], r"def run\(", {7})
        self.assertEqual([(r["number"], r["removes_same"], r.get("error")) for r in rows], [(6, None, "HTTP 502"), (5, True, None)])
        self.assertEqual(swarms.regulars(hub, FW), {"other", "kyegomez", ME})  # and "old" merged too long ago
        self.assertEqual(swarms.regulars(hub, FW, min_days=4), {"other", "rare", "kyegomez", ME})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            swarms.main(["competition", "arun", "--removed", r"def run\(", "--allow", "7", "--target", "framework"], hub=hub)
        self.assertEqual(out.getvalue().splitlines(), [
            "#6 closed by other (daily, +0/-0, opened , updated ) t6, doesn't remove these lines <u/6>",
            "#5 open by other (daily, +3/-1, opened 2026-12-01, updated 2026-12-02) t5, removes the same lines <u/5>"])

    def test_doctor_warns_on_a_gh_older_than_2_97(self):
        for out, status in (("gh version 2.96.0 (2026-07-02)\n", "WARN"), ("gh version 2.97.0 (2026-07-31)\n", "PASS"),
                            ("gh version 2.108.0 (2026-12-16)\n", "PASS"), ("gh version DEV\n", "WARN")):
            with self.subTest(out=out):
                self.assertEqual(swarms.gh_version_check(out)[0], status)
        self.assertEqual(swarms.gh_version_check(swarms.Failed("gh --version: not found")), ("FAIL", "gh --version: gh --version: not found"))

    def test_bots(self):
        self.assertTrue(swarms.is_bot("coderabbitai[bot]"))
        self.assertTrue(swarms.is_bot("github-actions"))
        self.assertFalse(swarms.is_bot("kyegomez"))


class KyeIssues(unittest.TestCase):
    def test_lists_the_issues_no_pr_named_by_then(self):
        repo = FW.code.repo

        def issue(n, at, closed="", who="kyegomez"):
            return github.Issue(repo=repo, number=n, title=f"[BUG][x][{n}]", url=f"u/{n}", author=who, created=at,
                                closed=closed, state="CLOSED" if closed else "OPEN")

        def pr(n, body, at, state="OPEN"):
            return github.PR(repo=repo, number=n, title="[FIX][x][y]", body=body, created=at, state=state)

        issues = [issue(1, "2026-11-22T22:06:00Z"), issue(2, "2026-11-22T22:06:00Z"), issue(3, "2026-11-22T22:06:00Z"),
                  issue(4, "2026-11-22T22:06:00Z", closed="2026-11-22T22:30:00Z"), issue(5, "2026-11-23T02:00:00Z"),
                  issue(6, "2026-11-22T22:06:00Z", closed="2026-11-23T01:00:00Z"), issue(7, "2026-11-22T22:06:00Z", who="x"),
                  issue(8, "2026-11-22T19:00:00Z"), issue(14, "2026-11-22T22:06:00Z")]
        prs = [pr(9, "Closes #2", "2026-11-22T23:00:00Z"), pr(10, "Closes #3", "2026-11-23T05:00:00Z"),
               pr(11, "Part of #12", "2026-11-22T23:00:00Z"), pr(13, "Closes #14", "2026-11-22T23:00:00Z", "CLOSED")]
        found = swarms.unclaimed_issues(github.Memory(issues=issues, prs=prs), FW, 4, swarms.parse_ts("2026-11-23T00:00:00Z"))
        # 2 has a PR by then, 3's PR comes later, 4 was closed, 5 didn't exist yet, and #12 isn't #1. 6 closed only
        # later, 7 isn't Kye's, 8 is older than the four hours, and the PR that named 14 counts though it is closed.
        self.assertEqual([i.number for i in found], [1, 3, 6])

    def test_outside_claims_lists_issues_only_old_outside_prs_name(self):
        repo = FW.code.repo
        issues = [github.Issue(repo=repo, number=n, title="t", url="u", author="kyegomez" if n != 2 else "x",
                               created="2026-11-01T00:00:00Z", assignees=("a",) if n == 6 else (),
                               state="CLOSED" if n == 8 else "OPEN") for n in range(1, 9)]

        def pr(number, issue, who, made, state="OPEN"):
            return github.PR(repo=repo, number=number, title="[FIX][x][y]", body=f"Closes #{issue}", author=who,
                             created=made, additions=1, deletions=1, state=state)

        old, new = "2026-11-10T00:00:00Z", "2026-11-24T00:00:00Z"
        prs = [pr(101, 1, "out", old), pr(102, 2, "out", old), pr(103, 3, "out", new), pr(104, 4, "out", old),
               pr(114, 4, "ayaan", old), pr(105, 5, "out", old), pr(106, 6, "out", old), pr(108, 8, "out", old),
               pr(115, 5, "me", old, "MERGED"), pr(117, 7, "out", old, "CLOSED")]
        hub = github.Memory(issues=issues, prs=prs)
        found = swarms.outside_claims(hub, FW, swarms.parse_ts("2026-11-26T00:00:00Z"), 7, {"ayaan", "me"})
        # Kye's issue first. 3's PR is 2 days old, 4 has a daily contributor's, 5 has a merged one, 6 is assigned,
        # 7's only PR is closed, and 8 is closed itself.
        self.assertEqual([(n.issue.number, [p.number for p in n.prs]) for n in found], [(1, [101]), (2, [102])])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            swarms.main(["outside-claims", "--target", "framework"], hub=hub)
        # The command goes by the clock, where every one of these PRs is old, and by who merged lately, which
        # is nobody here, so ayaan is an outsider.
        self.assertEqual(re.sub(r"\d+ days old", "N days old", out.getvalue()).splitlines(), [
            "# 4 open issues whose only open PRs are outside contributors' and 7+ days old, Kye's first",
            f"# Daily contributors: {ME}, kyegomez",
            "#4 N days old, by kyegomez  t  <u>", "  #114 by ayaan, N days old (+1/-1)", "  #104 by out, N days old (+1/-1)",
            "#3 N days old, by kyegomez  t  <u>", "  #103 by out, N days old (+1/-1)",
            "#1 N days old, by kyegomez  t  <u>", "  #101 by out, N days old (+1/-1)",
            "#2 N days old, by x  t  <u>", "  #102 by out, N days old (+1/-1)"])


    def test_each_list_the_picks_read_is_cut_where_it_always_was_and_nothing_says_so(self):
        """200 of Kye's issues and 500 PRs for the two commands about his issues; 500 issues, 1,000 open PRs and
        5,000 merged ones for outside-claims. Each list takes the entry at its limit and never sees the next."""
        repo, at, now = FW.code.repo, "2026-11-22T22:00:00Z", swarms.parse_ts("2026-11-23T00:00:00Z")
        issue = lambda n: github.Issue(repo=repo, number=n, author="kyegomez", created=at)
        pr = lambda n, names=0, who="out", state="OPEN": github.PR(
            repo=repo, number=n, body=f"Closes #{names}" if names else "", author=who, created=at, state=state)
        # Of 201 issues #1 is past the limit. Of 501 PRs #1000 is past it and names #3, and #1001, the last one in, names #4.
        hub = github.Memory(issues=map(issue, range(1, 202)), prs=[pr(1000, 3), pr(1001, 4), *map(pr, range(1002, 1501))])
        self.assertEqual([i.number for i in swarms.unclaimed_issues(hub, FW, 4, now)], [2, 3, *range(5, 202)])
        found = swarms.open_kye_issues(hub, FW)
        self.assertEqual([n.issue.number for n in found], list(range(201, 1, -1)))
        self.assertEqual({n.issue.number: [p.number for p in n.prs] for n in found if n.issue.number in (3, 4)}, {3: [], 4: [1001]})
        # Each of #1 to #5 has an outsider's old PR, so each is listed unless something else is seen. #1 is past
        # the 500 issues. A daily contributor's PR names #2 from past the 1,000 open PRs, and another names #4 as
        # the last one in. A merged PR names #3 from past the 5,000, and another names #5 as the last one in.
        hub = github.Memory(
            issues=map(issue, range(1, 502)),
            prs=[pr(10000, 2, "ayaan"), pr(10001, 4, "ayaan"), *map(pr, range(10002, 10996)),
                 *[pr(20000 + n, n) for n in range(1, 6)],
                 pr(100, 3, state="MERGED"), pr(30001, 5, state="MERGED"), *[pr(n, state="MERGED") for n in range(30002, 35001)]])
        found = swarms.outside_claims(hub, FW, swarms.parse_ts("2026-12-23T00:00:00Z"), 7, {"ayaan"})
        self.assertEqual([n.issue.number for n in found], [3, 2])

class LedgerOutcomes(unittest.TestCase):
    """What swarms.py reads from GitHub for the ledger's sync. The ledger's own rules are in test_ledger.py."""

    def sync(self, hub, *args, pick=None):
        """Run ledger sync on a file of its own, with one pick in it first when given: (exit code, output, rows).
        --ledger keeps it out of the Tasks root, which is pointed at the same temp folder all the same."""
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SWARMS_TASKS": str(Path(tmp) / "tasks")}), \
                contextlib.redirect_stdout(out):
            path = Path(tmp) / "outcomes.tsv"
            if pick:
                swarms.ledger.add_pick(FW, **pick, file=path)
            code = swarms.main(["ledger", "sync", "--ledger", str(path), *args], hub=hub)
            return code, out.getvalue(), swarms.ledger.rows(path)

    def test_later_marks_a_revert_and_someone_elses_fix_that_removes_my_lines(self):
        def pr(n, title, day, author="someone", files=("swarms/a.py",), body=""):
            return github.Merged(github.PR(number=n, title=title, body=body, author=author, state="MERGED",
                                           merged=f"2026-11-{day:02d}T12:00:00Z"), tuple(files))

        def diff(sign, n, path="swarms/a.py"):
            return f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n{sign}    value_{n} = compute_the_thing({n})\n"

        mine = [pr(n, "[PERF][a][Do it]", 1, swarms.USER, ("swarms/a.py", "tests/test_a.py")) for n in (1, 2, 3, 4, 5)]
        merged = mine + [
            pr(10, 'Revert "[PERF][a][Do it]"', 2, "kyegomez", body="Reverts kyegomez/swarms#1"),
            pr(11, "[FIX][a][Fix it]", 3),                              # removes the line #2 added
            pr(12, "[FIX][a][Fix it]", 3, swarms.USER),                 # my own follow-up to #3
            pr(13, "[FIX][a][Fix it]", 20),                             # removes #4's line, 19 days later
            pr(14, "[FIX][a][Fix it]", 3, files=("tests/test_a.py",)),  # removes #5's line in a test
        ]
        diffs = {n: diff("+", n) for n in (1, 2, 3, 4, 5)}
        diffs.update({11: diff("-", 2), 12: diff("-", 3), 13: diff("-", 4), 14: diff("-", 5, "tests/test_a.py")})
        asked = []
        later = swarms.undone_later(FW, [m.pr for m in mine], merged, lambda numbers: asked.extend(numbers) or diffs)
        self.assertEqual(later, {1: "reverted by #10", 2: "changed by fix #11"})
        self.assertEqual(asked, [2, 3, 4, 5, 11])  # no diff is read for a pair the dates and files rule out

    def test_sync_marks_a_revert_of_a_pr_that_merged_months_ago_when_the_revert_merged_this_fortnight(self):
        ago = lambda days: (swarms.now_utc() - dt.timedelta(days=days)).strftime("%Y-%m-%dT12:00:00Z")  # noqa: E731
        old = [github.PR(repo=FW.code.repo, number=n, title=f"[FIX][a][Fix {n}]", state="MERGED", author=swarms.USER,
                         created="2026-08-01T10:00:00Z", merged="2026-08-01T12:00:00Z", additions=1, deletions=1)
               for n in (6, 7)]
        reverts = [github.PR(repo=FW.code.repo, number=n, title=f'Revert "[FIX][a][Fix {undoes}]"', author="kyegomez",
                             body=f"Reverts kyegomez/swarms#{undoes}", state="MERGED", merged=ago(days))
                   for n, undoes, days in ((8, 6, 40), (9, 7, 2))]
        code, _, rows = self.sync(github.Memory(prs=old + reverts),
                                  pick=dict(item=old[1].title, pr="kyegomez/swarms#7", listed="2026-08-01"))
        self.assertEqual(code, 0)
        # #8 merged before the fortnight the sync asks about, so this sync doesn't see it.
        self.assertEqual([(r["pr"], r["later"], r["state"], r["hours"]) for r in rows],
                         [("kyegomez/swarms#6", "", "merged", "2.0"), ("kyegomez/swarms#7", "reverted by #9", "merged", "2.0")])

    def test_sync_reads_the_diffs_of_a_fix_and_of_my_pr_only_when_mine_merged_since_the_day_it_follows_from(self):
        repo = FW.code.repo
        ago = lambda days: (swarms.now_utc() - dt.timedelta(days=days)).strftime("%Y-%m-%dT12:00:00Z")  # noqa: E731
        diff = lambda sign, n: f"--- a/swarms/a.py\n+++ b/swarms/a.py\n@@ -1 +1 @@\n{sign}    value_{n} = compute({n})\n"  # noqa: E731
        mine = [github.PR(repo=repo, number=n, title=f"[PERF][a][Do {n}]", state="MERGED", author=swarms.USER,
                          created=ago(days + 1), merged=ago(days), additions=1, deletions=0) for n, days in ((1, 20), (2, 12))]
        fixes = [github.PR(repo=repo, number=n, title=f"[FIX][a][Fix {n}]", state="MERGED", author="someone", merged=ago(days))
                 for n, days in ((11, 13), (12, 9))]
        hub = github.Memory(prs=mine + fixes, changed={(repo, n): ("swarms/a.py",) for n in (1, 2, 11, 12)},
                            diffs={(repo, 2): diff("+", 2), (repo, 12): diff("-", 2)})  # no other diff is asked for
        code, _, rows = self.sync(hub, pick=dict(item="an old pick", listed="2026-08-01"))
        self.assertEqual(code, 0)
        # #11 merged a week after #1 and touches the same file, but #1 merged before the fortnight.
        self.assertEqual([(r["pr"], r["later"]) for r in rows if r["pr"]],
                         [(f"{repo}#1", ""), (f"{repo}#2", "changed by fix #12")])

    def test_sync_stores_what_the_maintainer_last_said_on_a_close_and_notes_a_close_without_a_word(self):
        repo = FW.code.repo
        closed = [github.PR(repo=repo, number=n, title=f"[FIX][a][Fix {n}]", state="CLOSED", author=swarms.USER,
                            created="2026-12-01T10:00:00Z", closed="2026-12-02T12:00:00Z", additions=1, deletions=1,
                            body="Closes #40.") for n in (1, 2)]
        said = github.Activity(
            comments=(github.Comment("kyegomez", "2026-12-02T11:00:00Z", "first"),
                      github.Comment("someone", "2026-12-02T12:30:00Z", "not his")),
            reviews=(github.Review("kyegomez", "COMMENTED", "2026-12-02T12:00:00Z", "not\nneeded"),))
        code, _, rows = self.sync(github.Memory(prs=closed, activities={(repo, 1): said}), "--since", "2026-12-01")
        self.assertEqual(code, 0)
        self.assertEqual([(r["state"], r["reason"], r["source"]) for r in rows],
                         [("closed", "not needed", "issue #40"), ("closed", "closed with no comment from Kye", "issue #40")])

    def test_the_maintainers_last_words_skip_empty_ones_and_other_people_and_stop_at_300_characters(self):
        said = github.Activity(
            comments=(github.Comment("kyegomez", "2026-12-02T11:00:00Z", "a " * 200),
                      github.Comment("kyegomez", "2026-12-02T13:00:00Z", " \n"),
                      github.Comment("someone", "2026-12-02T14:00:00Z", "not his")),
            reviews=(github.Review("kyegomez", "APPROVED", "2026-12-02T12:30:00Z", ""),
                     github.Review("kyegomez", "COMMENTED", "2026-12-02T10:00:00Z", "an earlier review")))
        self.assertEqual(swarms.maintainer_words("kyegomez", said), ("a " * 200).strip()[:300])
        self.assertEqual(swarms.maintainer_words("nobody", said), "")
        self.assertEqual(swarms.maintainer_words("kyegomez", github.Activity()), "")

    def test_a_pr_of_mine_becomes_the_outcome_the_ledger_takes(self):
        seen = github.Activity(github.PR(number=5, title="[FIX][a][Fix it]", body="Closes #40.", state="MERGED",
                                         created="2026-12-01T10:00:00Z", merged="2026-12-01T12:00:00Z",
                                         closed="2026-12-01T12:00:00Z", additions=2, deletions=1),
                               review_decision="CHANGES_REQUESTED")
        found = swarms.outcome(seen, "reverted by #9", lambda: "his words")
        self.assertEqual(
            (found.number, found.title, found.kind, found.body, found.state, found.opened, found.merged, found.closed,
             found.lines, found.changes_requested, found.later, found.said()),
            (5, "[FIX][a][Fix it]", "FIX", "Closes #40.", "merged", swarms.parse_ts("2026-12-01T10:00:00Z"),
             swarms.parse_ts("2026-12-01T12:00:00Z"), swarms.parse_ts("2026-12-01T12:00:00Z"), 3, True,
             "reverted by #9", "his words"))
        still_open = swarms.outcome(github.Activity(dataclasses.replace(seen.pr, state="OPEN", merged="", closed="")), "", str)
        self.assertEqual((still_open.state, still_open.merged, still_open.closed, still_open.changes_requested),
                         ("open", None, None, False))

    def test_a_repo_gh_cant_read_is_reported_and_the_command_exits_1(self):
        hub = github.Memory()
        hub.fail("authored", FW.code.repo, "HTTP 502")
        code, out, _ = self.sync(hub, "--since", "2026-12-01")
        self.assertEqual(code, 1)
        self.assertIn(f"WARN not synced, rows left as they were: {FW.code.repo}: HTTP 502", out)

    def test_a_maintainers_words_gh_cant_read_leave_that_repo_unsynced(self):
        closed = github.PR(repo=FW.code.repo, number=1, title="[FIX][a][Fix 1]", state="CLOSED", author=swarms.USER,
                           created="2026-12-01T10:00:00Z", closed="2026-12-02T12:00:00Z")
        hub = github.Memory(prs=[closed])
        hub.fail("said", FW.code.repo, "gh pr view 1 --repo ...: HTTP 502")
        code, out, _ = self.sync(hub, "--since", "2026-12-01")
        self.assertEqual(code, 1)
        self.assertIn(f"WARN not synced, rows left as they were: {FW.code.repo}: gh pr view 1 --repo ...: HTTP 502", out)

    def test_an_issue_is_taken_by_the_first_pr_that_closes_it_unless_one_of_mine_does(self):
        theirs = github.PR(number=3696, author="Steve-Dusty", created="2026-11-23T17:12:00Z")
        later = github.PR(number=3699, author="someone", created="2026-11-23T18:00:00Z")
        mine = github.PR(number=3700, author=swarms.USER, created="2026-11-24T17:12:00Z")
        opened = "2026-11-22T22:06:00Z"
        found = swarms.first_taker(opened, [later, theirs])
        self.assertEqual((found.by, found.number, round(found.hours, 1)), ("Steve-Dusty", 3696, 19.1))
        self.assertIsNone(swarms.first_taker(opened, []))  # nobody's PR closes it
        self.assertIsNone(swarms.first_taker(opened, [theirs, mine]))  # one of mine does
        gone = github.PR(number=3690, author="", created="2026-11-23T10:00:00Z")  # its author's account was deleted
        self.assertEqual(swarms.first_taker(opened, [gone, theirs]).by, "ghost")

    def test_an_issues_taker_is_read_from_the_prs_that_close_it_on_the_targets_code_repo(self):
        repo = FW.code.repo
        theirs = github.PR(repo=repo, number=3696, url=github.pr_url(repo, 3696), author="Steve-Dusty",
                           created="2026-11-23T17:12:00Z")
        hub = github.Memory(prs=[theirs], closers={
            (repo, 3676): github.Closers("2026-11-22T22:06:00Z", (theirs.url,)),
            (repo, 3677): github.Closers("2026-11-22T22:06:00Z")})
        found = swarms.issue_taker(hub, FW, 3676)
        self.assertEqual((found.by, found.number, round(found.hours, 1)), ("Steve-Dusty", 3696, 19.1))
        self.assertIsNone(swarms.issue_taker(hub, FW, 3677))  # nobody's PR closes it
        for read in ("closers", "pr"):  # GitHub can't be read: asked again at the next sync
            hub.fail(read, None, "HTTP 502")
            self.assertIsNone(swarms.issue_taker(hub, FW, 3676))
        self.assertEqual(swarms.issue_taker(hub, FW, 3676).number, 3696)

    def test_sync_marks_a_pick_taken_when_someone_elses_pr_closes_its_issue(self):
        repo = FW.code.repo
        theirs = github.PR(repo=repo, number=3696, url=github.pr_url(repo, 3696), author="Steve-Dusty",
                           created="2026-11-23T17:12:00Z")
        hub = github.Memory(prs=[theirs], closers={(repo, 3676): github.Closers("2026-11-22T22:06:00Z", (theirs.url,))})
        code, _, rows = self.sync(hub, pick=dict(item="[FEAT][a][Add it]", source="issue #3676"))
        self.assertEqual(code, 0)
        self.assertEqual([(r["state"], r["hours"], r["reason"]) for r in rows],
                         [("taken", "19.1", "taken by Steve-Dusty in #3696")])


class Publish(unittest.TestCase):
    def test_render_fills_known_and_marks_pending(self):
        posted = {"framework": {"url": "https://github.com/kyegomez/swarms/pull/9", "number": 9}}
        text = "Tracks #{{framework.number}}. Docs: {{docs.url}}"
        self.assertEqual(swarms.render(text, posted), "Tracks #9. Docs: (linked in a moment)")

    def test_placeholders(self):
        found = swarms.PLACEHOLDER.findall("tests: <N> passed by <model>; Docs: <docs PR link>; see <https://x.y>")
        self.assertEqual(found, ["<N>", "<model>", "<docs PR link>"])



class Labels(unittest.TestCase):
    def test_the_body_starts_with_every_label(self):
        paths = ["swarms/structs/a.py", "swarms/prompts/b.py", "swarms/structs/c.py", "swarms/cli.py", "tests/t.py"]
        cases = [
            ("[FIX][a][b]", "Labels: bug, prompts, structs, ai-generated\n\nCloses #1.", ""),
            ("[REFACTOR][a][b]", "\ufeffLabels: tech-debt, prompts, structs, ai-generated\r\nCloses #1.", ""),
            ("[PERF][a][b]", "Labels: bug, prompts, structs, ai-generated", "must start with 'Labels: performance, prompts"),
            ("[FEAT][a][b]", "Category: enhancement\n\nCloses #1.", "must start with 'Labels: enhancement, prompts"),
            ("Fix a", "Labels: bug", "has no category"),
        ]
        for title, body, want in cases:
            got = swarms.labels_problem(FW, title, body, paths)
            if want:
                self.assertIn(want, got, title)
            else:
                self.assertEqual(got, "", title)


class PublishFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.task = Path(self.tmp.name) / "task"
        self.task.mkdir()
        from _load import approved_item
        approved_item(self.task)
        files = {
            "pr_title.txt": "[FEAT][X.arun][Add an awaitable entry point]\n",
            "pr_body.md": "Labels: enhancement, ai-generated\n\nCloses #1.\n\nDocs: {{docs.url}}\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n",
            "pr_body_relabel.md": "Labels: enhancement, ai-generated\n\nCloses #1.\n\nDocs PR: {{docs.url}}\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n",
            "docs_title.txt": "[DOCS][X.arun][Document it (tracks swarms #{{framework.number}})]\n",
            "docs_body.md": "Tracks {{framework.url}} for kyegomez/swarms#1.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n",
        }
        for name, text in files.items():
            (self.task / name).write_text(text, encoding="utf-8")
        self.manifest = {
            "item": "[FEAT][X.arun][Add an awaitable entry point]", "source": "issue #1", "est_lines": "40",
            "prs": [
                {"id": "framework", "repo": FW.code.repo, "head": "Kpeguero16:feat/x-arun", "sha": "a" * 40,
                 "title": "pr_title.txt", "body": "pr_body.md", "relabel_body": "pr_body_relabel.md"},
                {"id": "docs", "repo": FW.docs.repo, "head": "Kpeguero16:docs/x-arun", "sha": "b" * 40,
                 "title": "docs_title.txt", "body": "docs_body.md"},
            ],
        }
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest), encoding="utf-8")
        self.addCleanup(self.tmp.cleanup)
        tasks = mock.patch.dict(os.environ, {"SWARMS_TASKS": str(Path(self.tmp.name) / "tasks")})
        tasks.start()
        self.addCleanup(tasks.stop)

    def hub(self, labeler=True, files=(), diff="", commits=(COMMIT,), prs=(), base=FW.code.base):
        """GitHub as the fixture needs it: both branches pushed and one commit ahead, issue #1 open, and a
        labeler that adds the AI label when a body is edited."""
        ahead = github.Comparison(ahead=1, merge_base="c" * 40, commits=tuple(commits), files=tuple(files), patch=diff)
        return github.Memory(
            login=ME, next_number=101, prs=prs, labeler={FW.code.repo: FW.ai_label} if labeler else None,
            heads={(f"{ME}/swarms", "feat/x-arun"): "a" * 40, (f"{ME}/swarms-framework-docs", "docs/x-arun"): "b" * 40,
                   # each upstream head is where the approval saw it
                   (FW.code.repo, FW.code.base): "d" * 40, (FW.docs.repo, FW.docs.base): "d" * 40},
            comparisons={(FW.code.repo, base, f"{ME}:{'a' * 40}"): ahead,
                         (FW.docs.repo, FW.docs.base, f"{ME}:{'b' * 40}"): ahead},
            issues=[github.Issue(repo=FW.code.repo, number=1)])

    def main(self, *argv, hub=None):
        return swarms.main(list(map(str, argv)), hub=hub or self.hub())

    def approve(self, skip=""):
        """Ask the text gate question with every title and body in it, and approve with Khalil's answer."""
        names = ["pr_title.txt", "pr_body.md", "docs_title.txt", "docs_body.md"]
        question = "\n\n".join((self.task / n).read_text(encoding="utf-8") for n in names if n != skip)
        question += "".join(f"\nrules framework {r}: lock {'d' * 12} -> master {'d' * 40}, no change" for r in (FW.code.repo, FW.docs.repo))
        (Path(self.tmp.name) / "question.md").write_text(question, encoding="utf-8")
        self.main("publish", "approve", self.task, "--question", Path(self.tmp.name) / "question.md",
                  "--answer", "Approve and post now")

    def post(self, hub):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = swarms.publish_post(hub, FW, self.task, swarms.load_manifest(self.task, FW)[0], label_wait=0)
        return code, out.getvalue()

    def test_posts_in_order_fills_links_relabels_and_records(self):
        hub = self.hub()
        code, out = self.post(hub)
        self.assertEqual(code, 0, out)
        self.assertEqual([(pr.repo, pr.title) for pr in hub.opened],
                         [(FW.code.repo, "[FEAT][X.arun][Add an awaitable entry point]"),
                          (FW.docs.repo, "[DOCS][X.arun][Document it (tracks swarms #101)]")])
        self.assertEqual(hub.opened[1].body.splitlines()[0],
                         "Tracks https://github.com/kyegomez/swarms/pull/101 for kyegomez/swarms#1.")
        # The framework body named the docs PR, which didn't exist yet, so it gets one edit with the link.
        # That edit changes the wording, which re-runs the labeler, so no relabel edit follows.
        framework = "https://github.com/kyegomez/swarms/pull/101"
        self.assertEqual(hub.edits, [(FW.code.repo, 101, "gh-pr-edit")])
        self.assertIn("Docs: https://github.com/The-Swarm-Corporation/swarms-framework-docs/pull/102\n",
                      hub.pr(framework).body)
        self.assertEqual(hub.labeled, [])  # the Framework takes its labels from the body's first line
        self.assertIn("LINKED framework", out)
        self.assertIn("LABEL [framework] not set: no permission to label kyegomez/swarms", out)
        self.assertNotIn("LABEL [docs] not set", out)
        self.assertIn("LABEL [framework] ai-generated present", out)
        self.assertTrue(out.rstrip().endswith(f"DISCORD\n[FEAT][X.arun][Add an awaitable entry point]\n{framework}"))
        rows = swarms.ledger.rows()
        self.assertEqual((rows[0]["pr"], rows[0]["source"], rows[0]["est_lines"]), ("kyegomez/swarms#101", "issue #1", "40"))
        self.assertIn(f"LEDGER {swarms.ledger.path()}", out)

    def test_relabel_edit_runs_once_when_the_label_is_missing(self):
        self.manifest["prs"] = self.manifest["prs"][:1]
        (self.task / "pr_body.md").write_text("Closes #1.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest), encoding="utf-8")
        hub = self.hub()
        code, out = self.post(hub)
        self.assertEqual(code, 0, out)
        self.assertEqual(hub.edits, [(FW.code.repo, 101, "gh-pr-edit")])
        self.assertIn("Docs PR: (linked in a moment)", hub.pr(FW.code.repo, 101).body)  # the relabel body's wording
        self.assertIn("LABEL [framework] ai-generated present after the wording edit", out)

    def test_label_still_missing_is_reported(self):
        self.manifest["prs"] = self.manifest["prs"][:1]
        (self.task / "pr_body.md").write_text("Closes #1.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest), encoding="utf-8")
        code, out = self.post(self.hub(labeler=False))
        self.assertEqual(code, 0, out)
        self.assertIn("still missing after the wording edit", out)

    def test_security_pr_never_gets_the_public_channel(self):
        self.manifest["security"] = True
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest), encoding="utf-8")
        code, out = self.post(self.hub())
        self.assertEqual(code, 0)
        self.assertIn("DISCORD #management or product channel only", out)

    def test_partial_create_still_records_the_ledger_row(self):
        hub = self.hub()
        hub.fail("open_pr", FW.docs.repo, "HTTP 502")
        code, out = self.post(hub)
        self.assertEqual(code, 3, out)
        self.assertIn("RESULT PARTIAL: [docs] gh pr create failed (HTTP 502); already posted: "
                      "https://github.com/kyegomez/swarms/pull/101; not posted: docs.", out)
        self.assertIn("not posted: docs", out)
        self.assertEqual(swarms.ledger.rows()[0]["pr"], "kyegomez/swarms#101")

    def test_failed_link_fill_is_partial_and_names_the_fix(self):
        hub = self.hub()
        hub.fail("edit_body", FW.code.repo, "HTTP 502", times=99)
        code, out = self.post(hub)
        self.assertEqual(code, 3, out)
        self.assertIn("WARN [framework] could not fill the links: HTTP 502", out)
        self.assertIn("WARN [framework] relabel edit failed: HTTP 502", out)
        saved = self.task / "framework.linked.md"
        self.assertIn(f"RESULT PARTIAL: posted", out)
        self.assertIn(f"gh pr edit https://github.com/kyegomez/swarms/pull/101 --body-file {saved}", out)
        self.assertIn("Docs: https://github.com/The-Swarm-Corporation/swarms-framework-docs/pull/102",
                      saved.read_text(encoding="utf-8"))
        self.assertEqual(swarms.ledger.rows()[0]["pr"], "kyegomez/swarms#101")

    def test_a_relabel_edit_that_lands_finishes_a_failed_link_fill(self):
        hub = self.hub()
        hub.fail("edit_body", FW.code.repo, "HTTP 502")  # the link fill fails; the relabel edit, with links filled, lands
        code, out = self.post(hub)
        self.assertEqual(code, 0, out)
        self.assertIn("LINKED framework the wording edit filled the links", out)
        self.assertIn("RESULT posted", out)

    def checks(self, on=None, **github_now):
        return swarms.publish_checks(self.hub(**github_now), FW, self.task, swarms.load_manifest(self.task, FW)[0], on)

    def test_a_folder_marked_legacy_posts_only_its_manifests_prs(self):
        self.approve()
        item = self.task / "item.json"
        item.unlink()
        self.assertTrue(any("item.json" in line for line in self.checks()))
        marked = swarms.text_gate.destinations(swarms.load_manifest(self.task, FW)[0])
        swarms.council.mark_legacy(self.task, "framework", marked)  # as the finished migration left such folders
        self.assertFalse([line for line in self.checks() if line.startswith("FAIL")])
        self.manifest["prs"][0]["head"] = "Kpeguero16:other"
        (self.task / "publish.json").write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(SystemExit, "legacy"):
            self.approve()

    def test_legacy_pr_thread_never_opens_a_companion(self):
        self.approve()
        (self.task / "item.json").unlink()
        hub = self.hub(prs=[github.PR(repo=FW.code.repo, number=42, author=ME)])
        self.main("council", "legacy", self.task, "42", "--target", "framework", hub=hub)
        self.assertIn("FAIL legacy covers only the existing PR", self.checks())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.main("publish", "post", self.task, "--target", "framework", hub=hub), 1)
        self.assertEqual(hub.opened, [])

    def test_missing_issue_and_wrong_framework_docs(self):
        self.approve()
        (self.task / "docs_body.md").write_text("kyegomez/swarms#2")
        self.assertTrue(any("doesn't name kyegomez/swarms#1" in line for line in self.checks()))
        from _load import approved_item
        approved_item(self.task, mode="new")
        with self.assertRaisesRegex(SystemExit, "missing recorded issue"):
            self.approve()
        self.assertTrue(any("missing recorded issue" in line for line in self.checks()))

    def test_every_framework_docs_body_names_only_the_recorded_issue(self):
        docs = self.manifest["prs"][1]
        docs["relabel_body"] = "docs_relabel.md"
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest))
        (self.task / "docs_body.md").write_text("kyegomez/swarms#1 and https://github.com/kyegomez/swarms/issues/2")
        (self.task / "docs_relabel.md").write_text("No issue")
        lines = self.checks()
        for name in ("docs_body.md", "docs_relabel.md"):
            self.assertTrue(any(name in line and "kyegomez/swarms#1" in line for line in lines), lines)

    def test_recorded_issue_controls_every_body(self):
        self.approve()
        for link in ("Closes", "Part of", "Part of #1. Closes"):
            for name in ("pr_body.md", "pr_body_relabel.md"):
                (self.task / name).write_text(f"{link} #2.")
            self.assertTrue(any("recorded issue #1" in line for line in self.checks()))
        (self.task / "spec.md").write_text("new direction")
        with self.assertRaisesRegex(SystemExit, "proof"):
            self.approve()
        hub = self.hub()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.main("publish", "post", self.task, hub=hub), 1)
        self.assertEqual(hub.opened, [])

    def test_checks_pass_on_approved_text(self):
        self.approve()
        lines = self.checks()
        self.assertFalse([line for line in lines if line.startswith("FAIL")], lines)
        fails = [line for line in self.checks(files=["swarms/tools/x.py"]) if line.startswith("FAIL")]
        self.assertTrue(any("must start with 'Labels: enhancement, tools, ai-generated'" in f for f in fails), fails)

    def test_checks_catch_a_refused_model_in_a_commit_and_in_a_body(self):
        self.approve()
        sonnet = github.Commit(COMMIT.sha, COMMIT.message.replace("Opus", "Sonnet"))  # as #4261: the body says only Opus
        fails = [line for line in self.checks(commits=[sonnet]) if line.startswith("FAIL")]
        self.assertIn("FAIL [framework] commit aaaaaaaa credits Claude Sonnet 5.5, which isn't an accepted model", fails)
        self.assertTrue(any("pr_body.md leaves out Claude Sonnet 5.5" in f for f in fails), fails)
        self.assertTrue(any("Never remove or change a credit" in f for f in fails), fails)
        body = (self.task / "docs_body.md").read_text(encoding="utf-8").replace("Opus 5.5", "Opus 5.5 and Claude Sonnet 5.5")
        (self.task / "docs_body.md").write_text(body, encoding="utf-8")
        self.assertTrue(any("[docs] docs_body.md credits Claude Sonnet 5.5" in line for line in self.checks()))

    def test_checks_catch_edits_placeholders_missing_disclosure_and_wrong_day(self):
        self.approve()
        (self.task / "pr_body.md").write_text("Closes #1.\n\nTests: <N> passed. Docs: {{doc.url}}\n", encoding="utf-8")
        fails = [line for line in self.checks(on="2000-01-01") if line.startswith("FAIL")]
        self.assertTrue(any("but this publish is for 2000-01-01" in f for f in fails), fails)
        self.assertTrue(any("approved text changed or missing: pr_body.md" in f for f in fails), fails)
        self.assertTrue(any("still has placeholders: <N>" in f for f in fails), fails)
        self.assertTrue(any("no '🤖 Generated with' line" in f for f in fails), fails)
        self.assertTrue(any("names unknown PR ids: doc" in f for f in fails), fails)

    def test_checks_catch_a_manifest_edit_after_approval(self):
        self.approve()
        self.manifest["prs"][0]["base"] = "release"
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest), encoding="utf-8")
        fails = [line for line in self.checks(base="release") if line.startswith("FAIL")]
        self.assertTrue(any("approved text changed or missing: publish.json" in f for f in fails), fails)

    def test_checks_catch_a_relabel_body_without_disclosure(self):
        (self.task / "pr_body_relabel.md").write_text("Closes #1.\n\nDocs PR: {{docs.url}}\n", encoding="utf-8")
        self.approve()
        fails = [line for line in self.checks() if line.startswith("FAIL")]
        self.assertTrue(any("pr_body_relabel.md has no '🤖 Generated with' line" in f for f in fails), fails)

    def test_checks_catch_a_title_that_names_a_later_pr(self):
        (self.task / "pr_title.txt").write_text("[FEAT][X.arun][Add it (docs in {{docs.url}})]\n", encoding="utf-8")
        self.approve()
        fails = [line for line in self.checks() if line.startswith("FAIL")]
        self.assertTrue(any("pr_title.txt names docs, which posts after it" in f for f in fails), fails)

    def test_the_target_publish_json_recorded_wins_and_a_typed_clash_fails(self):
        (self.task / "publish.json").write_text(json.dumps({**self.manifest, "target": "framework"}), encoding="utf-8")
        question = Path(self.tmp.name) / "question.md"  # every text, but no rules lines
        question.write_text("\n\n".join((self.task / n).read_text(encoding="utf-8")
                                        for n in ("pr_title.txt", "pr_body.md", "docs_title.txt", "docs_body.md")),
                        encoding="utf-8")
        approve = ["publish", "approve", str(self.task), "--question", str(question), "--answer", "Approve"]
        with self.assertRaises(SystemExit) as stop:
            self.main(*approve, "--target", "api")
        self.assertIn("is for the framework target, but --target says api", str(stop.exception))
        api = Path(self.tmp.name) / "api"
        subprocess.run(["git", "init", "-q", str(api)], check=True)
        subprocess.run(["git", "-C", str(api), "remote", "add", "upstream",
                        "https://github.com/The-Swarm-Corporation/Swarms-API.git"], check=True)
        with mock.patch.object(swarms.Path, "cwd", return_value=api), self.assertRaises(SystemExit) as stop:
            self.main(*approve)  # run from an API worktree, publish.json's framework still wins
        self.assertIn("swarms.py rules --target framework", str(stop.exception))

    def test_approval_needs_khalils_answer_to_a_question_that_shows_the_exact_text(self):
        with self.assertRaises(SystemExit) as stop:  # the question left out the docs body
            self.approve(skip="docs_body.md")
        self.assertIn("docs_body.md", str(stop.exception))
        self.manifest["approved_by"] = "khalil"  # a folder approved before the gate question was recorded
        (self.task / "publish.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        files = ["publish.json", "pr_title.txt", "pr_body.md", "pr_body_relabel.md", "docs_title.txt", "docs_body.md"]
        (self.task / "approved.sha256").write_text(
            "".join(f"{hashlib.sha256((self.task / f).read_bytes()).hexdigest()}  {f}\n" for f in files), encoding="utf-8")
        fails = [line for line in self.checks() if line.startswith("FAIL")]
        self.assertTrue(any("no record of Khalil's answer at the text gate" in f for f in fails), fails)
        self.approve()
        self.assertTrue(swarms.text_gate.answered(swarms.load_manifest(self.task, FW)[0]))
        (self.task / "text-gate.md").write_text("Sol: APPROVE", encoding="utf-8")
        fails = [line for line in self.checks() if line.startswith("FAIL")]
        self.assertTrue(any("approved text changed or missing: text-gate.md" in f for f in fails), fails)

    def test_checks_fail_a_pr_that_adds_a_copy(self):
        self.approve()
        diff = "diff --git a/swarms/a.py b/swarms/a.py\n@@ -0,0 +1 @@\n+def _helper():\n"
        c = MainClone(Path(self.tmp.name), FW.code.repo, "master", {"swarms/b.py": "def _helper():\n    pass\n"})
        mine = github.PR(repo=FW.code.repo, number=40, author=ME)  # another open PR of mine adds the same helper
        hub = self.hub(diff=diff, prs=[mine])
        hub.diffs[FW.code.repo, 40] = "diff --git a/swarms/c.py b/swarms/c.py\n@@ -0,0 +1 @@\n+def _helper():\n"
        with mock.patch.dict(os.environ, {FW.code.clone_env: str(c.path)}):
            fails = [line for line in swarms.publish_checks(hub, FW, self.task, swarms.load_manifest(self.task, FW)[0], None)
                     if line.startswith("FAIL")]
        self.assertTrue(any("_helper is added in swarms/a.py, and the base already defines it in swarms/b.py" in f for f in fails), fails)
        self.assertTrue(any("_helper is added in swarms/a.py, and my open PR #40 adds it in swarms/c.py" in f for f in fails), fails)

    def test_an_entry_that_names_terms_gets_the_prs_a_search_for_them_finds(self):
        pr = dict(swarms.text_gate.prs(swarms.load_manifest(self.task, FW)[0])[0], competition={"terms": ["arun"], "allow": [6]})
        hub = self.hub()
        hub.searches[github.query(repo=FW.code.repo, search="arun")] = [
            github.PR(repo=FW.code.repo, number=n, author="other", url=f"u/{n}") for n in (6, 5)]
        self.assertEqual([(r["number"], r["terms"]) for r in swarms.entry_facts(hub, FW, pr).rivals], [(5, ["arun"])])
        hub.fail("prs", FW.code.repo, "HTTP 502", times=9)  # every list of the repo's PRs, the search among them
        self.assertEqual(swarms.entry_facts(hub, FW, pr).rivals, swarms.Failed("HTTP 502"))

    def test_code_written_before_the_council_approved_fails(self):
        self.approve()
        old = json.loads((self.task / "item.json").read_text(encoding="utf-8"))  # from before approved_at existed
        new = dict(old, approved_at="2026-12-23T20:12:00+00:00")
        for item, date, status in ((new, "2026-12-23T20:04:00Z", "FAIL"), (new, "2026-12-23T20:12:00Z", "PASS"),
                                   (new, "2026-12-23T20:30:00Z", "PASS"), (old, "2026-12-23T20:04:00Z", None)):
            with self.subTest(date=date, status=status):
                (self.task / "item.json").write_text(json.dumps(item), encoding="utf-8")
                lines = self.checks(commits=[dataclasses.replace(COMMIT, written=date)])
                found = [line for line in lines if "the council approved the spec" in line]
                self.assertEqual([line.split()[0] for line in found], [status] * 2 if status else [], found)
                self.assertEqual(any(line.startswith("FAIL") for line in lines), status == "FAIL", lines)

    def test_checks_fail_without_approval(self):
        fails = [line for line in self.checks() if line.startswith("FAIL")]
        self.assertTrue(any("no approved.sha256" in f for f in fails), fails)

    def test_issue_open_checks_the_draft_and_skips_one_already_open(self):
        hub = self.hub()
        draft = self.task / "1-x.issue.md"
        draft.write_text("# [BUG][X.run][Drops img]\n\nSee <the input>.\n", encoding="utf-8")
        from _load import approved_item
        approved_item(self.task, mode="new", draft=draft)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.main("open-issue", draft, hub=hub), 1)
            draft.write_text("# [BUG][X.run][Drops img]\n\nIt needs a 🤖 Generated with line.\n", encoding="utf-8")
            approved_item(self.task, mode="new", draft=draft)
            self.assertEqual(self.main("open-issue", draft, hub=hub), 1)
            self.assertEqual(hub.opened_issues, [])
            body = "It drops img.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n"
            draft.write_text("# [BUG][X.run][Drops img]\n\n" + body, encoding="utf-8")
            approved_item(self.task, mode="new", draft=draft)
            self.assertEqual(self.main("open-issue", draft, hub=hub), 0)
            opened, = hub.opened_issues
            self.assertEqual((opened.repo, opened.title, opened.body), (FW.code.repo, "[BUG][X.run][Drops img]", body))
            self.assertEqual(json.loads((self.task / "item.json").read_text(encoding="utf-8"))["number"], opened.number)
            approved_item(self.task, mode="new", draft=draft)  # a retry after a dropped connection finds it open
            self.assertEqual(self.main("open-issue", draft, hub=hub), 0)
        self.assertEqual(hub.opened_issues, [opened])
        self.assertEqual(out.getvalue().splitlines()[-2:], [f"OPENED {opened.url}", f"EXISTS {opened.url}"])

    def test_the_label_wait_looks_every_twenty_seconds_until_its_time_is_up(self):
        hub = self.hub()
        opened = hub.open_pr(FW.code.repo, base="master", head=f"{ME}:feat/x-arun", title="t", body="b")
        now, waits = [0], []

        def wait(seconds):
            waits.append(seconds)
            now[0] += seconds
            if len(waits) == 3:
                hub.add_labels(FW.code.repo, opened.number, (FW.ai_label,))

        with mock.patch.object(github, "sleep", wait), mock.patch.object(github, "clock", lambda: now[0]):
            self.assertFalse(swarms.wait_for_label(hub, FW, opened.url, 30))  # looked at 0, 20 and 40 seconds
            self.assertEqual(waits, [20, 20])
            hub.fail("pr", opened.url, "HTTP 502")  # a look that fails is one more look that found nothing
            self.assertTrue(swarms.wait_for_label(hub, FW, opened.url, 30))
            self.assertEqual(waits, [20, 20, 20])


def loaded(*prs, **fields):
    """A manifest as text_gate.load leaves it, for the Framework."""
    return {**fields, "prs": [{"base": "master" if pr["repo"] == FW.code.repo else "main", "label": False, "labels": [],
                               "drift": "fail", "sha": "a" * 40, **pr} for pr in prs]}


class PublishJudge(unittest.TestCase):
    """The judging half of the publish check, on facts written out here. Nothing is fetched and nothing is faked."""

    BODY = "Labels: bug, ai-generated\n\nCloses #1.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n"
    CODE = {"id": "framework", "repo": FW.code.repo, "head": f"{ME}:fix", "title": "t.txt", "body": "b.md"}
    DOCS = {"id": "docs", "repo": FW.docs.repo, "head": f"{ME}:docs", "title": "dt.txt", "body": "db.md"}
    AHEAD = github.Comparison(ahead=1, merge_base="c" * 40, commits=(COMMIT,), files=("swarms/a.py",))

    def lines(self, entry=None, m=None, on=None, **facts):
        m = m or loaded(self.CODE, approval={"answer": "Approve"})
        entry = entry or swarms.EntryFacts(live="a" * 40, compared=self.AHEAD, copies=[])
        facts = {"today": dt.date(2026, 12, 31), "now": dt.datetime(2026, 12, 31, tzinfo=dt.timezone.utc), "login": ME,
                 "texts": {"t.txt": "[FIX][a][b]\n", "b.md": self.BODY}, "entries": {"framework": entry},
                 "permit": swarms.council.Permit(False, 1, None), "issues": swarms.IssueFacts(github.Issue(repo=FW.code.repo, number=1)),
                 "text_approved": dt.datetime(2026, 12, 30, tzinfo=dt.timezone.utc), **facts}
        return swarms.publish_lines(FW, Path("tasks/fix"), m, on, swarms.PublishFacts(**facts))

    def test_facts_with_nothing_wrong_judge_to_these_lines_in_this_order(self):
        self.assertEqual(self.lines(upstream={"kyegomez/swarms": ()}), [
            "PASS gh logged in as Kpeguero16",
            "PASS approved text and publish.json unchanged",
            "PASS kyegomez/swarms guidance unchanged since the approval",
            "PASS #1 is an open issue",
            "PASS [framework] Kpeguero16/swarms:fix is at aaaaaaaa, expected aaaaaaaa",
            "PASS [framework] no PR yet for fix",
            "INFO [framework] ahead 1, behind 0 of master",
            "PASS [framework] every commit credits only accepted models, and the body names each one",
            "PASS [framework] no new function repeats one on master or in another of my open PRs"])

    def test_each_fact_that_could_not_be_fetched_prints_its_own_line(self):
        failed = swarms.Failed
        lines = self.lines(login=failed("gh api user --jq .login: HTTP 401"), issues=swarms.IssueFacts(failed("HTTP 502")),
                           entry=swarms.EntryFacts(live=failed("gh api repos/x: Not Found (HTTP 404)"), posted=failed("HTTP 502"),
                                                   compared=failed("HTTP 500")))
        self.assertEqual([line for line in lines if not line.startswith("PASS")], [
            "FAIL gh auth: gh api user --jq .login: HTTP 401",
            "FAIL could not read issue #1: HTTP 502",
            "FAIL [framework] Kpeguero16/swarms:fix is at missing , expected aaaaaaaa",
            "FAIL [framework] could not list PRs for fix: HTTP 502",
            "FAIL [framework] compare failed: HTTP 500"])
        lines = self.lines(entry=swarms.EntryFacts(live="a" * 40, compared=dataclasses.replace(self.AHEAD, behind=2),
                                                   copies=failed("FAIL git fetch: offline"), since=failed("HTTP 502")))
        self.assertEqual([line for line in lines if line.startswith("FAIL")], [
            "FAIL [framework] the copies check could not run: FAIL git fetch: offline",
            "FAIL [framework] compare failed: HTTP 502"])
        # a refusal from the Council record, or a code PR body that couldn't be read, stands in for the issue lines
        self.assertIn("FAIL proof missing approval on abc", self.lines(permit=failed("FAIL proof missing approval on abc"), issues=None))
        lines = self.lines(issues=failed("gh pr view 12 --repo ...: HTTP 502"))
        self.assertIn("FAIL gh pr view 12 --repo ...: HTTP 502", lines)
        self.assertFalse(any("#1" in line for line in lines), lines)

    def test_the_wrong_login_day_head_and_commit_count_fail(self):
        m = loaded({**self.CODE, "commits": 2}, approval={"answer": "Approve"})
        fails = [line for line in self.lines(m=m, on="2026-12-30", login="someone", changed=("b.md",),
                                             entry=swarms.EntryFacts(live="b" * 40, compared=self.AHEAD, copies=[]))
                 if line.startswith("FAIL")]
        self.assertEqual(fails, [
            "FAIL today is 2026-12-31, but this publish is for 2026-12-30; a missed T3 run moves to next week",
            "FAIL gh logged in as someone",
            "FAIL approved text changed or missing: b.md",
            "FAIL [framework] Kpeguero16/swarms:fix is at bbbbbbbb, expected aaaaaaaa",
            "FAIL [framework] expected 2 commit(s) ahead of master, found 1"])
        unread = dataclasses.replace(self.AHEAD, ahead=300)  # GitHub lists 250 commits of a comparison at most
        self.assertIn("FAIL [framework] only 1 of 300 commits could be read, so their models aren't checked",
                      self.lines(entry=swarms.EntryFacts(live="a" * 40, compared=unread, copies=[])))

    def test_a_base_that_moved_under_the_prs_files_fails_or_warns_by_the_entrys_drift(self):
        behind = dataclasses.replace(self.AHEAD, behind=3)

        def drift(files, **entry):
            m = loaded({**self.CODE, **entry}, approval={"answer": "Approve"})
            found = swarms.EntryFacts(live="a" * 40, compared=behind, copies=[], since=github.Comparison(files=files))
            return [line for line in self.lines(found, m) if "branch point" in line]

        self.assertEqual(drift(("swarms/a.py", "swarms/z.py")),
                         ["FAIL [framework] master changed swarms/a.py since the branch point; rebase first"])
        self.assertEqual(drift(("swarms/a.py",), drift="warn"),
                         ["WARN [framework] master changed swarms/a.py since the branch point; rebase first"])
        self.assertEqual(drift(("swarms/z.py",)),
                         ["PASS [framework] nothing on master touched this PR's files since the branch point"])

    def test_a_copy_and_a_posted_pr_from_another_head_fail(self):
        posted = github.PR(url="https://github.com/kyegomez/swarms/pull/9", sha="b" * 40, base="master")
        fails = [line for line in self.lines(swarms.EntryFacts(live="a" * 40, posted=posted, compared=self.AHEAD,
                                                               copies=["_helper is added to 2 files: a.py, b.py"]))
                 if line.startswith("FAIL")]
        self.assertEqual(fails, ["FAIL [framework] PR already exists: https://github.com/kyegomez/swarms/pull/9",
                                 f"FAIL [framework] _helper is added to 2 files: a.py, b.py; {swarms.COPY_ADVICE}"])

    def test_a_rival_pr_blocks_when_it_removes_the_same_lines_or_came_after_the_approval(self):
        def rival(number, **fields):
            return {"number": number, "author": "other", "state": "OPEN", "terms": ["arun"], "url": f"u/{number}",
                    "createdAt": "2026-12-29T00:00:00Z", **fields}

        def judged(rivals, **comp):
            m = loaded({**self.CODE, "competition": {"terms": ["arun"], **comp}}, approval={"answer": "Approve"})
            found = swarms.EntryFacts(live="a" * 40, compared=self.AHEAD, copies=[], rivals=rivals)
            return [line for line in self.lines(found, m) if "#" in line and "issue" not in line or "compet" in line]

        self.assertEqual(judged([rival(5), rival(6, author=ME.lower())]), [
            "INFO [framework] #5 by other mentions arun but doesn't compete", "PASS [framework] no competing PR"])
        self.assertEqual(judged([rival(7, createdAt="2026-12-30T12:00:00Z"), rival(8, createdAt="2026-12-30T12:00:00Z", state="CLOSED")]), [
            "INFO [framework] #8 by other mentions arun but doesn't compete",
            "FAIL [framework] #7 by other (open): it was opened after you approved, so nobody has judged it u/7"])
        self.assertEqual(judged([rival(9, removes_same=True), rival(10, removes_same=None), rival(11, removes_same=False)], removed="x"), [
            "INFO [framework] #11 by other mentions arun but doesn't compete",
            "FAIL [framework] #9 by other (open): it removes the same lines u/9",
            "FAIL [framework] #10 by other (open): its diff could not be read u/10"])
        self.assertEqual(judged(swarms.Failed("HTTP 502")), ["FAIL [framework] competition check failed: HTTP 502"])

    def test_a_base_count_compares_the_file_on_the_base_with_what_the_entry_expects(self):
        checks = [{"path": "swarms/a.py", "needle": "def run", "count": 2}, {"path": "swarms/gone.py", "needle": "x", "count": 1}]
        m = loaded({**self.CODE, "base_counts": checks}, approval={"answer": "Approve"})
        found = swarms.EntryFacts(live="a" * 40, compared=self.AHEAD, copies=[],
                                  base_texts={"swarms/a.py": "def run(): pass\ndef run_all(): pass\n", "swarms/gone.py": None})
        self.assertEqual(self.lines(found, m)[-2:], ["PASS [framework] swarms/a.py has 2 of 'def run' on master, expected 2",
                                                     "FAIL [framework] swarms/gone.py has 0 of 'x' on master, expected 1"])

    def test_every_pr_needs_an_open_issue_that_the_docs_pr_names(self):
        m = loaded(self.CODE, self.DOCS)
        texts = {"b.md": "Fixes the bug, as `Closes #1` would say.\n", "db.md": "Tracks {{framework.url}}.\n"}
        closed = swarms.IssueFacts(github.Issue(repo=FW.code.repo, number=1, state="CLOSED"))
        self.assertEqual(swarms.issue_lines(FW, m, texts, 1, closed), [
            "FAIL [framework] b.md closes no issue: write Closes #N, or Part of #N for one PR of a split",
            "FAIL #1 is not an open issue", "FAIL [docs] db.md doesn't name kyegomez/swarms#1"])
        a_pr = swarms.IssueFacts(github.Issue(repo=FW.code.repo, number=1, is_pr=True))  # a PR's number is no issue
        named = {"b.md": "Closes #1.\n", "db.md": "For kyegomez/swarms#1 and kyegomez/swarms#2.\n"}
        self.assertEqual(swarms.issue_lines(FW, m, named, 1, a_pr), [
            "FAIL #1 is not an open issue", "FAIL [docs] db.md names another issue alongside kyegomez/swarms#1"])
        self.assertEqual(swarms.issue_lines(FW, m, {**named, "db.md": "For kyegomez/swarms#1.\n"}, 1,
                                            swarms.IssueFacts(github.Issue(repo=FW.code.repo, number=1))), ["PASS #1 is an open issue"])
        self.assertEqual(swarms.issue_lines(FW, m, {**texts, "b.md": "Closes #2.\n"}, 1),
                         ["FAIL code PR must name recorded issue #1", "FAIL the Swarms bodies close different issues: #1, #2"])
        self.assertEqual(swarms.issue_lines(FW, {**m, "security": True}, texts), [])


class Scans(unittest.TestCase):
    def test_unused_finds_unread_names_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            (tree / "swarms").mkdir()
            (tree / "tests").mkdir()
            (tree / "swarms" / "mod.py").write_text(
                "LIMIT = 3\nUNUSED_LIMIT = 4\n\n"
                "def used():\n    return LIMIT\n\n"
                "def dead():\n    return 1\n\n"
                "class Box:\n    def __init__(self):\n        self.kept = 1\n        self.write_only = 2\n\n"
                "    def size(self):\n        return self.kept\n\n"
                "class Traced:\n    def __init__(self, cap=1):\n        self.cap = cap\n        capture_init(self)\n",
                encoding="utf-8")
            (tree / "tests" / "test_mod.py").write_text("from swarms.mod import used, Box, Traced\nused()\nBox().size()\nTraced()\n",
                                                        encoding="utf-8")
            found = {d["name"] for d in swarms.find_unused([tree / "swarms"], tree, None)}
            self.assertEqual(found, {"UNUSED_LIMIT", "dead", "write_only"})
            hits = swarms.scan_names(FW, ["used"], tree, None)["used"]
            self.assertEqual(hits["areas"], {"swarms": 1, "tests": 2})
            self.assertEqual(swarms.telemetry_readers(FW, ["cap", "kept"], tree), ["self.cap in Traced (swarms/mod.py:18)"])

    def test_leads_group_ruff_hits_by_rule_with_tree_paths_in_line_order(self):
        tree = Path(tempfile.gettempdir()).resolve() / "tree"
        hits = [("B006", "b.py", 20), ("B006", "b.py", 3), ("S110", "a.py", 7)]
        raw = json.dumps([{"code": code, "filename": str(tree / "swarms" / name), "location": {"row": row}, "message": "m"}
                          for code, name, row in hits])
        self.assertEqual(swarms.parse_leads(raw, tree),
                         {"B006": ["swarms/b.py:3 m", "swarms/b.py:20 m"], "S110": ["swarms/a.py:7 m"]})

    def test_merged_filters_by_type_and_leaves_tests_out_of_the_files(self):
        import contextlib
        import io
        repo, day = FW.code.repo, lambda ago: f"{dt.date.today() - dt.timedelta(days=ago)}"
        merged = lambda n, title, who, ago: github.PR(repo=repo, number=n, title=title, author=who, state="MERGED",
                                                      merged=f"{day(ago)}T12:00:00Z")
        hub = github.Memory(prs=[merged(1, "[DOCS][a][Say it]", "y", 3), merged(2, "[FIX][A.run][Fix it]", "x", 2),
                                 merged(4, "[FIX][B.run][Fix that]", "z", 1), merged(3, "[FIX][C][Long ago]", "x", 400)],
                            changed={(repo, 2): ("swarms/a.py", "tests/test_a.py")})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            swarms.main(["merged", "--type", "fix", "--target", "framework"], hub=hub)
        self.assertEqual(out.getvalue().splitlines()[1:], [  # newest merge first, whatever its number
            f"#4 {day(1)} z [FIX][B.run][Fix that]", f"#2 {day(2)} x [FIX][A.run][Fix it]", "  swarms/a.py"])


class Environment(unittest.TestCase):
    def test_pinned_env_blanks_keys_and_pins_the_tree(self):
        os.environ["SOME_PROVIDER_API_KEY"] = "secret"
        try:
            env = swarms.pinned_env(FW, Path("/tmp/tree"))
        finally:
            del os.environ["SOME_PROVIDER_API_KEY"]
        self.assertEqual(env["SOME_PROVIDER_API_KEY"], "")
        self.assertEqual(env["OPENAI_API_KEY"], "")
        self.assertEqual(env["SWARMS_TELEMETRY_ON"], "false")
        self.assertEqual(env["PYTHONPATH"], str(Path("/tmp/tree")))

    def test_resolve_command_uses_the_venv(self):
        py = Path("/venv/bin/python")
        self.assertEqual(swarms.resolve_command(["pytest", "-q"], py), [str(py), "-m", "pytest", "-q"])
        self.assertEqual(swarms.resolve_command(["python", "x.py"], py), [str(py), "x.py"])
        self.assertEqual(swarms.resolve_command(["no-such-tool-here", "x"], py), ["no-such-tool-here", "x"])

    def test_resolve_command_runs_shims_on_path(self):
        """npx is npx.cmd on Windows, which runs only by its full path."""
        with tempfile.TemporaryDirectory() as tmp:
            if os.name == "nt":
                shim = Path(tmp) / "fakeshim.cmd"
                shim.write_text("@echo shim ok\r\n", encoding="utf-8")
            else:
                shim = Path(tmp) / "fakeshim"
                shim.write_text("#!/bin/sh\necho shim ok\n", encoding="utf-8")
                shim.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": tmp + os.pathsep + os.environ.get("PATH", "")}):
                cmd = swarms.resolve_command(["fakeshim"], Path(sys.executable))
                out = subprocess.run(cmd, capture_output=True, text=True).stdout
        self.assertTrue(Path(cmd[0]).is_absolute(), cmd)
        self.assertEqual(Path(cmd[0]).name.lower(), shim.name.lower())
        self.assertIn("shim ok", out)

    def test_the_upstream_remote_is_the_repo_itself_not_a_fork_or_a_lookalike(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            for name, url in (("lookalike", "https://github.com/kyegomez/swarms-foo.git"),
                              ("origin", "https://github.com/Kpeguero16/swarms.git"),
                              ("upstream", "git@github.com:kyegomez/swarms.git")):
                subprocess.run(["git", "-C", tmp, "remote", "add", name, url], check=True)
            # As in a partial clone, where git remote -v prints "(fetch) [blob:none]" after the fetch URL.
            subprocess.run(["git", "-C", tmp, "config", "remote.upstream.partialclonefilter", "blob:none"], check=True)
            self.assertEqual([u for n, u in swarms.target.remotes(Path(tmp)) if n == "upstream"],
                             ["git@github.com:kyegomez/swarms.git"])
            self.assertEqual(swarms.upstream_remote(Path(tmp), FW.code.repo), "upstream")
            with self.assertRaises(SystemExit):
                swarms.upstream_remote(Path(tmp), FW.docs.repo)

    def test_checkout_runs_only_fetch_and_worktree_in_the_main_clone(self):
        """AGENTS.md: other sessions share the main clones, so only fetch and worktree run there."""
        calls, real = [], swarms.git

        def watched(where, *args, **kwargs):  # the real git, with each call noted
            calls.append((Path(where), args))
            return real(where, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            c = MainClone(Path(tmp).resolve(), FW.code.repo, "master")
            forked_at = git(c.up, "rev-parse", "master")
            head = c.pr(12)
            tip = c.advance()
            run = Path(tmp).resolve() / "run"
            run.mkdir()
            (run / "swarms-12.json").write_text(json.dumps({"baseRefName": "master", "headRefOid": head}),
                                                encoding="utf-8")
            with mock.patch.dict(os.environ, {"SWARMS_REPO": str(c.path)}), mock.patch.object(swarms, "git", watched):
                made = swarms.checkout(github.Memory(), run, [(FW.code.repo, "pr:12"), (FW.code.repo, "master")])
            in_clone = {args[0] for path, args in calls if path == c.path}
            self.assertEqual(git(c.path, "status", "--porcelain"), "")
            self.assertEqual(git(c.path, "symbolic-ref", "--short", "HEAD"), "master")
        self.assertEqual(in_clone, {"fetch", "worktree"})
        self.assertEqual([m["head_sha"] for m in made], [head, tip])
        self.assertEqual(made[0]["base_sha"], forked_at)

    def test_snapshot_replaces_an_old_one_and_clones_with_long_paths_on(self):
        """On Windows git's pack files are read-only, and a fresh clone doesn't inherit the main clone's core.longpaths."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp).resolve()
            seed = tmp / "seed"
            seed.mkdir()
            git(seed, "init", "-q")
            git(seed, "commit", "-q", "--allow-empty", "-m", "first")
            for side in FW.repos:  # github.com's repos, as bare repos on this disk
                git(tmp, "clone", "-q", "--bare", seed, tmp / "github" / f"{side.repo}.git")
            pack = tmp / "snap" / "old.pack"
            pack.parent.mkdir()
            (pack.parent / ".swarms-snapshot").write_text("", encoding="utf-8")
            pack.write_text("x", encoding="utf-8")
            pack.chmod(0o444)
            offline = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{(tmp / 'github').as_uri()}/.insteadOf",
                       "GIT_CONFIG_VALUE_0": "https://github.com/"}
            out = io.StringIO()
            with mock.patch.dict(os.environ, offline), contextlib.redirect_stdout(out):
                swarms.main(["snapshot", "--dest", str(pack.parent), "--target", "framework"])
            self.assertFalse(pack.exists())
            head = git(seed, "rev-parse", "--short", "HEAD")
            self.assertEqual(out.getvalue().splitlines(),
                             [f"{side.repo} {head} {pack.parent / side.short}" for side in FW.repos])
            for side in FW.repos:
                self.assertEqual(git(pack.parent / side.short, "config", "core.longpaths"), "true")
                self.assertEqual(git(pack.parent / side.short, "rev-list", "--count", "HEAD"), "1")


class Secrets(unittest.TestCase):
    def test_redact(self):
        self.assertEqual(swarms.redact("https://Kpeguero16:ghp_abcdefghijklmnopqrstuvwxyz0123@github.com/x.git"),
                         "https://***@github.com/x.git")
        self.assertEqual(swarms.redact("export OPENAI_API_KEY=sk-live-123 and token: abc"),
                         "export OPENAI_API_KEY=*** and token: ***")
        self.assertEqual(swarms.redact("use sk-proj-ABCDEFGHIJKLMNOPQRST here"), "use *** here")
        self.assertEqual(swarms.redact("https://github.com/kyegomez/swarms.git"), "https://github.com/kyegomez/swarms.git")
        self.assertEqual(swarms.redact('{"PASSWORD": "SYNTHETIC_NOT_REAL", "user": "k"}'), '{"PASSWORD": "***", "user": "k"}')
        self.assertEqual(swarms.redact("{'api_key': 'sk_live_x,y'}"), "{'api_key': '***'}")
        self.assertEqual(swarms.redact("PASSWORD=ab,cd and TOKEN=abc}def"), "PASSWORD=*** and TOKEN=***")
        self.assertEqual(swarms.redact('PASSWORD="unterminated'), "PASSWORD=***")

    def test_errors_are_redacted_before_they_are_cut(self):
        key = "sk-proj-" + "S" * 30
        line = {"type": "user", "timestamp": "2026-11-05T10:00:00Z", "message": {"content": [
            {"type": "tool_result", "is_error": True, "content": "E" * 109 + " " + key}]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.jsonl"
            path.write_text(json.dumps(line) + "\n", encoding="utf-8")
            errors = swarms.summarize_claude(path)["errors"]
        self.assertEqual(list(errors), ["E" * 109 + " ***"])

    def test_redacted_errors_keep_their_counts(self):
        pc = [{"harness": "codex", "path": "a.jsonl", "tools": {}, "errors": {"ERROR TOKEN=alpha": 2, "ERROR TOKEN=beta": 3},
               "first": "", "start": "", "minutes": 1, "tool_calls": 0, "error_count": 5, "machine": "pc"}]
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / "pc.json"
            saved.write_text(json.dumps(pc), encoding="utf-8")
            with mock.patch("pathlib.Path.home", return_value=Path(tmp) / "empty-home"):
                rows = swarms.transcripts(7, "swarms", [str(saved)])
        self.assertEqual(dict(rows[0]["errors"]), {"ERROR TOKEN=***": 5})


class Transcripts(unittest.TestCase):
    def test_another_machines_sessions_merge_in(self):
        pc = [{"harness": "codex", "path": "C:\\Users\\k\\.codex\\sessions\\a.jsonl", "tools": {"shell": 9},
               "errors": {"exit 1: pytest": 3}, "first": "fix it, OPENAI_API_KEY=sk-test-123", "cwd": "C:\\swarms", "start": "2026-11-03 09:00",
               "minutes": 40, "tool_calls": 9, "error_count": 3, "machine": "pc"}]
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / "pc.json"
            saved.write_text(json.dumps(pc), encoding="utf-8")
            with mock.patch("pathlib.Path.home", return_value=Path(tmp) / "empty-home"):
                rows = swarms.transcripts(7, "swarms", [str(saved)])
                self.assertEqual(swarms.main(["transcripts", "--add", str(saved), "--json", str(Path(tmp) / "out.json")]), 0)
            again = json.loads((Path(tmp) / "out.json").read_text(encoding="utf-8"))
        self.assertEqual([r["machine"] for r in rows], ["pc"])
        self.assertEqual(rows[0]["errors"].most_common(1), [("exit 1: pytest", 3)])
        self.assertEqual(rows[0]["first"], "fix it, OPENAI_API_KEY=***")
        self.assertEqual(again[0]["first"], "fix it, OPENAI_API_KEY=***")

    def test_json_saves_every_session(self):
        pc = [{"harness": "codex", "path": f"{i}.jsonl", "tools": {}, "errors": {}, "first": "", "start": "",
               "minutes": 1, "tool_calls": 0, "error_count": 0, "machine": "pc"} for i in range(30)]
        with tempfile.TemporaryDirectory() as tmp, mock.patch("pathlib.Path.home", return_value=Path(tmp) / "empty-home"):
            saved, out = Path(tmp) / "pc.json", Path(tmp) / "out.json"
            saved.write_text(json.dumps(pc), encoding="utf-8")
            swarms.main(["transcripts", "--add", str(saved), "--json", str(out)])
            self.assertEqual(len(json.loads(out.read_text(encoding="utf-8"))), 30)


class FuzzTemplate(unittest.TestCase):
    def test_passes_as_shipped_and_reports_a_broken_promise_with_exit_1(self):
        import contextlib
        import io
        spec = importlib.util.spec_from_file_location("fuzz_template", ROOT / "skills/swarms-picks/scripts/fuzz_template.py")
        fuzz = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fuzz)
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["fuzz", "1", "0.05"]), contextlib.redirect_stdout(out):
            self.assertEqual(fuzz.main(), 0)
            with mock.patch.object(fuzz, "broken", lambda value: "wrong" if value else None):
                self.assertEqual(fuzz.main(), 1)
        self.assertIn("FOUND [object] broke", out.getvalue())


class Cli(unittest.TestCase):
    def test_today_runs(self):
        self.assertEqual(swarms.main(["today", "--date", "2026-11-04"]), 0)


if __name__ == "__main__":
    unittest.main()
