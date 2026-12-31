"""prune's plan: which fork branches, local branches, worktrees and tracking refs go. Offline: GitHub is a
github.Memory, the clones are temp git repos and HOME and the clone variables point into a temp folder."""
from __future__ import annotations

import dataclasses
import io
import json
import os
import re
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from _load import swarms

import github  # noqa: E402  (_load puts the scripts folder on sys.path)
import gitrun  # noqa: E402

SWARMS = "kyegomez/swarms"
FORK = "Kpeguero16/swarms"
API = "The-Swarm-Corporation/Swarms-API"
DOCS = "The-Swarm-Corporation/swarms-framework-docs"
SKILLS = "Kpeguero16/skills"
ME = "Kpeguero16"
OTHER = "someone"


def sha(c: str) -> str:
    return c * 40


def pr(n, state, head, oid, base="master", owner=ME, author=ME, repo=SWARMS) -> github.PR:
    """A PR by `author` whose head branch lives on `owner`'s fork."""
    return github.PR(repo=repo, number=n, state=state, branch=head, sha=oid, base=base, head_owner=owner, author=author)


def framework(clone: Path = Path("/nowhere")) -> swarms.PruneRepo:
    return swarms.PruneRepo(repo=SWARMS, fork="Kpeguero16/swarms", base="master", clone=clone, is_target=True)


def facts(mine=(), open_prs=(), fork=None, upstream=None, default="master") -> swarms.RepoFacts:
    return swarms.RepoFacts(tuple(mine), tuple(open_prs), dict(fork or {}), dict(upstream or {}), default)


def lines(rows) -> list[str]:
    return [swarms.prune_line(r) for r in rows]


class ForkRules(unittest.TestCase):
    def test_f1_deletes_a_branch_at_the_head_of_my_merged_pr(self):
        f = facts(mine=[pr(5, "MERGED", "fix/a", sha("a"))], fork={"fix/a": sha("a"), "master": sha("0")})
        self.assertEqual(lines(swarms.fork_rows(framework(), f, swarms.Protect())),
                         ["DELETE fork Kpeguero16/swarms fix/a aaaaaaaa F1 #5"])

    def test_f1_knows_my_fork_whatever_case_github_gives_my_login_in(self):
        f = facts(mine=[pr(5, "MERGED", "fix/a", sha("a"), owner=ME.lower())], fork={"fix/a": sha("a"), "master": sha("0")})
        self.assertEqual(lines(swarms.fork_rows(framework(), f, swarms.Protect())),
                         ["DELETE fork Kpeguero16/swarms fix/a aaaaaaaa F1 #5"])

    def test_f1_keeps_a_moved_tip_an_open_pr_a_protected_name_and_the_default_branch(self):
        mine = [pr(5, "MERGED", "fix/a", sha("a")), pr(6, "MERGED", "fix/b", sha("b")),
                pr(7, "MERGED", "fix/c", sha("c")), pr(8, "MERGED", "master", sha("0")),
                pr(9, "MERGED", "fix/d", sha("d"), owner=OTHER), pr(10, "MERGED", "fix/p", sha("9"))]
        open_prs = [pr(20, "OPEN", "fix/b", sha("e")), pr(21, "OPEN", "x", sha("f"), base="fix/c")]
        f = facts(mine=mine, open_prs=open_prs, default="master",
                  fork={"fix/a": sha("1"), "fix/b": sha("b"), "fix/c": sha("c"), "master": sha("0"),
                        "fix/d": sha("d"), "fix/p": sha("9")})
        got = lines(swarms.fork_rows(framework(), f, swarms.Protect(branches=frozenset({"fix/p"}))))
        self.assertEqual(got, [
            "REPORT merged-kept fork Kpeguero16/swarms fix/a 11111111: the tip moved after #5 merged",
            "REPORT merged-kept fork Kpeguero16/swarms fix/d dddddddd: #9 merged from someone:fix/d, not this fork",
            f"KEEP fork Kpeguero16/swarms fix/p 99999999 F1 #10: {swarms.PROTECTED}",
        ])

    def test_f2_deletes_an_untouched_copy_of_an_upstream_branch(self):
        f = facts(fork={"feat/x": sha("a")}, upstream={"feat/x": sha("a")})
        self.assertEqual(lines(swarms.fork_rows(framework(), f, swarms.Protect())),
                         ["DELETE fork Kpeguero16/swarms feat/x aaaaaaaa F2"])

    def test_f2_keeps_a_copy_someone_opened_a_pr_from_and_one_whose_upstream_moved(self):
        # #31 is someone's open PR whose head is Kpeguero16:feat/x, so it uses my copy
        f = facts(open_prs=[pr(30, "OPEN", "feat/x", sha("a"), owner=OTHER), pr(31, "OPEN", "feat/x", sha("a"))],
                  fork={"feat/x": sha("a"), "feat/y": sha("b"), "feat/z": sha("c")},
                  upstream={"feat/x": sha("a"), "feat/y": sha("2"), "feat/z": sha("c")},
                  mine=[pr(3, "CLOSED", "feat/z", sha("c"))])
        self.assertEqual(lines(swarms.fork_rows(framework(), f, swarms.Protect())), [
            "REPORT no-pr fork Kpeguero16/swarms feat/y bbbbbbbb: upstream feat/y is at 22222222",
            "REPORT closed-unmerged fork Kpeguero16/swarms feat/z cccccccc",
        ])
        # an open PR from someone else's fork with the same branch name doesn't use mine
        f = facts(open_prs=[pr(30, "OPEN", "feat/x", sha("a"), owner=OTHER)],
                  fork={"feat/x": sha("a")}, upstream={"feat/x": sha("a")})
        self.assertEqual(lines(swarms.fork_rows(framework(), f, swarms.Protect())),
                         ["DELETE fork Kpeguero16/swarms feat/x aaaaaaaa F2"])

    def test_the_skills_repo_has_no_f2_and_keeps_the_branch_its_clone_has_checked_out(self):
        skills = swarms.PruneRepo(repo=SKILLS, fork=SKILLS, base="main", clone=Path("/nowhere"), is_target=False)
        f = facts(mine=[pr(5, "MERGED", "t3/a", sha("a"), base="main")], default="main",
                  fork={"t3/a": sha("a"), "t3/copy": sha("b"), "main": sha("0")}, upstream={"t3/copy": sha("b")})
        self.assertEqual(lines(swarms.fork_rows(skills, f, swarms.Protect(), keep={"t3/a": "checked out in /c"})), [
            "KEEP fork Kpeguero16/skills t3/a aaaaaaaa F1 #5: checked out in /c",
            "REPORT no-pr fork Kpeguero16/skills t3/copy bbbbbbbb",
        ])


def git(cwd, *args) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t",
                           "-c", "commit.gpgsign=false", *map(str, args)],
                          check=True, capture_output=True, text=True).stdout.strip()


