"""The status, ledger and doctor commands cover every target. Offline: gh is faked."""
from __future__ import annotations

import datetime as dt
import subprocess
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from _load import swarms

API = "The-Swarm-Corporation/Swarms-API"
NOW = swarms.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


class ApiStatus(unittest.TestCase):
    def test_ci_and_the_missing_ai_label_count_for_nothing_on_an_api_pr(self):
        rollup = [{"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "STARTUP_FAILURE"},
                  {"__typename": "CheckRun", "name": "lint", "status": "QUEUED", "conclusion": ""}]

        def fake(*args, **kwargs):
            if args[:2] == ("pr", "view"):
                return {"number": 7, "body": "## Docs\nDocs: checked, no update needed\n", "baseRefName": "main", "headRefOid": "a" * 40, "createdAt": NOW,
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
        self.assertEqual((facts["target"], facts["hint"], facts["signals"], facts["ready"]),
                         ("api", "wait", ["Docs: checked, no update needed"], True))

    def test_status_asks_again_when_mergeability_is_unknown(self):
        urls = [f"https://github.com/{API}/pull/{n}" for n in (7, 8)]
        asked = []

        def facts(url):
            asked.append(url)
            settled = url == urls[0] and asked.count(url) == 2
            return {"url": url, "repo": API, "number": int(url[-1]), "mergeable": "CONFLICTING" if settled else "UNKNOWN",
                    "hint": "rebase" if settled else "wait"}

        def search(*filters, **kwargs):
            return [{"url": u} for u in urls] if filters == ("--author=@me", "--state=open") else []

        with mock.patch.object(swarms, "search_prs", search), mock.patch.object(swarms, "pr_facts", facts):
            data = swarms.collect_status()
        self.assertEqual([(p["number"], p["hint"], p["whose"]) for p in data["prs"]], [(7, "rebase", "mine"), (8, "wait", "mine")])
        self.assertEqual(data["errors"], [f"GitHub hasn't worked out whether these conflict: {API}#8"])

    def test_a_docs_line_is_a_signal_and_a_docs_pr_follows_its_api_pr(self):
        docs = "The-Swarm-Corporation/swarms-api-docs"
        state = body = None
        title, labels, code_title = "", [], "[BUGF][a][Fix it]"

        def fake(*args, **kwargs):
            if args[:3] == ("pr", "view", "7"):
                return {"state": state, "title": code_title, "labels": []}
            if args[:3] == ("pr", "view", "6"):  # an older attempt, closed
                return {"state": "CLOSED"}
            if args[:2] == ("pr", "view"):
                return {"number": 9, "title": title, "body": body, "baseRefName": "main", "headRefOid": "a" * 40,
                        "createdAt": NOW, "updatedAt": NOW, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                        "reviewDecision": "", "isDraft": False, "labels": labels, "comments": [], "reviews": [], "commits": [],
                        "statusCheckRollup": [], "deletions": 0}
            if args[:2] == ("api", "--paginate"):
                return []
            if args[0] == "api" and "/compare/" in args[1]:
                return {"behind_by": 0, "files": []}
            raise AssertionError(f"unexpected gh call {args}")

        def facts(repo):
            with mock.patch.object(swarms, "gh", fake):
                return swarms.pr_facts(f"https://github.com/{repo}/pull/9")

        body = f"Closes #1\n\nDocs: https://github.com/{docs}/pull/20\n"
        self.assertEqual(facts(API)["signals"], [f"Docs: https://github.com/{docs}/pull/20"])
        body = "No docs line here.\n"
        self.assertEqual(facts(API)["signals"], ["no Docs: line, which the target's rule asks of every PR"])
        # a security fix, by its title or its label, gets no docs PR, and its line says so
        title, labels = "[SECURITY][a][Fix it]", []
        body = "Closes #1\n\nDocs: checked, no update needed\n"
        self.assertEqual(facts(API)["signals"], ["security fix, which gets no docs PR, but its Docs: line says "
                                                 "'checked, no update needed' instead of 'none, no docs for security fixes'"])
        title, labels, body = "[BUGF][a][Fix it]", [{"name": "security"}], "No docs line here.\n"
        self.assertIn("says nothing instead of", facts(API)["signals"][0])
        body = "Docs: none, no docs for security fixes\n"
        self.assertEqual(facts(API)["signals"], ["Docs: none, no docs for security fixes"])
        title, labels, code_title = "", [], "[BUGF][a][Fix it]"
        self.assertEqual(facts(API)["signals"], ["Docs: none, no docs for security fixes, but neither its title nor "
                                                 "its labels mark it a security fix"])
        body = f"Docs for {API}#7. Merge after it.\n"
        for state, hint, ready in (("OPEN", "wait", False), ("MERGED", "wait", True), ("CLOSED", "close", False)):
            got = facts(docs)
            self.assertEqual((got["hint"], got["ready"]), (hint, ready), state)
        self.assertEqual(got["signals"], [f"closed without merging: {API}#7"])
        # a body that also names an older closed PR still waits on the open one it documents
        body = f"Docs for {API}#7. Merge after it. Replaces {API}#6.\n"
        state = "OPEN"
        self.assertEqual(facts(docs)["hint"], "wait")
        code_title = "[SECURITY][a][Fix it]"  # a docs PR for a security fix is closed, whatever its state
        got = facts(docs)
        self.assertEqual((got["hint"], got["signals"]), ("close", [f"documents a security fix, which gets no docs PR: {API}#7"]))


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
            subprocess.run(["git", "init", "-q", str(t / "docs")], check=True)  # the API docs clone's only remote is
            subprocess.run(["git", "-C", str(t / "docs"), "remote", "add", "origin",  # origin, at the org
                            "https://github.com/The-Swarm-Corporation/swarms-api-docs.git"], check=True)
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

    def test_doctor_fails_a_missing_docs_clone_of_every_target(self):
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
        self.assertIn(f"FAIL The-Swarm-Corporation/swarms-api-docs: no clone at {no} (set SWARMS_API_DOCS_REPO)", lines)
