"""The GitHub facts the swarms workflow reads and the writes it makes, behind one interface.

`GitHub` is the interface. `Gh` answers it by running the gh CLI, and holds every gh command line and the
retries. `Memory` answers it from data a test states, and applies each write to that data so a later read
sees it. Callers get the named values below in the glossary's terms, never gh's JSON.

There is no instance at module level (docs/adr/0001-no-active-target.md): swarms.py's main() makes one `Gh`
and passes it down as `hub`, beside the Target.

Only the calls of the publish path are here so far. The other families still use swarms.py's own gh().
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import subprocess
import tempfile
import time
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


# ---------------------------------------------------------------- the named values


@dataclass(frozen=True)
class PR:
    """A pull request. `state` is OPEN, CLOSED or MERGED, `head_owner` the login that owns the fork it comes
    from, `branch` and `sha` its head, and `created`, `merged` and `closed` GitHub's timestamps, "" for none."""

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


@dataclass(frozen=True)
class Commit:
    """A commit: its message, how many parents it has, and when it was written, which is the author date, the
    one a rebase keeps."""

    sha: str = ""
    message: str = ""
    parents: int = 1
    written: str = ""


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
    `is_pr` says so."""

    repo: str = ""
    number: int = 0
    url: str = ""
    state: str = "OPEN"
    title: str = ""
    body: str = ""
    author: str = ""
    labels: tuple[str, ...] = ()
    is_pr: bool = False


# ---------------------------------------------------------------- the interface


class GitHub:
    """What the workflow asks of GitHub. Every method raises GhError when GitHub refuses or can't be reached,
    and Absent, which is a GhError, when the thing isn't there."""

    def login(self) -> str:
        """The account gh is signed in as."""
        raise NotImplementedError

    def pr(self, repo_or_url: str, number: int | str | None = None) -> PR:
        """One PR, by its URL, or by its repo and number."""
        raise NotImplementedError

    def prs(self, repo: str, *, state: str = "open", head: str = "") -> list[PR]:
        """The repo's PRs in a state (open, closed, merged or all), from the branch `head` when given. Forks
        share branch names, so check `head_owner`."""
        raise NotImplementedError

    def head(self, repo: str, branch: str) -> str:
        """The SHA a branch is at. Absent when the repo has no such branch."""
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
             "baseRefName,createdAt,mergedAt,closedAt")
ISSUE_FIELDS = "number,url,state,title,body,author,labels"


def _login(who: dict | None) -> str:
    return (who or {}).get("login") or ""


def _names(labels: list | None) -> tuple[str, ...]:
    return tuple(label["name"] for label in labels or [])


def _pr(d: dict) -> PR:
    return PR(repo=url_parts(d["url"])[0], number=d["number"], url=d["url"], state=d["state"], title=d["title"],
              body=d.get("body") or "", author=_login(d.get("author")), draft=bool(d.get("isDraft")),
              labels=_names(d.get("labels")), head_owner=_login(d.get("headRepositoryOwner")),
              branch=d["headRefName"], sha=d["headRefOid"], base=d["baseRefName"], created=d.get("createdAt") or "",
              merged=d.get("mergedAt") or "", closed=d.get("closedAt") or "")


def _comparison(d: dict) -> Comparison:
    commits = tuple(Commit(c["sha"], c["commit"]["message"], len(c["parents"]),
                           (c["commit"].get("author") or {}).get("date") or "") for c in d.get("commits") or [])
    return Comparison(ahead=d["ahead_by"], behind=d["behind_by"], merge_base=d["merge_base_commit"]["sha"],
                      commits=commits, files=tuple(f["filename"] for f in d.get("files") or []))


