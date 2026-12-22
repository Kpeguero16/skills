"""Tests for how the guard and session hooks keep a model Kye refuses off a Swarms branch."""
from __future__ import annotations

import functools
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import ROOT, script, target

import models as guard_models  # noqa: E402  (_load put its folder on sys.path)

guard = script("guard", ROOT / "claude/hooks/guard.py")
TARGETS = target.load()
REPOS = [(t, side) for t in TARGETS.values() for side in t.repos]
OPUS = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
SONNET = "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"


def git(cwd, *args) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)


class Hooks(unittest.TestCase):
    """The guard on a worktree of each of the four repos, with no network: the open PR lookup is left out."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name).resolve()
        cls.trees = {}
        for n, (t, side) in enumerate(REPOS):
            main, wt = cls.root / f"main{n}", cls.root / f"wt{n}"
            main.mkdir()
            git(main, "init", "-q", "-b", side.base)
            git(main, "remote", "add", "upstream", f"https://github.com/{side.repo}.git")
            git(main, "remote", "add", "origin", f"https://github.com/Kpeguero16/{side.short}.git")
            git(main, "commit", "-q", "--allow-empty", "-m", "base")
            git(main, "update-ref", f"refs/remotes/upstream/{side.base}", "HEAD")
            git(main, "worktree", "add", "-q", "-b", "fix", str(wt))
            git(wt, "commit", "-q", "--allow-empty", "-m", "ok\n\n" + OPUS)
            git(wt, "branch", "sonnet")
            cls.trees[side.repo] = wt

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check(self, command, tree, **event):
        run, self.sent = subprocess.run, []

        def offline(cmd, *args, **kwargs):
            if "--head-branch" in cmd:
                at = cmd.index("--head-branch")
                self.sent.append(cmd[at + 1])
                cmd = cmd[:at] + cmd[at + 2:]
            return run(cmd, *args, **kwargs)

        with mock.patch.object(guard.subprocess, "run", offline), mock.patch.object(guard, "push_gate", return_value=""):
            return guard.check(command, tree, event) if event else guard.check(command, tree)

    def test_a_push_with_a_refused_commit_is_blocked_on_all_four_repos(self):
        push = "git push --force-with-lease origin HEAD:refs/heads/fix"
        for repo, tree in self.trees.items():
            git(tree, "commit", "-q", "--allow-empty", "-m", "rebased\n\n" + OPUS + "\n" + SONNET)
            self.addCleanup(git, tree, "reset", "-q", "--hard", "HEAD~1")
            self.assertIn("credits Claude Sonnet 5.5", self.check(push + "  # budget-override: why", tree), repo)
            self.assertEqual(self.sent, ["kpeguero16:fix"])  # it also asked for that branch's open PR

    def test_a_docs_push_checks_the_ref_it_sends_and_lets_a_deletion_go(self):
        docs = self.trees[TARGETS["framework"].docs.repo]
        git(docs, "checkout", "-q", "sonnet")
        git(docs, "commit", "-q", "--allow-empty", "-m", "x\n\n" + SONNET)
        git(docs, "checkout", "-q", "fix")
        self.assertIn("Claude Sonnet 5.5", self.check("git push origin sonnet", docs))
        self.assertIn("Claude Sonnet 5.5", self.check("git push origin sonnet:refs/heads/other", docs))
        self.assertEqual(self.check("git push origin --delete sonnet", docs), "")
        self.assertEqual(self.check("git push origin :sonnet", docs), "")
        self.assertIn("one named branch", self.check("git push --all origin", docs))

    def test_a_rebase_that_credits_nobody_is_caught_by_the_session(self):
        push, tree = "git push origin HEAD:refs/heads/fix", self.trees["kyegomez/swarms"]

        def line(model, name, **given):
            return json.dumps({"note": {"model": "claude-haiku-5-5"}, "message": {"model": model, "content": [{"type": "tool_use", "name": name, "input": given}]}})

        log = self.root / "session.jsonl"
        sub = self.root / "session/subagents/agent-1.jsonl"
        sub.parent.mkdir(parents=True)
        opus = {"model": "claude-opus-5-6[1m]", "transcript_path": str(log)}
        for path, entry, blocked in (
            (log, line("claude-sonnet-5-5", "Bash", command="git -C wt rebase upstream/master"), True),
            (sub, line("claude-sonnet-5-5", "Edit", file_path=str(tree / "a.py")), True),
            (sub, line("claude-haiku-5-5", "Bash", command="git log -3; grep -rn rebase ."), False),
            (log, line("claude-sonnet-5-5", "Write", file_path=str(self.root / "list.md")), False),
            (log, line("claude-opus-5-6", "Bash", command="git rebase upstream/master"), False),
        ):
            log.write_text("", encoding="utf-8")
            sub.write_text("", encoding="utf-8")
            path.write_text(entry + "\n", encoding="utf-8")
            self.assertEqual(bool(guard_models.session_problems(
                log, TARGETS["framework"].models, functools.partial(guard.worked_in, tree))), blocked, entry)
            if blocked:
                self.assertIn("It counts even when no commit credits it", self.check(push, tree, **opus))
        log.write_text("", encoding="utf-8")
        for command in (push, "git rebase upstream/master", "git commit -m x"):
            self.assertIn("Claude Sonnet 5.5", self.check(command, tree, model="claude-sonnet-5-5"), command)
        for command in (push, "git commit -m x"):
            self.assertEqual(self.check(command, tree, **opus), "", command)
        self.assertEqual(self.check("git rebase --abort", tree, model="claude-sonnet-5-5"), "")
        self.assertEqual(self.check("git commit -m x", self.root, model="claude-sonnet-5-5"), "")

    def session(self, *calls):
        """A transcript holding (model, tool, input) calls made in the framework tree, as an Opus session's event."""
        log = self.root / "calls.jsonl"
        tree = self.trees["kyegomez/swarms"]
        log.write_text("".join(json.dumps({"cwd": str(tree), "message": {"model": model, "content": [
            {"type": "tool_use", "name": tool, "input": given}]}}) + "\n" for model, tool, given in calls), encoding="utf-8")
        return {"model": "claude-opus-5-6", "transcript_path": str(log)}

    def test_a_push_goes_in_its_own_call_after_the_commit(self):
        # The hook runs before the call, so a commit made in the same call would go out unchecked.
        for repo in ("kyegomez/swarms", "The-Swarm-Corporation/swarms-api-docs"):
            tree, push = self.trees[repo], "git push origin HEAD:refs/heads/fix"
            for first in ("git commit -qm x", "git cherry-pick abc", "git rebase upstream/main", "git reset --hard sonnet",
                          "git -C . checkout sonnet"):
                self.assertIn("in its own call", self.check(f"{first} && {push}", tree), (repo, first))
            self.assertIn("in its own call", self.check(f"bash -c 'git commit -qm x && {push}'", tree))
        self.assertEqual(self.check(f"git fetch upstream; git status; {push}", tree), "")
        self.assertEqual(self.check(f"git -C '{self.root / 'main0'}' log -1; {push}", tree), "")

    def test_a_docs_clone_with_only_the_fork_as_a_remote_is_checked(self):
        docs = self.root / "fork-only"
        docs.mkdir()
        git(docs, "init", "-q", "-b", "fix")
        git(docs, "remote", "add", "origin", "https://github.com/Kpeguero16/swarms-api-docs.git")
        git(docs, "commit", "-q", "--allow-empty", "-m", "x\n\n" + SONNET)
        push = "git push origin HEAD:refs/heads/fix"
        self.assertIn("Claude Sonnet 5.5", self.check(push, docs, model="claude-sonnet-5-5"))
        self.assertIn("git remote add upstream", self.check(push, docs, model="claude-opus-5-6"))  # no base to compare with
        git(docs, "remote", "set-url", "origin", "https://github.com/someone/swarms-api-docs.git")
        self.assertEqual(self.check(push, docs, model="claude-sonnet-5-5"), "")

    def test_reading_with_a_refused_model_is_not_work(self):
        tree = self.trees["kyegomez/swarms"]
        (tree / "a.py").write_text("x = 1\n", encoding="utf-8")
        self.addCleanup((tree / "a.py").unlink)
        read = [("claude-haiku-5-5", "Bash", {"command": c}) for c in (
            "git merge-base upstream/master HEAD", 'grep -rn "git commit" . | head', "git log --grep 'git rebase x'",
            "git merge-tree --write-tree a b 2>&1", f"cat a.py > {(self.root / 'out.txt').as_posix()}", "sed -n 1,5p a.py >/dev/null",
            'cat a.py >> "' + (self.root / "out.txt").as_posix() + '"', 'run=$(mktemp -d); echo done >> "$run/a.py"',
            f"cp a.py {self.root.as_posix()}", 'python3 -c "print(open(\'a.py\').read())"')]
        self.assertEqual(self.check("git push origin HEAD:refs/heads/fix", tree, **self.session(*read)), "")

    def test_an_edit_through_the_shell_is_work(self):
        tree = self.trees["kyegomez/swarms"]
        (tree / "a.py").write_text("x = 1\n", encoding="utf-8")
        self.addCleanup((tree / "a.py").unlink)
        for command in ("cat > a.py <<'E'\nx = 2\nE", "echo y >> a.py", 'echo y >> "a.py"', "sed -i s/1/2/ a.py", "echo z | tee a.py", "cp ../b.py a.py",
                        "Set-Content -Path a.py -Value x", f"cd {self.root.as_posix()} && sed -i s/1/2/ {tree.name}/a.py",
                        "python3 - <<'E'\nfrom pathlib import Path\nPath('a.py').write_text('x')\nE",
                        "bash -c 'sed -i s/1/2/ a.py'", f"git -C {tree.as_posix()} rebase upstream/master"):
            event = self.session(("claude-sonnet-5-5", "Bash", {"command": command}))
            self.assertIn("Claude Sonnet 5.5", self.check("git push origin HEAD:refs/heads/fix", tree, **event), command)

    def hook(self, tool, given, cwd, model="claude-opus-5-6"):
        """The guard as Claude Code runs it: (exit code, stderr)."""
        event = {"tool_name": f"mcp__t3-code__{tool}", "tool_input": given, "cwd": str(cwd), "model": model}
        p = subprocess.run([sys.executable, str(ROOT / "claude/hooks/guard.py")], input=json.dumps(event).encode(), capture_output=True)
        return p.returncode, p.stderr.decode("utf-8", "replace")

    def test_a_swarms_thread_cannot_start_on_a_refused_model(self):
        tree, other = self.trees["kyegomez/swarms"], self.root
        sonnet = {"modelSelection": {"provider": "claudeAgent", "model": "claude-sonnet-5-5"}}
        rebase = {"title": "Rebase swarms #3514", "message": "Rebase https://github.com/kyegomez/swarms/pull/3514 with modernize"}
        for tool, given, cwd, model, code in (
            ("t3_thread_launch", {**rebase, **sonnet}, tree, "claude-opus-5-6", 2),
            ("t3_thread_launch", {**rebase, **sonnet}, other, "claude-opus-5-6", 2),
            ("t3_thread_launch", {"title": "x", "message": "Own it: leads/1.md", "workspaceStrategy": {"baseRef": "upstream/main"}, **sonnet}, other, "", 2),
            ("t3_thread_launch", rebase, tree, "claude-sonnet-5-5", 2),  # inherits this session's model
            ("t3_thread_launch", rebase, tree, "claude-opus-5-6", 0),
            ("t3_thread_launch", {**rebase, "modelSelection": {"model": "claude-opus-5-6"}}, tree, "claude-sonnet-5-5", 0),
            ("t3_thread_launch", {"title": "Pokemon", "message": "Fix the car", **sonnet}, other, "claude-opus-5-6", 0),
            ("create_threads", {"threads": [{"prompt": "a", "target": {"model": "claude-opus-5-6"}}, {"prompt": "b", "target": {"model": "claude-haiku-5-5"}}]}, tree, "", 2),
            ("t3_thread_configure", sonnet, tree, "", 2),
            ("t3_thread_configure", {}, tree, "claude-sonnet-5-5", 0),
        ):
            got, said = self.hook(tool, given, cwd, model)
            self.assertEqual(got, code, (tool, given, said))
            if code:
                self.assertIn("Use `claude-opus-5-6`", said)

    def test_the_settings_run_the_guard_on_the_launch_tools(self):
        groups = json.loads((ROOT / "claude/settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        for tool in guard.LAUNCHES:
            self.assertTrue(any(re.fullmatch(g["matcher"], f"mcp__t3-code__{tool}") for g in groups), tool)

    def test_a_session_on_a_refused_model_is_warned_first(self):
        session = script("session_hook", ROOT / "claude/hooks/session.py")
        with mock.patch.object(session, "warnings", list):
            tree = self.trees["kyegomez/swarms"]
            said = session.context(tree, "claude-sonnet-5-5")
            self.assertTrue(said.startswith("Warning: this session runs on Claude Sonnet 5.5"), said[:200])
            self.assertLess(len(said), 10_000)
            self.assertTrue(session.context(tree, "claude-opus-5-6").startswith("# House rules"))
            self.assertEqual(session.context(self.root, "claude-sonnet-5-5"), "")



if __name__ == "__main__":
    unittest.main()
