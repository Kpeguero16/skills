"""The rules watch: upstream guidance since the lock, and approvals that saw it. A fake gh; nothing here calls GitHub."""
from __future__ import annotations

import contextlib
import hashlib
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


class FakeUpstream:
    """Answers the gh calls the rules watch makes from {repo: {commit: {path: text}}} and {repo: head}."""

    def __init__(self, files: dict, heads: dict):
        self.files, self.heads, self.calls = files, heads, []

    def __call__(self, *args, json_out=True, **kwargs):
        args = tuple(map(str, args))
        self.calls.append(args)
        path = args[-1]
        repo = "/".join(path.split("/")[1:3])
        if "/commits/" in path:
            return self.heads[repo] + "\n"
        if "/git/trees/" in path:
            sha = path.split("/git/trees/")[1].split("?")[0]
            return {"truncated": False, "tree": [{"path": p, "type": "blob", "sha": hashlib.sha1(t.encode()).hexdigest()}
                                                 for p, t in self.files[repo][sha].items()]}
        if "/contents/" in path:
            name, ref = path.split("/contents/")[1].split("?ref=")
            if name not in self.files[repo][ref]:
                raise swarms.GhError("HTTP 404: Not Found")
            return self.files[repo][ref][name]
        raise AssertionError(f"unexpected gh call {args}")


def upstream(new_agents: str) -> FakeUpstream:
    old = {"AGENTS.md": "# Rules\n\nOpen an issue first.\n", "README.md": "hi\n"}
    new = {"AGENTS.md": new_agents, "README.md": "changed, but not guidance\n"}
    docs = {"CONTRIBUTING.md": "Be kind.\n"}
    return FakeUpstream({CODE: {OLD: old, NEW: new}, DOCS: {OLD: docs}}, {CODE: NEW, DOCS: OLD})


class RulesWatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lock = Path(self.tmp.name, "rules.lock")
        self.lock.write_text(json.dumps({"framework": {CODE: OLD, DOCS: OLD}}), encoding="utf-8")
        self.saved = swarms.gh
        self.addCleanup(setattr, swarms, "gh", self.saved)
        self.addCleanup(self.tmp.cleanup)

    def rules(self, fake, *flags):
        swarms.gh = fake
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = swarms.main(["rules", "--target", "framework", "--lock", str(self.lock), *flags])
        return code, out.getvalue()

    def test_prints_the_guidance_diff_since_the_lock_and_nothing_else(self):
        code, out = self.rules(upstream("# Rules\n\nOpen an issue first.\nLabels: list every label.\n"))
        self.assertEqual(code, 0, out)
        self.assertIn(f"rules framework {CODE}: lock {OLD[:12]} -> master {NEW}, 1 guidance file changed", out)
        self.assertIn("+Labels: list every label.", out)
        self.assertIn(f"rules framework {DOCS}: lock {OLD[:12]} -> main {OLD}, no change", out)
        self.assertNotIn("README", out)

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
        hub = swarms.github.Memory(login="Kpeguero16")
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
        fake = upstream("# Rules\n\nLabels: list every label.\n")
        texts = (task / "t.txt").read_text(encoding="utf-8") + (task / "b.md").read_text(encoding="utf-8")
        question = Path(self.tmp.name, "q.md")

        def approve(text):
            question.write_text(text, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                swarms.main(["publish", "approve", str(task), "--question", str(question), "--answer", "Approve"])

        with self.assertRaises(SystemExit) as stop:  # the question didn't show the rules diff
            approve(texts)
        self.assertIn("swarms.py rules --target framework", str(stop.exception))
        with self.assertRaises(SystemExit):  # a repo missing from the lock is not a reviewed one
            approve(texts + f"rules framework {CODE}: lock none -> master {NEW}, not in the lock\n"
                            f"rules framework {DOCS}: lock {OLD[:12]} -> main {OLD}, no change\n")
        approve(texts + self.rules(fake)[1])

        def checks(word="guidance"):
            def answer(*args, **kwargs):
                try:
                    return fake(*args, **kwargs)
                except (AssertionError, KeyError):
                    raise swarms.GhError("offline")
            swarms.gh = answer
            m, t = swarms.load_manifest(task, FW)
            hub = swarms.github.Memory(login="Kpeguero16", comparisons={  # the publish path's own facts, which aren't judged here
                (CODE, "master", f"Kpeguero16:{'a' * 40}"): swarms.github.Comparison()})
            return [line for line in swarms.publish_checks(hub, t, task, m, None) if word in line]

        self.assertEqual(checks(), [f"PASS {CODE} guidance unchanged since the approval",
                                    f"PASS {DOCS} guidance unchanged since the approval"])
        fake.files[CODE]["3" * 40] = {"AGENTS.md": "# Rules\n\nLabels: none.\n"}
        fake.heads[CODE] = "3" * 40
        self.assertIn(f"FAIL {CODE} changed its guidance (AGENTS.md) after Khalil approved the text; run `swarms.py rules --target "
                      "framework`, ask the text gate question again with its output, and approve again", checks())
        (task / "t.txt").write_text("[FIX][a][Pay the bounty]\n", encoding="utf-8")
        self.assertEqual(checks("bounty"), [f"FAIL [framework] t.txt says 'bounty', and {CODE} closes any issue or PR that does; reword it"])

    def test_check_says_how_to_approve_again_when_the_approval_saw_no_rules(self):
        m = {"target": "framework", "approval": {"answer": "Approve"}}
        fail = swarms.upstream_checks(FW, Path("tasks/fix"), m)
        self.assertEqual(len(fail), 1)
        self.assertIn("python3 swarms.py rules --target framework", fail[0])
        self.assertIn("publish approve tasks/fix --question", fail[0].replace("\\", "/"))
        m["approval"]["upstream"] = {"someone/else": OLD}
        self.assertIn("FAIL someone/else is in no profile", swarms.upstream_checks(FW, Path("tasks/fix"), m)[0])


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

            def gh(*args, **kwargs):
                path = args[-1]
                if "--paginate" in args:  # the commits OLD...NEW added; NEW was committed before OLD, then merged
                    return NEW + "\n"
                if path.startswith(f"repos/{CODE}/commits?sha={NEW}&path=AGENTS.md"):
                    return [{"sha": NEW, "commit": {"committer": {"date": "2026-11-29T12:00:00Z"}}},
                            {"sha": OLD, "commit": {"committer": {"date": "2026-11-30T00:00:00Z"}}}]
                return []
            with mock.patch.object(swarms, "gh", gh):
                self.assertEqual(swarms.lock_waits(root, swarms.dt.date(2026, 12, 1)),
                                 [f"waited {CODE} {NEW[:12]} AGENTS.md: committed 2026-11-29, lock moved 2026-12-04, 5.0 days"])


if __name__ == "__main__":
    unittest.main()
