"""Unit tests for skills/swarms-tools/scripts/swarms.py. Offline: nothing here calls gh or git."""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import ROOT, swarms

FW = swarms.TARGETS["framework"]
# What the compare call returns for the one commit a fixture's branch holds.
COMMITS = [{"sha": "a" * 40, "parents": [{}],
            "commit": {"message": "x\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"}}]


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
                {"title": "[FIX][b][Second]", "url": "https://x/2", "createdAt": "2026-11-04T15:00:00Z"},
                {"title": "[FIX][a_b][First]", "url": "https://x/1", "createdAt": "2026-11-04T14:00:00Z"},
            ],
            FW.docs.repo: [],
        }
        self.assertEqual(swarms.discord_messages(groups),
                         ["**Swarms**\n- [FIX][a\\_b][First] - <https://x/1>\n- [FIX][b][Second] - <https://x/2>"])


class Titles(unittest.TestCase):
    def test_type_and_size(self):
        self.assertEqual(swarms.pr_type("[chore][x][y]"), "CHORE")
        self.assertEqual(swarms.pr_type("no prefix"), "")
        self.assertEqual([swarms.size_bucket(n) for n in (0, 29, 30, 99, 100, 299, 300)],
                         ["under 30", "under 30", "30 to 99", "30 to 99", "100 to 299", "100 to 299", "300 and up"])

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
        grep = "up/master:swarms/structs/b.py:    def _require_unique(self) -> None:\nup/master:swarms/x.md:def run("
        with mock.patch.object(swarms, "git", lambda *args, **kwargs: grep if args[1] == "grep" else ""):
            self.assertEqual(swarms.defs_on_base(FW, Path("."), "up/master", ["run"]), {"_require_unique": {"swarms/structs/b.py"}})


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
    def test_rollup_normalizes_noise_and_reruns(self):
        rollup = [
            {"__typename": "CheckRun", "name": "test", "status": "COMPLETED", "conclusion": "FAILURE"},
            {"__typename": "CheckRun", "name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "CheckRun", "name": "lint", "status": "IN_PROGRESS", "conclusion": ""},
            {"__typename": "StatusContext", "context": "Bounty guard", "state": "FAILURE"},
        ]
        self.assertEqual(swarms.check_results(rollup, FW.docs.repo), [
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

    def test_docs_pr_is_not_ready_while_its_framework_pr_is_open(self):
        def fake(*args, json_out=True, **kwargs):
            args = tuple(map(str, args))
            if args[:3] == ("pr", "view", "https://github.com/The-Swarm-Corporation/swarms-framework-docs/pull/358"):
                return {"number": 358, "body": body,
                        "baseRefName": "main", "headRefOid": "a" * 40, "createdAt": "2026-11-01T00:00:00Z",
                        "updatedAt": "2026-11-04T00:00:00Z", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                        "reviewDecision": "", "isDraft": False, "labels": [], "comments": [], "reviews": [],
                        "commits": [], "statusCheckRollup": [], "deletions": 0}
            if args[:3] == ("pr", "view", "3124"):
                return {"state": state}
            if args[:3] == ("pr", "view", "2606"):
                raise swarms.GhError("gh pr view 2606: GraphQL: Could not resolve to a PullRequest with the number of 2606.")
            if args[:2] == ("api", "--paginate"):
                return []
            if args[0] == "api" and "/compare/" in args[1]:
                return {"behind_by": 0, "files": []}
            raise AssertionError(f"unexpected gh call {args}")

        url = "https://github.com/The-Swarm-Corporation/swarms-framework-docs/pull/358"
        body = "Tracks https://github.com/kyegomez/swarms/pull/3124."
        with mock.patch.object(swarms, "gh", fake):
            state = "OPEN"
            self.assertFalse(swarms.pr_facts(url)["ready"])
            state = "MERGED"
            self.assertTrue(swarms.pr_facts(url)["ready"])
            # Hand-written bodies name the PR in short form, next to the issue it closes.
            body = "Merge after kyegomez/swarms#3124. Closes kyegomez/swarms#2606."
            state = "OPEN"
            facts = swarms.pr_facts(url)
            self.assertEqual(facts["waits_on"], [{"pr": "kyegomez/swarms#3124", "state": "OPEN"}])
            self.assertFalse(facts["ready"])

    def test_ci_reports_only_failures_the_forked_base_did_not_have(self):
        stamp = "2026-11-07T13:31:32.6984345Z "
        base_log = "\n".join([stamp + "\x1b[31mFAILED tests/a.py::test_old - boom\x1b[0m",
                              stamp + "swarms/p.py:4:8: F401 [*] `uuid` imported but unused"])
        newer = f"HEAD is now at 3a5968f Merge {'c' * 40} into {'e' * 40}\nFAILED tests/c.py::test_newer - x\n"
        cases = [  # (PR log, base conclusion, expected exit, expected line, a check still running)
            (base_log.replace(":4:8:", ":9:8:"), "failure", 0, "PASS test: 2 failures here, 0 not on master", False),
            (base_log + "\nFAILED tests/b.py::test_new - x", "failure", 1, "  FAILED tests/b.py::test_new", False),
            (base_log, "success", 1, "FAIL test: fails here and passes on master", False),
            ("no test names here", "failure", 1, "WARN test: fails here and on master, and the log names no test", False),
            (base_log, "failure", 1, "RESULT pending", True),
            (base_log + "\n./swarms/a.py:3:1: C901 'f' is too complex (12)", "failure", 0, "RESULT clean", False),
            (newer + base_log, "failure", 0, "PASS test: 3 failures here, 0 not on master", False),
        ]
        for pr_log, base_conclusion, code, line, running in cases:
            def fake(*args, json_out=True, **kwargs):
                args = tuple(map(str, args))
                if args[:2] == ("pr", "view"):
                    return {"headRefOid": "h" * 40, "statusCheckRollup": [
                        {"name": "test", "status": "COMPLETED", "conclusion": "FAILURE",
                         "detailsUrl": "https://github.com/kyegomez/swarms/actions/runs/1/job/11"},
                        {"name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS"}]
                        + [{"name": "build", "status": "IN_PROGRESS"}] * running}
                if args[-1].endswith(f"/compare/master...{'h' * 40}"):
                    return {"merge_base_commit": {"sha": "f" * 40}}
                for sha, job in (("f" * 40, 22), ("e" * 40, 33)):
                    if args[-1].endswith(f"commits?sha={sha}&per_page=10"):
                        return [{"sha": sha}]
                    if args[-1].endswith(f"commits/{sha}/check-runs?per_page=100"):
                        return {"check_runs": [{"id": job, "name": "test", "status": "completed", "conclusion": base_conclusion}]}
                if args[-1].endswith("/jobs/11/logs"):
                    return pr_log
                if args[-1].endswith("/jobs/22/logs"):
                    return base_log
                if args[-1].endswith("/jobs/33/logs"):
                    return base_log + "\nFAILED tests/c.py::test_newer - x"
                raise AssertionError(f"unexpected gh call {args}")

            with self.subTest(line=line), mock.patch.object(swarms, "gh", fake):
                lines, got = swarms.ci_report(FW.code.repo, 7)
                self.assertEqual(got, code, lines)
                self.assertTrue(any(l.startswith(line) for l in lines), lines)

    def test_ci_wait_reports_once_the_running_jobs_finish(self):
        import contextlib
        import io
        rollups = iter([[{"name": "build", "status": "IN_PROGRESS"}]] + [[{"name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}]] * 2)
        fake = lambda *args, **kwargs: {"headRefOid": "h" * 40, "statusCheckRollup": next(rollups)}
        out = io.StringIO()
        with mock.patch.object(swarms, "gh", fake), mock.patch.object(swarms.time, "sleep") as sleep, contextlib.redirect_stdout(out):
            self.assertEqual(swarms.main(["ci", "7", "--wait"]), 0)
        self.assertEqual(sleep.call_count, 1)
        self.assertIn("RESULT clean", out.getvalue())

    def test_job_log_drops_the_escape_flag_on_a_gh_older_than_2_97(self):
        def fake_gh(new):  # gh 2.97+ refuses escape sequences without the flag; older gh doesn't know the flag
            calls = []

            def fake(*args, json_out=True, **kwargs):
                calls.append(args)
                if swarms.ESCAPE_FLAG in args and not new:
                    raise swarms.GhError(f"gh api {swarms.ESCAPE_FLAG} repos/...: unknown flag: {swarms.ESCAPE_FLAG}")
                if swarms.ESCAPE_FLAG not in args and new:
                    raise swarms.GhError("gh api repos/...: the response contains terminal escape sequences")
                return "\x1b[31mFAILED tests/a.py::test_x\x1b[0m"
            return fake, calls

        for new, first_calls in ((True, 1), (False, 2)):
            fake, calls = fake_gh(new)
            with self.subTest(new=new), mock.patch.object(swarms, "gh", fake), \
                    mock.patch.object(swarms, "escape_flag", [swarms.ESCAPE_FLAG]):
                self.assertIn("FAILED", swarms.job_log("kyegomez/swarms", 11))
                self.assertEqual(len(calls), first_calls)
                swarms.job_log("kyegomez/swarms", 12)  # an old gh is asked once: the second log goes without the flag
                self.assertEqual(len(calls), first_calls + 1)
                self.assertEqual(swarms.ESCAPE_FLAG in calls[-1], new)

    def test_job_log_raises_other_gh_errors(self):
        def fake(*args, **kwargs):
            raise swarms.GhError("gh api repos/...: HTTP 404: Not Found")
        with mock.patch.object(swarms, "gh", fake), mock.patch.object(swarms, "escape_flag", [swarms.ESCAPE_FLAG]):
            with self.assertRaisesRegex(swarms.GhError, "404"):
                swarms.job_log("kyegomez/swarms", 11)

    def test_doctor_warns_on_a_gh_older_than_2_97(self):
        for out, status in (("gh version 2.96.0 (2026-07-02)\n", "WARN"), ("gh version 2.97.0 (2026-07-31)\n", "PASS"),
                            ("gh version 2.108.0 (2026-12-16)\n", "PASS"), ("gh version DEV\n", "WARN")):
            with self.subTest(out=out), mock.patch.object(swarms, "gh", lambda *a, **k: out):
                self.assertEqual(swarms.gh_version_check()[0], status)

    def test_bots(self):
        self.assertTrue(swarms.is_bot("coderabbitai[bot]"))
        self.assertTrue(swarms.is_bot("github-actions"))
        self.assertFalse(swarms.is_bot("kyegomez"))


class KyeIssues(unittest.TestCase):
    def test_lists_the_issues_no_pr_named_by_then(self):
        def issue(n, at, closed=None):
            return {"number": n, "title": f"[BUG][x][{n}]", "url": f"u/{n}", "createdAt": at, "closedAt": closed}

        issues = [issue(1, "2026-11-22T22:06:00Z"), issue(2, "2026-11-22T22:06:00Z"), issue(3, "2026-11-22T22:06:00Z"),
                  issue(4, "2026-11-22T22:06:00Z", closed="2026-11-22T22:30:00Z"), issue(5, "2026-11-23T02:00:00Z")]
        prs = [{"number": 9, "title": "[FIX][x][y]", "body": "Closes #2", "createdAt": "2026-11-22T23:00:00Z"},
               {"number": 10, "title": "[FIX][x][y]", "body": "Closes #3", "createdAt": "2026-11-23T05:00:00Z"},
               {"number": 11, "title": "[FIX][x][y]", "body": "Part of #12", "createdAt": "2026-11-22T23:00:00Z"}]
        fake = lambda *args, **kwargs: issues if args[0] == "issue" else prs
        with mock.patch.object(swarms, "gh", fake):
            found = swarms.unclaimed_issues(FW, 4, swarms.parse_ts("2026-11-23T00:00:00Z"))
        # 2 has a PR by then, 3's PR comes later, 4 was closed, 5 didn't exist yet, and #12 isn't #1.
        self.assertEqual([i["number"] for i in found], [1, 3])

    def test_outside_claims_lists_issues_only_old_outside_prs_name(self):
        issues = [{"number": n, "title": "t", "url": "u", "author": {"login": "kyegomez" if n != 2 else "x"},
                   "createdAt": "2026-11-01T00:00:00Z", "assignees": [{"login": "a"}] if n == 6 else []}
                  for n in range(1, 8)]

        def pr(issue, who, made):
            return {"number": 100 + issue, "title": "[FIX][x][y]", "body": f"Closes #{issue}", "author": {"login": who},
                    "createdAt": made, "additions": 1, "deletions": 1}

        old, new = "2026-11-10T00:00:00Z", "2026-11-24T00:00:00Z"
        prs = [pr(1, "out", old), pr(2, "out", old), pr(3, "out", new), pr(4, "out", old), pr(4, "ayaan", old),
               pr(5, "out", old), pr(6, "out", old)]
        fake = lambda *args, **kwargs: issues if args[0] == "issue" else [pr(5, "me", old)] if "merged" in args else prs
        with mock.patch.object(swarms, "gh", fake):
            found = swarms.outside_claims(FW, swarms.parse_ts("2026-11-26T00:00:00Z"), 7, {"ayaan", "me"})
        # Kye's issue first. 3's PR is 2 days old, 4 has a daily contributor's, 5 has a merged one, 6 is assigned.
        self.assertEqual([i["number"] for i in found], [1, 2])

    def test_kye_edits_lists_his_commits_near_the_files_named(self):
        import contextlib
        import io

        def pr(n, *commits):
            return {"number": n, "mergedAt": f"2026-12-{n}T00:00:00Z", "commits": {"nodes": [
                {"commit": {"oid": oid, "parents": {"totalCount": parents}, "author": {"user": who and {"login": who}}}}
                for oid, who, parents in commits]}}

        prs = [pr(11, ("mine", "Kpeguero16", 1), ("judge", "kyegomez", 1), ("merge", "kyegomez", 2)),
               pr(12, ("router", "kyegomez", 1), ("unknown", None, 1))]
        files = {"judge": "swarms/agents/agent_judge.py", "router": "swarms/structs/swarm_router.py"}

        def fake(*args, **kwargs):
            if args[1] == "graphql":
                return [{"data": {"search": {"nodes": prs}}}]
            sha = args[1].rsplit("/", 1)[1]
            return {"sha": sha, "stats": {"additions": 1, "deletions": 2}, "commit": {
                "message": f"[REFACTOR][{sha}][Clear it]\n\nSimpler.\n\nCo-Authored-By: Claude Opus 5.6 <x@y.z>"},
                "files": [{"filename": files[sha], "additions": 1, "deletions": 2, "patch": "+clear()"}]}

        def run(*args):
            with mock.patch.object(swarms, "gh", fake), contextlib.redirect_stdout(io.StringIO()) as out:
                swarms.main(["kye-edits", *args, "--target", "framework"])
            return out.getvalue().splitlines()[1:]

        judge = ["#11 2026-12-11 judge +1/-2 [REFACTOR][judge][Clear it]", "  Simpler.", "  swarms/agents/agent_judge.py +1/-2"]
        self.assertEqual(run("swarms\\agents\\consistency_agent.py"), judge)
        self.assertEqual(run("swarms/agents", "--patch"), [*judge, "+clear()"])
        self.assertEqual([line for line in run() if line.startswith("#")][0][:3], "#12")
        self.assertEqual(len(run()), 6)


class Ledger(unittest.TestCase):
    def test_add_refuses_a_dropped_item(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SWARMS_TASKS": tmp}):
            self.assertIsNone(swarms.dropped_note("handoffs/2026-11-14/5-some-item.md"))
            (Path(tmp) / "some-item").mkdir()
            (Path(tmp) / "some-item" / "DROPPED.md").write_text("why", encoding="utf-8")
            with self.assertRaises(SystemExit) as stop:
                swarms.main(["ledger", "add", "--item", "x", "--brief", "handoffs/2026-11-14/5-some-item.md"])
            self.assertIn("DROPPED.md", str(stop.exception))
            self.assertFalse((Path(tmp) / "daily-opportunities").exists())

    def test_a_dropped_item_keeps_its_reason_in_the_ledger(self):
        lead = "leads/2026-12-06/2-some-item.md"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SWARMS_TASKS": tmp}):
            swarms.main(["ledger", "add", "--item", "x", "--source", "issue #5", "--lead", lead])
            with self.assertRaises(SystemExit):  # no DROPPED.md yet
                swarms.main(["ledger", "reason", "--lead", lead, "--reason", "can't reproduce"])
            (Path(tmp) / "some-item").mkdir()
            (Path(tmp) / "some-item" / "DROPPED.md").write_text("why", encoding="utf-8")
            swarms.main(["ledger", "reason", "--lead", lead, "--reason", "can't reproduce"])
            rows = swarms.read_ledger(swarms.ledger_path())
            self.assertEqual((rows[0]["state"], rows[0]["reason"]), ("dropped", "can't reproduce"))
            with mock.patch.object(swarms, "gh", side_effect=AssertionError("a dropped item isn't looked up")):
                self.assertEqual(swarms.taken_by_others(rows, dt.date(2026, 1, 1)), 0)
            stats = swarms.ledger_stats(rows, None, FW.code.repo)
            self.assertIn("Listed but never opened: 0.", stats)
            self.assertIn("Dropped at the spec step: 1.\n- x: can't reproduce", stats)
            # Found again under another lead name, by its issue or by the same slug spelled differently.
            for source, other in (("issue #5", "3-other-name.md"), ("bug found by reading", "1-Some_Item.md")):
                with self.assertRaises(SystemExit) as stop:
                    swarms.main(["ledger", "add", "--item", "y", "--source", source, "--lead", f"leads/2026-12-07/{other}"])
                self.assertIn("can't reproduce", str(stop.exception))

    def test_an_owner_thread_on_a_pr_records_a_drop(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SWARMS_TASKS": tmp}):
            swarms.write_ledger(swarms.ledger_path(), [{"pr": "kyegomez/swarms#7", "item": "x", "source": "issue #8", "state": "open"}])
            swarms.main(["ledger", "reason", "--pr", "kyegomez/swarms#7", "--reason", "wrong direction", "--dropped"])
            self.assertEqual(swarms.read_ledger(swarms.ledger_path())[0]["state"], "dropped")
            with self.assertRaises(SystemExit):
                swarms.main(["ledger", "add", "--item", "y", "--source", "issue #8"])

    def test_round_trip_upsert_and_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "outcomes.tsv"
            rows = []
            swarms.ledger_upsert(rows, listed="2026-11-01", item="[CHORE][a][Delete a]", source="deletion", est_lines="6")
            swarms.ledger_upsert(rows, item="[CHORE][a][Delete a]", pr="kyegomez/swarms#1", state="merged",
                                 lines="6", hours="1.5", type="CHORE")
            swarms.ledger_upsert(rows, listed="2026-11-01", item="[FIX][b][Fix b]\twith a tab", pr="kyegomez/swarms#2",
                                 state="closed", lines="140", type="FIX", reason="Not needed.\nThanks")
            swarms.write_ledger(path, rows)
            back = swarms.read_ledger(path)
            self.assertEqual(len(back), 2)
            self.assertEqual(back[0]["source"], "deletion")
            self.assertEqual(back[0]["pr"], "kyegomez/swarms#1")
            self.assertEqual(back[1]["item"], "[FIX][b][Fix b] with a tab")
            self.assertEqual(back[1]["reason"], "Not needed. Thanks")
            stats = swarms.ledger_stats(back, None, FW.code.repo)
            self.assertIn("| CHORE | 1 | 1 | 0 | 0 | 1.5 |", stats)
            self.assertIn("| 100 to 299 | 1 | 0 | 0 | 1 |  |", stats)
            self.assertIn("kyegomez/swarms#2 [FIX][b][Fix b] with a tab: Not needed. Thanks", stats)

    def test_failed_write_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "outcomes.tsv"
            with mock.patch.object(swarms.os, "replace", side_effect=PermissionError("locked")):
                with self.assertRaises(PermissionError):
                    swarms.write_ledger(path, [{"pr": "x#1"}])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_empty_values_never_overwrite(self):
        rows = [{"item": "x", "source": "issue #1", "pr": ""}]
        swarms.ledger_upsert(rows, item="x", source="", est_lines="5", reason=None)
        self.assertEqual(rows[0]["source"], "issue #1")
        self.assertEqual(rows[0]["est_lines"], "5")
        rows[0]["reason"] = "keep this"
        swarms.ledger_upsert(rows, item="x", source=" \t\n ", reason="  ")  # whitespace is empty too
        self.assertEqual((rows[0]["source"], rows[0]["reason"]), ("issue #1", "keep this"))

    def test_a_post_under_another_item_name_lands_on_the_pick_with_the_same_brief(self):
        clone = Path(tempfile.gettempdir()) / "swarms-clone"
        brief = "tasks/handoffs/2026-11-05/3-dead-test.md"
        pick = {"listed": "2026-11-05", "item": "[TEST][t][Delete the dead test]", "source": "deletion",
                "est_lines": "55", "pr": "", "brief": brief, "state": "listed"}
        with mock.patch.dict(os.environ, {"SWARMS_REPO": str(clone)}):
            rows = [dict(pick)]  # posted later under a reworded item and the absolute brief
            swarms.ledger_upsert(rows, item="Delete the dead test", pr="kyegomez/swarms#9", source="daily-opportunities",
                                 est_lines="57", brief=str(clone / brief), state="open")
            # Rows the old code already split: sync folds them back into one.
            split = [dict(pick), {"listed": "2026-11-05", "item": "Delete the dead test", "pr": "kyegomez/swarms#9",
                                  "brief": str(clone / brief), "state": "merged", "source": "daily-opportunities"}]
            self.assertEqual(swarms.fold_by_brief(split), 1)
        for got in (rows, split):
            self.assertEqual(len(got), 1)
            self.assertEqual((got[0]["pr"], got[0]["item"], got[0]["source"], got[0]["est_lines"]),
                             ("kyegomez/swarms#9", "[TEST][t][Delete the dead test]", "deletion", "55"))

    def test_a_lead_listed_on_one_machine_matches_its_path_on_another(self):
        name = "leads/2026-12-26/2-uv-cache.md"
        listed = f"C:/Users/me/Documents/Programming/swarms-tasks/{name}"
        for here in (name, f"/home/me/swarms-tasks/{name}", listed.replace("/", "\\")):
            rows = [{"item": "[FIX][a][b]", "source": "issue #9", "pr": "", "brief": listed, "state": "listed"}]
            row = swarms.ledger_upsert(rows, pr="o/r#1", brief=here, state="open")
            self.assertEqual((len(rows), row["item"], row["state"]), (1, "[FIX][a][b]", "open"), here)
        rows = [{"item": "x", "pr": "", "brief": listed}]
        self.assertIsNone(swarms.pick_for(rows, "leads/2026-12-25/2-uv-cache.md"))
        self.assertEqual(swarms.lead_slug(listed.replace("/", "\\")), "uv-cache")

    def test_later_marks_a_revert_and_someone_elses_fix_that_removes_my_lines(self):
        def pr(n, title, day, author="someone", files=("swarms/a.py",), body=""):
            return {"number": n, "title": title, "body": body, "author": {"login": author},
                    "mergedAt": f"2026-11-{day:02d}T12:00:00Z", "files": [{"path": f} for f in files]}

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
        later = swarms.undone_later(FW, mine, merged, lambda numbers: asked.extend(numbers) or diffs)
        self.assertEqual(later, {1: "reverted by #10", 2: "changed by fix #11"})
        self.assertEqual(asked, [2, 3, 4, 5, 11])  # no diff is read for a pair the dates and files rule out
        rows = [{"pr": "kyegomez/swarms#2", "item": "x", "state": "merged", "later": later[2]},
                {"pr": "kyegomez/swarms#6", "item": "y", "state": "merged"}]
        self.assertIn("1 of 2 merged.\n- kyegomez/swarms#2 x: changed by fix #11",
                      swarms.ledger_stats(rows, None, FW.code.repo))

    def test_sync_marks_a_revert_of_a_pr_that_merged_months_ago(self):
        old = {"number": 7, "title": "[FIX][a][Fix it]", "state": "MERGED", "createdAt": "2026-08-01T10:00:00Z",
               "mergedAt": "2026-08-01T12:00:00Z", "additions": 1, "deletions": 1, "reviewDecision": "", "body": ""}
        revert = {"number": 9, "title": 'Revert "[FIX][a][Fix it]"', "body": "Reverts kyegomez/swarms#7",
                  "author": {"login": "kyegomez"}, "mergedAt": "2026-11-15T12:00:00Z", "files": []}

        def fake(*args, **kwargs):
            found = [old] if "--author" in args else [revert]
            return found if FW.code.repo in args else []

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(swarms, "gh", fake):
            path = Path(tmp) / "outcomes.tsv"
            swarms.write_ledger(path, [{"listed": "2026-08-01", "item": old["title"], "pr": "kyegomez/swarms#7"}])
            swarms.ledger_sync(path, None)
            self.assertEqual(swarms.read_ledger(path)[0]["later"], "reverted by #9")

    def test_sync_keeps_a_stored_reason_and_dates_each_close(self):
        def closed(n, day):
            return {"number": n, "title": f"[FIX][a][Fix {n}]", "state": "CLOSED", "createdAt": f"2026-12-0{day}T10:00:00Z",
                    "closedAt": f"2026-12-0{day}T12:00:00Z", "mergedAt": None, "additions": 1, "deletions": 1,
                    "reviewDecision": "", "body": ""}

        fake = lambda *args, **kwargs: {} if args[:2] == ("pr", "view") else \
            [closed(1, 1), closed(2, 5)] if "--author" in args and FW.code.repo in args else []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(swarms, "gh", fake):
            path = Path(tmp) / "outcomes.tsv"
            swarms.write_ledger(path, [{"listed": "2026-12-01", "pr": "kyegomez/swarms#1", "state": "closed", "reason": "unknown"},
                                       {"listed": "2026-12-05", "pr": "kyegomez/swarms#2", "state": "dropped", "reason": "wrong"}])
            swarms.ledger_sync(path, None)
            rows = swarms.read_ledger(path)
        self.assertEqual([(r["state"], r["reason"], r["closed"][:10]) for r in rows],
                         [("closed", "unknown", "2026-12-01"), ("dropped", "wrong", "2026-12-05")])
        self.assertIn("Dropped at the spec step: 1.\n- kyegomez/swarms#2 [FIX][a][Fix 2]: wrong",
                      swarms.ledger_stats(rows, None, FW.code.repo))

    def test_status_asks_about_each_close_until_it_has_an_answer_and_stores_unknown(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SWARMS_TASKS": tmp}):
            (Path(tmp) / "pr-status").mkdir()  # a later status that nobody answered doesn't stop the asking
            (Path(tmp) / "pr-status" / f"{dt.date.today()}.md").write_text("", encoding="utf-8")
            row = lambda n, closed, reason: {"pr": f"kyegomez/swarms#{n}", "item": f"x{n}", "state": "closed",
                                             "closed": closed, "reason": reason}
            before = (swarms.REASONS_START - dt.timedelta(days=1)).isoformat()
            swarms.write_ledger(swarms.ledger_path(), [row(1, before + " 09:00", swarms.NO_COMMENT),
                                                       row(2, "2026-12-05 09:00", "not needed"),
                                                       row(3, "2026-12-05 09:00", swarms.NO_COMMENT)])
            ask = lambda: [r["pr"] for r in swarms.unexplained(swarms.read_ledger(swarms.ledger_path()))]
            self.assertEqual(ask(), ["kyegomez/swarms#3"])
            swarms.main(["ledger", "reason", "--pr", "kyegomez/swarms#3", "--reason", "Unknown"])
            self.assertEqual(swarms.read_ledger(swarms.ledger_path())[2]["reason"], "unknown")
            self.assertEqual(ask(), [])
            stats = swarms.ledger_stats(swarms.read_ledger(swarms.ledger_path()) + [
                {"pr": "kyegomez/swarms#4", "item": "x4", "state": "open", "reason": "split it"}], None, FW.code.repo)
            self.assertIn("Closed, with the reason:\n- kyegomez/swarms#1 x1: " + swarms.NO_COMMENT, stats)
            self.assertIn("- kyegomez/swarms#3 x3: unknown\n\nChanges requested:\n- kyegomez/swarms#4 x4: split it", stats)
            with self.assertRaises(SystemExit):
                swarms.main(["ledger", "reason", "--pr", "kyegomez/swarms#9", "--reason", "dup"])
            with self.assertRaises(SystemExit) as stop:  # Kye's own words stay unless --force
                swarms.main(["ledger", "reason", "--pr", "kyegomez/swarms#2", "--reason", "dup"])
            self.assertIn("not needed", str(stop.exception))
            swarms.main(["ledger", "reason", "--pr", "kyegomez/swarms#2", "--reason", "dup", "--force"])
            self.assertEqual(swarms.read_ledger(swarms.ledger_path())[1]["reason"], "dup")

    def test_a_pick_someone_else_took_and_the_other_machines_rows(self):
        issue = {"createdAt": "2026-11-22T22:06:00Z", "closedByPullRequestsReferences": [{"url": "u/3696"}]}
        theirs = {"number": 3696, "author": {"login": "Steve-Dusty"}, "createdAt": "2026-11-23T17:12:00Z"}
        fake = lambda *args, **kwargs: issue if args[:2] == ("issue", "view") else theirs
        today = dt.date.today().isoformat()
        pick = {"listed": today, "item": "[FEAT][ReasoningDuo.usage][Add it]", "source": "issue #3676", "state": "listed"}
        mine = [dict(pick), {"listed": today, "item": "[FIX][a][Fix a]", "pr": "kyegomez/swarms#1", "state": "merged",
                             "type": "FIX", "lines": "5", "hours": "1.0", "source": "unknown"}]
        with mock.patch.object(swarms, "gh", fake):
            self.assertEqual(swarms.taken_by_others(mine, dt.date.today()), 1)
        self.assertEqual((mine[0]["state"], mine[0]["hours"], mine[0]["reason"]),
                         ("taken", "19.1", "taken by Steve-Dusty in #3696"))
        pc = [dict(pick, item="[FEAT][ReasoningDuo.usage][Same issue, other title]"), {"listed": today, "item": "[FIX][a][Fix a]", "source": "issue #9", "brief": "b.md"},
              {"listed": today, "item": "[FIX][c][Fix c]", "pr": "kyegomez/swarms#2", "state": "open"}]
        rows = swarms.merge_ledgers(mine, pc)
        self.assertEqual([(r["item"], r.get("pr"), r["state"], r.get("source", "")) for r in rows], [
            ("[FEAT][ReasoningDuo.usage][Add it]", None, "taken", "issue #3676"),
            ("[FIX][a][Fix a]", "kyegomez/swarms#1", "merged", "issue #9"),
            ("[FIX][c][Fix c]", "kyegomez/swarms#2", "open", "")])
        stats = swarms.ledger_stats(rows, 7, FW.code.repo)
        self.assertIn("Listed but never opened: 0.", stats)
        self.assertIn("Taken by others first: 1, a median 19.1 hours after the issue opened.", stats)

    def test_sources_take_one_spelling_per_kind(self):
        cases = {"Kye issue #3780": "issue #3780", "kye-issue #3794": "issue #3794", "Kye's issue #3549": "issue #3549",
                 "kyegomez/swarms#3786": "issue #3786", "issue #3787": "issue #3787", "Speed": "speed",
                 "sibling of #3497": "sibling of #3497", "meeting 2026-11-25": "meeting 2026-11-25",
                 "Kye at the 2026-11-25 daily call": "", "fuzz": "", "issue #3347 follow-up from #3356": ""}
        self.assertEqual({k: swarms.source_form(k) for k in cases}, cases)
        rows = [{"item": "x", "source": "Kye issue #5", "brief": "", "pr": ""}]  # a pick written before this rule
        swarms.ledger_upsert(rows, item="x", pr="kyegomez/swarms#9")
        self.assertEqual(rows[0]["source"], "issue #5")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"SWARMS_TASKS": tmp}):
            with self.assertRaises(SystemExit) as stop:
                swarms.main(["ledger", "add", "--item", "x", "--source", "fuzz"])
            self.assertIn("isn't one of the swarms-picks forms", str(stop.exception))

    def test_infer_source(self):
        self.assertEqual(swarms.infer_source("Closes #3157.\n\nDeletes it."), "issue #3157")
        self.assertEqual(swarms.infer_source("No issue."), "")


class Publish(unittest.TestCase):
    def test_render_fills_known_and_marks_pending(self):
        posted = {"framework": {"url": "https://github.com/kyegomez/swarms/pull/9", "number": 9}}
        text = "Tracks #{{framework.number}}. Docs: {{docs.url}}"
        self.assertEqual(swarms.render(text, posted), "Tracks #9. Docs: (linked in a moment)")

    def test_placeholders(self):
        found = swarms.PLACEHOLDER.findall("tests: <N> passed by <model>; Docs: <docs PR link>; see <https://x.y>")
        self.assertEqual(found, ["<N>", "<model>", "<docs PR link>"])

    def test_manifest_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "publish.json").write_text(
                '{"prs": [{"id": "framework", "repo": "kyegomez/swarms", "head": "Kpeguero16:refactor/x",'
                ' "sha": "abc", "title": "t.txt", "body": "b.md"}]}', encoding="utf-8")
            m = swarms.load_manifest(Path(tmp), FW)[0]
            pr = m["prs"][0]
            self.assertEqual((pr["base"], pr["label"], pr["drift"]), ("master", True, "fail"))
            self.assertEqual(swarms.approved_files(m), ["publish.json", "t.txt", "b.md"])


class FakeGh:
    """Answers the gh calls publish makes, and records them."""

    def __init__(self, labeled_after_edit: bool = True, fail_create: str = "", fail_edits: int = 0):
        self.calls: list[tuple] = []
        self.fail_create, self.fail_edits = fail_create, fail_edits
        self.next_number = 100
        self.edited: set[str] = set()
        self.labeled_after_edit = labeled_after_edit

    def __call__(self, *args, json_out=True, **kwargs):
        args = tuple(map(str, args))
        self.calls.append(args)
        if args[:2] == ("pr", "create"):
            repo = args[args.index("--repo") + 1]
            if repo == self.fail_create:
                raise swarms.GhError("HTTP 502")
            self.next_number += 1
            return f"https://github.com/{repo}/pull/{self.next_number}\n"
        if args[:2] == ("pr", "edit"):
            if self.fail_edits:
                self.fail_edits -= 1
                raise swarms.GhError("HTTP 502")
            self.edited.add(args[2])
            return ""
        if args[:2] == ("pr", "view"):
            on = args[2] in self.edited and self.labeled_after_edit
            return {"labels": [{"name": FW.ai_label}] if on else []}
        if args[:2] == ("api", "user"):
            return "Kpeguero16\n"
        if args[:2] == ("pr", "list"):  # no PR exists yet, so post opens every one
            return []
        raise AssertionError(f"unexpected gh call {args}")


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
        self.saved = (swarms.gh, os.environ.get("SWARMS_TASKS"))
        os.environ["SWARMS_TASKS"] = str(Path(self.tmp.name) / "tasks")

    def tearDown(self):
        swarms.gh = self.saved[0]
        if self.saved[1] is None:
            os.environ.pop("SWARMS_TASKS", None)
        else:
            os.environ["SWARMS_TASKS"] = self.saved[1]
        self.tmp.cleanup()

    def approve(self, skip=""):
        """Ask the text gate question with every title and body in it, and approve with Khalil's answer."""
        names = ["pr_title.txt", "pr_body.md", "docs_title.txt", "docs_body.md"]
        question = "\n\n".join((self.task / n).read_text(encoding="utf-8") for n in names if n != skip)
        question += "".join(f"\nrules framework {r}: lock {'d' * 12} -> master {'d' * 40}, no change" for r in (FW.code.repo, FW.docs.repo))
        (Path(self.tmp.name) / "question.md").write_text(question, encoding="utf-8")
        swarms.main(["publish", "approve", str(self.task), "--question", str(Path(self.tmp.name) / "question.md"),
                     "--answer", "Approve and post now"])

    def post(self, fake):
        import contextlib
        import io
        swarms.gh = fake
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = swarms.publish_post(FW, self.task, swarms.load_manifest(self.task, FW)[0], label_wait=0)
        return code, out.getvalue()

    def test_posts_in_order_fills_links_relabels_and_records(self):
        fake = FakeGh()
        code, out = self.post(fake)
        self.assertEqual(code, 0, out)
        creates = [c for c in fake.calls if c[:2] == ("pr", "create")]
        self.assertEqual([c[c.index("--repo") + 1] for c in creates], [FW.code.repo, FW.docs.repo])
        self.assertIn("[DOCS][X.arun][Document it (tracks swarms #101)]", creates[1])
        # The framework body named the docs PR, which didn't exist yet, so it gets one edit with the link.
        # That edit changes the wording, which re-runs the labeler, so no relabel edit follows.
        framework = "https://github.com/kyegomez/swarms/pull/101"
        edits = [c for c in fake.calls if c[:2] == ("pr", "edit")]
        self.assertEqual([c[2] for c in edits], [framework])
        self.assertIn("LINKED framework", out)
        self.assertIn("LABEL [framework] not set: no permission to label kyegomez/swarms", out)
        self.assertNotIn("LABEL [docs] not set", out)
        self.assertIn("LABEL [framework] ai-generated present", out)
        self.assertTrue(out.rstrip().endswith(f"DISCORD\n[FEAT][X.arun][Add an awaitable entry point]\n{framework}"))
        rows = swarms.read_ledger(swarms.ledger_path())
        self.assertEqual((rows[0]["pr"], rows[0]["source"], rows[0]["est_lines"]), ("kyegomez/swarms#101", "issue #1", "40"))

    def test_relabel_edit_runs_once_when_the_label_is_missing(self):
        self.manifest["prs"] = self.manifest["prs"][:1]
        (self.task / "pr_body.md").write_text("Closes #1.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest), encoding="utf-8")
        fake = FakeGh()
        code, out = self.post(fake)
        self.assertEqual(code, 0, out)
        self.assertEqual(len([c for c in fake.calls if c[:2] == ("pr", "edit")]), 1)
        self.assertIn("LABEL [framework] ai-generated present after the wording edit", out)

    def test_label_still_missing_is_reported(self):
        self.manifest["prs"] = self.manifest["prs"][:1]
        (self.task / "pr_body.md").write_text("Closes #1.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest), encoding="utf-8")
        code, out = self.post(FakeGh(labeled_after_edit=False))
        self.assertEqual(code, 0, out)
        self.assertIn("still missing after the wording edit", out)

    def test_security_pr_never_gets_the_public_channel(self):
        self.manifest["security"] = True
        (self.task / "publish.json").write_text(__import__("json").dumps(self.manifest), encoding="utf-8")
        code, out = self.post(FakeGh())
        self.assertEqual(code, 0)
        self.assertIn("DISCORD #management or product channel only", out)

    def test_partial_create_still_records_the_ledger_row(self):
        code, out = self.post(FakeGh(fail_create=FW.docs.repo))
        self.assertEqual(code, 3, out)
        self.assertIn("RESULT PARTIAL: [docs] gh pr create failed", out)
        self.assertIn("not posted: docs", out)
        self.assertEqual(swarms.read_ledger(swarms.ledger_path())[0]["pr"], "kyegomez/swarms#101")

    def test_failed_link_fill_is_partial_and_names_the_fix(self):
        code, out = self.post(FakeGh(fail_edits=99))
        self.assertEqual(code, 3, out)
        saved = self.task / "framework.linked.md"
        self.assertIn(f"RESULT PARTIAL: posted", out)
        self.assertIn(f"gh pr edit https://github.com/kyegomez/swarms/pull/101 --body-file {saved}", out)
        self.assertIn("Docs: https://github.com/The-Swarm-Corporation/swarms-framework-docs/pull/102",
                      saved.read_text(encoding="utf-8"))
        self.assertEqual(swarms.read_ledger(swarms.ledger_path())[0]["pr"], "kyegomez/swarms#101")

    def test_a_relabel_edit_that_lands_finishes_a_failed_link_fill(self):
        fake = FakeGh(fail_edits=1)  # the link fill fails; the relabel edit, with links filled, lands
        code, out = self.post(fake)
        self.assertEqual(code, 0, out)
        self.assertIn("LINKED framework the wording edit filled the links", out)
        self.assertIn("RESULT posted", out)

    def checks(self, on=None, files=(), diff="", commits=None):
        fake = FakeGh()
        shas = {"feat/x-arun": "a" * 40, "docs/x-arun": "b" * 40}

        def answer(*args, json_out=True, **kwargs):
            args = tuple(map(str, args))
            if args[0] == "api" and "/commits/" in args[-1]:  # upstream heads, as the approval recorded them
                return "d" * 40 + "\n"
            if args[0] == "api" and "/git/ref/heads/" in args[1]:
                return shas[args[1].split("/git/ref/heads/")[1]] + "\n"
            if args[0] == "api" and "/compare/" in args[1] and not json_out:
                return diff
            if args[0] == "api" and "/compare/" in args[1]:
                return {"ahead_by": 1, "behind_by": 0, "commits": commits or COMMITS, "files": list(files),
                        "merge_base_commit": {"sha": "c" * 40}}
            if args[:2] == ("pr", "list"):
                return []
            if args[0] == "api" and "/issues/" in args[1]:
                return {"state": "open"}
            return fake(*args, json_out=json_out, **kwargs)

        swarms.gh = answer
        return swarms.publish_checks(FW, self.task, swarms.load_manifest(self.task, FW)[0], on)

    def test_migration_skips_missing_manifest_and_marks_valid_task(self):
        import contextlib
        import io

        self.approve()
        item = self.task / "item.json"
        item.unlink()
        root = self.task.parent
        (root / "approved.sha256").touch()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            swarms.main(["council", "migrate", str(root)])
        self.assertIn(f"Skipped {root}, missing publish.json", out.getvalue())
        self.assertFalse((root / "item.json").exists())
        self.assertTrue(json.loads(item.read_text())["legacy"])

    def test_recorded_issue_and_migration(self):
        self.approve()
        item = self.task / "item.json"
        item.unlink()
        self.assertTrue(any("item.json" in line for line in self.checks()))
        swarms.main(["council", "migrate", str(self.task)])
        self.assertFalse([line for line in self.checks() if line.startswith("FAIL")])
        self.manifest["prs"][0]["head"] = "Kpeguero16:other"
        (self.task / "publish.json").write_text(json.dumps(self.manifest))
        with self.assertRaisesRegex(SystemExit, "legacy"):
            self.approve()

    def test_legacy_pr_thread_never_opens_a_companion(self):
        self.approve()
        (self.task / "item.json").unlink()
        swarms.gh = lambda *args, **kwargs: {"state": "OPEN", "author": {"login": "Kpeguero16"}}
        swarms.main(["council", "legacy", str(self.task), "42", "--target", "framework"])
        self.checks()
        with mock.patch.object(swarms, "gh", wraps=swarms.gh) as fake:
            self.assertEqual(swarms.main(["publish", "post", str(self.task), "--target", "framework"]), 1)
            self.assertFalse(any(c.args[:2] == ("pr", "create") for c in fake.call_args_list))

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
        self.assertEqual(swarms.main(["publish", "post", str(self.task)]), 1)

    def test_checks_pass_on_approved_text(self):
        self.approve()
        lines = self.checks()
        self.assertFalse([line for line in lines if line.startswith("FAIL")], lines)
        fails = [line for line in self.checks(files=[{"filename": "swarms/tools/x.py"}]) if line.startswith("FAIL")]
        self.assertTrue(any("must start with 'Labels: enhancement, tools, ai-generated'" in f for f in fails), fails)

    def test_checks_catch_a_refused_model_in_a_commit_and_in_a_body(self):
        self.approve()
        sonnet = {**COMMITS[0], "commit": {"message": COMMITS[0]["commit"]["message"].replace("Opus", "Sonnet")}}
        with mock.patch.dict(globals(), COMMITS=[sonnet]):  # as #4261: the body says only Opus
            fails = [line for line in self.checks() if line.startswith("FAIL")]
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
        fails = [line for line in self.checks() if line.startswith("FAIL")]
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
            swarms.main([*approve, "--target", "api"])
        self.assertIn("is for the framework target, but --target says api", str(stop.exception))
        api = Path(self.tmp.name) / "api"
        subprocess.run(["git", "init", "-q", str(api)], check=True)
        subprocess.run(["git", "-C", str(api), "remote", "add", "upstream",
                        "https://github.com/The-Swarm-Corporation/Swarms-API.git"], check=True)
        with mock.patch.object(swarms.Path, "cwd", return_value=api), self.assertRaises(SystemExit) as stop:
            swarms.main(approve)  # run from an API worktree, publish.json's framework still wins
        self.assertIn("swarms.py rules --target framework", str(stop.exception))

    def test_approval_needs_khalils_answer_to_a_question_that_shows_the_exact_text(self):
        with self.assertRaises(SystemExit) as stop:  # the question left out the docs body
            self.approve(skip="docs_body.md")
        self.assertIn("docs_body.md", str(stop.exception))
        self.manifest["approved_by"] = "khalil"  # a folder approved before the gate question was recorded
        (self.task / "publish.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        files = swarms.approved_files(swarms.load_manifest(self.task, FW)[0])
        (self.task / "approved.sha256").write_text("".join(f"{swarms.sha256(self.task / f)}  {f}\n" for f in files), encoding="utf-8")
        fails = [line for line in self.checks() if line.startswith("FAIL")]
        self.assertTrue(any("no record of Khalil's answer at the text gate" in f for f in fails), fails)
        self.approve()
        self.assertEqual(swarms.load_manifest(self.task, FW)[0]["approval"]["answer"], "Approve and post now")
        (self.task / "text-gate.md").write_text("Sol: APPROVE", encoding="utf-8")
        fails = [line for line in self.checks() if line.startswith("FAIL")]
        self.assertTrue(any("approved text changed or missing: text-gate.md" in f for f in fails), fails)

    def test_an_approval_survives_other_line_endings_but_not_an_edit(self):
        self.approve()
        files = swarms.approved_files(swarms.load_manifest(self.task, FW)[0])
        lf = {f: (self.task / f).read_bytes().replace(b"\r\n", b"\n") for f in files}
        ends = {"LF": lf, "CRLF": {f: raw.replace(b"\n", b"\r\n") for f, raw in lf.items()}}
        changed = lambda: swarms.approval_changes(self.task, swarms.load_manifest(self.task, FW)[0])
        written = (self.task / "approved.sha256").read_text(encoding="utf-8")
        approvals = {"new": written}  # and the raw-byte hashes each machine saved before
        for name, side in ends.items():
            approvals[name] = "".join(f"{hashlib.sha256(raw).hexdigest()}  {f}\n" for f, raw in side.items())
        for saved, hashes in approvals.items():
            (self.task / "approved.sha256").write_text(hashes, encoding="utf-8")
            for here, side in ends.items():
                with self.subTest(saved=saved, here=here):
                    for f, raw in side.items():
                        (self.task / f).write_bytes(raw)
                    self.assertEqual(changed(), [])
                    for edit in (b" ", b"\n", b"\r\n"):  # a trailing space or an added blank line is a real edit
                        (self.task / "pr_body.md").write_bytes(side["pr_body.md"] + edit)
                        self.assertEqual(changed(), ["pr_body.md"])
        mixed = b"One.\r\nTwo.\n"  # a raw-byte approval of a file with both endings still holds where it was made
        (self.task / "pr_body.md").write_bytes(mixed)
        (self.task / "approved.sha256").write_text(
            approvals["LF"].replace(hashlib.sha256(lf["pr_body.md"]).hexdigest(), hashlib.sha256(mixed).hexdigest()),
            encoding="utf-8")
        self.assertEqual(changed(), [])

    def test_checks_fail_a_pr_that_adds_a_copy(self):
        self.approve()
        diff = "diff --git a/swarms/a.py b/swarms/a.py\n@@ -0,0 +1 @@\n+def _helper():\n"
        grep = "upstream/master:swarms/b.py:def _helper():"
        with mock.patch.object(swarms, "git", lambda *args, **kwargs: grep if args[1] == "grep" else ""), \
                mock.patch.object(swarms, "upstream_remote", lambda clone, repo: "upstream"):
            fails = [line for line in self.checks(diff=diff) if line.startswith("FAIL")]
        self.assertTrue(any("_helper is added in swarms/a.py, and the base already defines it in swarms/b.py" in f for f in fails), fails)

    def test_code_written_before_the_council_approved_fails(self):
        self.approve()
        old = swarms.council.load(self.task)  # from before approved_at existed
        new = dict(old, approved_at="2026-12-23T20:12:00+00:00")
        for item, date, status in ((new, "2026-12-23T20:04:00Z", "FAIL"), (new, "2026-12-23T20:12:00Z", "PASS"),
                                   (new, "2026-12-23T20:30:00Z", "PASS"), (old, "2026-12-23T20:04:00Z", None)):
            with self.subTest(date=date, status=status):
                swarms.council.write(self.task, item)
                commit = dict(COMMITS[0], commit=dict(COMMITS[0]["commit"], author={"date": date}))
                lines = self.checks(commits=[commit])
                found = [line for line in lines if "the council approved the spec" in line]
                self.assertEqual([line.split()[0] for line in found], [status] * 2 if status else [], found)
                self.assertEqual(any(line.startswith("FAIL") for line in lines), status == "FAIL", lines)

    def test_checks_fail_without_approval(self):
        fails = [line for line in self.checks() if line.startswith("FAIL")]
        self.assertTrue(any("no approved.sha256" in f for f in fails), fails)

    def test_every_pr_needs_an_open_issue_that_the_docs_pr_names(self):
        swarms.gh = lambda *args, **kwargs: {"state": "closed"}
        (self.task / "pr_body.md").write_text("Fixes the bug, as `Closes #1` would say.\n", encoding="utf-8")
        (self.task / "docs_body.md").write_text("Tracks {{framework.url}}.\n", encoding="utf-8")
        self.assertEqual(swarms.issue_checks(FW, self.task, self.manifest), [
            "FAIL [framework] pr_body.md closes no issue: write Closes #N, or Part of #N for one PR of a split",
            "FAIL #1 is not an open issue", "FAIL [docs] docs_body.md doesn't name kyegomez/swarms#1"])
        (self.task / "pr_body.md").write_text("Closes #2.\n", encoding="utf-8")
        self.assertEqual(swarms.issue_checks(FW, self.task, self.manifest), ["FAIL the Swarms bodies close different issues: #1, #2"])
        self.assertEqual(swarms.issue_checks(FW, self.task, {**self.manifest, "security": True}), [])

    def test_issue_open_checks_the_draft_and_skips_one_already_open(self):
        calls, mine = [], []
        swarms.gh = lambda *args, **kwargs: calls.append(args) or (mine if args[1] == "list" else "https://x/issues/7\n")
        draft = self.task / "1-x.issue.md"
        draft.write_text("# [BUG][X.run][Drops img]\n\nSee <the input>.\n", encoding="utf-8")
        from _load import approved_item
        approved_item(self.task, mode="new", draft=draft)
        self.assertEqual(swarms.main(["open-issue", str(draft)]), 1)
        draft.write_text("# [BUG][X.run][Drops img]\n\nIt needs a 🤖 Generated with line.\n", encoding="utf-8")
        approved_item(self.task, mode="new", draft=draft)
        self.assertEqual(swarms.main(["open-issue", str(draft)]), 1)
        self.assertEqual(calls, [])
        draft.write_text("# [BUG][X.run][Drops img]\n\nIt drops img.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        approved_item(self.task, mode="new", draft=draft)
        self.assertEqual(swarms.main(["open-issue", str(draft)]), 0)
        self.assertEqual(calls[-1][:6], ("issue", "create", "--repo", FW.code.repo, "--title", "[BUG][X.run][Drops img]"))
        approved_item(self.task, mode="new", draft=draft)
        mine.append({"title": "[BUG][X.run][Drops img]", "url": "x/issues/7",
                     "body": draft.read_text(encoding="utf-8").partition("\n")[2].strip()})
        swarms.main(["open-issue", str(draft)])
        self.assertEqual([c[1] for c in calls], ["list", "create", "list"])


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
        prs = [{"number": 1, "title": "[DOCS][a][Say it]", "author": {"login": "y"}, "mergedAt": "2026-11-13T12:00:00Z", "files": []},
               {"number": 2, "title": "[FIX][A.run][Fix it]", "author": {"login": "x"}, "mergedAt": "2026-11-14T12:00:00Z",
                "files": [{"path": "swarms/a.py"}, {"path": "tests/test_a.py"}]}]
        out = io.StringIO()
        with mock.patch.object(swarms, "gh", lambda *args, **kwargs: prs), contextlib.redirect_stdout(out):
            swarms.main(["merged", "--type", "fix"])
        self.assertEqual(out.getvalue().splitlines()[1:], ["#2 2026-11-14 x [FIX][A.run][Fix it]", "  swarms/a.py"])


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
        calls = []

        def fake_git(path, *args, check=True):
            calls.append((Path(path), args))
            return {"merge-base": "b" * 40, "rev-parse": "c" * 40}.get(args[0], "")

        with tempfile.TemporaryDirectory() as tmp:
            clone, run = Path(tmp) / "clone", Path(tmp) / "run"
            run.mkdir()
            (run / "swarms-12.json").write_text('{"baseRefName": "master", "headRefOid": "' + "a" * 40 + '"}',
                                                encoding="utf-8")
            os.environ["SWARMS_REPO"] = str(clone)
            try:
                with mock.patch.object(swarms, "git", fake_git), \
                        mock.patch.object(swarms, "upstream_remote", lambda c, r: "upstream"):
                    made = swarms.checkout(run, [(FW.code.repo, "pr:12"), (FW.code.repo, "master")])
            finally:
                del os.environ["SWARMS_REPO"]
        in_clone = {args[0] for path, args in calls if path == clone}
        self.assertEqual(in_clone, {"fetch", "worktree"})
        self.assertEqual([m["head_sha"] for m in made], ["a" * 40, "c" * 40])
        self.assertEqual(made[0]["base_sha"], "b" * 40)

    def test_snapshot_replaces_an_old_one_and_clones_with_long_paths_on(self):
        """On Windows git's pack files are read-only, and a fresh clone doesn't inherit the main clone's core.longpaths."""
        done = mock.Mock(returncode=0, stdout="abc1234\n", stderr="")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(swarms.subprocess, "run", return_value=done) as run:
            pack = Path(tmp) / "snap" / "old.pack"
            pack.parent.mkdir()
            (pack.parent / ".swarms-snapshot").write_text("", encoding="utf-8")
            pack.write_text("x", encoding="utf-8")
            pack.chmod(0o444)
            swarms.main(["snapshot", "--dest", str(pack.parent)])
            self.assertFalse(pack.exists())
        clones = [c.args[0] for c in run.call_args_list if "clone" in c.args[0]]
        self.assertEqual([("core.longpaths=true" in c) for c in clones], [True, True])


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
