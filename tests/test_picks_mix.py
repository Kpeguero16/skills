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


class Judged(unittest.TestCase):
    """What picks decides from the lists, with no GitHub at all."""

    def test_an_issue_is_unclaimed_while_open_and_named_by_no_pr_opened_by_then(self):
        at = lambda hour: f"2026-12-06T{hour:02}:00:00Z"
        now = swarms.parse_ts(at(12))
        issues = [github.Issue(number=1, created=at(9)), github.Issue(number=2, created=at(9)),
                  github.Issue(number=3, created=at(9), closed=at(11)), github.Issue(number=4, created=at(13)),
                  github.Issue(number=5, created=at(9))]
        prs = [github.PR(number=50, title="[FIX][a][b]", body="Closes #2", created=at(10)),
               github.PR(number=51, title="[FIX][a][b]", body="Closes #5", created=at(13))]  # opened after `now`
        self.assertEqual([i.number for i in swarms.unclaimed(list(reversed(issues)), prs, now)], [1, 5])

    def test_a_daily_contributor_merged_on_enough_separate_days_and_has_a_login(self):
        on = lambda who, day: github.PR(author=who, merged=f"2026-12-{day:02}T10:00:00Z")
        merges = ([on("steady", d) for d in range(1, 6)] + [on("burst", 1)] * 9 + [on("almost", d) for d in range(1, 5)]
                  + [on("", d) for d in range(1, 9)])  # a deleted account
        self.assertEqual(swarms.daily_contributors(merges), {"steady"})
        self.assertEqual(swarms.daily_contributors(merges, min_days=4), {"steady", "almost"})

    def test_an_outside_claim_is_an_unassigned_issue_whose_only_open_prs_are_old_and_outsiders(self):
        t = swarms.TARGETS["framework"]
        now = swarms.parse_ts("2026-12-20T00:00:00Z")
        old, new = "2026-12-01T00:00:00Z", "2026-12-18T00:00:00Z"
        issue = lambda n, **more: github.Issue(number=n, author="someone", created=old, **more)
        pr = lambda n, names, who="out", created=old: github.PR(number=n, title="[FIX][a][b]", body=f"Closes #{names}",
                                                                 author=who, created=created)
        issues = [issue(1), issue(2), issue(3), issue(4, assignees=("x",)), issue(5), issue(6),
                  github.Issue(number=7, author=t.maintainer, created=old)]
        open_prs = [pr(10, 1), pr(11, 2, who="steady"), pr(12, 3, created=new), pr(13, 4), pr(14, 5), pr(15, 7)]
        found = swarms.outside_claimed(t, issues, open_prs, [pr(20, 5)], now, 7, {"steady", t.maintainer})
        # Not a contributor's (2), a fresh PR's (3), an assigned one (4), one a merged PR names (5) or one no PR names (6).
        self.assertEqual([(n.issue.number, [p.number for p in n.prs]) for n in found], [(7, [15]), (1, [10])])


if __name__ == "__main__":
    unittest.main()
