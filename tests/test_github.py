"""github.py: the gh adapter against a fake gh process, and the in-memory adapter where it isn't obvious.

Only this file sees gh's arguments. Nothing here calls the real gh.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import swarms  # noqa: F401  (puts the scripts folder on sys.path)

import github  # noqa: E402

REPO, FORK = "kyegomez/swarms", "Kpeguero16/swarms"

# A stand-in for gh. It answers each call with the next scripted reply and keeps what it was run with: its
# arguments, its standard input when a "-" asks for it, and the text of any body file, whose path it replaces
# with <file> because that path is new on every run.
FAKE_GH = r'''
import json, pathlib, sys
home, args = pathlib.Path(sys.argv[1]), sys.argv[2:]
calls = json.loads((home / "calls.json").read_text(encoding="utf-8"))
replies = json.loads((home / "replies.json").read_text(encoding="utf-8"))
call = {"args": list(args), "files": []}
for i, arg in enumerate(args):
    path = arg[len("body=@"):] if arg.startswith("body=@") else arg if i and args[i - 1] == "--body-file" else ""
    if path and path != "-":
        call["files"].append(pathlib.Path(path).read_bytes().decode("utf-8").replace("\r\n", "\n"))
        call["args"][i] = arg.replace(path, "<file>")
if "-" in args:
    call["stdin"] = sys.stdin.buffer.read().decode("utf-8")
(home / "calls.json").write_text(json.dumps(calls + [call]), encoding="utf-8")
if len(calls) >= len(replies):
    sys.stderr.write("the fake gh has no reply left for " + " ".join(args))
    sys.exit(97)
reply = replies[len(calls)]
sys.stdout.buffer.write(reply.get("out", "").encode("utf-8"))
sys.stderr.buffer.write(reply.get("err", "").encode("utf-8"))
sys.exit(1 if reply.get("err") else 0)
'''


class GhAdapter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
        (self.home / "calls.json").write_text("[]", encoding="utf-8")
        self.hub = github.Gh(program=(sys.executable, str(self.home / "fake_gh.py"), str(self.home)))
        self.waits = []
        wait = mock.patch.object(github, "sleep", self.waits.append)
        wait.start()
        self.addCleanup(wait.stop)
        self.replies()

    def replies(self, *replies):
        """What gh answers, in order: a string or JSON-ready value for its output, or {"err": text} to fail."""
        (self.home / "calls.json").write_text("[]", encoding="utf-8")
        ready = [r if isinstance(r, dict) and set(r) == {"err"} else {"out": r if isinstance(r, str) else json.dumps(r)}
                 for r in replies]
        (self.home / "replies.json").write_text(json.dumps(ready), encoding="utf-8")

    def calls(self):
        return json.loads((self.home / "calls.json").read_text(encoding="utf-8"))

    def ran(self):
        return [" ".join(c["args"]) for c in self.calls()]

    def test_login_is_one_call_and_a_transient_error_is_waited_out(self):
        self.replies("Kpeguero16\n")
        self.assertEqual(self.hub.login(), "Kpeguero16")
        self.assertEqual(self.ran(), ["api user --jq .login"])
        self.replies({"err": "connection reset by peer"}, {"err": "HTTP 502"}, "Kpeguero16\n")
        self.assertEqual(self.hub.login(), "Kpeguero16")
        self.assertEqual(self.waits, [5, 15])
        self.replies({"err": "HTTP 401: Bad credentials"}, "Kpeguero16\n")
        with self.assertRaises(github.GhError) as stop:
            self.hub.login()
        self.assertEqual(str(stop.exception), "gh api user --jq .login: HTTP 401: Bad credentials")
        self.assertEqual(len(self.calls()), 1)  # not transient, so no second try

    def test_a_pr_is_read_by_url_or_by_repo_and_number_into_one_value(self):
        seen = {"number": 7, "url": f"https://github.com/{REPO}/pull/7", "state": "OPEN", "title": "[FIX][a][b]",
                "body": None, "author": {"login": "Kpeguero16"}, "isDraft": False, "labels": [{"name": "bug"}],
                "headRepositoryOwner": None, "headRefName": "fix", "headRefOid": "a" * 40, "baseRefName": "master",
                "createdAt": "2026-12-01T00:00:00Z", "mergedAt": None, "closedAt": None}
        self.replies(seen, seen)
        want = github.PR(repo=REPO, number=7, url=seen["url"], state="OPEN", title="[FIX][a][b]", author="Kpeguero16",
                         labels=("bug",), branch="fix", sha="a" * 40, base="master", created="2026-12-01T00:00:00Z")
        self.assertEqual(self.hub.pr(seen["url"]), want)  # a deleted fork has no owner, and an empty body is ""
        self.assertEqual(self.hub.pr(REPO, 7), want)
        self.assertEqual(self.ran(), [f"pr view {seen['url']} --json {github.PR_FIELDS}",
                                      f"pr view 7 --repo {REPO} --json {github.PR_FIELDS}"])
        self.replies({"err": "GraphQL: Could not resolve to a PullRequest with the number of 9."})
        with self.assertRaises(github.Absent) as stop:
            self.hub.pr(REPO, 9)
        self.assertTrue(str(stop.exception).startswith("gh pr view 9 --repo ...: GraphQL"), str(stop.exception))

    def test_prs_of_a_branch_are_listed_in_every_state(self):
        self.replies([])
        self.assertEqual(self.hub.prs(REPO, state="all", head="fix"), [])
        self.assertEqual(self.ran(), [f"pr list --repo {REPO} --state all --head fix --json {github.PR_FIELDS}"])

    def test_a_branch_head_is_its_sha_and_a_missing_branch_is_absent(self):
        self.replies("a" * 40 + "\n", {"err": "gh: Not Found (HTTP 404)"})
        self.assertEqual(self.hub.head(FORK, "fix"), "a" * 40)
        with self.assertRaises(github.Absent):
            self.hub.head(FORK, "gone")
        self.assertEqual(self.ran()[0], f"api repos/{FORK}/git/ref/heads/fix --jq .object.sha")
        self.assertEqual(len(self.calls()), 2)  # a 404 is an answer, not a reason to ask again

    def test_a_file_that_is_not_there_is_none_and_any_other_failure_raises(self):
        self.replies("text\n", {"err": "gh: Not Found (HTTP 404)"}, {"err": "HTTP 401: Bad credentials"})
        self.assertEqual(self.hub.file(REPO, "a.py", "master"), "text\n")
        self.assertIsNone(self.hub.file(REPO, "gone.py", "master"))
        with self.assertRaises(github.GhError):
            self.hub.file(REPO, "a.py", "master")
        self.assertEqual(self.ran()[0], f"api -H Accept: application/vnd.github.raw+json repos/{REPO}/contents/a.py?ref=master")

    def test_a_comparison_holds_commits_and_paths_and_the_patch_is_its_own_call(self):
        self.replies({"ahead_by": 2, "behind_by": 1, "merge_base_commit": {"sha": "c" * 40},
                      "commits": [{"sha": "a" * 40, "parents": [{}], "commit": {"message": "one", "author": {"date": "2026-12-23T20:04:00Z"}}},
                                  {"sha": "b" * 40, "parents": [{}, {}], "commit": {"message": "merge"}}],
                      "files": [{"filename": "swarms/a.py", "status": "modified"}]},
                     "diff --git a/swarms/a.py b/swarms/a.py\n")
        head = f"Kpeguero16:{'a' * 40}"
        self.assertEqual(self.hub.compare(REPO, "master", head), github.Comparison(
            ahead=2, behind=1, merge_base="c" * 40, files=("swarms/a.py",),
            commits=(github.Commit("a" * 40, "one", 1, "2026-12-23T20:04:00Z"), github.Commit("b" * 40, "merge", 2, ""))))
        self.assertEqual(self.hub.compare(REPO, "master", head, patch=True).patch, "diff --git a/swarms/a.py b/swarms/a.py\n")
        self.assertEqual(self.ran(), [f"api repos/{REPO}/compare/master...{head}",
                                      f"api repos/{REPO}/compare/master...{head} -H Accept: application/vnd.github.diff"])

    def test_an_issue_says_whether_it_is_open_and_whether_it_is_a_pr(self):
        self.replies({"number": 3, "state": "open", "title": "t", "html_url": "u", "user": {"login": "kyegomez"},
                      "labels": [{"name": "bug"}]},
                     {"number": 4, "state": "closed", "labels": [], "pull_request": {}},
                     {"labels": [{"name": "cleanup"}, {"name": "errors"}]})
        self.assertEqual(self.hub.issue(REPO, 3), github.Issue(repo=REPO, number=3, url="u", state="OPEN", title="t",
                                                               author="kyegomez", labels=("bug",)))
        closed = self.hub.issue(REPO, 4)
        self.assertEqual((closed.state, closed.is_pr), ("CLOSED", True))
        self.assertEqual(self.hub.labels(REPO, 5), ("cleanup", "errors"))
        self.assertEqual(self.ran(), [f"api repos/{REPO}/issues/{n}" for n in (3, 4, 5)])

    def test_my_open_issues_are_listed_and_label_rights_come_from_the_repo(self):
        self.replies([{"number": 7, "url": "u", "state": "OPEN", "title": "t", "body": "b", "author": {"login": "Kpeguero16"},
                       "labels": []}],
                     {"permissions": {"pull": True, "triage": False, "push": False}},
                     {"permissions": {"pull": True, "triage": True}})
        self.assertEqual(self.hub.issues(REPO, author="Kpeguero16"),
                         [github.Issue(repo=REPO, number=7, url="u", title="t", body="b", author="Kpeguero16")])
        self.assertFalse(self.hub.can_label(REPO))
        self.assertTrue(self.hub.can_label(REPO))
        self.assertEqual(self.ran(), [f"issue list --repo {REPO} --author Kpeguero16 --state open --limit 300 "
                                      f"--json {github.ISSUE_FIELDS}", f"api repos/{REPO}", f"api repos/{REPO}"])

    def test_open_pr_creates_once_and_sets_its_labels_over_rest(self):
        # gh pr create --label uses updatePullRequest, which Swarms-API refuses (#1263).
        self.replies(f"Creating pull request\nhttps://github.com/{REPO}/pull/12\n", [])
        opened = self.hub.open_pr(REPO, base="master", head="Kpeguero16:fix", title="[FIX][a][b]", body="Closes #1.\n",
                                  labels=("cleanup", "errors"))
        self.assertEqual((opened.number, opened.url, opened.repo), (12, f"https://github.com/{REPO}/pull/12", REPO))
        create, add = self.calls()
        self.assertEqual(" ".join(create["args"]), f"pr create --repo {REPO} --base master --head Kpeguero16:fix "
                                                   "--title [FIX][a][b] --body-file <file>")
        self.assertEqual(create["files"], ["Closes #1.\n"])
        self.assertEqual(" ".join(add["args"]), f"api -X POST repos/{REPO}/issues/12/labels -f labels[]=cleanup -f labels[]=errors")
        self.replies(f"https://github.com/{REPO}/pull/13\n", {"err": "HTTP 403: Must have admin rights"})
        self.assertEqual(self.hub.open_pr(REPO, base="master", head="Kpeguero16:x", title="t", body="b", labels=("bug",)).number, 13)
        self.replies(f"https://github.com/{REPO}/pull/14\n")  # no labels, no second call
        self.hub.open_pr(REPO, base="master", head="Kpeguero16:y", title="t", body="b")
        self.assertEqual(len(self.calls()), 1)

    def test_a_write_is_never_tried_twice(self):
        self.replies({"err": "HTTP 502"}, "never")
        with self.assertRaises(github.GhError) as stop:
            self.hub.open_pr(REPO, base="master", head="Kpeguero16:fix", title="t", body="b")
        self.assertEqual(str(stop.exception), f"gh pr create --repo {REPO} ...: HTTP 502")
        self.assertEqual((len(self.calls()), self.waits), (1, []))  # it may have gone through anyway
        self.replies({"err": "connection reset"}, "never")
        with self.assertRaises(github.GhError):
            self.hub.open_issue(REPO, title="t", body="b")
        self.assertEqual((len(self.calls()), self.waits), (1, []))

    def test_open_pr_falls_back_to_rest_when_graphql_is_rate_limited(self):
        self.replies({"err": "GraphQL: API rate limit exceeded for user ID 1."}, {"html_url": f"https://github.com/{REPO}/pull/15"})
        self.assertEqual(self.hub.open_pr(REPO, base="master", head="Kpeguero16:fix", title="t", body="the body\n").number, 15)
        rest = self.calls()[1]
        self.assertEqual(" ".join(rest["args"]), f"api repos/{REPO}/pulls -f title=t -f head=Kpeguero16:fix -f base=master "
                                                 "-F body=@<file>")
        self.assertEqual(rest["files"], ["the body\n"])

    def test_a_body_is_edited_the_way_the_repo_allows(self):
        self.replies("", "")
        self.hub.edit_body(REPO, 12, "new\n")
        self.hub.edit_body(REPO, 12, "newer\n", how="gh-api-patch")  # gh pr edit fails on the API's repo
        edit, patch = self.calls()
        self.assertEqual(" ".join(edit["args"]), f"pr edit https://github.com/{REPO}/pull/12 --body-file <file>")
        self.assertEqual(" ".join(patch["args"]), f"api -X PATCH repos/{REPO}/pulls/12 -F body=@<file>")
        self.assertEqual((edit["files"], patch["files"]), (["new\n"], ["newer\n"]))

    def test_an_issue_opens_with_its_body_on_standard_input(self):
        self.replies(f"https://github.com/{REPO}/issues/7\n")
        opened = self.hub.open_issue(REPO, title="[BUG][X.run][Drops img]", body="It drops img.\n", labels=("bug",))
        self.assertEqual((opened.number, opened.url), (7, f"https://github.com/{REPO}/issues/7"))
        call, = self.calls()
        self.assertEqual(" ".join(call["args"]), f"issue create --repo {REPO} --title [BUG][X.run][Drops img] --body-file - --label bug")
        self.assertEqual(call["stdin"].replace("\r\n", "\n"), "It drops img.\n")


class InMemory(unittest.TestCase):
    def test_closed_prs_include_the_merged_ones_as_gh_lists_them(self):
        hub = github.Memory(prs=[github.PR(repo=REPO, number=n, state=state)
                                 for n, state in ((1, "OPEN"), (2, "CLOSED"), (3, "MERGED"))])
        self.assertEqual([p.number for p in hub.prs(REPO, state="closed")], [3, 2])
        self.assertEqual([p.number for p in hub.prs(REPO, state="merged")], [3])

    def test_a_pr_that_was_opened_reads_back_with_its_labels_and_its_edited_body(self):
        hub = github.Memory(login="Kpeguero16", heads={(FORK, "fix"): "a" * 40}, next_number=101)
        opened = hub.open_pr(REPO, base="master", head="Kpeguero16:fix", title="t", body="b", labels=("bug",))
        self.assertEqual((opened.number, opened.url), (101, f"https://github.com/{REPO}/pull/101"))
        hub.edit_body(REPO, 101, "edited")
        found, = hub.prs(REPO, state="all", head="fix")
        self.assertEqual((found.body, found.labels, found.sha, found.head_owner, found.state),
                         ("edited", ("bug",), "a" * 40, "Kpeguero16", "OPEN"))
        self.assertEqual(hub.pr(opened.url), found)
        self.assertEqual(hub.labels(REPO, 101), ("bug",))
        self.assertTrue(hub.issue(REPO, 101).is_pr)  # GitHub answers for a PR's number as an issue too
        self.assertEqual((hub.opened, hub.edits, hub.labeled), ([opened], [(REPO, 101, "gh-pr-edit")], [(REPO, 101, ("bug",))]))
        self.assertEqual(hub.prs(REPO, head="other"), [])

    def test_an_issue_that_was_opened_is_listed_for_its_author(self):
        hub = github.Memory(login="Kpeguero16", issues=[github.Issue(repo=REPO, number=3, author="kyegomez", state="CLOSED")])
        opened = hub.open_issue(REPO, title="t", body="b")
        self.assertEqual(hub.issues(REPO, author="Kpeguero16"), [opened])
        self.assertEqual(hub.issue(REPO, 3).state, "CLOSED")

    def test_a_stated_failure_fires_that_many_times_and_only_where_it_was_stated(self):
        hub = github.Memory(login="Kpeguero16")
        hub.fail("open_pr", REPO, "HTTP 502", times=2)
        hub.open_pr(FORK, base="main", head="a:b", title="t", body="b")  # another repo
        for _ in range(2):
            with self.assertRaisesRegex(github.GhError, "HTTP 502"):
                hub.open_pr(REPO, base="main", head="a:b", title="t", body="b")
        self.assertEqual(hub.open_pr(REPO, base="main", head="a:b", title="t", body="b").number, 2)

    def test_labels_that_do_not_land_leave_the_pr_open_without_them(self):
        hub = github.Memory(login="Kpeguero16")
        hub.fail("add_labels", REPO, "HTTP 403")
        opened = hub.open_pr(REPO, base="main", head="a:b", title="t", body="b", labels=("bug",))
        self.assertEqual((hub.labels(REPO, opened.number), hub.labeled), ((), []))

    def test_what_is_not_there_is_absent_and_what_was_never_stated_is_an_error(self):
        hub = github.Memory()
        for read in (lambda: hub.head(FORK, "gone"), lambda: hub.pr(REPO, 1), lambda: hub.issue(REPO, 1)):
            with self.assertRaises(github.Absent):
                read()
        self.assertIsNone(hub.file(REPO, "a.py", "master"))
        self.assertEqual((hub.prs(REPO), hub.issues(REPO), hub.can_label(REPO)), ([], [], False))
        for read in (hub.login, lambda: hub.compare(REPO, "master", "a:b")):
            with self.assertRaises(github.Unseeded):
                read()

    def test_the_repos_labeler_labels_a_pr_when_its_body_is_edited(self):
        hub = github.Memory(login="Kpeguero16", labeler={REPO: "ai-generated"})
        opened = hub.open_pr(REPO, base="main", head="a:b", title="t", body="b")
        self.assertEqual(hub.pr(opened.url).labels, ())
        hub.edit_body(REPO, opened.number, "b2")
        self.assertEqual((hub.pr(opened.url).labels, hub.labeled), (("ai-generated",), []))


if __name__ == "__main__":
    unittest.main()
