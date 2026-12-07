"""Picks reserves lead slots by the mix and lists Kye's issues on every code repo. Offline: gh is faked."""
from __future__ import annotations

import importlib.util
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("swarms_cli_mix", ROOT / "skills/swarms-tools/scripts/swarms.py")
swarms = importlib.util.module_from_spec(spec)
sys.modules["swarms_cli_mix"] = swarms
spec.loader.exec_module(swarms)


class Slots(unittest.TestCase):
    def test_reserves_4_in_10_for_the_api_and_backfills_a_shortfall(self):
        self.assertEqual(swarms.lead_slots({"api": 9, "framework": 9})[0], {"api": 4, "framework": 6})
        self.assertEqual(swarms.lead_slots({"api": 1, "framework": 12}),
                         ({"api": 1, "framework": 9}, ["api had 1 real lead for its 4 slots.", "framework leads fill the 3 left over."]))
        self.assertEqual(swarms.lead_slots({"api": 2, "framework": 3}),
                         ({"api": 2, "framework": 3}, ["api had 2 real leads for its 4 slots.",
                                                      "framework had 3 real leads for its 6 slots.",
                                                      "The shortlist has 5 items, not 10."]))
        self.assertEqual(swarms.lead_slots({"api": 0, "framework": 9}, 3)[1][0], "api had 0 real leads for its 1 slot.")


API = "The-Swarm-Corporation/Swarms-API"


def issue(n, assignees=(), at="2026-12-06T15:00:00Z"):
    return {"number": n, "title": f"[BUGF][x][{n}]", "url": f"u/{n}", "createdAt": at, "closedAt": None,
            "labels": [], "assignees": [{"login": a} for a in assignees]}


class KyeIssues(unittest.TestCase):
    def test_lists_kyes_open_unassigned_issues_on_the_api_with_the_prs_naming_them(self):
        calls = []

        def fake(*args, **kwargs):
            calls.append(args)
            if args[0] == "issue":
                return [issue(1), issue(2, ["someone"]), issue(3)]
            return [{"number": 50, "title": "[BUGF][x][y]", "body": "Closes #3", "author": {"login": "out"},
                     "createdAt": "2026-12-06T16:00:00Z", "additions": 4, "deletions": 1}]

        with mock.patch.object(swarms, "gh", fake):
            found = swarms.open_kye_issues(swarms.PROFILES["api"])
        self.assertEqual([(i["number"], [p["number"] for p in i["prs"]]) for i in found], [(3, [50]), (1, [])])
        self.assertTrue(all(API in c and "kyegomez" in c for c in calls if c[0] == "issue"))

    def test_the_watch_lists_new_issues_on_both_code_repos(self):
        def fake(*args, **kwargs):
            repo = args[args.index("--repo") + 1]
            if args[0] == "issue":
                return [issue(7 if repo == API else 8, at="2026-12-06T18:00:00Z")]
            return []

        out = io.StringIO()
        with mock.patch.object(swarms, "gh", fake), redirect_stdout(out):
            swarms.main(["kye-issues", "--now", "2026-12-06T20:00:00Z"])
        self.assertIn("# 2 of Kye's issues", out.getvalue())
        self.assertIn(f"{API}#7 2.0 h old", out.getvalue())
        self.assertIn("kyegomez/swarms#8 2.0 h old", out.getvalue())
