"""The GitHub facts the swarms workflow reads and the writes it makes, behind one interface.

`GitHub` is the interface. `Gh` answers it by running the gh CLI, and holds every gh command line and the
retries. `Memory` answers it from data a test states, and applies each write to that data so a later read
sees it. Callers get the named values below in the glossary's terms, not gh's JSON. The one exception is
view(): the record the standup's facts files hold, which is written as gh printed it and judged by nobody here.

There is no instance at module level (docs/adr/0001-no-active-target.md): swarms.py's main() makes one `Gh`
and passes it down as `hub`, beside the Target.

The publish path, the PR facts that status, the standup, ci, competition, copies and models read, all of prune
and what the Ledger sync reads are here so far, with what the rules watch, the picks and doctor will read. Those
three still use swarms.py's own gh().
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

# Every retry and poll wait goes through these two, so a test replaces them and nothing else. A test that
# replaces time.sleep itself also replaces the sleep subprocess polls a child with.
sleep = time.sleep
clock = time.monotonic


class GhError(RuntimeError):
    """GitHub refused a call or couldn't be reached. The text starts with the gh command that failed."""


class Absent(GhError):
    """The thing asked for isn't there: a 404. The text is still gh's."""


class RealGhRefused(Exception):
    """The real gh was about to run while NO_REAL_GH is set. Not a GhError, so no caller takes it for GitHub's answer."""


# The tests set this, so no test can reach GitHub, in its own process or in a swarms.py it starts. On
# 2026-12-31 a test that called main() with no hub opened a real issue on kyegomez/swarms.
NO_REAL_GH = "SWARMS_NO_REAL_GH"


def refuse_real_gh(program, args) -> None:
    """Raise when `program` is the real gh and the environment forbids it."""
    if os.environ.get(NO_REAL_GH) and tuple(program) == ("gh",):
        raise RealGhRefused(f"{NO_REAL_GH} is set, so gh {' '.join(map(str, args[:3]))} was not run; "
                            "a test must give a github.Memory as the hub, or replace swarms.gh")


# Failures worth one more try. Nov 4's status run died on a connection reset, and a
# Mac out of local ports says "can't assign requested address".
TRANSIENT = re.compile(
    r"can't assign requested address|connection reset|unexpected EOF|i/o timeout|"
    r"TLS handshake timeout|HTTP 50[234]|timed out|temporarily unavailable|"
    r"stream error|GOAWAY|connection refused",
    re.I,
)
NOT_THERE = re.compile(r"HTTP 404|Not Found|Could not resolve to a")
# Repo permissions that may set labels on an issue or a PR.
LABELERS = ("triage", "push", "maintain", "admin")
API_PATCH = "gh-api-patch"  # a Profile's body_edit for a repo where gh pr edit fails
# every_pr() asks for this many and refuses a list that long: GitHub may have cut it off.
WHOLE_LIMIT = 1000
# authored(), merged_since() and merge_authors() ask for this many and take a list that long as it comes.
LIST_LIMIT = 1000


# ---------------------------------------------------------------- the named values


@dataclass(frozen=True)
class PR:
    """A pull request. `state` is OPEN, CLOSED or MERGED, `head_owner` the login that owns the fork it comes
    from, `branch` and `sha` its head, and `created`, `updated`, `merged` and `closed` GitHub's timestamps, ""
    for none. A PR that a search found has no head, base or size."""

    repo: str = ""
    number: int = 0
    url: str = ""
    state: str = "OPEN"
    title: str = ""
    body: str = ""
    author: str = ""
    draft: bool = False
    labels: tuple[str, ...] = ()
    head_owner: str = ""
    branch: str = ""
    sha: str = ""
    base: str = ""
    created: str = ""
    merged: str = ""
    closed: str = ""
    updated: str = ""
    additions: int = 0
    deletions: int = 0


@dataclass(frozen=True)
class Commit:
    """A commit: its message, how many parents it has, when it was written, which is the author date, the one
    a rebase keeps, and when it was committed, which a rebase moves."""

    sha: str = ""
    message: str = ""
    parents: int = 1
    written: str = ""
    committed: str = ""


@dataclass(frozen=True)
class Comparison:
    """A head against a base: how far ahead and behind it is, the commit both come from, and the commits and
    file paths the head adds. `patch` is the same change as a unified diff, when it was asked for."""

    ahead: int = 0
    behind: int = 0
    merge_base: str = ""
    commits: tuple[Commit, ...] = ()
    files: tuple[str, ...] = ()
    patch: str = ""


@dataclass(frozen=True)
class Issue:
    """An issue. `state` is OPEN or CLOSED. GitHub numbers PRs with issues and answers for a PR's number too;
    `is_pr` says so. `created` and `closed` are GitHub's timestamps, "" for none, and `assignees` the logins it
    is assigned to; issues() reads none of the three."""

    repo: str = ""
    number: int = 0
    url: str = ""
    state: str = "OPEN"
    title: str = ""
    body: str = ""
    author: str = ""
    labels: tuple[str, ...] = ()
    is_pr: bool = False
    created: str = ""
    closed: str = ""
    assignees: tuple[str, ...] = ()


@dataclass(frozen=True)
class Check:
    """One check on a PR's head. `outcome` is pass, fail, pending or skip, and `job` the id of its GitHub
    Actions job, "" when it has none. `context` marks a commit status, which has no job and isn't a run: one
    that is pending has nothing running that could finish."""

    name: str = ""
    outcome: str = "fail"
    job: str = ""
    context: bool = False

    @property
    def running(self) -> bool:
        """A check run that hasn't finished."""
        return self.outcome == "pending" and not self.context

    @property
    def passed(self) -> bool:
        """It succeeded, was neutral or was skipped."""
        return self.outcome in ("pass", "skip")


@dataclass(frozen=True)
class Run:
    """A check run on a commit: `status` is queued, in_progress or completed, and `conclusion` GitHub's word for
    how it ended, "" until it has."""

    id: int = 0
    name: str = ""
    status: str = "completed"
    conclusion: str = ""


@dataclass(frozen=True)
class Comment:
    """A comment on a line of a PR's diff."""

    author: str = ""
    at: str = ""
    body: str = ""


@dataclass(frozen=True)
class Review:
    """A review of a PR: `state` is APPROVED, CHANGES_REQUESTED, COMMENTED, DISMISSED or PENDING."""

    author: str = ""
    state: str = ""
    at: str = ""
    body: str = ""


@dataclass(frozen=True)
class Push:
    """A commit as a PR's conversation shows it: who wrote it, when it was committed, and its first line."""

    author: str = ""
    at: str = ""
    headline: str = ""


@dataclass(frozen=True)
class Activity:
    """An open PR with where it stands and what was said and done on it, which is what status judges.

    `mergeable` is MERGEABLE, CONFLICTING or UNKNOWN, `merge_state` GitHub's merge state such as CLEAN, DIRTY or
    BLOCKED, and `review_decision` APPROVED, CHANGES_REQUESTED, REVIEW_REQUIRED or "". `comments` are those on
    the PR itself, not on lines of its diff. `latest_reviews` is each reviewer's last review and
    `review_requests` who was asked for one, by login or team.
    """

    pr: PR = PR()
    mergeable: str = ""
    merge_state: str = ""
    review_decision: str = ""
    changed_files: int = 0
    checks: tuple[Check, ...] = ()
    comments: tuple[Comment, ...] = ()
    reviews: tuple[Review, ...] = ()
    commits: tuple[Push, ...] = ()
    latest_reviews: tuple[Review, ...] = ()
    review_requests: tuple[str, ...] = ()


@dataclass(frozen=True)
class PRCommits:
    """A PR with the commits that were read for it. `total` is how many it has, which is more when GitHub cut
    the list short."""

    pr: PR = PR()
    commits: tuple[Commit, ...] = ()
    total: int = 0


@dataclass(frozen=True)
class Merged:
    """A merged PR with the paths of the files it changed."""

    pr: PR = PR()
    files: tuple[str, ...] = ()


@dataclass(frozen=True)
class Closers:
    """When an issue was opened, and the URLs of the PRs that close it."""

    opened: str = ""
    prs: tuple[str, ...] = ()


