"""Picks reserves lead slots by the mix and lists Kye's issues on every code repo. GitHub is a github.Memory."""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stdout

from _load import swarms


class Slots(unittest.TestCase):
    def test_reserves_half_for_each_target_and_backfills_a_shortfall_either_way(self):
        self.assertEqual(swarms.lead_slots({"api": 9, "framework": 9})[0], {"api": 5, "framework": 5})
        self.assertEqual(swarms.lead_slots({"api": 1, "framework": 12}),
                         ({"api": 1, "framework": 9}, ["api had 1 real lead for its 5 slots.", "framework leads fill the 4 left over."]))
        self.assertEqual(swarms.lead_slots({"api": 12, "framework": 2}),
                         ({"api": 8, "framework": 2}, ["framework had 2 real leads for its 5 slots.", "api leads fill the 3 left over."]))
        self.assertEqual(swarms.lead_slots({"api": 2, "framework": 3}),
                         ({"api": 2, "framework": 3}, ["api had 2 real leads for its 5 slots.",
                                                      "framework had 3 real leads for its 5 slots.",
                                                      "The shortlist has 5 items, not 10."]))
        self.assertEqual(swarms.lead_slots({"api": 0, "framework": 9}, 2)[1][0], "api had 0 real leads for its 1 slot.")


API, FRAMEWORK = "The-Swarm-Corporation/Swarms-API", "kyegomez/swarms"
github = swarms.github


def issue(n, assignees=(), at="2026-12-06T15:00:00Z", repo=API, who="kyegomez", **more):
    return github.Issue(repo=repo, number=n, title=f"[BUGF][x][{n}]", url=f"u/{n}", author=who, created=at,
                        assignees=tuple(assignees), **more)


class KyeIssues(unittest.TestCase):
    def test_lists_kyes_open_unassigned_issues_on_the_api_with_the_prs_naming_them(self):
        pr = lambda n, body, **more: github.PR(repo=API, number=n, title="[BUGF][x][y]", body=body, author="out",
                                               created="2026-12-06T16:00:00Z", additions=4, deletions=1, **more)
        hub = github.Memory(
            issues=[issue(1), issue(2, ["someone"]), issue(3, labels=("bug",)), issue(4, who="other"), issue(5, state="CLOSED"),
                    issue(6, repo=FRAMEWORK)],
            prs=[pr(50, "Closes #3"), pr(51, "Closes #1", state="CLOSED"), pr(52, "Closes #1", state="MERGED")])
        found = swarms.open_kye_issues(hub, swarms.TARGETS["api"])
        # Not the assigned one, another author's, the closed one or the Framework's; and only an open PR counts.
        self.assertEqual([(n.issue.number, [p.number for p in n.prs]) for n in found], [(3, [50]), (1, [])])
        out = io.StringIO()
        with redirect_stdout(out):
            swarms.main(["kye-open", "--target", "api"], hub=hub)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], f"# 2 open, unassigned issues by kyegomez in {API}, newest first")
        self.assertRegex(lines[1], r"^#3 \d+ days old  \[BUGF\]\[x\]\[3\]  \[bug\]  <u/3>$")
        self.assertEqual(lines[2], "  named by #50 by out, opened 2026-12-06 (+4/-1)")
        self.assertRegex(lines[3], r"^#1 \d+ days old  \[BUGF\]\[x\]\[1\]  <u/1>$")

    def test_the_watch_lists_new_issues_on_both_code_repos(self):
        hub = github.Memory(issues=[issue(7, at="2026-12-06T18:00:00Z"), issue(8, at="2026-12-06T18:00:00Z", repo=FRAMEWORK)])
        out = io.StringIO()
        with redirect_stdout(out):
            swarms.main(["kye-issues", "--now", "2026-12-06T20:00:00Z"], hub=hub)
        self.assertIn("# 2 of Kye's issues", out.getvalue())
        self.assertIn(f"{API}#7 2.0 h old  [BUGF][x][7]  <u/7>", out.getvalue())
        self.assertIn("kyegomez/swarms#8 2.0 h old", out.getvalue())