class Clone:
    """A main clone of kyegomez/swarms with an upstream remote (a bare repo whose path names the repo) and an
    origin that names the fork. Commits are made with commit-tree, so the main clone never switches branches."""

    def __init__(self, root: Path, repo: str = SWARMS, fork: str = "Kpeguero16/swarms", base: str = "master"):
        self.root, self.base = root, base
        self.up = root / "up" / repo
        self.path = root / "clones" / repo.split("/")[1]
        self.up.mkdir(parents=True)
        git(self.up, "init", "-q", "--bare", "-b", base)
        self.path.mkdir(parents=True)
        git(self.path, "init", "-q", "-b", base)
        self.remote = "upstream" if fork != repo else "origin"  # the skills repo is its own fork: origin only
        git(self.path, "remote", "add", self.remote, self.up)
        if fork != repo:
            git(self.path, "remote", "add", "origin", root / "forks" / fork)
        (self.path / "README.md").write_text("hi\n")
        git(self.path, "add", "README.md")
        git(self.path, "commit", "-q", "-m", "base")
        git(self.path, "push", "-q", self.remote, f"{base}:refs/heads/{base}")
        self.n = 0

    def commit(self, parent: str, where: Path | None = None) -> str:
        self.n += 1
        where = where or self.path
        return git(where, "commit-tree", f"{parent}^{{tree}}", "-p", parent, "-m", f"c{self.n}")

    def branch(self, name: str, parent: str | None = None) -> str:
        tip = self.commit(parent or self.base)
        git(self.path, "branch", name, tip)
        return tip

    def upstream_only(self, parent: str, ref: str) -> str:
        """A commit on top of parent that exists only upstream, under ref."""
        git(self.path, "push", "-q", "upstream", f"{parent}:refs/heads/tmp-push")
        tip = self.commit(parent, where=self.up)
        git(self.up, "update-ref", ref, tip)
        git(self.up, "update-ref", "-d", "refs/heads/tmp-push")
        return tip

    def repo(self) -> swarms.PruneRepo:
        return swarms.PruneRepo(repo=SWARMS, fork="Kpeguero16/swarms", base=self.base, clone=self.path, is_target=True)


class LocalRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.c = Clone(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, f, protect=swarms.Protect(), **kw):
        return lines(swarms.local_rows(self.c.repo(), f, protect, **kw))

    def test_a_b_and_c_delete_branches_that_no_worktree_has_checked_out(self):
        a = self.c.branch("t3/a")
        b = self.c.branch("t3/b")
        b_head = self.c.upstream_only(b, "refs/pull/6/head")  # the PR got one more commit after this tip
        c = self.c.branch("t3/c")
        git(self.c.path, "push", "-q", "upstream", f"{c}:refs/heads/master")  # merged with a merge, not a squash
        git(self.c.path, "branch", "fix/in-base", c)  # C is for t3/ branches only
        f = facts(mine=[pr(5, "MERGED", "t3/a", a), pr(6, "MERGED", "t3/b", b_head)])
        self.assertEqual(self.plan(f), [
            f"DELETE branch {SWARMS} t3/a {a[:8]} A #5",
            f"DELETE branch {SWARMS} t3/b {b[:8]} B #6",
            f"DELETE branch {SWARMS} t3/c {c[:8]} C",
        ])

    def test_the_base_an_open_pr_and_a_protected_name_never_go(self):
        base = git(self.c.path, "rev-parse", "master")
        same_name = self.c.branch("fix/open")
        same_tip = self.c.branch("fix/tip")
        differs = self.c.branch("fix/differs")
        prot = self.c.branch("t3/prot")
        mine = [pr(8, "MERGED", "master", base), pr(11, "MERGED", "fix/open", same_name),
                pr(12, "MERGED", "fix/tip", same_tip), pr(13, "MERGED", "fix/differs", differs),
                pr(15, "MERGED", "t3/prot", prot)]
        open_prs = [pr(20, "OPEN", "fix/open", same_name), pr(21, "OPEN", "other", same_tip, owner=OTHER),
                    pr(22, "OPEN", "fix/differs", sha("e"))]
        got = self.plan(facts(mine=mine, open_prs=open_prs), swarms.Protect(branches=frozenset({"t3/prot"})))
        self.assertEqual(got, [
            f"REPORT differs-from-open-pr branch {SWARMS} fix/differs {differs[:8]}: #22 is at eeeeeeee",
            f"KEEP branch {SWARMS} t3/prot {prot[:8]} A #15: {swarms.PROTECTED}",
        ])

    def test_closed_and_pr_less_branches_are_reported_and_branches_in_base_are_silent(self):
        closed = self.c.branch("fix/closed")
        nopr = self.c.branch("fix/nopr")
        git(self.c.path, "branch", "fix/inbase", "master")
        got = self.plan(facts(mine=[pr(16, "CLOSED", "fix/closed", closed)]))
        self.assertEqual(got, [f"REPORT closed-unmerged branch {SWARMS} fix/closed {closed[:8]}",
                               f"REPORT no-pr branch {SWARMS} fix/nopr {nopr[:8]}"])

    def test_a_merged_branch_checked_out_in_the_main_clone_is_kept(self):
        tip = self.c.branch("t3/here")
        git(self.c.path, "checkout", "-q", "t3/here")
        got = self.plan(facts(mine=[pr(5, "MERGED", "t3/here", tip)]))
        self.assertEqual(got, [f"KEEP branch {SWARMS} t3/here {tip[:8]} A #5: checked out in the main clone "
                               f"{self.c.path}"])


def age(top: Path, days: float = 10) -> None:
    """Every file under top, .git aside, last changed `days` ago."""
    old = time.time() - days * 86400
    for folder, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            if f != ".git":
                os.utime(os.path.join(folder, f), (old, old))


