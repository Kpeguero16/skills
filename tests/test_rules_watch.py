"""The rules watch: upstream guidance since the lock, and approvals that saw it. GitHub is a github.Memory."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import swarms

FW = swarms.TARGETS["framework"]
CODE, DOCS = "kyegomez/swarms", "The-Swarm-Corporation/swarms-framework-docs"
OLD, NEW = "1" * 40, "2" * 40


ME = "Kpeguero16"
github = swarms.github


def upstream(new_agents: str) -> github.Memory:
    """The code repo at NEW, where its AGENTS.md and README.md differ from OLD, and the docs repo still at OLD."""
    old = {"AGENTS.md": "# Rules\n\nOpen an issue first.\n", "README.md": "hi\n"}
    new = {"AGENTS.md": new_agents, "README.md": "changed, but not guidance\n"}
    files = {(CODE, path, ref): text for ref, held in ((OLD, old), (NEW, new)) for path, text in held.items()}
    return github.Memory(login=ME, heads={(CODE, "master"): NEW, (DOCS, "main"): OLD},
                         files={**files, (DOCS, "CONTRIBUTING.md", OLD): "Be kind.\n"})


class RulesWatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lock = Path(self.tmp.name, "rules.lock")
        self.lock.write_text(json.dumps({"framework": {CODE: OLD, DOCS: OLD}}), encoding="utf-8")
        self.addCleanup(self.tmp.cleanup)

    def rules(self, hub, *flags):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = swarms.main(["rules", "--target", "framework", "--lock", str(self.lock), *flags], hub=hub)
        return code, out.getvalue()

    def test_prints_the_guidance_diff_since_the_lock_and_nothing_else(self):
        code, out = self.rules(upstream("# Rules\n\nOpen an issue first.\nLabels: list every label.\n"))
        self.assertEqual(code, 0, out)
        self.assertIn(f"rules framework {CODE}: lock {OLD[:12]} -> master {NEW}, 1 guidance file changed", out)
        self.assertIn("+Labels: list every label.", out)
        self.assertIn(f"rules framework {DOCS}: lock {OLD[:12]} -> main {OLD}, no change", out)
        self.assertNotIn("README", out)

    def test_a_guidance_file_that_was_added_or_deleted_is_a_change_and_its_name_matches_in_any_case(self):
        hub = upstream("# Rules\n")
        del hub.files[CODE, "AGENTS.md", NEW]
        hub.files[CODE, ".github/pull_request_template.md", NEW] = "## Checks\n"  # the profile spells it in capitals
        code, out = self.rules(hub)
        self.assertIn(f"-> master {NEW}, 2 guidance files changed", out)
        self.assertIn(f"--- {CODE}/AGENTS.md @ {OLD[:12]}\n+++ /dev/null", out)
        self.assertIn(f"--- /dev/null\n+++ {CODE}/.github/pull_request_template.md @ {NEW[:12]}", out)
        self.assertLess(out.index("AGENTS.md @"), out.index("pull_request_template.md @"))  # the profile's order

    def test_a_repo_that_is_not_in_the_lock_is_said_to_be_and_update_moves_the_lock_to_the_heads(self):
        self.lock.write_text(json.dumps({"framework": {DOCS: OLD}, "api": {"x/y": OLD}}), encoding="utf-8")
        code, out = self.rules(upstream("changed\n"), "--update")
        self.assertIn(f"rules framework {CODE}: lock none -> master {NEW}, not in the lock; review its guidance and add it "
                      "to swarms/rules.lock", out)
        self.assertEqual(json.loads(self.lock.read_text(encoding="utf-8")),
                         {"framework": {CODE: NEW, DOCS: OLD}, "api": {"x/y": OLD}})

    def test_a_tree_github_cut_short_stops_the_watch_and_leaves_the_lock(self):
        hub = upstream("changed\n")
        hub.fail("tree", CODE, f"the tree of {CODE} at {OLD[:12]} is too big to list in one call")
        before = self.lock.read_text(encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, out = self.rules(hub, "--update")
        self.assertEqual((code, out, err.getvalue()),
                         (2, "", f"FAIL gh: the tree of {CODE} at {OLD[:12]} is too big to list in one call\n"))
        self.assertEqual(self.lock.read_text(encoding="utf-8"), before)

    def test_update_refuses_the_installed_clones_lock(self):
        home = Path(self.tmp.name, "home")  # ~/.agents/skills/swarms-tools is a folder here, so the clone is ~/.agents
        (home / ".agents/skills/swarms-tools").mkdir(parents=True)
        (home / ".agents/swarms").mkdir()
        self.lock = home / ".agents/swarms/rules.lock"
        self.lock.write_text("{}", encoding="utf-8")
        with mock.patch("pathlib.Path.home", return_value=home), self.assertRaises(SystemExit) as stop:
            self.rules(upstream("changed\n"), "--update")
        self.assertIn("worktree of the skills repo", str(stop.exception))
        self.assertEqual(self.lock.read_text(encoding="utf-8"), "{}")

    def test_words_upstream_closes_an_issue_or_pr_for_are_refused(self):
        self.assertIn("'Bounty', 'PayPal'", swarms.auto_close_problem(FW.code, "[FIX][a][b]\n\nBounty, by PayPal."))
        self.assertEqual(swarms.auto_close_problem(FW.code, "[FIX][a][Raise on an empty list]"), "")
        self.assertEqual(swarms.auto_close_problem(FW.docs, "bounty"), "")
        hub = github.Memory(login=ME)
        draft = "[FIX][a][b]\n\nFor the bounty.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.6)\n"
        fails, done = swarms.open_draft(hub, FW, draft, CODE, [])
        self.assertEqual((len(fails), done, hub.opened_issues), (1, "", []))
        self.assertIn("says 'bounty'", fails[0])

    def test_check_fails_when_guidance_changed_after_the_approval(self):
        task = Path(self.tmp.name, "task")
        task.mkdir()
        from _load import approved_item
        approved_item(task)
        (task / "t.txt").write_text("[FIX][a][b]\n", encoding="utf-8")
        (task / "b.md").write_text("Labels: bug, ai-generated\n\nCloses #1.\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        (task / "publish.json").write_text(json.dumps({"target": "framework", "prs": [
            {"id": "framework", "repo": CODE, "head": "Kpeguero16:fix", "sha": "a" * 40, "title": "t.txt", "body": "b.md"}]}))
        hub = upstream("# Rules\n\nLabels: list every label.\n")
        hub.comparisons[CODE, "master", f"{ME}:{'a' * 40}"] = github.Comparison()  # the publish path's own fact, not judged here
        texts = (task / "t.txt").read_text(encoding="utf-8") + (task / "b.md").read_text(encoding="utf-8")
        question = Path(self.tmp.name, "q.md")

        def approve(text):
            question.write_text(text, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                swarms.main(["publish", "approve", str(task), "--question", str(question), "--answer", "Approve"], hub=hub)

        with self.assertRaises(SystemExit) as stop:  # the question didn't show the rules diff
            approve(texts)
        self.assertIn("swarms.py rules --target framework", str(stop.exception))
        with self.assertRaises(SystemExit):  # a repo missing from the lock is not a reviewed one
            approve(texts + f"rules framework {CODE}: lock none -> master {NEW}, not in the lock\n"
                            f"rules framework {DOCS}: lock {OLD[:12]} -> main {OLD}, no change\n")
        approve(texts + self.rules(hub)[1])

        def checks(word="guidance"):
            m, t = swarms.load_manifest(task, FW)
            return [line for line in swarms.publish_checks(hub, t, task, m, None) if word in line]

        self.assertEqual(checks(), [f"PASS {CODE} guidance unchanged since the approval",
                                    f"PASS {DOCS} guidance unchanged since the approval"])
        hub.fail("commit_sha", DOCS, "HTTP 502")
        self.assertEqual(checks(), [f"PASS {CODE} guidance unchanged since the approval",
                                    f"FAIL could not read the upstream guidance of {DOCS}: HTTP 502"])
        hub.files[CODE, "AGENTS.md", "3" * 40] = "# Rules\n\nLabels: none.\n"
        hub.heads[CODE, "master"] = "3" * 40
        self.assertIn(f"FAIL {CODE} changed its guidance (AGENTS.md) after Khalil approved the text; run `swarms.py rules --target "
                      "framework`, ask the text gate question again with its output, and approve again", checks())
        hub.files[CODE, "README.md", "4" * 40] = "only the README, which is not guidance\n"
        hub.files[CODE, "AGENTS.md", "4" * 40] = hub.files[CODE, "AGENTS.md", NEW]
        hub.heads[CODE, "master"] = "4" * 40  # the head moved, and the guidance is what the approval saw
        self.assertIn(f"PASS {CODE} guidance unchanged since the approval", checks())
        (task / "t.txt").write_text("[FIX][a][Pay the bounty]\n", encoding="utf-8")
        self.assertEqual(checks("bounty"), [f"FAIL [framework] t.txt says 'bounty', and {CODE} closes any issue or PR that does; reword it"])

    def test_check_says_how_to_approve_again_when_the_approval_saw_no_rules(self):
        m = {"target": "framework", "approval": {"answer": "Approve"}}
        hub = github.Memory()  # nothing is read for an approval that saw no repo, or a repo in no profile
        self.assertEqual(swarms.upstream_facts(hub, {"target": "framework"}), None)
        self.assertEqual(swarms.upstream_lines(FW, Path("tasks/fix"), None), [])
        fail = swarms.upstream_lines(FW, Path("tasks/fix"), swarms.upstream_facts(hub, m))
        self.assertEqual(len(fail), 1)
        self.assertIn("python3 swarms.py rules --target framework", fail[0])
        self.assertIn("publish approve tasks/fix --question", fail[0].replace("\\", "/"))
        m["approval"]["upstream"] = {"someone/else": OLD}
        self.assertIn("FAIL someone/else is in no profile", swarms.upstream_lines(FW, Path("tasks/fix"), swarms.upstream_facts(hub, m))[0])


class LockWaits(unittest.TestCase):
    def test_each_guidance_change_waits_from_its_commit_to_the_lock_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def commit(lock, when):
                (root / "swarms").mkdir(exist_ok=True)
                (root / "swarms/rules.lock").write_text(json.dumps({"framework": lock}), encoding="utf-8")
                env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_NAME": "t",
                       "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
                for args in (["add", "-A"], ["commit", "-qm", "lock"]):
                    subprocess.run(["git", "-C", tmp, "-c", "commit.gpgsign=false", *args], check=True, env={**os.environ, **env})
            subprocess.run(["git", "init", "-q", tmp], check=True)
            commit({CODE: OLD, DOCS: OLD}, "2026-12-01T00:00:00+00:00")
            subprocess.run(["git", "-C", tmp, "checkout", "-qb", "pr"], check=True)  # the PR's commit predates its merge
            commit({CODE: NEW, DOCS: OLD}, "2026-12-03T00:00:00+00:00")
            subprocess.run(["git", "-C", tmp, "checkout", "-q", "-"], check=True)
            subprocess.run(["git", "-C", tmp, "-c", "commit.gpgsign=false", "merge", "-q", "--no-ff", "-m", "merge", "pr"], check=True,
                           env={**os.environ, "GIT_COMMITTER_DATE": "2026-12-04T12:00:00+00:00", "GIT_AUTHOR_NAME": "t",
                                "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})

            # NEW was committed before OLD and merged after it, so only the move's own commits count.
            commit = lambda sha, at: github.Commit(sha, committed=at)
            history = {(CODE, NEW, path): () for path in FW.code.guidance}
            history[CODE, NEW, "AGENTS.md"] = (commit(NEW, "2026-11-29T12:00:00Z"), commit(OLD, "2026-11-30T00:00:00Z"))
            hub = github.Memory(comparisons={(CODE, OLD, NEW): github.Comparison(commits=(commit(NEW, ""),))}, history=history)
            self.assertEqual(swarms.lock_waits(hub, root, swarms.dt.date(2026, 12, 1)),
                             [f"waited {CODE} {NEW[:12]} AGENTS.md: committed 2026-11-29, lock moved 2026-12-04, 5.0 days"])


class RulesLines(unittest.TestCase):
    """What `rules` prints for what the watch found, with no GitHub at all."""

    def test_each_repo_gets_a_line_and_a_changed_file_its_diff(self):
        W = swarms.Watched
        found = [W("o/code", "master", "b" * 40, "a" * 40, (("AGENTS.md", "DIFF 1"), ("CLAUDE.md", "DIFF 2"))),
                 W("o/one", "main", "c" * 40, "a" * 40, (("AGENTS.md", "DIFF 3"),)),
                 W("o/same", "main", "a" * 40, "a" * 40), W("o/new", "main", "d" * 40)]
        self.assertEqual(swarms.rules_lines("framework", found), [
            f"rules framework o/code: lock {'a' * 12} -> master {'b' * 40}, 2 guidance files changed", "DIFF 1", "DIFF 2",
            f"rules framework o/one: lock {'a' * 12} -> main {'c' * 40}, 1 guidance file changed", "DIFF 3",
            f"rules framework o/same: lock {'a' * 12} -> main {'a' * 40}, no change",
            f"rules framework o/new: lock none -> main {'d' * 40}, not in the lock; "
            "review its guidance and add it to swarms/rules.lock"])


if __name__ == "__main__":
    unittest.main()
