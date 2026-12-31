"""Tests for the accepted-model check: models.py, `swarms.py models` and `publish check`.

CLOSED holds the credits of the eight PRs Kye closed on 2026-12-21, as they stood on GitHub.
"""
from __future__ import annotations

import contextlib
import io
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from _load import ROOT, swarms, target

TARGETS = target.load()
github = swarms.github
LINE = "🤖 Generated with [Claude Code](https://claude.com/claude-code) "
OPUS = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
SONNET = "Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
# PR -> (the end of the body's disclosure line, the trailers of each commit)
CLOSED = {
    "swarms#3337": ("(Claude Opus 5.5; rebased onto master with Claude Sonnet 5.5)", [[OPUS], [OPUS], [OPUS]]),
    "swarms#3514": ("(Claude Opus 5.5)", [[OPUS, SONNET]]),
    "swarms#3824": ("(Claude Opus 5.5, rebased with Claude Sonnet 5.5)", [[OPUS, SONNET], [OPUS], [OPUS], [OPUS], [SONNET]]),
    "swarms#3857": ("(Claude Opus 5.5 and Claude Sonnet 5.5)", [[OPUS, SONNET], [OPUS]]),
    "swarms#4159": ("(Claude Opus 5.5 and Claude Sonnet 5.5)", [[OPUS, SONNET], [SONNET]]),
    "swarms#4261": ("(Claude Opus 5.5)", [[OPUS, SONNET]]),
    "swarms-framework-docs#642": ("(Claude Opus 5.5)", [[OPUS], [OPUS], [SONNET], [SONNET]]),
    "swarms-framework-docs#661": ("(Claude Opus 5.5, Claude Sonnet 5.5)", [[OPUS], [SONNET]]),
}


def commits(*trailers: list[str]) -> list[tuple[str, str, int]]:
    return [(f"{n:040x}", "[FIX][x][y]\n\n" + "\n".join(lines), 1) for n, lines in enumerate(trailers, 1)]


def git(cwd, *args) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)


class Credits(unittest.TestCase):
    def problems(self, body, *trailers, t=TARGETS["framework"]):
        return swarms.pr_model_problems(t, body, commits(*trailers))

    def test_each_closed_pr_fails_on_every_target(self):
        for t in TARGETS.values():
            for pr, (credit, trailers) in CLOSED.items():
                found = self.problems("Fixes it.\n\n" + LINE + credit, *trailers, t=t)
                self.assertTrue(any("Claude Sonnet 5.5, which isn't an accepted model" in p for p in found), (pr, found))
        for pr in ("swarms#3514", "swarms#4261", "swarms-framework-docs#642"):  # the three whose bodies hid it
            found = self.problems(LINE + CLOSED[pr][0], *CLOSED[pr][1])
            self.assertTrue(any("leaves out Claude Sonnet 5.5" in p for p in found), (pr, found))

    def test_open_pr_forms_pass(self):
        fable, newer = OPUS.replace("Opus 5.5", "Fable 5.2"), OPUS.replace("5.5", "5.6")
        for credit, trailers in (
            ("(Claude Opus 5.5)", [[OPUS]]), ("(Claude Opus 5.5, claude-opus-5-5)", [[OPUS]]),
            ("(Claude Opus 5.5 and Claude Fable 5.2)", [[OPUS], [fable]]),
            ("(Claude Fable 5.2, rebased by Claude Opus 5.5)", [[fable, OPUS]]),
            ("(first version: Claude Opus 5.5, claude-opus-5-5; this version: Claude Opus 5.6, claude-opus-5-6)", [[newer]]),
            ("(Claude Opus 5.6)", [[OPUS.replace("5.5", "5.6 (1M context)"), "Co-Authored-By: Kye Gomez <kye@x.com>"]]),
        ):
            self.assertEqual(self.problems(LINE + credit, *trailers), [], credit)

    def test_a_model_in_ordinary_text_is_not_a_credit(self):
        evidence = ("`claude-sonnet-5` and Claude Sonnet 4.6 now stream.\n\n```\n" + LINE + "(Claude Haiku 5.5)\n" + SONNET
                    + "\n```\n\n| gpt-5.4-mini | 3 passed |\n\n")
        self.assertEqual(self.problems(evidence + LINE + "(Claude Opus 5.5)", [OPUS]), [])
        message = "[FIX][LiteLLM][Keep claude-sonnet-5 thinking]\n\nRan on Claude Sonnet 5.\n\n" + OPUS
        self.assertEqual(swarms.models.commit_problems([("a" * 40, message, 1)], TARGETS["framework"].models), [])

    def test_older_smaller_and_unnamed_models_are_refused(self):
        for name in ("Claude Opus 5", "Claude Fable 5.1", "Claude Haiku 5.5", "claude-opus-4-7-20251001", "claude-opus-4-20250514",
                     "Claude 3.5 Sonnet", "Claude Opus", "Claude", "Claude Code", "Codex", "Cursor", "GPT-5.4-mini", "Claude Mythos 6"):
            found = self.problems(None, [f"Co-Authored-By: {name} <noreply@anthropic.com>"])
            self.assertEqual(len(found), 1, (name, found))
        self.assertIn("credits no model", self.problems(None, [])[0])
        for credit in ("", "(Claude)", "(Claude Opus)", "(Claude Opus 5.5 and Sonnet 5.5)"):
            self.assertTrue(self.problems(LINE + credit, [OPUS]), credit)
        self.assertEqual(self.problems(None, [OPUS, "Co-authored-by: Cursor <cursoragent@cursor.com>"]), [])
        merge = [("a" * 40, "Merge branch 'master' into fix", 2)]
        self.assertEqual(swarms.models.commit_problems(merge, TARGETS["framework"].models), [])

    def test_other_providers_pass_on_the_listed_model_only(self):
        for name, passes in (
            ("GPT-6.3 Astra", True), ("gpt-6.3-astra", True), ("gpt-6.2-astra", False), ("GPT-6.3 Sol", False), ("GPT-6.3", False),
            ("Gemini 4 Neon", True), ("gemini-4-neon", True), ("Gemini 4 Hydrogen", False), ("Gemini 4", False), ("Gemini 3 Neon", False),
        ):
            for t in TARGETS.values():
                found = self.problems(LINE + f"({name})", [f"Co-authored-by: Codex ({name}) <noreply@openai.com>"], t=t)
                self.assertEqual(not found, passes, (t.name, name, found))

    def test_the_advice_is_to_redo_the_work_not_to_change_the_credit(self):
        for t in TARGETS.values():
            advice = swarms.models.redo(t.models, t.start_model)
            self.assertIn("Never remove or change a credit", advice)
            self.assertIn("Redo the refused work in a thread on `claude-opus-5-6`", advice)

    def test_every_model_a_profile_or_swarms_skill_starts_is_accepted(self):
        pins = [m for f in ROOT.glob("skills/swarms-*/SKILL.md") for m in re.findall(r"^model: (.+)$", f.read_text(encoding="utf-8"), re.M)]
        for t in TARGETS.values():
            for model in [t.start_model, *pins]:
                self.assertEqual([swarms.models.refusal(c, t.models) for c in swarms.models.named(model)], [""], model)