class Worktrees(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.c = Clone(self.root)
        self.tip = self.c.branch("t3/done")
        self.wt = self.root / "wt" / "done"
        git(self.c.path, "worktree", "add", "-q", self.wt, "t3/done")
        self.f = facts(mine=[pr(5, "MERGED", "t3/done", self.tip)])
        self.complete = swarms.Protect(complete=True)

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, protect=None, **kw):
        age(self.wt)
        return lines(swarms.local_rows(self.c.repo(), self.f, protect or self.complete, **kw))

    def kept(self, reason):
        return [f"KEEP worktree {SWARMS} {self.wt} t3/done {self.tip[:8]} A #5: {reason}"]

    def test_a_merged_clean_old_worktree_goes_with_its_branch(self):
        self.assertEqual(self.plan(), [f"DELETE worktree {SWARMS} {self.wt} t3/done {self.tip[:8]} A #5"])

    def test_ignorable_leftovers_dont_count_as_work(self):
        (self.wt / "__pycache__").mkdir()
        (self.wt / "__pycache__" / "x.pyc").write_bytes(b"x")
        (self.wt / ".DS_Store").write_bytes(b"x")
        (self.wt / "pkg" / ".pytest_cache").mkdir(parents=True)
        (self.wt / "pkg" / ".pytest_cache" / "v").write_text("x")
        self.assertEqual(self.plan(), [f"DELETE worktree {SWARMS} {self.wt} t3/done {self.tip[:8]} A #5"])

    def test_a_tasks_folder_or_a_dotenv_is_work(self):
        (self.wt / "tasks").mkdir()
        (self.wt / "tasks" / "notes.md").write_text("x")
        self.assertEqual(self.plan(), self.kept("has work: 1 path"))
        (self.wt / ".gitignore").write_text(".env\n")
        (self.wt / ".env").write_text("KEY=1\n")
        self.assertEqual(self.plan(), self.kept("has work: 3 paths"))

    def ignored_folder(self, name: str) -> Path:
        """A folder in the worktree that git ignores through the clone's info/exclude, holding a .env."""
        with (self.c.path / ".git" / "info" / "exclude").open("a", encoding="utf-8") as f:
            f.write(f"{name}/\n")
        (self.wt / name).mkdir()
        (self.wt / name / ".env").write_text("KEY=1\n")
        return self.wt / name

    def test_an_ignored_folder_whose_name_git_quotes_is_still_looked_inside(self):
        self.ignored_folder("build-é")  # git status quotes this name unless asked for -z
        self.assertEqual(self.plan(), self.kept("has work: 1 path"))

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a folder this user can't read")
    def test_an_ignored_folder_that_cant_be_read_counts_as_work(self):
        folder = self.ignored_folder("build") / "secret"  # git lists build/ and doesn't look inside
        (folder.parent / ".env").rename(folder.parent / ".DS_Store")  # ignorable, so only secret/ can hold work
        folder.mkdir()
        os.chmod(folder, 0)
        try:
            self.assertEqual(self.plan(), self.kept("has work: 1 path"))
        finally:
            os.chmod(folder, 0o755)

    def test_a_recent_file_keeps_it(self):
        age(self.wt)
        os.utime(self.wt / "README.md", None)
        got = lines(swarms.local_rows(self.c.repo(), self.f, self.complete, days=3))
        self.assertEqual(got, self.kept("a file changed in the last 3 days"))

    def test_a_protected_path_an_incomplete_protect_file_and_the_working_folder_keep_it(self):
        listed = swarms.Protect(complete=True, worktrees=frozenset({swarms.same_path(self.wt)}))
        self.assertEqual(self.plan(listed), self.kept("protected by a thread"))
        self.assertEqual(self.plan(swarms.Protect(worktrees=frozenset())),
                         self.kept("no complete protect file, so no worktree goes this run"))
        (self.wt / "sub").mkdir()
        self.assertEqual(self.plan(here=self.wt / "sub"), self.kept("prune runs from it"))
        self.assertEqual(self.plan(main_clones=(self.wt,)),
                         [f"KEEP branch {SWARMS} t3/done {self.tip[:8]} A #5: checked out in the main clone {self.wt}"])

    def test_unmerged_worktrees_with_work_and_commit_free_ones_are_reported(self):
        git(self.c.path, "worktree", "add", "-q", "--detach", self.root / "wt" / "free", "master")
        git(self.c.path, "worktree", "add", "-q", "-b", "fix/busy", self.root / "wt" / "busy", self.c.commit("master"))
        (self.root / "wt" / "busy" / "draft.md").write_text("x")
        got = self.plan(protect=swarms.Protect(complete=True, worktrees=frozenset({swarms.same_path(self.wt)})))
        busy = git(self.root / "wt" / "busy", "rev-parse", "HEAD")
        size = swarms.dir_size(self.root / "wt" / "free")
        self.assertEqual(got, [
            f"REPORT no-pr branch {SWARMS} fix/busy {busy[:8]}",
            f"KEEP worktree {SWARMS} {self.wt} t3/done {self.tip[:8]} A #5: protected by a thread",
            f"REPORT has-work worktree {SWARMS} {self.root / 'wt' / 'busy'}: 1 path",
            "REPORT commit-free worktree kyegomez/swarms: 1 worktrees, 0.0 MB",
        ])
        free = [r for r in swarms.local_rows(self.c.repo(), self.f, swarms.Protect()) if r["kind"] == "commit-free"]
        self.assertEqual(free[0]["size_bytes"], size)
        self.assertGreater(size, 0)

    def test_a_warning_from_git_prints_on_one_line(self):
        r = swarms.row("WARN", repo=SWARMS, reason="git fetch failed: fatal: no\n\nPlease check")
        self.assertEqual(swarms.prune_line(r), f"WARN {SWARMS}: git fetch failed: fatal: no Please check")

    def test_tracking_refs_of_branches_gone_from_the_fork_go(self):
        head = git(self.c.path, "rev-parse", "master")
        for b in ("master", "fix/gone", "fix/there"):
            git(self.c.path, "update-ref", f"refs/remotes/origin/{b}", head)
        self.f = dataclasses.replace(self.f, fork_branches={"master": head, "fix/there": head})
        got = self.plan()
        self.assertIn(f"DELETE ref {SWARMS} origin/fix/gone {head[:8]}", got)
        self.assertEqual([g for g in got if g.startswith("DELETE ref")],
                         [f"DELETE ref {SWARMS} origin/fix/gone {head[:8]}"])


FORKS = {SWARMS: FORK, DOCS: "Kpeguero16/swarms-framework-docs", API: "Kpeguero16/Swarms-API",
         "The-Swarm-Corporation/swarms-api-docs": "Kpeguero16/swarms-api-docs", SKILLS: SKILLS}


def hub(prs=(), branches=None, login=ME, make=github.Memory, **state) -> github.Memory:
    """GitHub for prune: the login, the PRs, and each repo's or fork's branches as {repo: {name: sha}}. Every
    fork's default branch is stated, main for the skills repo and master for the rest."""
    heads = {(repo, name): tip for repo, named in (branches or {}).items() for name, tip in named.items()}
    defaults = {fork: "main" if fork == SKILLS else "master" for fork in FORKS.values()}
    return make(login=login, prs=prs, heads=heads, defaults=defaults, **state)


