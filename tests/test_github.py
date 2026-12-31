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

    def test_prs_are_listed_by_author_search_and_limit_after_the_repo(self):
        self.replies([], [])
        self.hub.prs(REPO, author="Kpeguero16", limit=100)
        self.hub.prs(REPO, state="all", search="arun in:title", limit=50)
        self.assertEqual(self.ran(), [
            f"pr list --repo {REPO} --author Kpeguero16 --state open --limit 100 --json {github.PR_FIELDS}",
            f"pr list --repo {REPO} --state all --search arun in:title --limit 50 --json {github.PR_FIELDS}"])

    def test_a_search_keeps_the_order_of_its_qualifiers_and_maps_what_it_finds(self):
        hit = {"url": f"https://github.com/{REPO}/pull/7", "number": 7, "title": "[FIX][a][b]", "state": "merged",
               "createdAt": "2026-12-07T10:00:00Z", "closedAt": "2026-12-07T12:00:00Z",
               "repository": {"name": "swarms", "nameWithOwner": REPO}, "labels": [{"name": "security"}]}
        self.replies([hit], [], [], None)
        self.assertEqual(self.hub.search(author="@me", repo=REPO, created="2026-12-07T00:00:00..2026-12-07T23:59:59"), [
            github.PR(repo=REPO, number=7, url=hit["url"], state="MERGED", title="[FIX][a][b]", labels=("security",),
                      created="2026-12-07T10:00:00Z", closed="2026-12-07T12:00:00Z")])
        self.hub.search(owner="Kpeguero16", state="open")
        self.hub.search(author="@me", merged=">=2026-12-06T00:00:00Z")
        self.assertEqual(self.hub.search(author="@me", state="open"), [])
        tail = f"--limit 1000 --json {github.SEARCH_FIELDS}"
        self.assertEqual(self.ran(), [
            f"search prs --author=@me --repo {REPO} --created=2026-12-07T00:00:00..2026-12-07T23:59:59 {tail}",
            f"search prs --owner=Kpeguero16 --state=open {tail}",
            f"search prs --author=@me --merged-at=>=2026-12-06T00:00:00Z {tail}",
            f"search prs --author=@me --state=open {tail}"])
        self.replies({"err": "HTTP 401: Bad credentials"})
        with self.assertRaises(github.GhError) as stop:
            self.hub.search(author="@me", state="open")
        self.assertEqual(str(stop.exception), "gh search prs --author=@me --state=open ...: HTTP 401: Bad credentials")

    def test_a_view_is_ghs_own_record_for_the_facts_files(self):
        record = {"number": 7, "author": {"login": "Kpeguero16", "is_bot": False}, "statusCheckRollup": []}
        self.replies(record)
        self.assertEqual(self.hub.view(REPO, 7), record)
        self.assertEqual(self.ran(), [f"pr view 7 --repo {REPO} --json {github.VIEW_FIELDS}"])

    def test_a_prs_activity_is_one_call_read_into_named_values(self):
        url = f"https://github.com/{REPO}/pull/7"
        self.replies({
            "number": 7, "url": url, "state": "OPEN", "title": "[FIX][a][b]", "body": "Closes #1.",
            "author": {"login": "Kpeguero16", "is_bot": False}, "isDraft": False, "labels": [{"name": "bug", "color": "d73a4a"}],
            "headRepositoryOwner": {"login": "Kpeguero16"}, "headRefName": "fix", "headRefOid": "a" * 40, "baseRefName": "master",
            "createdAt": "2026-12-01T00:00:00Z", "updatedAt": "2026-12-03T00:00:00Z", "mergedAt": None, "closedAt": None,
            "additions": 5, "deletions": 3, "changedFiles": 2, "mergeable": "CONFLICTING", "mergeStateStatus": "DIRTY",
            "reviewDecision": "CHANGES_REQUESTED",
            "statusCheckRollup": [{"__typename": "CheckRun", "name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}],
            "comments": [{"author": {"login": "kyegomez"}, "createdAt": "2026-12-02T00:00:00Z", "body": "why?"}],
            "reviews": [{"author": {"login": "kyegomez"}, "state": "CHANGES_REQUESTED", "submittedAt": "2026-12-02T01:00:00Z", "body": "no"},
                        {"author": None, "state": "PENDING", "submittedAt": None, "body": ""}],
            "latestReviews": [{"author": {"login": "kyegomez"}, "state": "CHANGES_REQUESTED", "submittedAt": "2026-12-02T01:00:00Z", "body": "no"}],
            "reviewRequests": [{"__typename": "User", "login": "other"}, {"__typename": "Team", "name": "Core", "slug": "core"}],
            "commits": [{"oid": "a" * 40, "messageHeadline": "Fix it", "committedDate": "2026-12-01T00:00:00Z",
                         "authors": [{"login": "", "name": "Khalil"}, {"login": "claude"}]},
                        {"oid": "b" * 40, "messageHeadline": "More", "committedDate": "2026-12-01T01:00:00Z", "authors": []}]})
        review = github.Review("kyegomez", "CHANGES_REQUESTED", "2026-12-02T01:00:00Z", "no")
        self.assertEqual(self.hub.activity(url), github.Activity(
            pr=github.PR(repo=REPO, number=7, url=url, title="[FIX][a][b]", body="Closes #1.", author="Kpeguero16",
                         labels=("bug",), head_owner="Kpeguero16", branch="fix", sha="a" * 40, base="master",
                         created="2026-12-01T00:00:00Z", updated="2026-12-03T00:00:00Z", additions=5, deletions=3),
            mergeable="CONFLICTING", merge_state="DIRTY", review_decision="CHANGES_REQUESTED", changed_files=2,
            checks=(github.Check("test", "pass"),), comments=(github.Comment("kyegomez", "2026-12-02T00:00:00Z", "why?"),),
            reviews=(review, github.Review("", "PENDING")), latest_reviews=(review,), review_requests=("other", "core"),
            commits=(github.Push("Khalil", "2026-12-01T00:00:00Z", "Fix it"), github.Push("", "2026-12-01T01:00:00Z", "More"))))
        # the same one call status has always made, so its cost and a failure's first words are what they were
        self.assertEqual(self.ran(), [f"pr view {url} --json {github.VIEW_FIELDS},{github.ACTIVITY_FIELDS}"])
        self.assertEqual(f"{github.VIEW_FIELDS},{github.ACTIVITY_FIELDS}", (
            "number,title,url,state,author,isDraft,createdAt,updatedAt,mergedAt,closedAt,mergeable,mergeStateStatus,"
            "reviewDecision,additions,deletions,changedFiles,headRefOid,headRefName,baseRefName,labels,statusCheckRollup,"
            "body,reviews,comments,commits,latestReviews,reviewRequests,headRepositoryOwner"))

    def test_a_date_bound_becomes_a_search_flag_as_it_was_written(self):
        self.replies([], [], [])
        self.hub.search(author="@me", created=">=2026-12-24")
        self.hub.search(author="@me", merged=">=2026-12-30T08:00:00Z")
        self.hub.search(author="@me", repo=REPO, created="2026-12-07T00:00:00-05:00..2026-12-07T23:59:59-05:00")
        self.assertEqual([ran.split(" --limit")[0] for ran in self.ran()], [
            "search prs --author=@me --created=>=2026-12-24", "search prs --author=@me --merged-at=>=2026-12-30T08:00:00Z",
            f"search prs --author=@me --repo {REPO} --created=2026-12-07T00:00:00-05:00..2026-12-07T23:59:59-05:00"])

    def test_a_diff_is_the_text_gh_prints(self):
        self.replies("diff --git a/a.py b/a.py\n")
        self.assertEqual(self.hub.diff(REPO, 7), "diff --git a/a.py b/a.py\n")
        self.assertEqual(self.ran(), [f"pr diff 7 --repo {REPO}"])

    def test_checks_tell_a_run_from_a_status_and_find_the_actions_job(self):
        self.replies({"statusCheckRollup": [
            {"__typename": "CheckRun", "name": "test", "status": "COMPLETED", "conclusion": "FAILURE",
             "detailsUrl": f"https://github.com/{REPO}/actions/runs/1/job/11"},
            {"__typename": "CheckRun", "name": "lint", "status": "COMPLETED", "conclusion": "SKIPPED"},
            {"__typename": "CheckRun", "name": "build", "status": "IN_PROGRESS", "conclusion": ""},
            {"__typename": "StatusContext", "context": "Bounty guard", "state": "PENDING", "targetUrl": "https://x"},
            {"__typename": "StatusContext", "context": "netlify", "state": "SUCCESS"},
            {"__typename": "CheckRun", "name": "docs", "status": "COMPLETED", "conclusion": "NEUTRAL"},
            {"__typename": "StatusContext", "context": "vercel", "state": "ERROR"}]}, {"statusCheckRollup": None})
        Check = github.Check
        checks = self.hub.checks(REPO, 7)
        self.assertEqual(checks, (
            Check("test", "fail", job="11"), Check("lint", "skip"), Check("build", "pending"),
            Check("Bounty guard", "pending", context=True), Check("netlify", "pass", context=True),
            Check("docs", "pass"), Check("vercel", "fail", context=True)))
        # a pending status isn't a run, so nothing waits for it, and a skipped run didn't fail
        self.assertEqual(([c.name for c in checks if c.running], [c.name for c in checks if c.passed]),
                         (["build"], ["lint", "netlify", "docs"]))
        self.assertEqual(self.hub.checks(REPO, 8), ())
        self.assertEqual(self.ran()[0], f"pr view 7 --repo {REPO} --json statusCheckRollup")

    def test_every_page_of_a_prs_review_comments_and_commits_is_read(self):
        comment = lambda who, at: {"user": {"login": who}, "created_at": at, "body": "why?"}
        commit = lambda sha: {"sha": sha * 40, "parents": [{}], "commit": {"message": sha, "author": {"date": "2026-12-01T00:00:00Z"}}}
        self.replies([[comment("kyegomez", "2026-12-01T00:00:00Z")], [comment("other", "2026-12-02T00:00:00Z")]],
                     [[commit("a"), commit("b")], [commit("c")]], [])
        self.assertEqual(self.hub.review_comments(REPO, 7), (github.Comment("kyegomez", "2026-12-01T00:00:00Z", "why?"),
                                                             github.Comment("other", "2026-12-02T00:00:00Z", "why?")))
        self.assertEqual([c.message for c in self.hub.pr_commits(REPO, 7)], ["a", "b", "c"])
        self.assertEqual(self.hub.review_comments(REPO, 8), ())
        self.assertEqual(self.ran(), [f"api --paginate --slurp repos/{REPO}/pulls/7/comments",
                                      f"api --paginate --slurp repos/{REPO}/pulls/7/commits?per_page=100",
                                      f"api --paginate --slurp repos/{REPO}/pulls/8/comments"])
        self.replies({"err": "HTTP 401: Bad credentials"})
        with self.assertRaises(github.GhError) as stop:
            self.hub.review_comments(REPO, 7)
        self.assertEqual(str(stop.exception), f"gh api --paginate --slurp repos/{REPO}/pulls/7/comments: HTTP 401: Bad credentials")

    def test_my_open_prs_come_with_their_commits_over_every_page_of_one_query(self):
        def page(*prs):
            return {"data": {"search": {"nodes": [
                {"url": f"https://github.com/{REPO}/pull/{n}", "body": body, "commits": {"totalCount": total, "nodes": [
                    {"commit": {"oid": "a" * 40, "message": "one", "parents": {"totalCount": 1}}}]}}
                for n, body, total in prs]}}}

        self.replies([page((7, "the body", 1)), page((8, None, 120))])
        seven, eight = self.hub.open_pr_commits(REPO, "Kpeguero16")
        self.assertEqual((seven.pr.url, seven.pr.body, seven.commits, seven.total),
                         (f"https://github.com/{REPO}/pull/7", "the body", (github.Commit("a" * 40, "one", 1),), 1))
        self.assertEqual((eight.pr.body, len(eight.commits), eight.total), ("", 1, 120))  # GitHub cut the list at 100
        call, = self.calls()
        self.assertEqual(call["args"][:5] + call["args"][6:], [
            "api", "graphql", "--paginate", "--slurp", "-f", "-f", f"q=repo:{REPO} is:pr is:open author:Kpeguero16"])
        self.assertTrue(call["args"][5].startswith("query=query($q:String!,$endCursor:String)"))

    def test_a_pr_and_the_open_pr_of_a_branch_can_be_read_over_rest(self):
        pull = {"number": 7, "html_url": f"https://github.com/{REPO}/pull/7", "state": "closed", "title": "t", "body": None,
                "user": {"login": "Kpeguero16"}, "draft": False, "labels": [{"name": "bug"}], "merged_at": "2026-12-02T00:00:00Z",
                "head": {"ref": "fix", "sha": "a" * 40, "repo": None}, "base": {"ref": "master"}}
        self.replies(pull, [{**pull, "state": "open", "merged_at": None, "head": {**pull["head"], "repo": {"owner": {"login": "Kpeguero16"}}}}], [])
        merged = self.hub.pr_over_rest(REPO, 7)
        self.assertEqual((merged.state, merged.body, merged.url, merged.labels, merged.head_owner, merged.branch, merged.base),
                         ("MERGED", "", pull["html_url"], ("bug",), "", "fix", "master"))
        found = self.hub.open_pr_from(REPO, "Kpeguero16:fix/a b")
        self.assertEqual((found.state, found.head_owner), ("OPEN", "Kpeguero16"))
        self.assertIsNone(self.hub.open_pr_from(REPO, "Kpeguero16:none"))
        self.assertEqual(self.ran(), [f"api repos/{REPO}/pulls/7", f"api repos/{REPO}/pulls?state=open&head=Kpeguero16:fix%2Fa%20b",
                                      f"api repos/{REPO}/pulls?state=open&head=Kpeguero16:none"])

    def test_a_branchs_newest_commits_and_a_commits_check_runs(self):
        self.replies([{"sha": "f" * 40, "parents": [{}], "commit": {"message": "m"}}],
                     {"check_runs": [{"id": 22, "name": "test", "status": "completed", "conclusion": "failure"},
                                     {"id": 23, "name": "lint", "status": "in_progress", "conclusion": None}]}, None, None)
        self.assertEqual(self.hub.commits(REPO, "master"), (github.Commit("f" * 40, "m", 1),))
        self.assertEqual(self.hub.check_runs(REPO, "f" * 40), (github.Run(22, "test", "completed", "failure"),
                                                               github.Run(23, "lint", "in_progress", "")))
        self.assertEqual((self.hub.commits(REPO, "e" * 40, limit=3), self.hub.check_runs(REPO, "e" * 40)), ((), ()))
        self.assertEqual(self.ran(), [f"api repos/{REPO}/commits?sha=master&per_page=10",
                                      f"api repos/{REPO}/commits/{'f' * 40}/check-runs?per_page=100",
                                      f"api repos/{REPO}/commits?sha={'e' * 40}&per_page=3",
                                      f"api repos/{REPO}/commits/{'e' * 40}/check-runs?per_page=100"])

    def test_a_job_log_goes_without_the_escape_flag_once_gh_says_it_predates_it(self):
        flag, path = github.ESCAPE_FLAG, f"repos/{REPO}/actions/jobs"
        log = "\x1b[31mFAILED tests/a.py::test_x\x1b[0m"
        self.replies(log, log)  # gh 2.97 and newer refuses escape sequences without the flag
        self.assertIn("FAILED", self.hub.job_log(REPO, 11))
        self.hub.job_log(REPO, 12)
        self.assertEqual(self.ran(), [f"api {flag} {path}/11/logs", f"api {flag} {path}/12/logs"])
        self.replies({"err": f"unknown flag: {flag}"}, log, log)  # an older gh doesn't know the flag
        self.assertIn("FAILED", self.hub.job_log(REPO, 11))
        self.hub.job_log(REPO, 12)  # it is asked once: the second log goes without the flag
        self.assertEqual(self.ran(), [f"api {flag} {path}/11/logs", f"api {path}/11/logs", f"api {path}/12/logs"])

    def test_a_job_log_raises_any_other_failure(self):
        self.replies({"err": "HTTP 404: Not Found"})
        with self.assertRaisesRegex(github.GhError, "404"):
            self.hub.job_log(REPO, 11)
        self.assertEqual(len(self.calls()), 1)

    def test_every_pr_is_one_lean_list_and_one_as_long_as_its_limit_is_refused(self):
        row = lambda n, state, owner: {"number": n, "state": state, "headRefName": f"fix/{n}", "headRefOid": str(n) * 40,
                                       "baseRefName": "master", "headRepositoryOwner": owner}
        self.replies([row(7, "MERGED", {"login": "Kpeguero16"}), row(6, "CLOSED", None)], None)
        self.assertEqual(self.hub.every_pr(REPO, author="Kpeguero16", state="all"), [
            github.PR(repo=REPO, number=7, url=f"https://github.com/{REPO}/pull/7", state="MERGED", head_owner="Kpeguero16",
                      branch="fix/7", sha="7" * 40, base="master"),
            github.PR(repo=REPO, number=6, url=f"https://github.com/{REPO}/pull/6", state="CLOSED", branch="fix/6",
                      sha="6" * 40, base="master")])  # a deleted fork has no owner
        self.assertEqual(self.hub.every_pr(REPO), [])
        fields = "number,state,headRefName,headRefOid,baseRefName,headRepositoryOwner"
        self.assertEqual(self.ran(), [f"pr list --repo {REPO} --author Kpeguero16 --state all --limit 1000 --json {fields}",
                                      f"pr list --repo {REPO} --state open --limit 1000 --json {fields}"])
        # A list as long as its limit may have been cut off, and a cut-off list could pass a live branch for merged.
        three = [row(n, "OPEN", None) for n in (3, 2, 1)]
        self.replies(three, three, three)
        self.assertEqual(len(self.hub.every_pr(REPO, limit=4)), 3)
        for author, flags in (("Kpeguero16", "--author Kpeguero16 --state all"), ("", "--state all")):
            with self.assertRaises(github.GhError) as stop:
                self.hub.every_pr(REPO, author=author, state="all", limit=3)
            self.assertEqual(str(stop.exception), f"gh pr list --repo {REPO} {flags} hit its limit of 3")
        self.assertEqual(self.ran()[0], f"pr list --repo {REPO} --state open --limit 4 --json {fields}")

    def test_my_prs_in_every_state_are_one_lean_list_that_is_taken_as_long_as_it_comes(self):
        row = lambda n, state, **more: {  # noqa: E731
            "number": n, "title": f"[FIX][a][Fix {n}]", "state": state, "createdAt": "2026-12-01T10:00:00Z",
            "mergedAt": None, "closedAt": None, "additions": 2, "deletions": 1, "url": f"https://github.com/{REPO}/pull/{n}",
            "reviewDecision": "", "body": "Closes #40.", **more}
        self.replies([row(7, "MERGED", mergedAt="2026-12-02T10:00:00Z", closedAt="2026-12-02T10:00:01Z"),
                      row(6, "OPEN", reviewDecision="CHANGES_REQUESTED", body=None)])
        self.assertEqual(self.hub.authored(REPO, "Kpeguero16"), [
            github.Activity(github.PR(repo=REPO, number=7, url=f"https://github.com/{REPO}/pull/7", state="MERGED",
                                      title="[FIX][a][Fix 7]", body="Closes #40.", created="2026-12-01T10:00:00Z",
                                      merged="2026-12-02T10:00:00Z", closed="2026-12-02T10:00:01Z", additions=2, deletions=1)),
            github.Activity(github.PR(repo=REPO, number=6, url=f"https://github.com/{REPO}/pull/6", title="[FIX][a][Fix 6]",
                                      created="2026-12-01T10:00:00Z", additions=2, deletions=1),
                            review_decision="CHANGES_REQUESTED")])
        fields = "number,title,state,createdAt,mergedAt,closedAt,additions,deletions,url,reviewDecision,body"
        self.assertEqual(self.ran(), [f"pr list --repo {REPO} --author Kpeguero16 --state all --limit 1000 --json {fields}"])
        # Unlike every_pr(), a list as long as its limit is what the caller gets.
        self.replies([row(n, "OPEN") for n in (3, 2, 1)])
        self.assertEqual([a.pr.number for a in self.hub.authored(REPO, "Kpeguero16", limit=3)], [3, 2, 1])
        self.assertIn("--limit 3 ", self.ran()[0])

    def test_the_merges_since_a_day_come_with_their_files_and_a_full_list_is_taken_too(self):
        row = lambda n, who, *paths: {"number": n, "title": f"[FIX][a][Fix {n}]", "body": "", "author": who,  # noqa: E731
                                      "mergedAt": "2026-12-02T10:00:00Z", "files": [{"path": p, "additions": 1} for p in paths]}
        self.replies([row(9, {"login": "kyegomez"}, "swarms/a.py", "tests/test_a.py"), row(8, None)], None)
        self.assertEqual(self.hub.merged_since(REPO, "2026-12-01"), [
            github.Merged(github.PR(repo=REPO, number=9, url=f"https://github.com/{REPO}/pull/9", state="MERGED",
                                    title="[FIX][a][Fix 9]", author="kyegomez", merged="2026-12-02T10:00:00Z"),
                          ("swarms/a.py", "tests/test_a.py")),
            github.Merged(github.PR(repo=REPO, number=8, url=f"https://github.com/{REPO}/pull/8", state="MERGED",
                                    title="[FIX][a][Fix 8]", merged="2026-12-02T10:00:00Z"))])
        self.assertEqual(self.hub.merged_since(REPO, "2026-12-01"), [])
        self.assertEqual(self.ran()[0], f"pr list --repo {REPO} --state merged --limit 1000 --search merged:>=2026-12-01 "
                                        "--json number,title,body,author,mergedAt,files")
        self.replies([row(n, None) for n in (2, 1)])
        self.assertEqual(len(self.hub.merged_since(REPO, "2026-12-01", limit=2)), 2)
        self.assertIn("--limit 2 ", self.ran()[0])

    def test_what_was_said_on_a_pr_is_its_comments_and_reviews_and_nothing_else_is_asked(self):
        kye = {"login": "kyegomez"}
        self.replies({"comments": [{"author": kye, "createdAt": "2026-12-02T11:00:00Z", "body": "first"}],
                      "reviews": [{"author": kye, "state": "COMMENTED", "submittedAt": None, "body": ""},
                                  {"author": None, "state": "APPROVED", "submittedAt": "2026-12-02T12:00:00Z", "body": "ok"}]},
                     {"comments": [], "reviews": []}, {"err": "HTTP 500"}, None)
        self.assertEqual(self.hub.said(REPO, 7), github.Activity(
            comments=(github.Comment("kyegomez", "2026-12-02T11:00:00Z", "first"),),
            reviews=(github.Review("kyegomez", "COMMENTED", "", ""), github.Review("", "APPROVED", "2026-12-02T12:00:00Z", "ok"))))
        self.assertEqual(self.hub.said(REPO, 8), github.Activity())
        self.assertEqual(self.ran()[0], f"pr view 7 --repo {REPO} --json reviews,comments")
        with self.assertRaises(github.GhError) as stop:  # the Ledger sync prints this beside the repo's name
            self.hub.said(REPO, 9)
        self.assertEqual(str(stop.exception), "gh pr view 9 --repo ...: HTTP 500")
        with self.assertRaises(github.GhError) as stop:  # no answer is not "nothing said": the Ledger would keep that for good
            self.hub.said(REPO, 10)
        self.assertEqual(str(stop.exception), "gh pr view 10 --repo ...: gh printed nothing")

    def test_an_issues_closers_are_when_it_opened_and_the_urls_of_the_prs_that_close_it(self):
        self.replies({"createdAt": "2026-11-22T22:06:00Z", "closedByPullRequestsReferences": [
                          {"number": 3696, "url": f"https://github.com/{REPO}/pull/3696"},
                          {"number": 12, "url": f"https://github.com/{FORK}/pull/12"}]},
                     {"createdAt": "2026-11-22T22:06:00Z", "closedByPullRequestsReferences": None},
                     {"err": "GraphQL: Could not resolve to an Issue with the number of 5."})
        self.assertEqual(self.hub.closers(REPO, 3676), github.Closers(
            "2026-11-22T22:06:00Z", (f"https://github.com/{REPO}/pull/3696", f"https://github.com/{FORK}/pull/12")))
        self.assertEqual(self.hub.closers(REPO, 3677), github.Closers("2026-11-22T22:06:00Z"))
        self.assertEqual(self.ran()[0], f"issue view 3676 --repo {REPO} --json createdAt,closedByPullRequestsReferences")
        with self.assertRaises(github.Absent):
            self.hub.closers(REPO, 5)

    def test_a_repos_branches_are_read_over_every_page(self):
        branch = lambda name, sha: {"name": name, "commit": {"sha": sha * 40}, "protected": False}
        self.replies([[branch("master", "0"), branch("fix/a", "a")], [branch("fix/b", "b")]], None)
        self.assertEqual(self.hub.branches(FORK), {"master": "0" * 40, "fix/a": "a" * 40, "fix/b": "b" * 40})
        self.assertEqual(self.hub.branches(FORK), {})
        self.assertEqual(self.ran(), [f"api --paginate --slurp repos/{FORK}/branches"] * 2)

    def test_a_repo_names_its_default_branch(self):
        self.replies({"default_branch": "master", "permissions": {}}, {})
        self.assertEqual((self.hub.default_branch(FORK), self.hub.default_branch(FORK)), ("master", ""))
        self.assertEqual(self.ran(), [f"api repos/{FORK}"] * 2)

    def test_a_fork_is_synced_with_its_source_and_never_forced(self):
        self.replies("", {"err": "can't sync because there are diverging changes"})
        self.hub.sync_fork(FORK, source=REPO, branch="master")
        with self.assertRaises(github.GhError) as stop:
            self.hub.sync_fork(FORK, source=REPO, branch="master")
        self.assertEqual(str(stop.exception), f"gh repo sync {FORK} --source ...: can't sync because there are diverging changes")
        self.assertEqual(self.ran(), [f"repo sync {FORK} --source {REPO} --branch master"] * 2)

    def ref(self, sha):
        return {"ref": "refs/heads/x", "object": {"sha": sha * 40, "type": "commit"}}

    def test_a_branch_is_dropped_only_after_its_head_is_read_again(self):
        read, delete = f"api repos/{FORK}/git/ref/heads/", f"api -X DELETE repos/{FORK}/git/refs/heads/"
        self.replies(self.ref("a"), "")
        self.assertEqual(self.hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.DROPPED))
        self.assertEqual(self.ran(), [read + "fix/a", delete + "fix/a"])
        self.replies(self.ref("b"))  # it moved since it was judged, so it stays
        self.assertEqual(self.hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.MOVED, now="b" * 40))
        self.assertEqual(self.ran(), [read + "fix/a"])
        self.replies({"err": "gh: Not Found (HTTP 404)"})  # someone else deleted it first
        self.assertEqual(self.hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.GONE))
        self.assertEqual(self.ran(), [read + "fix/a"])
        self.replies({})  # an answer with no SHA in it is no branch
        self.assertEqual(self.hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.GONE))

    def test_a_branch_that_cant_be_read_is_not_dropped_and_a_404_in_its_name_is_not_githubs(self):
        self.replies({"err": "HTTP 500: Server Error"})
        self.assertEqual(self.hub.drop_branch(FORK, "fix/404", "a" * 40), github.Dropped(
            github.UNREAD, error=f"gh api repos/{FORK}/git/ref/heads/fix/404: HTTP 500: Server Error"))
        self.assertEqual(len(self.calls()), 1)
        self.replies({"err": "HTTP 500: Not Found in the cache"})  # only GitHub's own 404 says the branch is gone
        self.assertEqual(self.hub.drop_branch(FORK, "fix/a", "a" * 40).outcome, github.UNREAD)
        self.assertEqual(len(self.calls()), 1)

    def test_a_branch_name_with_url_characters_is_encoded_in_both_paths(self):
        self.replies(self.ref("a"), "")  # a # or ? would cut the path short at another branch
        self.assertEqual(self.hub.drop_branch(FORK, "fix/a#1?", "a" * 40).outcome, github.DROPPED)
        self.assertEqual(self.ran(), [f"api repos/{FORK}/git/ref/heads/fix/a%231%3F",
                                      f"api -X DELETE repos/{FORK}/git/refs/heads/fix/a%231%3F"])

    def test_a_copy_is_dropped_only_while_its_source_still_has_the_branch_at_the_same_sha(self):
        up, mine = f"api repos/{REPO}/git/ref/heads/feat/x", f"api repos/{FORK}/git/ref/heads/feat/x"
        self.replies(self.ref("a"), self.ref("a"), "")
        self.assertEqual(self.hub.drop_branch(FORK, "feat/x", "a" * 40, source=REPO).outcome, github.DROPPED)
        # the source first, so the read of the branch itself is the latest one before the delete
        self.assertEqual(self.ran(), [up, mine, f"api -X DELETE repos/{FORK}/git/refs/heads/feat/x"])
        self.replies(self.ref("b"))
        self.assertEqual(self.hub.drop_branch(FORK, "feat/x", "a" * 40, source=REPO),
                         github.Dropped(github.SOURCE_MOVED, now="b" * 40))
        self.assertEqual(self.ran(), [up])
        self.replies({"err": "gh: Not Found (HTTP 404)"})
        self.assertEqual(self.hub.drop_branch(FORK, "feat/x", "a" * 40, source=REPO), github.Dropped(github.SOURCE_MOVED))
        self.assertEqual(self.ran(), [up])
        self.replies({"err": "HTTP 401: Bad credentials"})
        self.assertEqual(self.hub.drop_branch(FORK, "feat/x", "a" * 40, source=REPO),
                         github.Dropped(github.UNREAD, error=f"gh {up}: HTTP 401: Bad credentials"))
        self.assertEqual(self.ran(), [up])

    def test_a_failed_delete_is_tried_once_and_judged_by_reading_the_branch_again(self):
        delete = f"api -X DELETE repos/{FORK}/git/refs/heads/fix/a"
        failed = f"gh {delete}: HTTP 502"
        drop = lambda: self.hub.drop_branch(FORK, "fix/a", "a" * 40)
        self.replies(self.ref("a"), {"err": "HTTP 502"}, self.ref("a"))  # transient, yet a delete isn't tried again
        self.assertEqual(drop(), github.Dropped(github.REFUSED, error=failed))
        self.assertEqual((self.ran()[1:2], len(self.calls()), self.waits), ([delete], 3, []))
        self.replies(self.ref("a"), {"err": "HTTP 502"}, {"err": "gh: Not Found (HTTP 404)"})  # it went through anyway
        self.assertEqual(drop(), github.Dropped(github.DROPPED))
        self.replies(self.ref("a"), {"err": "HTTP 422: Reference update failed"}, self.ref("9"))
        self.assertEqual(drop(), github.Dropped(github.MOVED, now="9" * 40))
        self.replies(self.ref("a"), {"err": "HTTP 502"}, {"err": "HTTP 401: Bad credentials"})  # unread counts as still there
        self.assertEqual(drop(), github.Dropped(github.REFUSED, error=failed))


    def test_gh_says_its_own_version_and_a_gh_that_cant_start_is_an_error(self):
        self.replies("gh version 2.108.0 (2026-12-16)\nhttps://github.com/cli/cli/releases/tag/v2.108.0\n", {"err": "no such gh"})
        self.assertTrue(self.hub.version().startswith("gh version 2.108.0 (2026-12-16)\n"))
        with self.assertRaises(github.GhError) as stop:
            self.hub.version()
        self.assertEqual((str(stop.exception), self.ran()), ("gh --version: no such gh", ["--version", "--version"]))

    def test_the_rate_limits_are_the_calls_left_in_each_budget(self):
        self.replies({"resources": {"core": {"limit": 5000, "remaining": 4990, "used": 10}, "graphql": {"remaining": 0}},
                      "rate": {"remaining": 4990}})
        self.assertEqual(self.hub.rate_limits(), {"core": 4990, "graphql": 0})
        self.assertEqual(self.ran(), ["api rate_limit"])

    def test_a_branchs_commit_sha_is_asked_of_the_commits_route_and_a_missing_one_is_absent(self):
        self.replies("2" * 40 + "\n", {"err": "gh: No commit found for SHA: gone (HTTP 422)"}, {"err": "gh: Not Found (HTTP 404)"})
        self.assertEqual(self.hub.commit_sha(REPO, "master"), "2" * 40)
        with self.assertRaises(github.GhError) as stop:
            self.hub.commit_sha(REPO, "gone")
        self.assertNotIsInstance(stop.exception, github.Absent)
        self.assertEqual(str(stop.exception), "gh api -H Accept: application/vnd.github.sha "
                                              f"repos/{REPO}/commits/gone: gh: No commit found for SHA: gone (HTTP 422)")
        with self.assertRaises(github.Absent):
            self.hub.commit_sha("no/repo", "main")
        self.assertEqual(self.ran()[0], f"api -H Accept: application/vnd.github.sha repos/{REPO}/commits/master")

    def test_a_tree_lists_each_files_blob_and_one_github_cut_short_is_refused(self):
        entries = [{"path": "AGENTS.md", "type": "blob", "sha": "a" * 40}, {"path": ".github", "type": "tree", "sha": "b" * 40},
                   {"path": ".github/labeler.yml", "type": "blob", "sha": "c" * 40}]
        self.replies({"truncated": False, "tree": entries}, {"truncated": True, "tree": entries})
        self.assertEqual(self.hub.tree(REPO, "1" * 40), {"AGENTS.md": "a" * 40, ".github/labeler.yml": "c" * 40})
        with self.assertRaises(github.GhError) as stop:  # a file missing from a cut-off list would read as deleted
            self.hub.tree(REPO, "1" * 40)
        self.assertEqual(str(stop.exception), f"the tree of {REPO} at 111111111111 is too big to list in one call")
        self.assertEqual(self.ran()[0], f"api repos/{REPO}/git/trees/{'1' * 40}?recursive=1")

    def test_the_commits_a_head_adds_are_read_over_every_page_and_those_of_a_path_carry_their_commit_date(self):
        row = lambda sha, date: {"sha": sha, "parents": [{}], "commit": {"message": "m", "committer": {"date": date}}}
        self.replies("a" * 40 + "\n" + "b" * 40 + "\n" + "c" * 40 + "\n", "",  # gh prints each page's SHAs one after another
                     [row("b" * 40, "2026-11-29T12:00:00Z")], None)
        self.assertEqual(self.hub.added_commits(REPO, "1" * 40, "2" * 40), ("a" * 40, "b" * 40, "c" * 40))
        self.assertEqual(self.hub.added_commits(REPO, "1" * 40, "1" * 40), ())
        self.assertEqual(self.hub.commits(REPO, "2" * 40, path="AGENTS.md", limit=100),
                         (github.Commit("b" * 40, "m", 1, "", "2026-11-29T12:00:00Z"),))
        self.assertEqual(self.hub.commits(REPO, "2" * 40, path=".github/labeler.yml", limit=100), ())
        self.assertEqual(self.ran(), [
            f"api --paginate repos/{REPO}/compare/{'1' * 40}...{'2' * 40}?per_page=100 --jq .commits[].sha",
            f"api --paginate repos/{REPO}/compare/{'1' * 40}...{'1' * 40}?per_page=100 --jq .commits[].sha",
            f"api repos/{REPO}/commits?sha={'2' * 40}&path=AGENTS.md&per_page=100",
            f"api repos/{REPO}/commits?sha={'2' * 40}&path=.github/labeler.yml&per_page=100"])

    def test_prs_are_listed_for_what_they_say_in_one_lean_list_that_is_taken_as_long_as_it_comes(self):
        row = lambda n, **more: {"number": n, "title": f"[FIX][a][Fix {n}]", "body": "Closes #3", "state": "OPEN",  # noqa: E731
                                 "author": {"login": "out"}, "createdAt": "2026-12-06T16:00:00Z", "additions": 4,
                                 "deletions": 1, **more}
        self.replies([row(9), row(8, body=None, author=None, state="MERGED")], None, [row(n) for n in (3, 2, 1)])
        self.assertEqual(self.hub.pr_texts(REPO, state="all", since="2026-12-06T15:00:00Z", limit=500), [
            github.PR(repo=REPO, number=9, url=f"https://github.com/{REPO}/pull/9", title="[FIX][a][Fix 9]", body="Closes #3",
                      author="out", created="2026-12-06T16:00:00Z", additions=4, deletions=1),
            github.PR(repo=REPO, number=8, url=f"https://github.com/{REPO}/pull/8", state="MERGED", title="[FIX][a][Fix 8]",
                      created="2026-12-06T16:00:00Z", additions=4, deletions=1)])
        self.assertEqual(self.hub.pr_texts(REPO, state="merged", limit=5000), [])
        self.assertEqual(len(self.hub.pr_texts(REPO, limit=3)), 3)  # no refusal at the limit
        fields = "number,title,body,state,author,createdAt,additions,deletions"
        self.assertEqual(self.ran(), [
            f"pr list --repo {REPO} --state all --limit 500 --search created:>=2026-12-06T15:00:00Z --json {fields}",
            f"pr list --repo {REPO} --state merged --limit 5000 --json {fields}",
            f"pr list --repo {REPO} --state open --limit 3 --json {fields}"])

    def test_issues_are_listed_without_their_bodies_and_a_full_list_is_taken_too(self):
        row = lambda n, **more: {"number": n, "title": f"[BUG][x][{n}]", "url": f"https://github.com/{REPO}/issues/{n}",  # noqa: E731
                                 "state": "OPEN", "author": {"login": "kyegomez"}, "createdAt": "2026-12-06T15:00:00Z",
                                 "closedAt": None, "labels": [], "assignees": [], **more}
        self.replies([row(5, labels=[{"name": "bug"}], assignees=[{"login": "a"}, {"login": "b"}]),
                      row(4, state="CLOSED", closedAt="2026-12-06T16:00:00Z", author=None)], None, [row(n) for n in (2, 1)])
        self.assertEqual(self.hub.lean_issues(REPO, author="kyegomez", state="all", since="2026-12-06T14:00:00Z", limit=200), [
            github.Issue(repo=REPO, number=5, url=f"https://github.com/{REPO}/issues/5", title="[BUG][x][5]", author="kyegomez",
                         labels=("bug",), created="2026-12-06T15:00:00Z", assignees=("a", "b")),
            github.Issue(repo=REPO, number=4, url=f"https://github.com/{REPO}/issues/4", state="CLOSED", title="[BUG][x][4]",
                         created="2026-12-06T15:00:00Z", closed="2026-12-06T16:00:00Z")])
        self.assertEqual(self.hub.lean_issues(REPO, limit=500), [])
        self.assertEqual(len(self.hub.lean_issues(REPO, limit=2)), 2)
        fields = "number,title,url,state,author,createdAt,closedAt,labels,assignees"
        self.assertEqual(self.ran(), [
            f"issue list --repo {REPO} --author kyegomez --state all --limit 200 --search created:>=2026-12-06T14:00:00Z --json {fields}",
            f"issue list --repo {REPO} --state open --limit 500 --json {fields}",
            f"issue list --repo {REPO} --state open --limit 2 --json {fields}"])

    def test_who_merged_since_a_day_is_asked_without_the_files(self):
        self.replies([{"author": {"login": "ayaan"}, "mergedAt": "2026-12-02T10:00:00Z"},
                      {"author": None, "mergedAt": "2026-12-01T10:00:00Z"}], [{"author": {"login": "a"}, "mergedAt": "x"}] * 2)
        self.assertEqual(self.hub.merge_authors(REPO, "2026-12-01"), [
            github.PR(repo=REPO, state="MERGED", author="ayaan", merged="2026-12-02T10:00:00Z"),
            github.PR(repo=REPO, state="MERGED", merged="2026-12-01T10:00:00Z")])
        self.assertEqual(len(self.hub.merge_authors(REPO, "2026-12-01", limit=2)), 2)
        self.assertEqual(self.ran(), [
            f"pr list --repo {REPO} --state merged --limit 1000 --search merged:>=2026-12-01 --json author,mergedAt",
            f"pr list --repo {REPO} --state merged --limit 2 --search merged:>=2026-12-01 --json author,mergedAt"])