# What drop_branch() did with a branch.
DROPPED = "dropped"  # it is deleted
GONE = "gone"  # someone else had deleted it
MOVED = "moved"  # it is at another SHA now, so it stays
SOURCE_MOVED = "source-moved"  # the repo it was copied from has it at another SHA, or no longer has it
UNREAD = "unread"  # its head couldn't be read, so nothing was deleted
REFUSED = "refused"  # the delete failed and the branch is where it was


@dataclass(frozen=True)
class Dropped:
    """How drop_branch() ended. `outcome` is one of the six above, and only DROPPED says the branch was deleted.
    `now` is the SHA a branch that MOVED is at, or its source's for SOURCE_MOVED, "" when the source has no
    such branch. `error` is the failure's text for UNREAD and REFUSED."""

    outcome: str = REFUSED
    now: str = ""
    error: str = ""


def query(**what) -> tuple:
    """A search, as the qualifiers it was asked with. Memory's `searches` are keyed by it, where a value of ...
    stands for any, such as a date worked out from the clock."""
    return tuple(sorted((k, v) for k, v in what.items() if v != ""))


# ---------------------------------------------------------------- the interface


class GitHub:
    """What the workflow asks of GitHub. Every method raises GhError when GitHub refuses or can't be reached,
    and Absent, which is a GhError, when the thing isn't there."""

    def version(self) -> str:
        """What gh --version prints. It asks gh about itself, not GitHub."""
        raise NotImplementedError

    def login(self) -> str:
        """The account gh is signed in as."""
        raise NotImplementedError

    def rate_limits(self) -> dict[str, int]:
        """How many calls the account has left in each of GitHub's budgets, such as core and graphql."""
        raise NotImplementedError

    def pr(self, repo_or_url: str, number: int | str | None = None) -> PR:
        """One PR, by its URL, or by its repo and number."""
        raise NotImplementedError

    def pr_over_rest(self, repo: str, number: int | str) -> PR:
        """One PR, asked for over REST, which has its own budget."""
        raise NotImplementedError

    def prs(self, repo: str, *, state: str = "open", head: str = "", author: str = "", search: str = "",
            limit: int | None = None) -> list[PR]:
        """The repo's PRs in a state (open, closed, merged or all), newest first: from the branch `head`, by
        `author`, or matching GitHub's `search`, when given. Forks share branch names, so check `head_owner`.
        Without a `limit` gh stops at 30."""
        raise NotImplementedError

    def open_pr_from(self, repo: str, head: str) -> PR | None:
        """The open PR on `repo` from `head`, as owner:branch, or None. Over REST."""
        raise NotImplementedError

    def search(self, *, author: str = "", owner: str = "", repo: str = "", state: str = "", created: str = "",
               merged: str = "") -> list[PR]:
        """PRs across GitHub, up to 1,000: by `author` (@me is the signed-in account), on repos of `owner`, on
        one `repo`, in a `state`, `created` or `merged` in a date range as GitHub's search writes one."""
        raise NotImplementedError

    def activity(self, url: str) -> Activity:
        """An open PR, by its URL, with where it stands and what was said and done on it. One call."""
        raise NotImplementedError

    def authored(self, repo: str, author: str, *, limit: int = LIST_LIMIT) -> list[Activity]:
        """The newest `limit` PRs of `author` on a repo, in every state. A longer list is cut there and nothing
        says so. Of each, only `review_decision` and the PR's `number`, `url`, `state`, `title`, `body`,
        `created`, `merged`, `closed`, `additions` and `deletions` are promised."""
        raise NotImplementedError

    def merged_since(self, repo: str, day: str, *, limit: int = LIST_LIMIT) -> list[Merged]:
        """The PRs merged into a repo on `day`, as YYYY-MM-DD, or later, anyone's, with the files each changed.
        A list longer than `limit` is cut there and nothing says so. Of the PR only `number`, `title`, `body`,
        `author` and `merged` are promised."""
        raise NotImplementedError

    def merge_authors(self, repo: str, day: str, *, limit: int = LIST_LIMIT) -> list[PR]:
        """The PRs merged into a repo on `day` or later, as merged_since() lists them, read for who wrote each
        and when it merged: only `author` and `merged` are promised, and no files are asked for."""
        raise NotImplementedError

    def pr_texts(self, repo: str, *, limit: int, state: str = "open", since: str = "") -> list[PR]:
        """The newest `limit` PRs of a repo in a state, anyone's, for reading what each says: created at
        `since`, a timestamp, or later when given. A longer list is cut there and nothing says so. Of each PR
        only `number`, `url`, `state`, `title`, `body`, `author`, `created`, `additions` and `deletions` are
        promised."""
        raise NotImplementedError

    def said(self, repo: str, number: int | str) -> Activity:
        """What was said on a PR. Of the Activity only `comments` and `reviews` are promised."""
        raise NotImplementedError

    def closers(self, repo: str, number: int | str) -> Closers:
        """When an issue was opened and which PRs close it, on any repo."""
        raise NotImplementedError

    def view(self, repo: str, number: int | str) -> dict:
        """A PR as gh pr view prints it for VIEW_FIELDS. It is a document, not a value to judge: prs-today and
        checkout write it to the standup's facts files as it is, the skills read those files, and their format
        is CLI output. Judge a PR from pr() or activity()."""
        raise NotImplementedError

    def diff(self, repo: str, number: int | str) -> str:
        """A PR's change as a unified diff."""
        raise NotImplementedError

    def checks(self, repo: str, number: int | str) -> tuple[Check, ...]:
        """The checks on a PR's head, reruns included."""
        raise NotImplementedError

    def review_comments(self, repo: str, number: int | str) -> tuple[Comment, ...]:
        """Every comment on a line of a PR's diff."""
        raise NotImplementedError

    def pr_commits(self, repo: str, number: int | str) -> tuple[Commit, ...]:
        """Every commit of a PR."""
        raise NotImplementedError

    def open_pr_commits(self, repo: str, author: str) -> list[PRCommits]:
        """Each open PR of `author` on a repo with its commits, the first 100 of them, and how many it has. Of
        the PR only `url` and `body` are promised."""
        raise NotImplementedError

    def commits(self, repo: str, ref: str, *, path: str = "", limit: int = 10) -> tuple[Commit, ...]:
        """The newest `limit` commits up to a branch or a SHA, newest first: only those that changed `path`,
        when given."""
        raise NotImplementedError

    def commit_sha(self, repo: str, ref: str) -> str:
        """The SHA of the commit a branch names, on the repo itself. Absent when it names none."""
        raise NotImplementedError

    def added_commits(self, repo: str, base: str, head: str) -> tuple[str, ...]:
        """The SHA of every commit `head` has that `base` doesn't, however many there are."""
        raise NotImplementedError

    def tree(self, repo: str, ref: str) -> dict[str, str]:
        """Every file of a repo at a commit: {path: the SHA of its blob}. GhError for a tree too big to list
        in one call, since a file missing from a cut-off list would read as deleted."""
        raise NotImplementedError

    def check_runs(self, repo: str, sha: str) -> tuple[Run, ...]:
        """The check runs on a commit."""
        raise NotImplementedError

    def job_log(self, repo: str, job: int | str) -> str:
        """The log of a GitHub Actions job."""
        raise NotImplementedError

    def head(self, repo: str, branch: str) -> str:
        """The SHA a branch is at. Absent when the repo has no such branch."""
        raise NotImplementedError

    def every_pr(self, repo: str, *, author: str = "", state: str = "open", limit: int = WHOLE_LIMIT) -> list[PR]:
        """All of the repo's PRs in a state, by `author` when given, for a caller a cut-off list would mislead:
        GhError when there are `limit` or more, because the list may have been cut off there. Of each PR only
        `number`, `state`, `head_owner`, `branch`, `sha` and `base` are promised."""
        raise NotImplementedError

    def branches(self, repo: str) -> dict[str, str]:
        """Every branch of a repo, with the SHA it is at."""
        raise NotImplementedError

    def default_branch(self, repo: str) -> str:
        """The repo's default branch, "" when GitHub names none."""
        raise NotImplementedError

    def sync_fork(self, fork: str, *, source: str, branch: str) -> None:
        """Bring a fork's branch up to its source's. Never forced: GhError when the two have diverged."""
        raise NotImplementedError

    def drop_branch(self, repo: str, branch: str, sha: str, *, source: str = "") -> Dropped:
        """Delete a branch, only while it is still at `sha`, and say how that ended. It raises nothing.

        With `source`, the repo the branch was copied from, it goes only while the source still has it at
        `sha` too; the source is read first, so the read of the branch itself is the latest one before the
        delete. The delete is tried once. When it fails it may have gone through anyway, so the branch is read
        again and what it is now decides; a branch that can't be read then counts as still there.
        """
        try:
            if source and (up := self._tip(source, branch)) != sha:
                return Dropped(SOURCE_MOVED, now=up or "")
            now = self._tip(repo, branch)
            if now is None:
                return Dropped(GONE)
            if now != sha:
                return Dropped(MOVED, now=now)
        except GhError as e:
            return Dropped(UNREAD, error=str(e))
        try:
            self._delete_branch(repo, branch)
        except GhError as e:
            try:
                now = self._tip(repo, branch)
            except GhError:
                now = sha
            if now is not None:
                return Dropped(MOVED, now=now) if now != sha else Dropped(REFUSED, error=str(e))
        return Dropped(DROPPED)

    def _tip(self, repo: str, branch: str) -> str | None:
        """The SHA a branch is at for drop_branch(), None when the repo has no such branch."""
        raise NotImplementedError

    def _delete_branch(self, repo: str, branch: str) -> None:
        """drop_branch()'s one write."""
        raise NotImplementedError

    def compare(self, repo: str, base: str, head: str, *, patch: bool = False) -> Comparison:
        """`head` against `base`, each a branch, a SHA or owner:ref. With patch=True it asks for the diff
        instead, and only `patch` is promised."""
        raise NotImplementedError

    def file(self, repo: str, path: str, ref: str) -> str | None:
        """A file's text on a ref, or None when it isn't there."""
        raise NotImplementedError

    def issue(self, repo: str, number: int | str) -> Issue:
        raise NotImplementedError

    def issues(self, repo: str, *, author: str = "", state: str = "open", limit: int = 300) -> list[Issue]:
        raise NotImplementedError

    def lean_issues(self, repo: str, *, limit: int, author: str = "", state: str = "open", since: str = "") -> list[Issue]:
        """The newest `limit` issues of a repo in a state (open, closed or all), without their bodies: by
        `author`, or created at `since`, a timestamp, or later, when given. A longer list is cut there and
        nothing says so."""
        raise NotImplementedError

    def labels(self, repo: str, number: int | str) -> tuple[str, ...]:
        """The labels on an issue or a PR."""
        raise NotImplementedError

    def can_label(self, repo: str) -> bool:
        """Whether the signed-in account may set labels on the repo."""
        raise NotImplementedError

    def open_pr(self, repo: str, *, base: str, head: str, title: str, body: str, labels: tuple[str, ...] = ()) -> PR:
        """Open a PR from `head`, as owner:branch, and then set its labels. A label that doesn't land raises
        nothing, and the PR returned doesn't say which did: read them back with labels()."""
        raise NotImplementedError

    def add_labels(self, repo: str, number: int | str, labels) -> None:
        raise NotImplementedError

    def edit_body(self, repo: str, number: int | str, body: str, *, how: str = "gh-pr-edit") -> None:
        """Replace a posted PR's body. `how` is the Profile's body_edit, the route the repo allows."""
        raise NotImplementedError

    def open_issue(self, repo: str, *, title: str, body: str, labels: tuple[str, ...] = ()) -> Issue:
        raise NotImplementedError


