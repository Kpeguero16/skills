"""The status, ledger and doctor commands cover every target. Offline: gh is faked."""
from __future__ import annotations

import datetime as dt
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("swarms_cli_api", ROOT / "skills/swarms-tools/scripts/swarms.py")
swarms = importlib.util.module_from_spec(spec)
sys.modules["swarms_cli_api"] = swarms
spec.loader.exec_module(swarms)

API = "The-Swarm-Corporation/Swarms-API"
NOW = swarms.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


class ApiStatus(unittest.TestCase):
    def test_ci_and_the_missing_ai_label_count_for_nothing_on_an_api_pr(self):
        rollup = [{"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "STARTUP_FAILURE"},
                  {"__typename": "CheckRun", "name": "lint", "status": "QUEUED", "conclusion": ""}]

        def fake(*args, **kwargs):
            if args[:2] == ("pr", "view"):
                return {"number": 7, "body": "", "baseRefName": "main", "headRefOid": "a" * 40, "createdAt": NOW,
                        "updatedAt": NOW, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "",
                        "isDraft": False, "labels": [{"name": "bug"}], "comments": [], "reviews": [], "commits": [],
                        "statusCheckRollup": rollup, "deletions": 0}
            if args[:2] == ("api", "--paginate"):
                return []
            if args[0] == "api" and "/compare/" in args[1]:
                return {"behind_by": 0, "files": []}
            raise AssertionError(f"unexpected gh call {args}")

        with mock.patch.object(swarms, "gh", fake):
            facts = swarms.pr_facts(f"https://github.com/{API}/pull/7")
        self.assertEqual((facts["target"], facts["hint"], facts["signals"], facts["ready"]), ("api", "wait", [], True))


class ApiLedger(unittest.TestCase):
    def test_sync_records_api_merges_closes_and_kyes_reason(self):
        def pr(n, state, merged=None, closed=None):
            return {"number": n, "title": f"[BUGF][a][Fix {n}]", "state": state, "createdAt": "2026-12-01T10:00:00Z",
                    "mergedAt": merged, "closedAt": closed, "additions": 2, "deletions": 1, "reviewDecision": "", "body": ""}

        def fake(*args, **kwargs):
            if args[:2] == ("pr", "view"):
                return {"comments": [{"author": {"login": "kyegomez"}, "createdAt": NOW, "body": "billing does this"}]}
            if "--author" in args and API in args:
                return [pr(1, "MERGED", merged="2026-12-01T12:00:00Z"), pr(2, "CLOSED", closed="2026-12-02T12:00:00Z")]
            return []

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(swarms, "gh", fake):
            path = Path(tmp) / "outcomes.tsv"
            swarms.write_ledger(path, [{"listed": "2026-12-01", "item": "x", "pr": "kyegomez/swarms#5", "state": "open"}])
            swarms.ledger_sync(path, None)
            rows = {r["pr"]: r for r in swarms.read_ledger(path)}
        self.assertEqual([(rows[f"{API}#{n}"]["state"], rows[f"{API}#{n}"]["hours"], rows[f"{API}#{n}"]["reason"])
                          for n in (1, 2)], [("merged", "2.0", ""), ("closed", "", "billing does this")])


class Mix(unittest.TestCase):
    def test_status_reports_the_7_day_share_of_code_prs_per_target_without_docs_prs(self):
        repos = ["kyegomez/swarms"] * 3 + [API, "The-Swarm-Corporation/swarms-framework-docs",
                                           "The-Swarm-Corporation/swarms-api-docs", "Kpeguero16/skills"]
        week = (dt.date.today() - dt.timedelta(days=7)).isoformat()

        def fake(*args, **kwargs):
            if f"--created=>={week}" in args:
                return [{"url": f"u{i}", "repository": {"nameWithOwner": r}} for i, r in enumerate(repos)]
            return []

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(swarms, "gh", fake), redirect_stdout(out):
            swarms.main(["status", "--out", str(Path(tmp) / "s.json"), "--target", "framework"])
        self.assertIn("Code PRs opened in the last 7 days: api 1 (25%), framework 3 (75%)", out.getvalue())
        rows = [{"listed": dt.date.today().isoformat(), "pr": f"{r}#{i}", "state": "open"} for i, r in enumerate(repos)]
        self.assertIn("Code PRs opened: api 1 (25%), framework 3 (75%)", swarms.ledger_stats(rows, 7, None))


class Doctor(unittest.TestCase):
    def test_doctor_checks_every_targets_clones(self):
        fake = lambda *args, **kwargs: {"resources": {"core": {"remaining": 999}, "graphql": {"remaining": 999}}} \
            if args[:2] == ("api", "rate_limit") else swarms.USER
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "docs/.git").mkdir(parents=True)  # the API docs clone's only remote is origin, at the org
            (t / "docs/.git/config").write_text('[remote "origin"]\n\turl = https://github.com/The-Swarm-Corporation/swarms-api-docs.git\n')
            env = {"SWARMS_TASKS": tmp, "SWARMS_REPO": str(t / "no"), "SWARMS_DOCS_REPO": str(t / "no"),
                   "SWARMS_API_REPO": str(t / "no"), "SWARMS_API_DOCS_REPO": str(t / "docs")}
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(swarms, "gh", fake), \
                    mock.patch.object(swarms, "SKILLS_DIR", t / "skills"), redirect_stdout(out):
                swarms.main(["doctor", "--target", "framework"])
        lines = out.getvalue().splitlines()
        self.assertIn(f"FAIL {API}: no clone at {t / 'no'} (set SWARMS_API_REPO)", lines)
        self.assertIn(f"PASS The-Swarm-Corporation/swarms-api-docs: clone {t / 'docs'}, remotes "
                      "origin=https://github.com/The-Swarm-Corporation/swarms-api-docs.git", lines)

    def test_doctor_passes_a_missing_docs_clone_that_the_target_never_uses(self):
        fake = lambda *args, **kwargs: {"resources": {"core": {"remaining": 999}, "graphql": {"remaining": 999}}} \
            if args[:2] == ("api", "rate_limit") else swarms.USER
        with tempfile.TemporaryDirectory() as tmp:
            no = str(Path(tmp) / "no")
            env = {"SWARMS_TASKS": tmp, "SWARMS_REPO": no, "SWARMS_DOCS_REPO": no, "SWARMS_API_REPO": no,
                   "SWARMS_API_DOCS_REPO": no}
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(swarms, "gh", fake), \
                    mock.patch.object(swarms, "SKILLS_DIR", Path(tmp) / "skills"), redirect_stdout(out):
                swarms.main(["doctor", "--target", "framework"])
        lines = out.getvalue().splitlines()
        self.assertIn(f"FAIL The-Swarm-Corporation/swarms-framework-docs: no clone at {no} (set SWARMS_DOCS_REPO)", lines)
        self.assertIn("PASS The-Swarm-Corporation/swarms-api-docs: no clone, and the api target needs none "
                      "(its docs changes go through gh)", lines)