class Command(unittest.TestCase):
    def run_models(self, *args, hub):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            return swarms.main(["models", *args], hub=hub), out.getvalue()

    def test_a_pr_by_number_and_the_open_scan(self):
        credit, trailers = CLOSED["swarms#4261"]
        made = tuple(github.Commit(sha, message, parents) for sha, message, parents in commits(*trailers))
        docs = "The-Swarm-Corporation/swarms-api-docs"
        hub = github.Memory(prs=[github.PR(repo=repo, number=4261, url="https://x/1", body=LINE + credit, author=swarms.USER)
                                 for repo in ("kyegomez/swarms", docs)],
                            commits={("kyegomez/swarms", 4261): made, (docs, 4261): made})
        for args in (["4261", "--target", "framework"], ["--open"]):
            code, out = self.run_models(*args, hub=hub)
            self.assertEqual(code, 1, out)
            self.assertIn("credits Claude Sonnet 5.5", out)
            self.assertIn("leaves out Claude Sonnet 5.5", out)
        self.assertIn("RESULT 2 of 2 open PRs name", out)  # the scan read every target's repos
        hub.fail("pr", "kyegomez/swarms", "GraphQL: API rate limit exceeded")  # a PR by number is read over REST
        self.assertEqual(self.run_models("4261", "--target", "framework", hub=hub)[0], 1)

    def test_the_open_scan_says_when_github_cut_a_prs_commits_short(self):
        repo = "kyegomez/swarms"
        made = (github.Commit("a" * 40, "x\n\n" + OPUS.replace("5.5", "5.6")),)
        hub = github.Memory(prs=[github.PR(repo=repo, number=7, url="https://x/7", author=swarms.USER,
                                           body=LINE + "(Claude Opus 5.6)")],
                            commits={(repo, 7): made}, cut_off={(repo, 7): 120})
        code, out = self.run_models("--open", hub=hub)
        self.assertEqual((code, out.splitlines()[0]), (1, "FAIL https://x/7 only 1 of its 120 commits were read"))
        hub.cut_off.clear()
        self.assertEqual(self.run_models("--open", hub=hub)[0], 0)

    def test_a_branch_is_checked_with_its_open_prs_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "-q")
            git(tmp, "remote", "add", "upstream", "https://github.com/The-Swarm-Corporation/swarms-framework-docs")
            git(tmp, "commit", "-q", "--allow-empty", "-m", "base by a refused model\n\n" + SONNET)
            git(tmp, "update-ref", "refs/remotes/upstream/main", "HEAD")
            git(tmp, "commit", "-q", "--allow-empty", "-m", "x\n\n" + OPUS.replace("5.5", "5.6"))
            args = ("--tree", tmp, "--head-branch", "Kpeguero16:fix")
            docs = "The-Swarm-Corporation/swarms-framework-docs"
            pr = lambda body: github.Memory(prs=[github.PR(repo=docs, number=1, url="https://x/1", body=body,
                                                           head_owner="Kpeguero16", branch="fix")])
            code, out = self.run_models(*args, hub=pr(LINE + "(Claude Opus 5.5)"))
            self.assertEqual(code, 1, out)
            self.assertIn("leaves out Claude Opus 5.6", out)
            self.assertIn("Add the missing model", out)
            code, out = self.run_models(*args, hub=pr(LINE + "(Claude Opus 5.5, rebased with Claude Opus 5.6)"))
            self.assertEqual(code, 0, out)
            self.assertIn("and https://x/1 credit only accepted models", out)
            self.assertEqual(self.run_models(*args, hub=github.Memory())[0], 0)  # no PR is open from the branch yet


if __name__ == "__main__":
    unittest.main()