def pr_url(repo: str, number: int | str) -> str:
    return f"https://github.com/{repo}/pull/{number}"


def url_parts(url: str) -> tuple[str, int]:
    """The repo and number a PR's or an issue's URL names."""
    owner, name, _, number = url.rstrip("/").split("/")[-4:]
    return f"{owner}/{name}", int(number)


# ---------------------------------------------------------------- the gh adapter

PR_FIELDS = ("number,url,state,title,body,author,isDraft,labels,headRepositoryOwner,headRefName,headRefOid,"
             "baseRefName,createdAt,mergedAt,closedAt,updatedAt,additions,deletions")
SEARCH_FIELDS = "url,number,title,createdAt,state,repository,labels,closedAt"
# What view() reads. A file written from it is read by the standup skill, so a field leaves this list only
# with it. activity() reads these and ACTIVITY_FIELDS in one call.
VIEW_FIELDS = (
    "number,title,url,state,author,isDraft,createdAt,updatedAt,mergedAt,closedAt,mergeable,"
    "mergeStateStatus,reviewDecision,additions,deletions,changedFiles,headRefOid,headRefName,"
    "baseRefName,labels,statusCheckRollup"
)
ACTIVITY_FIELDS = "body,reviews,comments,commits,latestReviews,reviewRequests,headRepositoryOwner"
OPEN_PR_COMMITS = """query($q:String!,$endCursor:String){search(query:$q,type:ISSUE,first:25,after:$endCursor){
pageInfo{hasNextPage endCursor} nodes{... on PullRequest{url body commits(first:100){totalCount
nodes{commit{oid message parents{totalCount}}}}}}}}"""
# gh 2.97.0 refuses to print a raw body with terminal escape sequences, as job logs have, unless given this
# flag, even into a pipe. Older gh has no such flag and prints them anyway, so the flag is dropped there.
ESCAPE_FLAG = "--allow-escape-sequences"
ISSUE_FIELDS = "number,url,state,title,body,author,labels"
# What authored() and merged_since() read, for up to a thousand PRs in one call each.
AUTHORED_FIELDS = "number,title,state,createdAt,mergedAt,closedAt,additions,deletions,url,reviewDecision,body"
MERGED_FIELDS = "number,title,body,author,mergedAt,files"
# What pr_texts() reads, for up to 5,000 PRs in one call, and lean_issues(), for up to 500 issues.
TEXT_FIELDS = "number,title,body,state,author,createdAt,additions,deletions"
LEAN_ISSUE_FIELDS = "number,title,url,state,author,createdAt,closedAt,labels,assignees"
# What every_pr() reads: enough to say where each PR's branch is, and cheap for a thousand PRs in one call.
LEAN_PR_FIELDS = "number,state,headRefName,headRefOid,baseRefName,headRepositoryOwner"


def _cut_off(repo: str, author: str, state: str, limit: int) -> str:
    """What every_pr() says of a list as long as its limit."""
    flags = " ".join([*(["--author", author] if author else []), "--state", state])
    return f"gh pr list --repo {repo} {flags} hit its limit of {limit}"


def _ref(branch: str) -> str:
    """A branch name for a REST path. A # or ? in a name would cut the path short at another branch."""
    return urllib.parse.quote(branch, safe="/")


def _login(who: dict | None) -> str:
    return (who or {}).get("login") or ""


def _names(labels: list | None) -> tuple[str, ...]:
    return tuple(label["name"] for label in labels or [])


def _pr(d: dict) -> PR:
    return PR(repo=url_parts(d["url"])[0], number=d["number"], url=d["url"], state=d["state"], title=d["title"],
              body=d.get("body") or "", author=_login(d.get("author")), draft=bool(d.get("isDraft")),
              labels=_names(d.get("labels")), head_owner=_login(d.get("headRepositoryOwner")),
              branch=d["headRefName"], sha=d["headRefOid"], base=d["baseRefName"], created=d.get("createdAt") or "",
              merged=d.get("mergedAt") or "", closed=d.get("closedAt") or "", updated=d.get("updatedAt") or "",
              additions=d.get("additions") or 0, deletions=d.get("deletions") or 0)