class InMemory(unittest.TestCase):
    def test_a_search_finds_what_was_stated_for_that_query_and_nothing_else(self):
        seven, eight = github.PR(repo=REPO, number=7), github.PR(repo=REPO, number=8, state="CLOSED")
        hub = github.Memory(prs=[seven], searches={github.query(author="@me", state="open"): [seven],
                                                    github.query(author="@me", created=...): [seven, eight],
                                                    github.query(repo=REPO, search="arun"): [eight, seven]})
        self.assertEqual(hub.search(author="@me", state="open"), [seven])
        self.assertEqual(hub.search(author="@me", created=">=2026-12-24"), [seven, eight])  # ... stands for any date
        hub.searches[github.query(author="@me", merged=lambda bound: bound.startswith(">="))] = [eight]
        self.assertEqual(hub.search(author="@me", merged=">=2026-12-30T08:00:00Z"), [eight])  # a function judges the value
        with self.assertRaises(github.Unseeded):
            hub.search(author="@me", merged="<=2026-12-30T08:00:00Z")
        self.assertEqual(hub.prs(REPO, state="all", search="arun"), [eight, seven])
        self.assertEqual(hub.prs(REPO, state="all", search="arun", limit=1), [eight])
        self.assertEqual(hub.prs(REPO, search="arun"), [seven])  # the state still narrows what the search found
        for unstated in (lambda: hub.search(owner="Kpeguero16", state="open"), lambda: hub.search(author="@me"),
                         lambda: hub.prs(REPO, search="run")):
            with self.assertRaises(github.Unseeded):  # it can't work out what GitHub's search would find
                unstated()

    def test_prs_narrow_by_author_and_limit_and_a_branchs_open_pr_is_found_by_its_owner(self):
        hub = github.Memory(prs=[github.PR(repo=REPO, number=n, author=who, head_owner=who, branch="fix")
                                 for n, who in ((1, "Kpeguero16"), (2, "other"), (3, "Kpeguero16"))])
        self.assertEqual([p.number for p in hub.prs(REPO, author="Kpeguero16")], [3, 1])
        self.assertEqual([p.number for p in hub.prs(REPO, limit=2)], [3, 2])
        self.assertEqual(hub.open_pr_from(REPO, "other:fix").number, 2)
        self.assertIsNone(hub.open_pr_from(REPO, "nobody:fix"))

    def test_answers_in_turn_change_between_reads_and_a_view_is_the_readers_own_copy(self):
        running, done = (github.Check("build", "pending"),), (github.Check("build", "pass"),)
        hub = github.Memory(checks={(REPO, 7): github.InTurn(running, done)},
                            views={(REPO, 7): {"number": 7, "labels": []}})
        self.assertEqual([hub.checks(REPO, 7) for _ in range(3)], [running, done, done])
        hub.view(REPO, 7)["labels"].append("changed by the reader")
        self.assertEqual(hub.view(REPO, "7"), {"number": 7, "labels": []})

    def test_my_open_prs_come_with_the_commits_stated_for_each(self):
        commit = github.Commit("a" * 40, "one")
        hub = github.Memory(prs=[github.PR(repo=REPO, number=7, author="Kpeguero16", body="b"),
                                 github.PR(repo=REPO, number=8, author="other"),
                                 github.PR(repo=REPO, number=9, author="Kpeguero16", state="MERGED")],
                            commits={(REPO, 7): (commit,)})
        self.assertEqual(hub.open_pr_commits(REPO, "Kpeguero16"), [github.PRCommits(hub.pr(REPO, 7), (commit,), 1)])
        self.assertEqual(hub.pr_commits(REPO, 7), (commit,))
        hub.cut_off[REPO, 7] = 120  # GitHub gave the first of its 120 commits
        self.assertEqual(hub.open_pr_commits(REPO, "Kpeguero16")[0].total, 120)

    def test_a_pr_over_rest_is_the_same_pr_and_fails_on_its_own(self):
        hub = github.Memory(prs=[github.PR(repo=REPO, number=7)])
        hub.fail("pr", REPO, "GraphQL: API rate limit exceeded")
        self.assertEqual(hub.pr_over_rest(REPO, 7).number, 7)  # REST has its own budget
        hub.fail("pr_over_rest", REPO, "HTTP 502")
        with self.assertRaisesRegex(github.GhError, "HTTP 502"):
            hub.pr_over_rest(REPO, 7)

    def test_a_pr_fact_nobody_stated_is_an_error_except_where_none_is_an_answer(self):
        hub = github.Memory(history={(REPO, "master"): (github.Commit("f" * 40), github.Commit("e" * 40))},
                            logs={(REPO, 11): "FAILED tests/a.py::test_x"})
        self.assertEqual((hub.review_comments(REPO, 7), hub.check_runs(REPO, "f" * 40)), ((), ()))
        self.assertEqual(([c.sha[0] for c in hub.commits(REPO, "master", limit=1)], hub.job_log(REPO, "11")),
                         (["f"], "FAILED tests/a.py::test_x"))
        for read in (lambda: hub.view(REPO, 7), lambda: hub.activity(f"https://github.com/{REPO}/pull/7"),
                     lambda: hub.diff(REPO, 7), lambda: hub.checks(REPO, 7),
                     lambda: hub.pr_commits(REPO, 7), lambda: hub.commits(REPO, "main"), lambda: hub.job_log(REPO, 12)):
            with self.assertRaises(github.Unseeded):
                read()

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

    def test_a_dropped_branch_is_gone_from_every_later_read_and_is_kept_in_a_list(self):
        hub = github.Memory(heads={(FORK, "fix/a"): "a" * 40, (FORK, "master"): "0" * 40, (REPO, "master"): "0" * 40})
        self.assertEqual(hub.branches(FORK), {"fix/a": "a" * 40, "master": "0" * 40})
        self.assertEqual(hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.DROPPED))
        self.assertEqual((hub.branches(FORK), hub.dropped), ({"master": "0" * 40}, [(FORK, "fix/a", "a" * 40)]))
        with self.assertRaises(github.Absent):
            hub.head(FORK, "fix/a")
        self.assertEqual(hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.GONE))
        self.assertEqual(hub.drop_branch(FORK, "master", "1" * 40), github.Dropped(github.MOVED, now="0" * 40))
        self.assertEqual((hub.branches(FORK), len(hub.dropped), hub.branches("nobody/none")), ({"master": "0" * 40}, 1, {}))

    def test_a_branch_can_move_or_go_between_the_list_and_the_drop(self):
        hub = github.Memory(heads={(FORK, b): c * 40 for b, c in (("fix/a", "a"), ("fix/b", "b"), ("fix/c", "c"))} |
                            {(REPO, "fix/c"): "c" * 40},
                            moves={(FORK, "fix/a"): "1" * 40, (FORK, "fix/b"): None, (REPO, "fix/c"): None})
        self.assertEqual(hub.branches(FORK)["fix/a"], "a" * 40)  # the list is read before anything moves
        self.assertEqual(hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.MOVED, now="1" * 40))
        self.assertEqual(hub.drop_branch(FORK, "fix/b", "b" * 40), github.Dropped(github.GONE))
        self.assertEqual(hub.drop_branch(FORK, "fix/c", "c" * 40, source=REPO), github.Dropped(github.SOURCE_MOVED))
        self.assertEqual((hub.dropped, hub.branches(FORK)), ([], {"fix/a": "1" * 40, "fix/c": "c" * 40}))

    def test_a_delete_can_be_refused_or_land_without_an_answer_and_a_read_can_fail(self):
        hub = github.Memory(heads={(FORK, b): c * 40 for b, c in (("fix/a", "a"), ("fix/b", "b"), ("fix/c", "c"))},
                            refused={(FORK, "fix/a"): "HTTP 422", (FORK, "fix/c"): "HTTP 422"},
                            unanswered={(FORK, "fix/b"): "timed out after 120s"},
                            moves={(FORK, "fix/c"): github.InTurn("c" * 40, "9" * 40)})  # it moves as the delete fails
        self.assertEqual(hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.REFUSED, error="HTTP 422"))
        self.assertEqual(hub.drop_branch(FORK, "fix/b", "b" * 40), github.Dropped(github.DROPPED))
        self.assertEqual(hub.drop_branch(FORK, "fix/c", "c" * 40), github.Dropped(github.MOVED, now="9" * 40))
        self.assertEqual((hub.dropped, sorted(hub.branches(FORK))), ([(FORK, "fix/b", "b" * 40)], ["fix/a", "fix/c"]))
        hub.fail("head", FORK, "HTTP 500")
        self.assertEqual(hub.drop_branch(FORK, "fix/a", "a" * 40), github.Dropped(github.UNREAD, error="HTTP 500"))

    def test_every_pr_refuses_a_list_as_long_as_its_limit_as_gh_would(self):
        hub = github.Memory(prs=[github.PR(repo=REPO, number=n, author="Kpeguero16" if n % 2 else "other",
                                           state="MERGED" if n > 2 else "OPEN") for n in range(1, 5)])
        self.assertEqual([p.number for p in hub.every_pr(REPO, author="Kpeguero16", state="all", limit=3)], [3, 1])
        self.assertEqual([p.number for p in hub.every_pr(REPO)], [2, 1])
        with self.assertRaises(github.GhError) as stop:
            hub.every_pr(REPO, state="all", limit=4)
        self.assertEqual(str(stop.exception), f"gh pr list --repo {REPO} --state all hit its limit of 4")

    def test_an_authors_prs_carry_what_was_stated_of_each_and_are_cut_at_the_limit(self):
        said = github.Activity(review_decision="CHANGES_REQUESTED", comments=(github.Comment("kyegomez", "t", "split it"),))
        mine = [github.PR(repo=REPO, number=n, author="Kpeguero16", state=state)
                for n, state in ((1, "MERGED"), (2, "CLOSED"), (3, "OPEN"))]
        hub = github.Memory(prs=[*mine, github.PR(repo=REPO, number=4, author="other")], activities={(REPO, 2): said})
        found = hub.authored(REPO, "Kpeguero16")
        self.assertEqual([(a.pr, a.review_decision) for a in found],
                         [(mine[2], ""), (mine[1], "CHANGES_REQUESTED"), (mine[0], "")])
        self.assertEqual([a.pr.number for a in hub.authored(REPO, "Kpeguero16", limit=2)], [3, 2])  # no refusal
        self.assertEqual((hub.said(REPO, 2).comments, hub.said(REPO, 3)), (said.comments, github.Activity()))
        with self.assertRaises(github.Absent):
            hub.said(REPO, 9)
        self.assertEqual(hub.authored(FORK, "Kpeguero16"), [])
        hub.fail("authored", REPO, "HTTP 502")
        with self.assertRaisesRegex(github.GhError, "HTTP 502"):
            hub.authored(REPO, "Kpeguero16")

    def test_the_merges_since_a_day_go_by_the_utc_day_each_merged_on(self):
        hub = github.Memory(prs=[github.PR(repo=REPO, number=1, state="MERGED", merged="2026-11-30T23:59:59Z"),
                                 github.PR(repo=REPO, number=2, state="MERGED", merged="2026-12-01T00:00:00Z"),
                                 github.PR(repo=REPO, number=3, state="MERGED", merged="2026-12-05T00:00:00Z"),
                                 github.PR(repo=REPO, number=4, state="CLOSED", closed="2026-12-05T00:00:00Z"),
                                 github.PR(repo=REPO, number=5)], changed={(REPO, 2): ["swarms/a.py"]})
        self.assertEqual([(m.pr.number, m.files) for m in hub.merged_since(REPO, "2026-12-01")],
                         [(3, ()), (2, ("swarms/a.py",))])
        self.assertEqual([m.pr.number for m in hub.merged_since(REPO, "2026-11-01", limit=2)], [3, 2])

    def test_an_issues_closers_are_stated_and_asking_for_any_other_is_an_error(self):
        closers = github.Closers("2026-11-22T22:06:00Z", (f"https://github.com/{REPO}/pull/3696",))
        hub = github.Memory(closers={(REPO, 3676): closers})
        self.assertEqual(hub.closers(REPO, "3676"), closers)
        with self.assertRaises(github.Unseeded):
            hub.closers(REPO, 1)
        hub.fail("closers", REPO, "HTTP 502")
        with self.assertRaises(github.GhError):
            hub.closers(REPO, 3676)

    def test_a_default_branch_is_stated_a_sync_is_kept_and_a_failure_may_be_any_error(self):
        hub = github.Memory(defaults={FORK: "master"}, heads={(REPO, "master"): "1" * 40, (FORK, "master"): "0" * 40})
        self.assertEqual(hub.default_branch(FORK), "master")
        with self.assertRaises(github.Unseeded):
            hub.default_branch(REPO)
        hub.sync_fork(FORK, source=REPO, branch="master")
        self.assertEqual((hub.synced, hub.head(FORK, "master")), ([(FORK, REPO, "master")], "1" * 40))
        hub.fail("sync_fork", FORK, "diverging changes")
        with self.assertRaisesRegex(github.GhError, "diverging"):
            hub.sync_fork(FORK, source=REPO, branch="master")
        hub.fail("branches", FORK, RuntimeError("boom"))  # not GitHub's answer: a bug, which nothing catches
        with self.assertRaises(RuntimeError):
            hub.branches(FORK)
        self.assertEqual(len(hub.synced), 1)


    def test_a_tree_is_the_files_stated_at_a_ref_and_two_refs_agree_only_on_the_same_text(self):
        hub = github.Memory(heads={(REPO, "master"): "2" * 40}, files={
            (REPO, "AGENTS.md", "1" * 40): "old\n", (REPO, "AGENTS.md", "2" * 40): "new\n",
            (REPO, "README.md", "1" * 40): "same\n", (REPO, "README.md", "2" * 40): "same\n", (FORK, "x.md", "2" * 40): ""})
        old, new = hub.tree(REPO, "1" * 40), hub.tree(REPO, "2" * 40)
        self.assertEqual((sorted(old), sorted(new)), (["AGENTS.md", "README.md"],) * 2)
        self.assertEqual((old["README.md"] == new["README.md"], old["AGENTS.md"] == new["AGENTS.md"]), (True, False))
        with self.assertRaises(github.Unseeded):
            hub.tree(REPO, "3" * 40)
        self.assertEqual(hub.commit_sha(REPO, "master"), "2" * 40)
        with self.assertRaises(github.GhError) as stop:
            hub.commit_sha(REPO, "gone")
        self.assertNotIsInstance(stop.exception, github.Absent)  # as Gh: GitHub answers 422 there, not 404

    def test_added_commits_come_from_the_comparison_and_a_paths_history_is_stated_on_its_own(self):
        one, two = github.Commit("a" * 40, committed="2026-11-29T12:00:00Z"), github.Commit("b" * 40)
        hub = github.Memory(comparisons={(REPO, "old", "new"): github.Comparison(commits=(one, two))},
                            history={(REPO, "new"): (two, one), (REPO, "new", "AGENTS.md"): (one,)})
        self.assertEqual(hub.added_commits(REPO, "old", "new"), ("a" * 40, "b" * 40))
        self.assertEqual((hub.commits(REPO, "new"), hub.commits(REPO, "new", path="AGENTS.md")), ((two, one), (one,)))
        for read in (lambda: hub.added_commits(REPO, "new", "old"), lambda: hub.commits(REPO, "new", path="CLAUDE.md"),
                     hub.version, hub.rate_limits):
            with self.assertRaises(github.Unseeded):
                read()
        hub = github.Memory(version="gh version 2.108.0\n", limits={"core": 1})
        self.assertEqual((hub.version(), hub.rate_limits()), ("gh version 2.108.0\n", {"core": 1}))

    def test_lean_lists_go_by_state_author_and_the_time_each_was_created_and_are_cut_at_the_limit(self):
        issue = lambda n, at, **more: github.Issue(**{"repo": REPO, "number": n, "body": "long", "author": "kyegomez", "created": at, **more})
        pr = lambda n, at, **more: github.PR(repo=REPO, number=n, created=at, **more)
        hub = github.Memory(
            issues=[issue(1, "2026-12-01T00:00:00Z"), issue(2, "2026-12-02T00:00:00Z", state="CLOSED"),
                    issue(3, "2026-12-03T00:00:00Z"), issue(4, "2026-12-03T00:00:00Z", author="x")],
            prs=[pr(5, "2026-12-01T00:00:00Z"), pr(6, "2026-12-02T00:00:00Z", state="MERGED", author="a", merged="2026-12-03T01:00:00Z"),
                 pr(7, "2026-12-03T00:00:00Z", state="CLOSED"), pr(8, "2026-12-03T00:00:00Z")])
        numbers = lambda found: [x.number for x in found]
        self.assertEqual(numbers(hub.lean_issues(REPO, limit=9)), [4, 3, 1])
        self.assertEqual(numbers(hub.lean_issues(REPO, author="kyegomez", state="all", since="2026-12-02T00:00:00Z", limit=9)), [3, 2])
        self.assertEqual((numbers(hub.lean_issues(REPO, limit=2)), hub.lean_issues(REPO, limit=1)[0].body), ([4, 3], ""))
        self.assertEqual(numbers(hub.pr_texts(REPO, limit=9)), [8, 5])
        self.assertEqual(numbers(hub.pr_texts(REPO, state="all", since="2026-12-02T00:00:00Z", limit=9)), [8, 7, 6])
        self.assertEqual((numbers(hub.pr_texts(REPO, state="merged", limit=9)), numbers(hub.pr_texts(REPO, state="all", limit=1))), ([6], [8]))
        self.assertEqual(numbers(hub.merge_authors(REPO, "2026-12-03")), [6])
        self.assertEqual(hub.merge_authors(REPO, "2026-12-04"), [])

if __name__ == "__main__":
    unittest.main()