class Gh(GitHub):
    """GitHub through the gh CLI. `program` is the command that starts gh, which a test points at a stand-in.

    The first five words of each command line are part of what a failure prints, so CLI lines quote them.
    Change one only with the output it changes.
    """

    def __init__(self, program: tuple[str, ...] = ("gh",)):
        self.program = tuple(program)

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

    def login(self) -> str:
        return self._run("api", "user", "--jq", ".login", json_out=False).strip()

    def pr(self, repo_or_url, number=None) -> PR:
        where = [repo_or_url] if number is None else [number, "--repo", repo_or_url]
        return _pr(self._run("pr", "view", *where, "--json", PR_FIELDS))

    def prs(self, repo, *, state="open", head="") -> list[PR]:
        found = self._run("pr", "list", "--repo", repo, "--state", state, *(["--head", head] if head else []),
                          "--json", PR_FIELDS)
        return [_pr(d) for d in found or []]

    def head(self, repo, branch) -> str:
        return self._run("api", f"repos/{repo}/git/ref/heads/{branch}", "--jq", ".object.sha", json_out=False).strip()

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
                     author=_login(d.get("user")), labels=_names(d.get("labels")), is_pr="pull_request" in d)

    def issues(self, repo, *, author="", state="open", limit=300) -> list[Issue]:
        found = self._run("issue", "list", "--repo", repo, *(["--author", author] if author else []),
                          "--state", state, "--limit", limit, "--json", ISSUE_FIELDS)
        return [Issue(repo=repo, number=d["number"], url=d["url"], state=d["state"], title=d["title"],
                      body=d.get("body") or "", author=_login(d.get("author")), labels=_names(d.get("labels")))
                for d in found or []]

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


class Memory(GitHub):
    """GitHub as data, for tests. State what GitHub holds when you make it:

        login        the signed-in account
        prs, issues  the PR and Issue values that exist
        heads        {(repo, branch): sha}
        files        {(repo, path, ref): text}
        comparisons  {(repo, base, head): Comparison}
        labelers     the repos the account may set labels on
        labeler      {repo: label} that GitHub's own labeler adds to a PR there each time its body is edited
        next_number  the number the next PR or issue opened gets

    A write changes that state, so a later read sees it, and is also kept in `opened`, `opened_issues`,
    `labeled` and `edits`. A read of something that isn't there raises Absent or returns nothing, as GitHub
    would. The login and a comparison have no such answer, so asking for one that was never stated raises
    Unseeded. `fail` states a failure.
    """

    def __init__(self, *, login: str = "", prs=(), issues=(), heads=None, files=None, comparisons=None,
                 labelers=(), labeler=None, next_number: int = 1):
        self._login, self.next_number = login, next_number
        self._prs = {(p.repo.lower(), p.number): p for p in prs}
        self._issues = {(i.repo.lower(), i.number): i for i in issues}
        self.heads, self.files, self.comparisons = dict(heads or {}), dict(files or {}), dict(comparisons or {})
        self.labelers, self.labeler = set(labelers), dict(labeler or {})
        self.opened: list[PR] = []  # as open_pr returned them
        self.opened_issues: list[Issue] = []
        self.labeled: list[tuple[str, int, tuple[str, ...]]] = []  # (repo, number, labels) for each add that landed
        self.edits: list[tuple[str, int, str]] = []  # (repo, number, how) for each body edit that landed
        self._failures: list[list] = []

    def fail(self, method: str, where: str | None, error: str, times: int = 1) -> None:
        """Make the next `times` calls of a method fail with GhError(error). `where` is the call's first
        argument, a repo or a URL, or None for any."""
        self._failures.append([method, where, error, times])

    def _call(self, method: str, where: str | None = None) -> None:
        for failure in self._failures:
            if failure[0] == method and failure[1] in (None, where) and failure[3] > 0:
                failure[3] -= 1
                raise GhError(failure[2])

    def _find(self, repo: str, number) -> PR:
        found = self._prs.get((repo.lower(), int(number)))
        if not found:
            raise Absent(f"{repo}#{number}: Not Found (HTTP 404)")
        return found

    def _number(self) -> int:
        self.next_number += 1
        return self.next_number - 1

    def login(self) -> str:
        self._call("login")
        if not self._login:
            raise Unseeded("Memory was given no login")
        return self._login

    def pr(self, repo_or_url, number=None) -> PR:
        self._call("pr", repo_or_url)
        return self._find(*(url_parts(repo_or_url) if number is None else (repo_or_url, number)))

    def prs(self, repo, *, state="open", head="") -> list[PR]:
        self._call("prs", repo)
        return [p for (where, _), p in sorted(self._prs.items(), reverse=True)
                if where == repo.lower() and head in ("", p.branch)
                and (state in ("all", p.state.lower()) or (state, p.state) == ("closed", "MERGED"))]  # as gh pr list does

    def head(self, repo, branch) -> str:
        self._call("head", repo)
        if (repo, branch) not in self.heads:
            raise Absent(f"{repo} has no branch {branch}: Not Found (HTTP 404)")
        return self.heads[repo, branch]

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