def _rest_pr(d: dict) -> PR:
    """A PR as REST's pulls routes give it. REST says closed for a merged one, with the time it merged."""
    head, state = d["head"], "MERGED" if d.get("merged_at") else d["state"].upper()
    return PR(repo=url_parts(d["html_url"])[0], number=d["number"], url=d["html_url"], state=state, title=d["title"],
              body=d.get("body") or "", author=_login(d.get("user")), draft=bool(d.get("draft")),
              labels=_names(d.get("labels")), head_owner=_login((head.get("repo") or {}).get("owner")),
              branch=head["ref"], sha=head["sha"], base=d["base"]["ref"], created=d.get("created_at") or "",
              merged=d.get("merged_at") or "", closed=d.get("closed_at") or "", updated=d.get("updated_at") or "",
              additions=d.get("additions") or 0, deletions=d.get("deletions") or 0)


def _found(d: dict) -> PR:
    """A PR as gh search prs gives it, which says open, closed or merged in lower case."""
    return PR(repo=d["repository"]["nameWithOwner"], number=d["number"], url=d["url"], state=d["state"].upper(),
              title=d["title"], labels=_names(d.get("labels")), created=d.get("createdAt") or "",
              closed=d.get("closedAt") or "")


def _commit(c: dict) -> Commit:
    return Commit(c["sha"], c["commit"]["message"], len(c["parents"]), (c["commit"].get("author") or {}).get("date") or "",
                  (c["commit"].get("committer") or {}).get("date") or "")


def _created_since(since: str) -> list[str]:
    return ["--search", f"created:>={since}"] if since else []


def _check(c: dict) -> Check:
    """One entry of statusCheckRollup: a check run, or a commit status, which has a context and a state."""
    if c.get("__typename") == "StatusContext" or "context" in c:
        outcome = {"SUCCESS": "pass", "PENDING": "pending", "EXPECTED": "pending"}.get((c.get("state") or "").upper(), "fail")
        return Check(c.get("context", ""), outcome, context=True)
    outcome = "pending"
    if (c.get("status") or "").upper() == "COMPLETED":
        outcome = {"SUCCESS": "pass", "NEUTRAL": "pass", "SKIPPED": "skip"}.get((c.get("conclusion") or "").upper(), "fail")
    job = re.search(r"/job/(\d+)", c.get("detailsUrl") or "")
    return Check(c.get("name", ""), outcome, job.group(1) if job else "")


def _review(r: dict) -> Review:
    return Review(_login(r.get("author")), r.get("state") or "", r.get("submittedAt") or "", r.get("body") or "")


def _comment(c: dict) -> Comment:
    return Comment(_login(c.get("author")), c.get("createdAt") or "", c.get("body") or "")


def _activity(d: dict) -> Activity:
    """A PR as gh pr view prints it for VIEW_FIELDS and ACTIVITY_FIELDS."""
    pushes = []
    for c in d.get("commits") or []:
        authors = [a.get("login") or a.get("name") or "" for a in c.get("authors") or []]
        pushes.append(Push(authors[0] if authors else "", c.get("committedDate") or "", c.get("messageHeadline") or ""))
    return Activity(
        pr=_pr(d), mergeable=d.get("mergeable") or "", merge_state=d.get("mergeStateStatus") or "",
        review_decision=d.get("reviewDecision") or "", changed_files=d.get("changedFiles") or 0,
        checks=tuple(_check(c) for c in d.get("statusCheckRollup") or []),
        comments=tuple(_comment(c) for c in d.get("comments") or []),
        reviews=tuple(_review(r) for r in d.get("reviews") or []), commits=tuple(pushes),
        latest_reviews=tuple(_review(r) for r in d.get("latestReviews") or []),
        review_requests=tuple(r.get("login") or r.get("slug") or r.get("name") or "" for r in d.get("reviewRequests") or []))


def _comparison(d: dict) -> Comparison:
    commits = tuple(_commit(c) for c in d.get("commits") or [])
    return Comparison(ahead=d["ahead_by"], behind=d["behind_by"], merge_base=d["merge_base_commit"]["sha"],
                      commits=commits, files=tuple(f["filename"] for f in d.get("files") or []))


