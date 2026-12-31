"""The status, ledger and doctor commands cover every target. Offline: the status reads a github.Memory, and gh
is faked for the ledger and doctor, which haven't moved to one."""
from __future__ import annotations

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
github = swarms.github
NOW = swarms.now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def record(number=7, **fields):
    """A PR as view() gives it: mergeable, clean, opened just now, with no activity."""
    return {"number": number, "title": "", "body": "", "baseRefName": "main", "headRefOid": "a" * 40, "createdAt": NOW,
            "updatedAt": NOW, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "",
            "isDraft": False, "labels": [], "comments": [], "reviews": [], "commits": [], "statusCheckRollup": [],
            "deletions": 0, **fields}


def hub_with(repo, seen, **state):
    """GitHub holding one PR's record, with its head level with its base."""
    level = {(repo, "main", "a" * 40): github.Comparison()}
    return github.Memory(views={(repo, seen["number"]): seen}, comparisons=level, **state)


def searches(mine=(), theirs=(), merged=(), week=()):
    """What the four searches of a status run find."""
    return {github.query(author="@me", state="open"): list(mine), github.query(owner=swarms.USER, state="open"): list(theirs),
            github.query(author="@me", merged=...): list(merged), github.query(author="@me", created=...): list(week)}


class ApiStatus(unittest.TestCase):
    def test_ci_and_the_missing_ai_label_count_for_nothing_on_an_api_pr(self):
        rollup = [{"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "STARTUP_FAILURE"},
                  {"__typename": "CheckRun", "name": "lint", "status": "QUEUED", "conclusion": ""}]
        seen = record(body="## Docs\nDocs: checked, no update needed\n", labels=[{"name": "bug"}], statusCheckRollup=rollup)
        facts = swarms.pr_facts(hub_with(API, seen), f"https://github.com/{API}/pull/7")
        self.assertEqual((facts["target"], facts["hint"], facts["signals"], facts["ready"]),
                         ("api", "wait", ["Docs: checked, no update needed"], True))

    def test_status_asks_again_when_mergeability_is_unknown(self):
        urls = [f"https://github.com/{API}/pull/{n}" for n in (7, 8)]
        unknown = lambda n: record(n, url=urls[n - 7], mergeable="UNKNOWN", body="Docs: checked, no update needed\n")
        hub = github.Memory(
            searches=searches(mine=[github.PR(repo=API, number=n, url=u) for n, u in zip((7, 8), urls)]),
            comparisons={(API, "main", "a" * 40): github.Comparison()},
            # GitHub has worked out #7 by the second time it is asked, and never works out #8
            views={(API, 7): github.InTurn(unknown(7), {**unknown(7), "mergeable": "CONFLICTING"}), (API, 8): unknown(8)})
        data = swarms.collect_status(hub)
        self.assertEqual([(p["number"], p["hint"], p["whose"]) for p in data["prs"]], [(7, "rebase", "mine"), (8, "wait", "mine")])
        self.assertEqual(data["errors"], [f"GitHub hasn't worked out whether these conflict: {API}#8"])

    def test_a_status_run_lists_others_prs_on_my_repos_and_what_merged_and_reports_a_search_that_failed(self):
        mine = github.PR(repo=API, number=7, url=f"https://github.com/{API}/pull/7")
        theirs = github.PR(repo="Kpeguero16/skills", number=3, url="https://github.com/Kpeguero16/skills/pull/3")
        done = github.PR(repo=API, number=5, url=f"https://github.com/{API}/pull/5", title="[FIX][a][b]", state="MERGED")
        skills = record(3, url=theirs.url, title="A fix")
        hub = github.Memory(searches=searches(mine=[mine], theirs=[mine, theirs], merged=[done]),
                            views={(API, 7): record(7, url=mine.url), ("Kpeguero16/skills", 3): skills},
                            comparisons={(API, "main", "a" * 40): github.Comparison(),
                                         ("Kpeguero16/skills", "main", "a" * 40): github.Comparison()})
        data = swarms.collect_status(hub)
        self.assertEqual([(p["repo"], p["number"], p["whose"]) for p in data["prs"]],
                         [(API, 7, "mine"), ("Kpeguero16/skills", 3, "theirs")])  # mine isn't listed again as theirs
        self.assertEqual(data["merged_24h"], [{"pr": f"{API}#5", "title": "[FIX][a][b]", "url": done.url}])
        self.assertEqual((data["counts"], data["errors"]), ({"open": 2, "repos": 2}, []))
        hub.fail("view", mine.url, "HTTP 502")  # one PR that can't be read is an error line, and the rest are reported
        partly = swarms.collect_status(hub)
        self.assertEqual(([p["number"] for p in partly["prs"]], partly["errors"]), ([3], [f"{mine.url}: HTTP 502"]))
        hub.fail("search", None, "gh search prs --author=@me --state=open ...: HTTP 502")
        empty = swarms.collect_status(hub)
        self.assertEqual(empty, {"errors": ["listing your open PRs failed, so this report is empty: "
                                            "gh search prs --author=@me --state=open ...: HTTP 502"], "prs": []})

    def test_a_docs_line_is_a_signal_and_a_docs_pr_follows_its_api_pr(self):
        docs = "The-Swarm-Corporation/swarms-api-docs"

        def facts(repo, body, title="", labels=(), code=None):
            prs = [github.PR(repo=API, number=6, state="CLOSED")]  # an older attempt, closed
            prs += [github.PR(repo=API, number=7, state=code[0], title=code[1])] if code else []
            seen = record(9, title=title, body=body, labels=[{"name": name} for name in labels])
            return swarms.pr_facts(hub_with(repo, seen, prs=prs), f"https://github.com/{repo}/pull/9")

        self.assertEqual(facts(API, f"Closes #1\n\nDocs: https://github.com/{docs}/pull/20\n")["signals"],
                         [f"Docs: https://github.com/{docs}/pull/20"])
        self.assertEqual(facts(API, "No docs line here.\n")["signals"], ["no Docs: line, which the target's rule asks of every PR"])
        # a security fix, by its title or its label, gets no docs PR, and its line says so
        self.assertEqual(facts(API, "Closes #1\n\nDocs: checked, no update needed\n", title="[SECURITY][a][Fix it]")["signals"],
                         ["security fix, which gets no docs PR, but its Docs: line says "
                          "'checked, no update needed' instead of 'none, no docs for security fixes'"])
        self.assertIn("says nothing instead of",
                      facts(API, "No docs line here.\n", title="[BUGF][a][Fix it]", labels=["security"])["signals"][0])
        none = "Docs: none, no docs for security fixes\n"
        self.assertEqual(facts(API, none, title="[BUGF][a][Fix it]", labels=["security"])["signals"],
                         ["Docs: none, no docs for security fixes"])
        self.assertEqual(facts(API, none)["signals"], ["Docs: none, no docs for security fixes, but neither its title nor "
                                                       "its labels mark it a security fix"])
        body = f"Docs for {API}#7. Merge after it.\n"
        for state, hint, ready in (("OPEN", "wait", False), ("MERGED", "wait", True), ("CLOSED", "close", False)):
            got = facts(docs, body, code=(state, "[BUGF][a][Fix it]"))
            self.assertEqual((got["hint"], got["ready"]), (hint, ready), state)
        self.assertEqual(got["signals"], [f"closed without merging: {API}#7"])
        # a body that also names an older closed PR still waits on the open one it documents
        body = f"Docs for {API}#7. Merge after it. Replaces {API}#6.\n"
        self.assertEqual(facts(docs, body, code=("OPEN", "[BUGF][a][Fix it]"))["hint"], "wait")
        got = facts(docs, body, code=("OPEN", "[SECURITY][a][Fix it]"))  # a docs PR for a security fix is closed, whatever its state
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

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(swarms, "gh", fake), redirect_stdout(io.StringIO()):
            path = Path(tmp) / "outcomes.tsv"
            swarms.ledger.add_pick(swarms.TARGETS["framework"], "x", pr="kyegomez/swarms#5", listed="2026-12-01", file=path)
            self.assertEqual(swarms.main(["ledger", "sync", "--ledger", str(path)]), 0)
            rows = {r["pr"]: r for r in swarms.ledger.rows(path)}
        self.assertEqual([(rows[f"{API}#{n}"]["state"], rows[f"{API}#{n}"]["hours"], rows[f"{API}#{n}"]["reason"])
                          for n in (1, 2)], [("merged", "2.0", ""), ("closed", "", "billing does this")])


class Mix(unittest.TestCase):
    def test_status_reports_the_7_day_share_of_code_prs_per_target_without_docs_prs(self):
        repos = ["kyegomez/swarms"] * 3 + [API, "The-Swarm-Corporation/swarms-framework-docs",
                                           "The-Swarm-Corporation/swarms-api-docs", "Kpeguero16/skills"]
        hub = github.Memory(searches=searches(week=[github.PR(repo=r, number=i) for i, r in enumerate(repos)]))
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(out):
            swarms.main(["status", "--out", str(Path(tmp) / "s.json"), "--target", "framework"], hub=hub)
        self.assertIn("Code PRs opened in the last 7 days: api 1 (25%), framework 3 (75%)", out.getvalue())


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