class PruneCase(unittest.TestCase):
    """HOME, the clone variables and the skills clone in a temp folder; run_prune runs main on a github.Memory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.env = {"HOME": str(self.root / "home"), "USERPROFILE": str(self.root / "home")}
        for var in ("SWARMS_REPO", "SWARMS_DOCS_REPO", "SWARMS_API_REPO", "SWARMS_API_DOCS_REPO"):
            self.env[var] = str(self.root / "none" / var)
        self.skills_clone = self.root / "none" / "skills"

    def tearDown(self):
        self.tmp.cleanup()

    def run_prune(self, hub, *args):
        out, err = io.StringIO(), io.StringIO()
        self.out = out  # what was printed, for a run that raises
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(swarms, "installed_clone", lambda home: self.skills_clone), \
                redirect_stdout(out), redirect_stderr(err):
            code = swarms.main(["prune", *map(str, args)], hub=hub)
        return code, out.getvalue(), err.getvalue()


class Command(PruneCase):

    def test_the_repos_prune_covers_are_the_ones_these_tests_state(self):
        with mock.patch.dict(os.environ, self.env):
            self.assertEqual({r.repo: r.fork for r in swarms.prune_repos(Path(self.env["HOME"]))}, FORKS)

    def test_a_wrong_gh_login_fails_before_anything(self):
        # A branch that would go, and no default branch stated: any read past the login would show.
        wrong = github.Memory(login="someone", prs=[pr(5, "MERGED", "fix/a", sha("a"))], heads={(FORK, "fix/a"): sha("a")})
        code, out, _ = self.run_prune(wrong, "--apply")
        self.assertEqual(code, 1)
        self.assertEqual(out, "FAIL gh is logged in as someone, not Kpeguero16; run gh auth switch -u Kpeguero16\n")
        self.assertEqual((wrong.dropped, wrong.synced), ([], []))

    def test_the_login_check_ignores_case(self):
        code, out, _ = self.run_prune(hub(login=ME.lower()))
        self.assertEqual(code, 0, out)
        self.assertNotIn("FAIL gh is logged in", out)

    def test_a_failed_query_skips_that_repo_and_exits_1_while_the_others_go_on(self):
        seen = hub([pr(5, "MERGED", "fix/a", sha("a"))], {FORK: {"fix/a": sha("a"), "master": sha("0")}})
        seen.fail("branches", "Kpeguero16/Swarms-API", "gh api Kpeguero16/Swarms-API: HTTP 404")
        code, out, _ = self.run_prune(seen)
        got = out.splitlines()
        self.assertEqual(code, 1)
        self.assertIn("DELETE fork Kpeguero16/swarms fix/a aaaaaaaa F1 #5", got)
        self.assertIn(f"INFO {SWARMS}: no clone at {self.env['SWARMS_REPO']}, local steps skipped", got)
        self.assertEqual([g for g in got if g.startswith("WARN")],
                         [f"WARN {API}: a gh query failed, so nothing in this repo was decided: "
                          "gh api Kpeguero16/Swarms-API: HTTP 404"])
        self.assertIn("INFO The-Swarm-Corporation/swarms-api-docs: no clone at "
                      f"{self.env['SWARMS_API_DOCS_REPO']}, local steps skipped", got)
        self.assertEqual(got[-1], "RESULT plan: 1 to delete (fork 1, branch 0, worktree 0, ref 0), 0 kept, 1 warning")
        self.assertEqual(seen.dropped, [])  # a plan deletes nothing

    def test_json_dash_prints_the_rows_as_json_and_the_lines_on_stderr(self):
        seen = hub([pr(5, "MERGED", "fix/a", sha("a"))], {FORK: {"fix/a": sha("a")}})
        code, out, err = self.run_prune(seen, "--fork", "--json", "-")
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(rows, [dict(action="DELETE", scope="fork", repo="Kpeguero16/swarms", name="fix/a",
                                     sha=sha("a"), rule="F1", pr=5, path=None, reason=None, kind=None,
                                     size_bytes=None)])
        self.assertEqual(err.splitlines()[-1],
                         "RESULT plan: 1 to delete (fork 1, branch 0, worktree 0, ref 0), 0 kept, 0 warnings")

    def test_the_skills_repo_keeps_the_branch_its_clone_has_checked_out_on_both_sides(self):
        c = Clone(self.root, repo=SKILLS, fork=SKILLS, base="main")
        self.skills_clone = c.path
        tip = c.branch("t3/a")
        git(c.path, "checkout", "-q", "t3/a")
        seen = hub([pr(5, "MERGED", "t3/a", tip, base="main", repo=SKILLS)], {SKILLS: {"t3/a": tip, "main": sha("0")}})
        code, out, _ = self.run_prune(seen)
        got = out.splitlines()
        self.assertEqual(code, 0, out)
        self.assertIn(f"KEEP fork {SKILLS} t3/a {tip[:8]} F1 #5: checked out in {c.path}", got)
        self.assertIn(f"KEEP branch {SKILLS} t3/a {tip[:8]} A #5: checked out in the main clone {c.path}", got)

    def test_the_facts_hold_upstream_branches_for_a_target_only_and_the_forks_own_default_branch(self):
        seen = hub([pr(5, "MERGED", "fix/a", sha("a")), pr(6, "OPEN", "fix/b", sha("b"), owner=OTHER, author=OTHER)],
                   {FORK: {"fix/a": sha("a"), "main": sha("0")}, SWARMS: {"master": sha("1")}, SKILLS: {"t3/a": sha("c")}})
        seen.defaults[FORK] = "main"
        got = swarms.repo_facts(seen, framework(), True)
        self.assertEqual(got, facts(mine=[seen.pr(SWARMS, 5)], open_prs=[seen.pr(SWARMS, 6)], default="main",
                                    fork={"fix/a": sha("a"), "main": sha("0")}, upstream={"master": sha("1")}))
        # the local pass needs neither, and takes the repo's base for the default
        self.assertEqual(swarms.repo_facts(seen, framework(), False),
                         dataclasses.replace(got, upstream_branches={}, default="master"))
        seen.defaults[FORK] = ""  # GitHub names none
        self.assertEqual(swarms.repo_facts(seen, framework(), True).default, "master")
        # no upstream to compare with: the skills repo's branches are the fork's and nothing else
        skills = swarms.PruneRepo(repo=SKILLS, fork=SKILLS, base="main", clone=Path("/nowhere"), is_target=False)
        self.assertEqual(swarms.repo_facts(seen, skills, True), facts(fork={"t3/a": sha("c")}, default="main"))


class ApplyCase(PruneCase):
    """A plain tasks root and a machine name for the record."""

    def setUp(self):
        super().setUp()
        self.env.update(SWARMS_TASKS=str(self.root / "tasks"), SWARMS_MACHINE="testbox")

    def record(self) -> list[str]:
        files = list((self.root / "tasks" / "spring-cleaning").glob("*.txt"))
        self.assertEqual([f.name for f in files], [f"{swarms.dt.date.today().isoformat()}-testbox.txt"])
        return files[0].read_text(encoding="utf-8").splitlines()

    def recorded(self) -> list[str]:
        """The names the record says this run deleted."""
        return [line.split("\t")[4] for line in self.record() if not line.startswith("#")]


class Apply(ApplyCase):

    def test_f1_deletes_the_fork_branch_and_records_it(self):
        seen = hub([pr(5, "MERGED", "fix/a", sha("a"))], {FORK: {"fix/a": sha("a"), "master": sha("0")}})
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        got = out.splitlines()
        self.assertEqual(code, 0, out)
        self.assertEqual(seen.dropped, [(FORK, "fix/a", sha("a"))])
        self.assertEqual(seen.branches(FORK), {"master": sha("0")})
        self.assertIn("DELETE fork Kpeguero16/swarms fix/a aaaaaaaa F1 #5", got)
        self.assertEqual(got[-1], "RESULT applied: 1 deleted (fork 1, branch 0, worktree 0, ref 0), 0 kept, "
                                  "0 warnings")
        today = swarms.dt.date.today().isoformat()
        self.assertEqual(self.record()[-1],
                         "\t".join([today, "testbox", "fork", "Kpeguero16/swarms", "fix/a", sha("a"), "F1", "5"]))

    def test_a_pr_list_as_long_as_its_limit_decides_nothing_in_that_repo(self):
        # 1,000 open PRs: the list may be cut off, and a cut-off list could hide the open PR that keeps a branch.
        crowd = [pr(n, "OPEN", f"feat/{n}", sha("f"), owner=OTHER, author=OTHER) for n in range(1001, 2001)]
        seen = hub([pr(5, "MERGED", "fix/a", sha("a")), *crowd, pr(6, "MERGED", "fix/b", sha("b"), repo=API)],
                   {FORK: {"fix/a": sha("a")}, "Kpeguero16/Swarms-API": {"fix/b": sha("b")}})
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        got = out.splitlines()
        self.assertEqual(code, 1, out)
        self.assertIn(f"WARN {SWARMS}: a gh query failed, so nothing in this repo was decided: "
                      f"gh pr list --repo {SWARMS} --state open hit its limit of 1000", got)
        self.assertFalse([g for g in got if re.search(rf"{FORK}[ :]", g)], out)  # not planned, not deleted, not synced
        self.assertEqual(seen.dropped, [("Kpeguero16/Swarms-API", "fix/b", sha("b"))])
        self.assertNotIn((FORK, SWARMS, "master"), seen.synced)
        # one PR fewer and the list is whole
        seen = hub([pr(5, "MERGED", "fix/a", sha("a")), *crowd[1:]], {FORK: {"fix/a": sha("a")}})
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        self.assertEqual((code, seen.dropped), (0, [(FORK, "fix/a", sha("a"))]), out)

    def test_my_own_pr_list_as_long_as_its_limit_decides_nothing_either(self):
        mine = [pr(n, "MERGED", f"fix/{n}", sha("a")) for n in range(1, 1001)]
        seen = hub(mine, {FORK: {"fix/1": sha("a")}})
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        self.assertIn(f"WARN {SWARMS}: a gh query failed, so nothing in this repo was decided: "
                      f"gh pr list --repo {SWARMS} --author Kpeguero16 --state all hit its limit of 1000", out.splitlines())
        self.assertEqual((code, seen.dropped), (1, []))

    def test_a_dry_run_deletes_nothing_on_github(self):
        seen = hub([pr(5, "MERGED", "fix/a", sha("a"))],
                   {FORK: {"fix/a": sha("a"), "feat/up": sha("e")}, SWARMS: {"feat/up": sha("e")}})
        code, out, _ = self.run_prune(seen, "--fork")
        self.assertEqual(code, 0, out)
        self.assertEqual([g for g in out.splitlines() if g.startswith("DELETE")],
                         ["DELETE fork Kpeguero16/swarms feat/up eeeeeeee F2", "DELETE fork Kpeguero16/swarms fix/a aaaaaaaa F1 #5"])
        self.assertEqual((seen.dropped, seen.synced, sorted(seen.branches(FORK))), ([], [], ["feat/up", "fix/a"]))

    def test_only_the_branches_the_rules_name_are_deleted(self):
        # Every kind of branch the fork rules keep, beside one F1 and one F2 that go.
        mine = [pr(1, "MERGED", "fix/gone", sha("a")), pr(2, "MERGED", "fix/moved", sha("b")),
                pr(3, "MERGED", "fix/open", sha("c")), pr(4, "CLOSED", "fix/closed", sha("d")),
                pr(5, "MERGED", "fix/theirs", sha("e"), owner=OTHER), pr(6, "MERGED", "fix/held", sha("f")),
                pr(7, "MERGED", "fix/base", sha("7")), pr(8, "MERGED", "master", sha("0"))]
        open_prs = [pr(20, "OPEN", "fix/open", sha("c")), pr(21, "OPEN", "x", sha("8"), base="fix/base", owner=OTHER, author=OTHER),
                    pr(22, "OPEN", "feat/used", sha("9"), author=OTHER)]  # someone's PR from my copy
        fork = {"fix/gone": sha("a"), "fix/moved": sha("1"), "fix/open": sha("c"), "fix/closed": sha("d"),
                "fix/theirs": sha("e"), "fix/held": sha("f"), "fix/base": sha("7"), "master": sha("0"),
                "fix/nopr": sha("2"), "feat/copy": sha("3"), "feat/ahead": sha("4"), "feat/used": sha("9")}
        seen = hub(mine + open_prs, {FORK: fork, SWARMS: {"feat/copy": sha("3"), "feat/ahead": sha("5"), "feat/used": sha("9")}})
        protect = self.root / "protect.json"
        protect.write_text(json.dumps({"complete": True, "worktrees": [], "branches": ["fix/held"]}))
        code, out, _ = self.run_prune(seen, "--fork", "--apply", "--protect", protect)
        self.assertEqual(code, 0, out)
        self.assertEqual(seen.dropped, [(FORK, "feat/copy", sha("3")), (FORK, "fix/gone", sha("a"))])
        self.assertEqual(seen.branches(FORK), {b: s for b, s in fork.items() if b not in ("feat/copy", "fix/gone")})
        self.assertIn(f"KEEP fork Kpeguero16/swarms fix/held ffffffff F1 #6: {swarms.PROTECTED}", out.splitlines())
        self.assertEqual(self.recorded(), ["feat/copy", "fix/gone"])

    def test_a_moved_tip_keeps_a_gone_branch_counts_and_a_failed_delete_warns_while_the_rest_go_on(self):
        mine = [pr(n, "MERGED", f"fix/{c}", sha(c)) for n, c in enumerate("abcd", start=1)]
        fork = {f"fix/{c}": sha(c) for c in "abcd"} | {"feat/up": sha("e"), "feat/up2": sha("f"), "feat/up3": sha("3")}
        refusal = "gh api -X DELETE repos/Kpeguero16/swarms/git/refs/heads/fix/c: Reference cannot be deleted (HTTP 422)"
        seen = hub(mine, {FORK: fork, SWARMS: {"feat/up": sha("e"), "feat/up2": sha("f"), "feat/up3": sha("3")}},
                   moves={(FORK, "fix/a"): sha("1"), (FORK, "fix/b"): None, (SWARMS, "feat/up2"): sha("2"),
                          (SWARMS, "feat/up3"): None},
                   refused={(FORK, "fix/c"): refusal})
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        got = out.splitlines()
        self.assertEqual(code, 1, out)
        self.assertEqual(seen.dropped, [(FORK, "feat/up", sha("e")), (FORK, "fix/d", sha("d"))])
        for line in ["DELETE fork Kpeguero16/swarms feat/up eeeeeeee F2",
                     "KEEP fork Kpeguero16/swarms feat/up2 ffffffff F2: upstream feat/up2 moved to 22222222 "
                     "after the plan",
                     "KEEP fork Kpeguero16/swarms feat/up3 33333333 F2: upstream feat/up3 is gone after the plan",
                     "KEEP fork Kpeguero16/swarms fix/a aaaaaaaa F1 #1: the tip moved to 11111111 after the plan",
                     "INFO Kpeguero16/swarms: fix/b was already gone",
                     f"WARN Kpeguero16/swarms: couldn't delete fix/c: {refusal}",
                     "DELETE fork Kpeguero16/swarms fix/d dddddddd F1 #4"]:
            self.assertIn(line, got)
        self.assertEqual(got[-1], "RESULT applied: 3 deleted (fork 3, branch 0, worktree 0, ref 0), 3 kept, "
                                  "1 warning")
        self.assertEqual(sorted(seen.branches(FORK)), ["feat/up2", "feat/up3", "fix/a", "fix/c"])
        # the record holds what this run deleted, not what someone else had
        self.assertEqual(self.recorded(), ["feat/up", "fix/d"])

    def test_a_branch_whose_head_cant_be_read_stays_with_a_warning(self):
        seen = hub([pr(5, "MERGED", "fix/a", sha("a"))], {FORK: {"fix/a": sha("a")}})
        seen.fail("head", FORK, "gh api repos/Kpeguero16/swarms/git/ref/heads/fix/a: HTTP 401: Bad credentials")
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        self.assertEqual(code, 1, out)
        self.assertIn("WARN Kpeguero16/swarms: couldn't read fix/a: gh api repos/Kpeguero16/swarms/git/ref/heads/fix/a: "
                      "HTTP 401: Bad credentials", out.splitlines())
        self.assertEqual((seen.dropped, seen.branches(FORK)), ([], {"fix/a": sha("a")}))
        self.assertFalse((self.root / "tasks").exists())

    def test_each_deletion_prints_when_done_and_is_recorded_when_a_later_repo_raises(self):
        printed = []

        class Watched(github.Memory):
            def drop_branch(hub, *args, **kw):
                printed.append(self.out.getvalue())  # what was printed before this branch was dropped
                return super().drop_branch(*args, **kw)

        seen = hub([pr(5, "MERGED", "fix/a", sha("a")), pr(6, "MERGED", "fix/b", sha("b"))],
                   {FORK: {"fix/a": sha("a"), "fix/b": sha("b"), "master": sha("0")}}, make=Watched)
        seen.fail("every_pr", DOCS, RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            self.run_prune(seen, "--fork", "--apply")
        self.assertEqual(seen.dropped, [(FORK, "fix/a", sha("a")), (FORK, "fix/b", sha("b"))])
        self.assertIn("DELETE fork Kpeguero16/swarms fix/a aaaaaaaa F1 #5", printed[1].splitlines())
        self.assertEqual(self.recorded(), ["fix/a", "fix/b"])

    def test_a_delete_that_lands_without_an_answer_counts_as_done_and_is_recorded(self):
        seen = hub([pr(5, "MERGED", "fix/a", sha("a"))], {FORK: {"fix/a": sha("a"), "master": sha("0")}},
                   unanswered={(FORK, "fix/a"): "Reference does not exist (HTTP 422)"})
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        got = out.splitlines()
        self.assertEqual(code, 0, out)
        self.assertIn("DELETE fork Kpeguero16/swarms fix/a aaaaaaaa F1 #5", got)
        self.assertEqual(got[-1], "RESULT applied: 1 deleted (fork 1, branch 0, worktree 0, ref 0), 0 kept, "
                                  "0 warnings")
        self.assertEqual(self.recorded(), ["fix/a"])

    def test_each_target_fork_is_synced_after_its_pass_but_not_the_skills_repo_or_a_skipped_repo(self):
        seen = hub()
        seen.fail("branches", "Kpeguero16/Swarms-API", "HTTP 404")
        failed = "gh repo sync Kpeguero16/swarms-framework-docs --source ...: can't sync because there are diverging changes"
        seen.fail("sync_fork", "Kpeguero16/swarms-framework-docs", failed)
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        got = out.splitlines()
        self.assertEqual(code, 1, out)
        self.assertEqual(sorted(seen.synced), [
            ("Kpeguero16/swarms", SWARMS, "master"),
            ("Kpeguero16/swarms-api-docs", "The-Swarm-Corporation/swarms-api-docs", "main"),
        ])
        self.assertIn(f"INFO Kpeguero16/swarms: synced master with {SWARMS}", got)
        self.assertIn(f"WARN Kpeguero16/swarms-framework-docs: gh repo sync failed: {failed}", got)
        # nothing synced on a dry run
        seen = hub()
        self.run_prune(seen, "--fork")
        self.assertEqual(seen.synced, [])

    def test_without_a_tasks_root_the_record_is_printed_with_a_warning(self):
        self.env["SWARMS_TASKS"] = ""  # the default root under the temp HOME doesn't exist
        seen = hub([pr(5, "MERGED", "fix/a", sha("a"))], {FORK: {"fix/a": sha("a"), "master": sha("0")}})
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        got = out.splitlines()
        self.assertEqual(code, 1, out)
        self.assertEqual(seen.dropped, [(FORK, "fix/a", sha("a"))])
        warn = [g for g in got if g.startswith("WARN")]
        self.assertEqual(len(warn), 1, out)
        self.assertTrue(warn[0].startswith("WARN the record of what was deleted wasn't written: no tasks root at "),
                        warn[0])
        today = swarms.dt.date.today().isoformat()
        record = "\t".join([today, "testbox", "fork", "Kpeguero16/swarms", "fix/a", sha("a"), "F1", "5"])
        self.assertEqual(got[got.index(warn[0]) + 1], record)
        self.assertEqual(got[-1], "RESULT applied: 1 deleted (fork 1, branch 0, worktree 0, ref 0), 0 kept, "
                                  "1 warning")
        self.assertFalse((self.root / "home" / "Documents").exists())

    def test_a_dry_run_or_an_apply_with_nothing_deleted_writes_no_record(self):
        seen = hub([pr(5, "MERGED", "fix/a", sha("a"))], {FORK: {"fix/a": sha("a"), "master": sha("0")}})
        self.run_prune(seen, "--fork")
        self.run_prune(hub(), "--fork", "--apply")
        self.assertFalse((self.root / "tasks").exists())

    def test_a_branch_whose_name_has_url_characters_goes_and_the_one_its_name_is_cut_to_stays(self):
        seen = hub([pr(5, "MERGED", "fix/a#1", sha("a"))], {FORK: {"fix/a#1": sha("a"), "fix/a": sha("b")}})
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual((seen.dropped, seen.branches(FORK)), ([(FORK, "fix/a#1", sha("a"))], {"fix/a": sha("b")}))

    def test_a_failed_delete_is_judged_by_what_the_branch_is_afterwards(self):
        names = {"fix/slow": "a", "fix/moved": "b", "fix/404": "c"}  # a 404 in a name isn't a 404 from GitHub
        refusal = "gh api -X DELETE repos/Kpeguero16/swarms/git/refs/heads/fix/404: Reference cannot be deleted (HTTP 422)"
        seen = hub([pr(n, "MERGED", b, sha(c)) for n, (b, c) in enumerate(names.items(), start=1)],
                   {FORK: {b: sha(c) for b, c in names.items()}},
                   unanswered={(FORK, "fix/slow"): "timed out after 120s"},  # went through, but gh timed out waiting
                   refused={(FORK, "fix/moved"): "Reference update failed (HTTP 422)", (FORK, "fix/404"): refusal},
                   moves={(FORK, "fix/moved"): github.InTurn(sha("b"), sha("9"))})  # it moved as the delete failed
        code, out, _ = self.run_prune(seen, "--fork", "--apply")
        got = out.splitlines()
        self.assertEqual(code, 1, out)
        for line in ["DELETE fork Kpeguero16/swarms fix/slow aaaaaaaa F1 #1",
                     "KEEP fork Kpeguero16/swarms fix/moved bbbbbbbb F1 #2: the tip moved to 99999999 after the plan",
                     f"WARN Kpeguero16/swarms: couldn't delete fix/404: {refusal}"]:
            self.assertIn(line, got)
        self.assertEqual(got[-1], "RESULT applied: 1 deleted (fork 1, branch 0, worktree 0, ref 0), 1 kept, "
                                  "1 warning")
        self.assertEqual(sorted(seen.branches(FORK)), ["fix/404", "fix/moved"])
        self.assertEqual(self.recorded(), ["fix/slow"])


class ApplyLocal(ApplyCase):
    """--local --apply on a temp clone of kyegomez/swarms, with a complete protect file."""

    def setUp(self):
        super().setUp()
        self.c = Clone(self.root)
        self.env["SWARMS_REPO"] = str(self.c.path)
        self.protect = self.root / "protect.json"
        self.protect.write_text(json.dumps({"complete": True, "worktrees": [], "branches": []}))
        self.head = git(self.c.path, "rev-parse", "master")
        self.mine = []

    def worktree(self, name: str) -> tuple[Path, str]:
        tip = self.c.branch(name)
        wt = self.root / "wt" / name.replace("/", "-")
        git(self.c.path, "worktree", "add", "-q", wt, name)
        self.mine.append(pr(len(self.mine) + 1, "MERGED", name, tip))
        return wt, tip

    def apply(self, *args):
        seen = hub(self.mine, {FORK: {"master": self.head}})
        return self.run_prune(seen, "--local", "--apply", "--protect", self.protect, *args)

    def branches(self) -> list[str]:
        return git(self.c.path, "for-each-ref", "refs/heads", "--format=%(refname:lstrip=2)").splitlines()

    def test_merged_branches_worktrees_and_stale_tracking_refs_go_and_are_recorded(self):
        a = self.c.branch("t3/a")
        self.mine.append(pr(9, "MERGED", "t3/a", a))
        wt, tip = self.worktree("t3/done")
        age(wt)
        git(self.c.path, "update-ref", "refs/remotes/origin/fix/gone", self.head)
        size = swarms.dir_size(wt)
        code, out, _ = self.apply("--json", self.root / "applied.json")
        got = out.splitlines()
        self.assertEqual(code, 0, out)
        for line in [f"DELETE branch {SWARMS} t3/a {a[:8]} A #9",
                     f"DELETE worktree {SWARMS} {wt} t3/done {tip[:8]} A #2",
                     f"DELETE ref {SWARMS} origin/fix/gone {self.head[:8]}"]:
            self.assertIn(line, got)
        self.assertEqual(got[-1], "RESULT applied: 3 deleted (fork 0, branch 1, worktree 1, ref 1), 0 kept, "
                                  "0 warnings")
        self.assertEqual(self.branches(), ["master"])
        self.assertFalse(wt.exists())
        self.assertEqual(git(self.c.path, "for-each-ref", "refs/remotes/origin"), "")
        rows = json.loads((self.root / "applied.json").read_text())
        self.assertEqual([x["size_bytes"] for x in rows if x["scope"] == "worktree"], [size])
        self.assertEqual([line.split("\t")[2:5] for line in self.record() if not line.startswith("#")],
                         [["branch", SWARMS, "t3/a"], ["worktree", SWARMS, "t3/done"],
                          ["ref", SWARMS, "origin/fix/gone"]])

    def test_a_worktree_git_refuses_to_remove_keeps_its_branch_and_warns(self):
        wt, tip = self.worktree("t3/cached")
        (wt / "__pycache__").mkdir()
        (wt / "__pycache__" / "x.pyc").write_bytes(b"x")  # ignorable to prune, untracked to git
        age(wt)
        code, out, _ = self.apply()
        got = out.splitlines()
        self.assertEqual(code, 1, out)
        warn = [g for g in got if g.startswith("WARN")]
        self.assertEqual(len(warn), 1, out)
        self.assertTrue(warn[0].startswith(f"WARN {SWARMS}: git worktree remove {wt} failed, so t3/cached stays: "),
                        warn[0])
        self.assertTrue(wt.exists())
        self.assertIn("t3/cached", self.branches())
        self.assertEqual(got[-1], "RESULT applied: 0 deleted (fork 0, branch 0, worktree 0, ref 0), 0 kept, "
                                  "1 warning")

    def test_a_lock_error_is_tried_once_more_then_warns_and_the_lock_stays(self):
        a = self.c.branch("t3/a")
        self.mine.append(pr(9, "MERGED", "t3/a", a))
        lock = self.c.path / ".git" / "refs" / "heads" / "t3" / "a.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("")
        waits = []
        with mock.patch.object(gitrun, "sleep", waits.append):
            code, out, _ = self.apply()
        self.assertEqual(code, 1, out)
        self.assertEqual(waits, [gitrun.LOCK_WAIT])
        self.assertTrue(any(g.startswith(f"WARN {SWARMS}: git branch -D t3/a failed: ") for g in out.splitlines()),
                        out)
        self.assertTrue(lock.exists())
        self.assertIn("t3/a", self.branches())
        # the other git lets go before the second try
        with mock.patch.object(gitrun, "sleep", lambda s: lock.unlink()):
            code, out, _ = self.apply()
        self.assertEqual(code, 0, out)
        self.assertIn(f"DELETE branch {SWARMS} t3/a {a[:8]} A #9", out.splitlines())

    def test_worktree_entries_whose_folder_is_gone_are_pruned_and_their_merged_branch_goes(self):
        wt, tip = self.worktree("t3/vanished")
        import shutil
        shutil.rmtree(wt)
        code, out, _ = self.apply()
        self.assertEqual(code, 0, out)
        self.assertIn(f"DELETE branch {SWARMS} t3/vanished {tip[:8]} A #1", out.splitlines())
        self.assertIn(f"INFO {SWARMS}: git worktree prune removed 1 entry whose folder was gone", out.splitlines())
        self.assertEqual(self.branches(), ["master"])
        self.assertEqual(len(swarms.worktrees(self.c.path)), 1)

    def test_the_tracking_ref_of_a_fork_branch_deleted_in_the_same_run_goes_too(self):
        git(self.c.path, "update-ref", "refs/remotes/origin/fix/a", self.head)
        state = dict(prs=[pr(5, "MERGED", "fix/a", sha("a"))], branches={FORK: {"master": self.head, "fix/a": sha("a")}})
        seen = hub(**state)
        code, out, _ = self.run_prune(seen, "--apply", "--protect", self.protect)
        got = out.splitlines()
        self.assertEqual(code, 0, out)
        self.assertEqual(seen.dropped, [(FORK, "fix/a", sha("a"))])
        self.assertIn(f"DELETE ref {SWARMS} origin/fix/a {self.head[:8]}", got)
        self.assertEqual(git(self.c.path, "for-each-ref", "refs/remotes/origin"), "")
        # the dry run plans the same
        git(self.c.path, "update-ref", "refs/remotes/origin/fix/a", self.head)
        code, out, _ = self.run_prune(hub(**state), "--protect", self.protect)
        self.assertIn(f"DELETE ref {SWARMS} origin/fix/a {self.head[:8]}", out.splitlines())

    def test_without_a_complete_protect_file_no_worktree_entry_is_pruned_and_its_branch_stays(self):
        wt, tip = self.worktree("t3/vanished")  # a live thread's worktree whose folder is missing for now
        import shutil
        shutil.rmtree(wt)
        for protect in ({"complete": False, "worktrees": [], "branches": []}, None):
            with self.subTest(protect=protect):
                if protect is None:
                    code, out, _ = self.run_prune(hub(self.mine), "--local", "--apply")
                else:
                    self.protect.write_text(json.dumps(protect))
                    code, out, _ = self.apply()
                got = out.splitlines()
                self.assertEqual(code, 0, out)
                self.assertIn(f"INFO {SWARMS}: no complete protect file, so git worktree prune didn't run", got)
                self.assertIn(f"KEEP worktree {SWARMS} {wt} t3/vanished {tip[:8]} A #1: no complete protect file, "
                              "so no worktree goes this run", got)
                self.assertIn("t3/vanished", self.branches())
                self.assertEqual(len(swarms.worktrees(self.c.path)), 2)

    def test_worktree_entries_are_not_pruned_while_a_thread_holds_one_whose_folder_is_gone(self):
        wt, tip = self.worktree("t3/vanished")
        import shutil
        shutil.rmtree(wt)
        for held in ({"worktrees": [str(wt)]}, {"branches": ["t3/vanished"]}):
            with self.subTest(held=held):
                self.protect.write_text(json.dumps({"complete": True, "worktrees": [], "branches": []} | held))
                code, out, _ = self.apply()
                self.assertIn(f"INFO {SWARMS}: a thread holds a worktree whose folder is gone, so git worktree "
                              "prune didn't run", out.splitlines())
                self.assertIn("t3/vanished", self.branches())
                self.assertEqual(len(swarms.worktrees(self.c.path)), 2)

    def test_while_worktree_prune_is_skipped_no_branch_of_a_vanished_worktree_is_planned_to_go(self):
        held, _ = self.worktree("t3/held")
        other, _ = self.worktree("t3/other")
        import shutil
        shutil.rmtree(held)
        shutil.rmtree(other)
        self.protect.write_text(json.dumps({"complete": True, "worktrees": [str(held)], "branches": []}))
        for args in ((), ("--apply",)):
            with self.subTest(args=args):
                seen = hub(self.mine, {FORK: {"master": self.head}})
                code, out, _ = self.run_prune(seen, "--local", "--protect", self.protect, *args)
                self.assertEqual(code, 0, out)
                self.assertFalse([g for g in out.splitlines() if g.startswith(("DELETE", "WARN"))], out)
                self.assertEqual(self.branches(), ["master", "t3/held", "t3/other"])
                self.assertEqual(len(swarms.worktrees(self.c.path)), 3)

    def test_a_repo_skipped_on_a_failed_query_keeps_its_worktree_entries(self):
        wt, _ = self.worktree("t3/vanished")
        import shutil
        shutil.rmtree(wt)
        seen = hub(self.mine)
        seen.fail("every_pr", SWARMS, "HTTP 404")
        code, out, _ = self.run_prune(seen, "--local", "--apply", "--protect", self.protect)
        self.assertEqual(code, 1, out)
        self.assertNotIn("git worktree prune removed", out)
        self.assertEqual(len(swarms.worktrees(self.c.path)), 2)
        self.assertIn("t3/vanished", self.branches())

    def test_a_tracking_ref_goes_with_its_sha_recorded_and_only_while_it_hasnt_moved(self):
        git(self.c.path, "update-ref", "refs/remotes/origin/fix/gone", self.head)
        code, out, _ = self.apply()
        self.assertEqual(code, 0, out)
        self.assertIn(f"DELETE ref {SWARMS} origin/fix/gone {self.head[:8]}", out.splitlines())
        rows = [line.split("\t") for line in self.record() if not line.startswith("#")]
        self.assertEqual([r[2:6] for r in rows], [["ref", SWARMS, "origin/fix/gone", self.head]])
        self.assertIn("# To restore a tracking ref: git update-ref refs/remotes/<name> <sha> in that repo's clone.",
                      self.record())
        moved = self.c.commit("master")
        git(self.c.path, "update-ref", "refs/remotes/origin/fix/moved", moved)
        got = swarms.apply_local(self.c.repo(), swarms.row("DELETE", "ref", SWARMS, name="origin/fix/moved",
                                                           sha=self.head))
        self.assertEqual([x["action"] for x in got], ["WARN"])
        self.assertEqual(git(self.c.path, "rev-parse", "refs/remotes/origin/fix/moved"), moved)

    def test_a_symbolic_tracking_ref_is_never_planned_and_its_target_survives(self):
        git(self.c.path, "update-ref", "refs/remotes/origin/master", self.head)
        git(self.c.path, "symbolic-ref", "refs/remotes/origin/gone", "refs/remotes/origin/master")
        code, out, _ = self.apply()
        self.assertEqual(code, 0, out)
        self.assertFalse([g for g in out.splitlines() if g.startswith("DELETE ref")], out)
        self.assertEqual(git(self.c.path, "rev-parse", "refs/remotes/origin/master"), self.head)
        self.assertEqual(git(self.c.path, "symbolic-ref", "refs/remotes/origin/gone"), "refs/remotes/origin/master")
        # a symbolic ref planned anyway goes by itself, never its target
        got = swarms.apply_local(self.c.repo(), swarms.row("DELETE", "ref", SWARMS, name="origin/gone",
                                                           sha=self.head))
        self.assertEqual([x["action"] for x in got], ["DELETE"])
        self.assertEqual(git(self.c.path, "rev-parse", "refs/remotes/origin/master"), self.head)
        self.assertEqual(git(self.c.path, "for-each-ref", "--format=%(refname)", "refs/remotes/origin"),
                         "refs/remotes/origin/master")

    def test_a_branch_or_worktree_that_moved_since_the_plan_stays(self):
        a = self.c.branch("t3/a")
        wt, tip = self.worktree("t3/done")
        moved = self.c.commit("master")
        got = swarms.apply_local(self.c.repo(), swarms.row("DELETE", "branch", SWARMS, name="t3/a", sha=moved,
                                                           rule="A", pr=9))
        self.assertEqual(lines(got), [f"KEEP branch {SWARMS} t3/a {moved[:8]} A #9: moved since the plan"])
        self.assertIn("t3/a", self.branches())
        planned = dict(path=str(wt), name="t3/done", rule="A", pr=1)
        got = swarms.apply_local(self.c.repo(), swarms.row("DELETE", "worktree", SWARMS, sha=moved, **planned))
        self.assertEqual(lines(got), [f"KEEP worktree {SWARMS} {wt} t3/done {moved[:8]} A #1: moved since the plan"])
        git(wt, "checkout", "-q", "-b", "t3/other")  # the same commit on another branch
        got = swarms.apply_local(self.c.repo(), swarms.row("DELETE", "worktree", SWARMS, sha=tip, **planned))
        self.assertEqual(lines(got), [f"KEEP worktree {SWARMS} {wt} t3/done {tip[:8]} A #1: moved since the plan"])
        self.assertTrue(wt.exists())
        self.assertEqual(self.branches(), ["master", "t3/a", "t3/done", "t3/other"])

    def test_work_that_appears_in_a_worktree_after_the_plan_keeps_it(self):
        wt, tip = self.worktree("t3/done")
        age(wt)
        planned = [x for x in swarms.local_rows(self.c.repo(), facts(mine=self.mine), swarms.Protect(complete=True))
                   if x["action"] == "DELETE"]
        self.assertEqual(lines(planned), [f"DELETE worktree {SWARMS} {wt} t3/done {tip[:8]} A #1"])
        with (self.c.path / ".git" / "info" / "exclude").open("a", encoding="utf-8") as f:
            f.write(".env\n")
        (wt / ".env").write_text("KEY=1\n")
        age(wt)  # old, so only the work check can see it
        got = swarms.apply_local(self.c.repo(), planned[0])
        self.assertEqual(lines(got), [f"KEEP worktree {SWARMS} {wt} t3/done {tip[:8]} A #1: has work: 1 path"])
        (wt / ".env").unlink()
        os.utime(wt / "README.md", None)  # a fresh file, clean to git
        got = swarms.apply_local(self.c.repo(), planned[0], days=3)
        self.assertEqual(lines(got), [f"KEEP worktree {SWARMS} {wt} t3/done {tip[:8]} A #1: a file changed in the "
                                      "last 3 days"])
        self.assertTrue((wt / "README.md").exists())
        self.assertIn("t3/done", self.branches())

    def test_a_worktree_that_switches_commit_during_the_file_checks_stays(self):
        wt, tip = self.worktree("t3/done")
        age(wt)
        planned = swarms.row("DELETE", "worktree", SWARMS, path=str(wt), name="t3/done", sha=tip, rule="A", pr=1)
        real = swarms.worktree_work

        def switching(*args, **kw):  # same files, new detached commit, while the work check runs
            git(wt, "commit", "-q", "--allow-empty", "-m", "late")
            git(wt, "checkout", "-q", "--detach")
            return real(*args, **kw)
        with mock.patch.object(swarms, "worktree_work", switching):
            got = swarms.apply_local(self.c.repo(), planned)
        self.assertEqual(lines(got), [f"KEEP worktree {SWARMS} {wt} t3/done {tip[:8]} A #1: moved since the plan"])
        self.assertTrue(wt.exists())

    def test_a_branch_that_moves_after_its_worktree_is_removed_stays(self):
        wt, tip = self.worktree("t3/done")
        age(wt)
        moved = self.c.commit("master")
        real = swarms.git

        def racing(clone, *args, **kw):  # the real git, with another session's update right after the removal
            p = real(clone, *args, **kw)
            if args[:2] == ("worktree", "remove") and p.returncode == 0:
                git(self.c.path, "update-ref", "refs/heads/t3/done", moved)
            return p
        planned = swarms.row("DELETE", "worktree", SWARMS, path=str(wt), name="t3/done", sha=tip, rule="A", pr=1)
        with mock.patch.object(swarms, "git", racing):
            got = swarms.apply_local(self.c.repo(), planned)
        self.assertEqual(lines(got), [f"DELETE worktree {SWARMS} {wt} t3/done {tip[:8]} A #1",
                                      f"KEEP branch {SWARMS} t3/done {tip[:8]} A #1: moved since the plan"])
        self.assertFalse(wt.exists())
        self.assertEqual(git(self.c.path, "rev-parse", "refs/heads/t3/done"), moved)

    def test_a_branch_that_moves_while_a_lock_is_waited_out_stays(self):
        a = self.c.branch("t3/a")
        moved = self.c.commit("master")
        lock = self.c.path / ".git" / "refs" / "heads" / "t3" / "a.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("")

        def other_git_moves_it(seconds):
            lock.unlink()
            git(self.c.path, "update-ref", "refs/heads/t3/a", moved)
        planned = swarms.row("DELETE", "branch", SWARMS, name="t3/a", sha=a, rule="A", pr=9)
        with mock.patch.object(gitrun, "sleep", other_git_moves_it):
            got = swarms.apply_local(self.c.repo(), planned)
        self.assertEqual(lines(got), [f"KEEP branch {SWARMS} t3/a {a[:8]} A #9: moved since the plan"])
        self.assertEqual(git(self.c.path, "rev-parse", "refs/heads/t3/a"), moved)

    def test_a_removed_worktree_is_recorded_when_its_branch_cant_go(self):
        wt, tip = self.worktree("t3/done")
        age(wt)
        lock = self.c.path / ".git" / "refs" / "heads" / "t3" / "done.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("")
        with mock.patch.object(gitrun, "sleep", lambda s: None):
            code, out, _ = self.apply()
        got = out.splitlines()
        self.assertEqual(code, 1, out)
        self.assertFalse(wt.exists())
        self.assertIn(f"DELETE worktree {SWARMS} {wt} t3/done {tip[:8]} A #1", got)
        warn = [g for g in got if g.startswith("WARN")]
        self.assertEqual(len(warn), 1, out)
        self.assertTrue(warn[0].startswith(f"WARN {SWARMS}: git branch -D t3/done failed: "), warn[0])
        self.assertEqual(got[-1], "RESULT applied: 1 deleted (fork 0, branch 0, worktree 1, ref 0), 0 kept, "
                                  "1 warning")
        rows = [line.split("\t") for line in self.record() if not line.startswith("#")]
        self.assertEqual([r[2:6] for r in rows], [["worktree", SWARMS, "t3/done", tip]])


if __name__ == "__main__":
    unittest.main()