class Gh(GitHub):
    """GitHub through the gh CLI. `program` is the command that starts gh, which a test points at a stand-in.

    The first five words of each command line are part of what a failure prints, so CLI lines quote them.
    Change one only with the output it changes.
    """

    def __init__(self, program: tuple[str, ...] = ("gh",)):
        self.program = tuple(program)
        # The one thing a Gh learns: that this gh predates ESCAPE_FLAG. It is set once, to the same value by
        # whichever thread finds out, so the thread pools in swarms.py can share a Gh.
        self._escape_flag: tuple[str, ...] = (ESCAPE_FLAG,)

    def _run(self, *args, json_out: bool = True, timeout: int = 120, tries: int = 3, input: str | None = None):
        """Run gh with a timeout, and again after a network error. A write passes tries=1: it may have landed."""
        args = [str(a) for a in args]
        refuse_real_gh(self.program, args)
        err = ""
        for attempt in range(tries):
            try:
                p = subprocess.run([*self.program, *args], capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", input=input, timeout=timeout)
            except subprocess.TimeoutExpired:
                err = f"timed out after {timeout}s"
            else:
                if p.returncode == 0:
                    if not json_out:
                        return p.stdout
                    return json.loads(p.stdout) if p.stdout.strip() else None
                err = (p.stderr or p.stdout).strip()
                if not TRANSIENT.search(err):
                    break
            if attempt < tries - 1:
                sleep(5 * 3**attempt)
        shown = " ".join(["gh", *args[:4]]) + (" ..." if len(args) > 4 else "")
        raise (Absent if NOT_THERE.search(err) else GhError)(f"{shown}: {err[:500]}")

    def _with_body(self, body: str, run):
        """Call run with the path of a file that holds `body`, which gh reads."""
        with tempfile.TemporaryDirectory(prefix="swarms-publish-") as scratch:
            path = Path(scratch) / "body.md"
            path.write_text(body, encoding="utf-8")
            return run(path)

    def _pages(self, path: str) -> list:
        """Every page of a REST list, flattened."""
        out: list = []
        for page in self._run("api", "--paginate", "--slurp", path) or []:
            out.extend(page if isinstance(page, list) else [page])
        return out

    def version(self) -> str:
        return self._run("--version", json_out=False)

    def login(self) -> str:
        return self._run("api", "user", "--jq", ".login", json_out=False).strip()

    def rate_limits(self) -> dict[str, int]:
        budgets = self._run("api", "rate_limit")["resources"]
        return {name: budget["remaining"] for name, budget in budgets.items() if "remaining" in budget}

    def pr(self, repo_or_url, number=None) -> PR:
        where = [repo_or_url] if number is None else [number, "--repo", repo_or_url]
        return _pr(self._run("pr", "view", *where, "--json", PR_FIELDS))

    def pr_over_rest(self, repo, number) -> PR:
        return _rest_pr(self._run("api", f"repos/{repo}/pulls/{number}"))

    def prs(self, repo, *, state="open", head="", author="", search="", limit=None) -> list[PR]:
        flags = [f for name, value in (("--author", author), ("--state", state), ("--head", head), ("--search", search),
                                       ("--limit", limit)) if value for f in (name, value)]
        return [_pr(d) for d in self._run("pr", "list", "--repo", repo, *flags, "--json", PR_FIELDS) or []]

    def open_pr_from(self, repo, head) -> PR | None:
        found = self._run("api", f"repos/{repo}/pulls?state=open&head={urllib.parse.quote(head, safe=':')}") or []
        return _rest_pr(found[0]) if found else None

    def search(self, *, author="", owner="", repo="", state="", created="", merged="") -> list[PR]:
        # In this order, which is the one a failure has always printed its first words in.
        flags = [f"--{name}={value}" for name, value in (("author", author), ("owner", owner)) if value]
        flags += ["--repo", repo] if repo else []
        flags += [f"--{name}={value}" for name, value in (("state", state), ("created", created), ("merged-at", merged))
                  if value]
        return [_found(d) for d in self._run("search", "prs", *flags, "--limit", "1000", "--json", SEARCH_FIELDS) or []]

    def activity(self, url) -> Activity:
        return _activity(self._run("pr", "view", url, "--json", f"{VIEW_FIELDS},{ACTIVITY_FIELDS}"))

    def authored(self, repo, author, *, limit=LIST_LIMIT) -> list[Activity]:
        found = self._run("pr", "list", "--repo", repo, "--author", author, "--state", "all", "--limit", limit,
                          "--json", AUTHORED_FIELDS) or []
        return [Activity(PR(repo=repo, number=d["number"], url=d.get("url") or pr_url(repo, d["number"]),
                            state=d["state"], title=d["title"], body=d.get("body") or "", created=d["createdAt"],
                            merged=d.get("mergedAt") or "", closed=d.get("closedAt") or "",
                            additions=d["additions"], deletions=d["deletions"]),
                         review_decision=d.get("reviewDecision") or "") for d in found]

    def merged_since(self, repo, day, *, limit=LIST_LIMIT) -> list[Merged]:
        found = self._run("pr", "list", "--repo", repo, "--state", "merged", "--limit", limit, "--search",
                          f"merged:>={day}", "--json", MERGED_FIELDS) or []
        return [Merged(PR(repo=repo, number=d["number"], url=pr_url(repo, d["number"]), state="MERGED",
                          title=d["title"], body=d.get("body") or "", author=_login(d.get("author")),
                          merged=d["mergedAt"]),
                       tuple(f["path"] for f in d.get("files") or [])) for d in found]

    def merge_authors(self, repo, day, *, limit=LIST_LIMIT) -> list[PR]:
        found = self._run("pr", "list", "--repo", repo, "--state", "merged", "--limit", limit, "--search",
                          f"merged:>={day}", "--json", "author,mergedAt") or []
        return [PR(repo=repo, state="MERGED", author=_login(d.get("author")), merged=d["mergedAt"]) for d in found]

    def pr_texts(self, repo, *, limit, state="open", since="") -> list[PR]:
        found = self._run("pr", "list", "--repo", repo, "--state", state, "--limit", limit, *_created_since(since),
                          "--json", TEXT_FIELDS) or []
        return [PR(repo=repo, number=d["number"], url=pr_url(repo, d["number"]), state=d["state"], title=d["title"],
                   body=d.get("body") or "", author=_login(d.get("author")), created=d["createdAt"],
                   additions=d["additions"], deletions=d["deletions"]) for d in found]

    def said(self, repo, number) -> Activity:
        d = self._run("pr", "view", number, "--repo", repo, "--json", "reviews,comments")
        if d is None:  # nothing said and no answer look alike to the Ledger, which keeps a reason once it has one
            raise GhError(f"gh pr view {number} --repo ...: gh printed nothing")
        return Activity(comments=tuple(_comment(c) for c in d.get("comments") or []),
                        reviews=tuple(_review(r) for r in d.get("reviews") or []))

    def closers(self, repo, number) -> Closers:
        d = self._run("issue", "view", number, "--repo", repo, "--json", "createdAt,closedByPullRequestsReferences")
        return Closers(d["createdAt"], tuple(ref["url"] for ref in d.get("closedByPullRequestsReferences") or []))

    def view(self, repo, number) -> dict:
        return self._run("pr", "view", number, "--repo", repo, "--json", VIEW_FIELDS)

    def diff(self, repo, number) -> str:
        return self._run("pr", "diff", number, "--repo", repo, json_out=False)

    def checks(self, repo, number) -> tuple[Check, ...]:
        seen = self._run("pr", "view", number, "--repo", repo, "--json", "statusCheckRollup")
        return tuple(_check(c) for c in seen["statusCheckRollup"] or [])

    def review_comments(self, repo, number) -> tuple[Comment, ...]:
        return tuple(Comment(_login(c.get("user")), c["created_at"], c.get("body") or "")
                     for c in self._pages(f"repos/{repo}/pulls/{number}/comments"))

    def pr_commits(self, repo, number) -> tuple[Commit, ...]:
        return tuple(_commit(c) for c in self._pages(f"repos/{repo}/pulls/{number}/commits?per_page=100"))

    def open_pr_commits(self, repo, author) -> list[PRCommits]:
        pages = self._run("api", "graphql", "--paginate", "--slurp", "-f", f"query={OPEN_PR_COMMITS}",
                          "-f", f"q=repo:{repo} is:pr is:open author:{author}") or []
        return [PRCommits(PR(repo=repo, number=url_parts(pr["url"])[1], url=pr["url"], body=pr["body"] or "", author=author),
                          tuple(Commit(n["commit"]["oid"], n["commit"]["message"], n["commit"]["parents"]["totalCount"])
                                for n in pr["commits"]["nodes"]),
                          pr["commits"]["totalCount"])
                for page in pages for pr in page["data"]["search"]["nodes"]]

    def commits(self, repo, ref, *, path="", limit=10) -> tuple[Commit, ...]:
        only = f"&path={path}" if path else ""
        return tuple(_commit(c) for c in self._run("api", f"repos/{repo}/commits?sha={ref}{only}&per_page={limit}") or [])

    def commit_sha(self, repo, ref) -> str:
        # Not head(): that reads a git ref, and this asks the commits route for the SHA alone.
        return self._run("api", "-H", "Accept: application/vnd.github.sha", f"repos/{repo}/commits/{ref}",
                         json_out=False).strip()

    def added_commits(self, repo, base, head) -> tuple[str, ...]:
        return tuple(self._run("api", "--paginate", f"repos/{repo}/compare/{base}...{head}?per_page=100",
                               "--jq", ".commits[].sha", json_out=False).split())

    def tree(self, repo, ref) -> dict[str, str]:
        tree = self._run("api", f"repos/{repo}/git/trees/{ref}?recursive=1")
        if tree.get("truncated"):
            raise GhError(f"the tree of {repo} at {ref[:12]} is too big to list in one call")
        return {e["path"]: e["sha"] for e in tree["tree"] if e["type"] == "blob"}

    def check_runs(self, repo, sha) -> tuple[Run, ...]:
        runs = self._run("api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100") or {}
        return tuple(Run(r["id"], r["name"], r.get("status") or "", r.get("conclusion") or "")
                     for r in runs.get("check_runs", []))

    def job_log(self, repo, job) -> str:
        path = f"repos/{repo}/actions/jobs/{job}/logs"
        try:
            return self._run("api", *self._escape_flag, path, json_out=False)
        except GhError as e:
            if not self._escape_flag or f"unknown flag: {ESCAPE_FLAG}" not in str(e):
                raise
        self._escape_flag = ()  # this gh predates the flag: leave it off from now on
        return self._run("api", path, json_out=False)

    def _head(self, repo, ref, *, jq: bool = True) -> str | None:
        """The SHA a branch is at. This is the one place that asks. A failure prints its command line, and
        head()'s has always had --jq where prune's has none, so both are kept."""
        path = f"repos/{repo}/git/ref/heads/{ref}"
        if jq:
            return self._run("api", path, "--jq", ".object.sha", json_out=False).strip()
        return ((self._run("api", path) or {}).get("object") or {}).get("sha")

    def head(self, repo, branch) -> str:
        return self._head(repo, branch)

    def every_pr(self, repo, *, author="", state="open", limit=WHOLE_LIMIT) -> list[PR]:
        flags = [*(["--author", author] if author else []), "--state", state]
        got = self._run("pr", "list", "--repo", repo, *flags, "--limit", limit, "--json", LEAN_PR_FIELDS) or []
        if len(got) >= limit:
            raise GhError(_cut_off(repo, author, state, limit))
        return [PR(repo=repo, number=d["number"], url=pr_url(repo, d["number"]), state=d["state"],
                   head_owner=_login(d.get("headRepositoryOwner")), branch=d["headRefName"], sha=d["headRefOid"],
                   base=d["baseRefName"]) for d in got]

    def branches(self, repo) -> dict[str, str]:
        return {b["name"]: b["commit"]["sha"] for b in self._pages(f"repos/{repo}/branches")}

    def default_branch(self, repo) -> str:
        return (self._run("api", f"repos/{repo}") or {}).get("default_branch") or ""

    def sync_fork(self, fork, *, source, branch) -> None:
        self._run("repo", "sync", fork, "--source", source, "--branch", branch, json_out=False)

    def _tip(self, repo, branch) -> str | None:
        try:
            return self._head(repo, _ref(branch), jq=False)
        except GhError as e:
            # GitHub's own status, not a 404 anywhere in the text, such as a branch named fix/404.
            if re.search(r"\bHTTP 404\b", str(e)):
                return None
            raise

    def _delete_branch(self, repo, branch) -> None:
        self._run("api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{_ref(branch)}", json_out=False, tries=1)

    def compare(self, repo, base, head, *, patch=False) -> Comparison:
        path = f"repos/{repo}/compare/{base}...{head}"
        if patch:
            return Comparison(patch=self._run("api", path, "-H", "Accept: application/vnd.github.diff", json_out=False))
        return _comparison(self._run("api", path))

    def file(self, repo, path, ref) -> str | None:
        try:
            return self._run("api", "-H", "Accept: application/vnd.github.raw+json",
                             f"repos/{repo}/contents/{path}?ref={ref}", json_out=False)
        except GhError as e:
            if "404" in str(e) or "Not Found" in str(e):
                return None
            raise

    def _issue_json(self, repo, number) -> dict:
        return self._run("api", f"repos/{repo}/issues/{number}")

    def issue(self, repo, number) -> Issue:
        d = self._issue_json(repo, number)
        return Issue(repo=repo, number=d.get("number") or int(number), url=d.get("html_url") or "",
                     state=d["state"].upper(), title=d.get("title") or "", body=d.get("body") or "",
                     author=_login(d.get("user")), labels=_names(d.get("labels")), is_pr="pull_request" in d,
                     created=d.get("created_at") or "", closed=d.get("closed_at") or "",
                     assignees=tuple(_login(a) for a in d.get("assignees") or []))

    def issues(self, repo, *, author="", state="open", limit=300) -> list[Issue]:
        found = self._run("issue", "list", "--repo", repo, *(["--author", author] if author else []),
                          "--state", state, "--limit", limit, "--json", ISSUE_FIELDS)
        return [Issue(repo=repo, number=d["number"], url=d["url"], state=d["state"], title=d["title"],
                      body=d.get("body") or "", author=_login(d.get("author")), labels=_names(d.get("labels")))
                for d in found or []]

    def lean_issues(self, repo, *, limit, author="", state="open", since="") -> list[Issue]:
        found = self._run("issue", "list", "--repo", repo, *(["--author", author] if author else []), "--state", state,
                          "--limit", limit, *_created_since(since), "--json", LEAN_ISSUE_FIELDS) or []
        return [Issue(repo=repo, number=d["number"], url=d["url"], state=d["state"], title=d["title"],
                      author=_login(d.get("author")), labels=_names(d.get("labels")), created=d["createdAt"],
                      closed=d.get("closedAt") or "", assignees=tuple(_login(a) for a in d.get("assignees") or []))
                for d in found]

    def labels(self, repo, number) -> tuple[str, ...]:
        return _names(self._issue_json(repo, number)["labels"])

    def can_label(self, repo) -> bool:
        rights = self._run("api", f"repos/{repo}").get("permissions") or {}
        return any(rights.get(p) for p in LABELERS)

    def open_pr(self, repo, *, base, head, title, body, labels=()) -> PR:
        def create(body_file):
            try:
                return self._run("pr", "create", "--repo", repo, "--base", base, "--head", head, "--title", title,
                                 "--body-file", body_file, json_out=False, tries=1).strip().splitlines()[-1]
            except GhError as e:
                if "rate limit" not in str(e).lower():
                    raise
                # GraphQL is used up; REST has its own budget.
                return self._run("api", f"repos/{repo}/pulls", "-f", f"title={title}", "-f", f"head={head}",
                                 "-f", f"base={base}", "-F", f"body=@{body_file}", tries=1)["html_url"]

        url = self._with_body(body, create)
        number = int(url.rstrip("/").split("/")[-1])
        try:
            self.add_labels(repo, number, labels)
        except GhError:
            pass  # the caller reads the labels back and says which are missing
        owner, _, branch = head.partition(":")
        return PR(repo=repo, number=number, url=url, title=title, body=body, head_owner=owner, branch=branch, base=base)

    def add_labels(self, repo, number, labels) -> None:
        """Over REST. gh pr create --label uses updatePullRequest, which Swarms-API refuses (#1263)."""
        if labels:
            self._run("api", "-X", "POST", f"repos/{repo}/issues/{number}/labels",
                      *[arg for label in labels for arg in ("-f", f"labels[]={label}")])

    def edit_body(self, repo, number, body, *, how="gh-pr-edit") -> None:
        if how == API_PATCH:
            run = lambda f: self._run("api", "-X", "PATCH", f"repos/{repo}/pulls/{number}", "-F", f"body=@{f}", json_out=False)
        else:
            run = lambda f: self._run("pr", "edit", pr_url(repo, number), "--body-file", f, json_out=False)
        self._with_body(body, run)

    def open_issue(self, repo, *, title, body, labels=()) -> Issue:
        out = self._run("issue", "create", "--repo", repo, "--title", title, "--body-file", "-",
                        *(arg for label in labels for arg in ("--label", label)), input=body, json_out=False, tries=1)
        url = out.strip().splitlines()[-1]
        return Issue(repo=repo, number=int(url.rstrip("/").rsplit("/", 1)[1]), url=url, title=title, body=body,
                     labels=tuple(labels))


# ---------------------------------------------------------------- the in-memory adapter


class Unseeded(AssertionError):
    """A test asked Memory for a fact it never stated."""


class InTurn(list):
    """Answers Memory gives one after another, the last one from then on: InTurn(running, done) for a check
    that finishes between two reads."""

    def __init__(self, *answers):
        super().__init__(answers)


class Memory(GitHub):
    """GitHub as data, for tests. State what GitHub holds when you make it:

        version      what gh --version prints
        login        the signed-in account
        limits       {budget: calls left}, GitHub's rate limits
        prs, issues  the PR and Issue values that exist
        heads        {(repo, branch): sha}; commit_sha() reads a repo's own branch from here too
        files        {(repo, path, ref): text}; tree() lists the files stated at a ref, each with a blob SHA
                     made from its text, so two refs agree on a file only where its text is the same
        comparisons  {(repo, base, head): Comparison}
        labelers     the repos the account may set labels on
        labeler      {repo: label} that GitHub's own labeler adds to a PR there each time its body is edited
        next_number  the number the next PR or issue opened gets
        searches     {query(...): [PR, ...]}, what each search finds
        activities   {(repo, number): Activity}, for the PRs status judges; said() and authored() read what was
                     said on a PR and its review decision from here too
        changed      {(repo, number): the paths of the files a PR changes}
        closers      {(repo, number): Closers}, for the issues whose closing PRs are asked for
        views        {(repo, number): the record view() gives}
        diffs        {(repo, number): the PR's diff}
        checks       {(repo, number): (Check, ...)}
        comments     {(repo, number): (Comment, ...)}, the comments on lines of a PR's diff
        commits      {(repo, number): (Commit, ...)}, a PR's commits
        cut_off      {(repo, number): how many commits the PR has}, for one whose list GitHub cut short
        history      {(repo, ref): (Commit, ...)}, the commits up to a branch or a SHA, newest first, and
                     {(repo, ref, path): (Commit, ...)} for those of them that changed a path
        runs         {(repo, sha): (Run, ...)}
        logs         {(repo, job): text}
        defaults     {repo: its default branch}
        moves        {(repo, branch): SHA}, where a branch is by the time drop_branch() reads it, after
                     branches() listed it from `heads`; None for one that is gone by then
        refused      {(repo, branch): error}, the branches whose delete fails
        unanswered   {(repo, branch): error}, the branches whose delete lands and fails all the same

    A write changes that state, so a later read sees it, and is also kept in `opened`, `opened_issues`,
    `labeled`, `edits`, `dropped` and `synced`. A read of something that isn't there raises Absent or returns
    nothing, as GitHub would: a PR with no activity stated has nothing said on it and no review decision, and
    one with no files stated changes none. gh's version, the login, the rate limits, a comparison, an activity,
    a view, a diff, a PR's checks and commits, a branch's history, a tree, a log, a default branch and an
    issue's closers have no such answer, so asking for one that was never stated raises Unseeded.
    `fail` states a failure. An activity, a view, a PR's checks or a move may be an InTurn, for a fact that
    changes between two reads. every_pr() refuses a list as long as its limit, as Gh does. merged_since()
    goes by the day in each PR's `merged`, which is UTC, as GitHub's search does.

    Memory cannot work out what a GitHub search would find. Each search is stated as data, keyed by the query
    it was asked with: query(author="@me", state="open") for search(), and query(repo=..., search=...) for
    prs() with a search. A stated value of ... matches any, and a function matches what it answers true for,
    which is how a test checks a date worked out from the clock. A search nobody stated raises Unseeded.
    """

    def __init__(self, *, login: str = "", prs=(), issues=(), heads=None, files=None, comparisons=None,
                 labelers=(), labeler=None, next_number: int = 1, searches=None, views=None, diffs=None, checks=None,
                 comments=None, commits=None, history=None, runs=None, logs=None, activities=None, cut_off=None,
                 defaults=None, moves=None, refused=None, unanswered=None, changed=None, closers=None,
                 version: str = "", limits=None):
        self._login, self.next_number = login, next_number
        self._version, self.limits = version, limits
        self._prs = {(p.repo.lower(), p.number): p for p in prs}
        self._issues = {(i.repo.lower(), i.number): i for i in issues}
        self.heads, self.files, self.comparisons = dict(heads or {}), dict(files or {}), dict(comparisons or {})
        self.labelers, self.labeler = set(labelers), dict(labeler or {})
        self.searches, self.views, self.diffs = dict(searches or {}), dict(views or {}), dict(diffs or {})
        self.checks_of, self.comments, self.commits_of = dict(checks or {}), dict(comments or {}), dict(commits or {})
        self.history, self.runs = dict(history or {}), dict(runs or {})
        self.activities, self.cut_off = dict(activities or {}), dict(cut_off or {})
        self.logs = {(repo, str(job)): text for (repo, job), text in (logs or {}).items()}
        self.opened: list[PR] = []  # as open_pr returned them
        self.opened_issues: list[Issue] = []
        self.labeled: list[tuple[str, int, tuple[str, ...]]] = []  # (repo, number, labels) for each add that landed
        self.edits: list[tuple[str, int, str]] = []  # (repo, number, how) for each body edit that landed
        self.defaults, self.moves = dict(defaults or {}), dict(moves or {})
        self.refused, self.unanswered = dict(refused or {}), dict(unanswered or {})
        self.changed, self.closers_of = dict(changed or {}), dict(closers or {})
        self.dropped: list[tuple[str, str, str]] = []  # (repo, branch, the SHA it was at) for each delete that landed
        self.synced: list[tuple[str, str, str]] = []  # (fork, source, branch)
        self._failures: list[list] = []

    def fail(self, method: str, where: str | None, error: str | Exception, times: int = 1) -> None:
        """Make the next `times` calls of a method fail with GhError(error), or with `error` itself when it is
        an exception. `where` is the call's first argument, a repo or a URL, or None for any. drop_branch()
        reads as "head" does."""
        self._failures.append([method, where, error, times])

    def _call(self, method: str, where: str | None = None) -> None:
        for failure in self._failures:
            if failure[0] == method and failure[1] in (None, where) and failure[3] > 0:
                failure[3] -= 1
                raise failure[2] if isinstance(failure[2], Exception) else GhError(failure[2])

    def _find(self, repo: str, number) -> PR:
        found = self._prs.get((repo.lower(), int(number)))
        if not found:
            raise Absent(f"{repo}: Could not resolve to a PullRequest with the number of {number}.")  # gh's words
        return found

    def _number(self) -> int:
        self.next_number += 1
        return self.next_number - 1

    def _stated(self, held: dict, key, what: str):
        """What a test stated for `key`, the next answer of an InTurn."""
        if key not in held:
            raise Unseeded(f"Memory was given no {what}")
        answer = held[key]
        if isinstance(answer, InTurn):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        return answer

    def _searched(self, **what) -> list[PR]:
        asked = dict(query(**what))
        for stated, found in self.searches.items():
            if set(dict(stated)) == set(asked) and all(
                    v is ... or v == asked[k] or (callable(v) and v(asked[k])) for k, v in stated):
                return list(found)
        raise Unseeded(f"Memory was given no search for {asked}")

    def version(self) -> str:
        self._call("version")
        if not self._version:
            raise Unseeded("Memory was given no version of gh")
        return self._version

    def login(self) -> str:
        self._call("login")
        if not self._login:
            raise Unseeded("Memory was given no login")
        return self._login

    def rate_limits(self) -> dict[str, int]:
        self._call("rate_limits")
        if self.limits is None:
            raise Unseeded("Memory was given no rate limits")
        return dict(self.limits)

    def pr(self, repo_or_url, number=None) -> PR:
        self._call("pr", repo_or_url)
        return self._find(*(url_parts(repo_or_url) if number is None else (repo_or_url, number)))

    def pr_over_rest(self, repo, number) -> PR:
        self._call("pr_over_rest", repo)
        return self._find(repo, number)

    def prs(self, repo, *, state="open", head="", author="", search="", limit=None) -> list[PR]:
        self._call("prs", repo)
        among = self._searched(repo=repo, search=search) if search else [
            p for (where, _), p in sorted(self._prs.items(), reverse=True) if where == repo.lower()]
        found = [p for p in among if head in ("", p.branch) and author in ("", p.author)
                 and (state in ("all", p.state.lower()) or (state, p.state) == ("closed", "MERGED"))]  # as gh pr list does
        return found[:limit]

    def open_pr_from(self, repo, head) -> PR | None:
        self._call("open_pr_from", repo)
        owner, _, branch = head.partition(":")
        return next((p for p in self.prs(repo, head=branch) if p.head_owner == owner), None)

    def search(self, *, author="", owner="", repo="", state="", created="", merged="") -> list[PR]:
        self._call("search", repo or None)
        return self._searched(author=author, owner=owner, repo=repo, state=state, created=created, merged=merged)

    def activity(self, url) -> Activity:
        self._call("activity", url)
        repo, number = url_parts(url)
        return self._stated(self.activities, (repo, number), f"activity of {repo}#{number}")

    def _activity_of(self, p: PR) -> Activity:
        """What was stated for a PR, the first answer of an InTurn, or a PR nobody has said a word on."""
        stated = self.activities.get((p.repo, p.number))
        return (stated[0] if isinstance(stated, InTurn) else stated) or Activity(pr=p)

    def authored(self, repo, author, *, limit=LIST_LIMIT) -> list[Activity]:
        self._call("authored", repo)
        return [dataclasses.replace(self._activity_of(p), pr=p) for p in self.prs(repo, author=author, state="all")][:limit]

    def merged_since(self, repo, day, *, limit=LIST_LIMIT) -> list[Merged]:
        self._call("merged_since", repo)
        return [Merged(p, tuple(self.changed.get((repo, p.number), ())))
                for p in self.prs(repo, state="merged") if p.merged[:10] >= day][:limit]

    def merge_authors(self, repo, day, *, limit=LIST_LIMIT) -> list[PR]:
        self._call("merge_authors", repo)
        return [p for p in self.prs(repo, state="merged") if p.merged[:10] >= day][:limit]

    def pr_texts(self, repo, *, limit, state="open", since="") -> list[PR]:
        self._call("pr_texts", repo)
        return [p for p in self.prs(repo, state=state) if p.created >= since][:limit]

    def said(self, repo, number) -> Activity:
        self._call("said", repo)
        stated = self._activity_of(self._find(repo, number))
        return Activity(comments=stated.comments, reviews=stated.reviews)  # all Gh fills

    def closers(self, repo, number) -> Closers:
        self._call("closers", repo)
        return self._stated(self.closers_of, (repo, int(number)), f"closers of {repo}#{number}")

    def view(self, repo, number) -> dict:
        self._call("view", repo)
        return copy.deepcopy(self._stated(self.views, (repo, int(number)), f"view of {repo}#{number}"))

    def diff(self, repo, number) -> str:
        self._call("diff", repo)
        return self._stated(self.diffs, (repo, int(number)), f"diff of {repo}#{number}")

    def checks(self, repo, number) -> tuple[Check, ...]:
        self._call("checks", repo)
        return tuple(self._stated(self.checks_of, (repo, int(number)), f"checks of {repo}#{number}"))

    def review_comments(self, repo, number) -> tuple[Comment, ...]:
        self._call("review_comments", repo)
        return tuple(self.comments.get((repo, int(number)), ()))

    def pr_commits(self, repo, number) -> tuple[Commit, ...]:
        self._call("pr_commits", repo)
        return tuple(self._stated(self.commits_of, (repo, int(number)), f"commits of {repo}#{number}"))

    def open_pr_commits(self, repo, author) -> list[PRCommits]:
        self._call("open_pr_commits", repo)
        found = []
        for p in self.prs(repo, author=author):
            commits = self.pr_commits(repo, p.number)
            found.append(PRCommits(p, commits, self.cut_off.get((repo, p.number), len(commits))))
        return found

    def commits(self, repo, ref, *, path="", limit=10) -> tuple[Commit, ...]:
        self._call("commits", repo)
        key, of = ((repo, ref, path), f"{path} up to ") if path else ((repo, ref), "")
        return tuple(self._stated(self.history, key, f"history of {of}{ref} on {repo}"))[:limit]

    def commit_sha(self, repo, ref) -> str:
        self._call("commit_sha", repo)
        if (repo, ref) not in self.heads:
            raise Absent(f"{repo} has no commit {ref}: Not Found (HTTP 404)")
        return self.heads[repo, ref]

    def added_commits(self, repo, base, head) -> tuple[str, ...]:
        self._call("added_commits", repo)
        if (repo, base, head) not in self.comparisons:
            raise Unseeded(f"Memory was given no comparison of {head} with {base} on {repo}")
        return tuple(c.sha for c in self.comparisons[repo, base, head].commits)

    def tree(self, repo, ref) -> dict[str, str]:
        self._call("tree", repo)
        found = {path: hashlib.sha1(text.encode("utf-8")).hexdigest()
                 for (where, path, at), text in self.files.items() if (where, at) == (repo, ref)}
        if not found:
            raise Unseeded(f"Memory was given no file of {repo} at {ref}")
        return found

    def check_runs(self, repo, sha) -> tuple[Run, ...]:
        self._call("check_runs", repo)
        return tuple(self.runs.get((repo, sha), ()))

    def job_log(self, repo, job) -> str:
        self._call("job_log", repo)
        return self._stated(self.logs, (repo, str(job)), f"log of job {job} on {repo}")

    def head(self, repo, branch) -> str:
        self._call("head", repo)
        if (repo, branch) not in self.heads:
            raise Absent(f"{repo} has no branch {branch}: Not Found (HTTP 404)")
        return self.heads[repo, branch]

    def every_pr(self, repo, *, author="", state="open", limit=WHOLE_LIMIT) -> list[PR]:
        self._call("every_pr", repo)
        found = self.prs(repo, author=author, state=state)
        if len(found) >= limit:
            raise GhError(_cut_off(repo, author, state, limit))
        return found

    def branches(self, repo) -> dict[str, str]:
        self._call("branches", repo)
        return {branch: sha for (where, branch), sha in self.heads.items() if where == repo}

    def default_branch(self, repo) -> str:
        self._call("default_branch", repo)
        return self._stated(self.defaults, repo, f"default branch of {repo}")

    def sync_fork(self, fork, *, source, branch) -> None:
        self._call("sync_fork", fork)
        if (source, branch) in self.heads:
            self.heads[fork, branch] = self.heads[source, branch]
        self.synced.append((fork, source, branch))

    def _tip(self, repo, branch) -> str | None:
        self._call("head", repo)
        if (repo, branch) in self.moves:
            now = self._stated(self.moves, (repo, branch), "move")
            self.heads.pop((repo, branch), None)
            if now is not None:
                self.heads[repo, branch] = now
        return self.heads.get((repo, branch))

    def _delete_branch(self, repo, branch) -> None:
        key = (repo, branch)
        if key in self.refused:
            raise GhError(self.refused[key])
        self.dropped.append((repo, branch, self.heads.pop(key)))
        self.moves.pop(key, None)
        if key in self.unanswered:
            raise GhError(self.unanswered[key])

    def compare(self, repo, base, head, *, patch=False) -> Comparison:
        self._call("compare", repo)
        if (repo, base, head) not in self.comparisons:
            raise Unseeded(f"Memory was given no comparison of {head} with {base} on {repo}")
        return self.comparisons[repo, base, head]

    def file(self, repo, path, ref) -> str | None:
        self._call("file", repo)
        return self.files.get((repo, path, ref))

    def issue(self, repo, number) -> Issue:
        self._call("issue", repo)
        found = self._issues.get((repo.lower(), int(number)))
        if found:
            return found
        p = self._find(repo, number)
        return Issue(repo=p.repo, number=p.number, url=p.url, state="OPEN" if p.state == "OPEN" else "CLOSED",
                     title=p.title, body=p.body, author=p.author, labels=p.labels, is_pr=True)

    def issues(self, repo, *, author="", state="open", limit=300) -> list[Issue]:
        self._call("issues", repo)
        found = [i for (where, _), i in sorted(self._issues.items(), reverse=True)
                 if where == repo.lower() and state in ("all", i.state.lower()) and author in ("", i.author)]
        return found[:limit]

    def lean_issues(self, repo, *, limit, author="", state="open", since="") -> list[Issue]:
        self._call("lean_issues", repo)
        found = [dataclasses.replace(i, body="") for i in self.issues(repo, author=author, state=state, limit=None)]
        return [i for i in found if i.created >= since][:limit]

    def labels(self, repo, number) -> tuple[str, ...]:
        self._call("labels", repo)
        return self.issue(repo, number).labels

    def can_label(self, repo) -> bool:
        self._call("can_label", repo)
        return repo in self.labelers

    def open_pr(self, repo, *, base, head, title, body, labels=()) -> PR:
        self._call("open_pr", repo)
        owner, _, branch = head.partition(":")
        number = self._number()
        new = PR(repo=repo, number=number, url=pr_url(repo, number), title=title, body=body, author=self._login,
                 head_owner=owner, branch=branch, sha=self.heads.get((f"{owner}/{repo.split('/')[1]}", branch), ""),
                 base=base)
        self._prs[repo.lower(), number] = new
        self.opened.append(new)
        try:
            self.add_labels(repo, number, labels)
        except GhError:
            pass
        return new

    def add_labels(self, repo, number, labels) -> None:
        if not labels:
            return
        self._call("add_labels", repo)
        key = (repo.lower(), int(number))
        if key in self._issues:
            old = self._issues[key]
            self._issues[key] = dataclasses.replace(old, labels=tuple(dict.fromkeys([*old.labels, *labels])))
        else:
            old = self._find(repo, number)
            self._prs[key] = dataclasses.replace(old, labels=tuple(dict.fromkeys([*old.labels, *labels])))
        self.labeled.append((repo, int(number), tuple(labels)))

    def edit_body(self, repo, number, body, *, how="gh-pr-edit") -> None:
        self._call("edit_body", repo)
        self._prs[repo.lower(), int(number)] = dataclasses.replace(self._find(repo, number), body=body)
        self.edits.append((repo, int(number), how))
        if repo in self.labeler:
            self.add_labels(repo, number, (self.labeler[repo],))
            self.labeled.pop()  # the labeler's doing, not a write of ours

    def open_issue(self, repo, *, title, body, labels=()) -> Issue:
        self._call("open_issue", repo)
        number = self._number()
        new = Issue(repo=repo, number=number, url=f"https://github.com/{repo}/issues/{number}", title=title, body=body,
                    author=self._login, labels=tuple(labels))
        self._issues[repo.lower(), number] = new
        self.opened_issues.append(new)
        return new
