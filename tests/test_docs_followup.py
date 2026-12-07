"""Docs issues after an API merge: drafts, approval, reuse and opening, against a fake gh. Nothing here posts."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("swarms_docs_cli", ROOT / "skills/swarms-tools/scripts/swarms.py")
swarms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(swarms)
API, API_DOCS = "The-Swarm-Corporation/Swarms-API", "The-Swarm-Corporation/swarms-api-docs"
ROBOT = "🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5, claude-opus-5-5)"
PAGES = "## Docs\n\n- docs/capabilities/decision-models.mdx:200: the 402 row gets a body.\n- docs/errors.mdx: add it.\n"


def pr(number, state="MERGED", docs=PAGES):
    return {"number": number, "state": state, "url": f"https://github.com/{API}/pull/{number}",
            "title": f"[BUGF][_require_credits][Send the 402 body #{number}]", "labels": [{"name": "billing"}],
            "mergedAt": "2026-12-06T10:00:00Z" if state == "MERGED" else None,
            "body": f"Closes #1\n\nThe fix.\n\n{docs}\n{ROBOT}"}


class FakeGh:
    def __init__(self, prs=(), issues=(), permission="pull"):
        self.prs, self.issues, self.permission, self.calls = list(prs), list(issues), permission, []

    def __call__(self, *args, json_out=True, **kwargs):
        args = tuple(map(str, args))
        self.calls.append(args)
        if args[:2] == ("pr", "list"):
            return self.prs
        if args[:2] == ("issue", "list"):
            return self.issues
        if args[:2] == ("pr", "view"):
            return next(p for p in self.prs if str(p["number"]) == args[2])
        if args[:2] == ("issue", "create"):
            return f"https://github.com/{API_DOCS}/issues/9\n"
        if args[:2] == ("issue", "comment"):
            return f"{args[2]}#issuecomment-1\n"
        if args[0] == "api" and "-X" in args:
            return {}
        if args[0] == "api":
            return {"permissions": {p: p in ("pull", self.permission) for p in ("pull", "triage", "push")}}
        raise AssertionError(f"unexpected gh call {args}")


class DocsFollowup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tasks = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"SWARMS_TASKS": self.tmp.name})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        swarms.use_target("framework")
        self.tmp.cleanup()

    def run_cli(self, fake, *argv):
        with mock.patch.object(swarms, "gh", fake), contextlib.redirect_stdout(io.StringIO()) as out:
            code = swarms.main(["docs-issues", *argv])
        return code, out.getvalue()

    def test_one_draft_per_merged_pr_with_docs_impact(self):
        fake = FakeGh([pr(5), pr(6, docs="Docs: checked, no update needed."), pr(7, "OPEN"), pr(8, "CLOSED")])
        code, out = self.run_cli(fake, "draft", "--model", "Claude Opus 5.5, claude-opus-5-5")
        self.assertEqual(code, 0, out)
        drafts = sorted(p.name for p in (self.tasks / "docs-issues").glob("*.md"))
        self.assertEqual(drafts, ["api-5.md"])
        self.assertEqual(swarms.SWARMS, "kyegomez/swarms")  # the target in use before the draft
        text = (self.tasks / "docs-issues/api-5.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# [DOCS][billing][<"), text)  # WARP, with the docs change to write
        self.assertIn(f"{API}#5 merged on 2026-12-06", text)
        self.assertIn("## New behavior\n", text)
        self.assertIn("decision-models.mdx:200", text)
        self.assertIn("docs/errors.mdx", text)
        self.assertTrue(text.rstrip().endswith(ROBOT))
        self.assertEqual(self.run_cli(fake, "draft", "--model", "x, y")[0], 0)  # a second status drafts nothing new
        self.assertEqual(len(list((self.tasks / "docs-issues").glob("*.md"))), 1)

    def test_docs_impact_on_merged_api_bodies(self):  # Docs sections of merged Swarms-API PRs, cut short
        swarms.use_target("api")
        for body, pages in [
            ("## Docs impact\nNone. `grep` finds only the changelog line.\n\n" + ROBOT, ""),  # 1143
            ("Docs only: no code changed.\n\nDocs: checked, no update needed. Internal reports.\n", ""),  # 1114
            ("Docs: I checked `pricing.mdx`, so no docs-repo update is needed.\n", ""),  # 1094
            ("Docs: No guide page sends null, so no hand-written page changes.\n\n## Verification\n", ""),  # 1012
            ("Docs: the guide should say max_loops is at most 50.\n\nDocs: the max_loops row now states it.\n",
             "the guide should say max_loops is at most 50.\nthe max_loops row now states it."),  # 1046
            (PAGES + "\n## How verified\n- a test\n", PAGES.partition("\n\n")[2].strip()),
            ("Docs: update pricing.mdx. No other page changes needed.\n",  # only the first sentence can say "none"
             "update pricing.mdx. No other page changes needed."),
            ("**Docs**\n\nUpdate pricing.mdx for the 402.\n\n" + ROBOT, "Update pricing.mdx for the 402."),
            ("Docs impact: N/A\n", ""),
            ("Docs: `docs/a.mdx:1` says x.\n", "`docs/a.mdx:1` says x."),
            ("Docs: No pricing change needed. Update errors.mdx.\n", "No pricing change needed. Update errors.mdx."),
            ("## Docs\nNone\n- Update errors.mdx.\n", "None\n- Update errors.mdx."),
        ]:
            self.assertEqual(swarms.docs_impact(body), pages, body)

    def fill(self, ident):
        draft = self.tasks / f"docs-issues/{ident}.md"
        text = re.sub(r"\]\[<[^>]+>\]", "][Say a 402 has a body]", draft.read_text(encoding="utf-8"), count=1)
        draft.write_text(text.replace("<what a reader of these pages sees now, from the PR body>", "A 402 has a body."),
                         encoding="utf-8")

    def approve(self, fake, *ids, answer="Approve all", flags=()):
        question = self.tasks / "question.md"
        reuse = lambda i: json.loads((self.tasks / f"docs-issues/{i}.json").read_text(encoding="utf-8"))["reuse"]
        question.write_text("Open these?\n\n" + "\n\n".join(f"`{i}` -> {reuse(i) or 'new issue'}\n" +
            (self.tasks / f"docs-issues/{i}.md").read_text(encoding="utf-8") for i in ids), encoding="utf-8")
        return self.run_cli(fake, "approve", *ids, *flags, "--question", str(question), "--answer", answer)

    def posts(self, fake):
        return [c for c in fake.calls if c[:2] in (("issue", "create"), ("issue", "comment")) or "-X" in c]

    def test_nothing_opens_before_approval_then_one_issue_and_a_link(self):
        fake = FakeGh([pr(5)])
        self.run_cli(fake, "draft", "--model", "Claude Opus 5.5, claude-opus-5-5")
        code, out = self.run_cli(fake, "open", "api-5")
        self.assertEqual((code, self.posts(fake)), (1, []), out)
        with self.assertRaises(SystemExit):  # the New behavior placeholder is still in it
            self.approve(fake, "api-5")
        self.fill("api-5")
        with self.assertRaises(SystemExit):  # no record of the question Khalil saw or his answer
            self.run_cli(fake, "approve", "api-5")
        (self.tasks / "question.md").write_text("Open api-5?", encoding="utf-8")
        with self.assertRaises(SystemExit):  # the question didn't show the draft
            self.run_cli(fake, "approve", "api-5", "--question", str(self.tasks / "question.md"), "--answer", "yes")
        for answer in ("Decide tomorrow", "Approve api-6 only", "Do not approve all", "Approve all?", "Approve api-5 and"):  # not a yes to api-5
            with self.assertRaises(SystemExit):
                self.approve(fake, "api-5", answer=answer)
        self.assertEqual(self.approve(fake, "api-5")[0], 0)
        st = json.loads((self.tasks / "docs-issues/api-5.json").read_text(encoding="utf-8"))
        self.assertEqual(st["approval"]["answer"], "Approve all")
        self.assertIn("A 402 has a body.", (self.tasks / "docs-issues" / st["approval"]["question"]).read_text())
        code, out = self.run_cli(fake, "open", "api-5")
        create, patch = self.posts(fake)
        self.assertEqual((code, create[:4], "--label" in create), (0, ("issue", "create", "--repo", API_DOCS), False), out)
        self.assertEqual(patch[:4], ("api", "-X", "PATCH", f"repos/{API}/pulls/5"))
        self.assertIn("without the documentation label", out)
        self.assertEqual(self.run_cli(fake, "open", "api-5")[0], 0)  # a rerun posts nothing more
        self.assertEqual(len(self.posts(fake)), 2)

    def test_a_failed_body_edit_leaves_no_file_behind(self):
        fake = FakeGh([pr(5)])
        self.run_cli(fake, "draft", "--model", "Claude Opus 5.5, claude-opus-5-5")
        self.fill("api-5")
        self.approve(fake, "api-5")
        def failing(*args, **kwargs):
            if "-X" in args:
                raise SystemExit("FAIL gh: the body edit failed")
            return fake(*args, **kwargs)
        with self.assertRaises(SystemExit):
            self.run_cli(failing, "open", "api-5")
        self.assertEqual(list((self.tasks / "docs-issues").glob("*.body.md")), [])

    def test_a_dropped_draft_is_not_asked_again(self):
        fake = FakeGh([pr(5)])
        self.run_cli(fake, "draft", "--model", "Claude Opus 5.5, claude-opus-5-5")
        self.assertEqual(self.run_cli(fake, "drop", "api-5")[0], 0)
        code, out = self.run_cli(fake, "draft", "--model", "Claude Opus 5.5, claude-opus-5-5")
        self.assertEqual(out.strip(), "No docs issue to draft or open.")
        self.assertEqual((self.run_cli(fake, "open", "api-5")[0], self.posts(fake)), (1, []))

    def test_an_open_docs_issue_that_names_the_pr_is_reused(self):
        issue = lambda n, title, body: {"number": n, "url": f"https://github.com/{API_DOCS}/issues/{n}",
                                        "title": title, "body": body}
        named, page = issue(3, "[Docs][billing][x] (tracks API #5)", ""), issue(4, "[Docs][y][z]", "docs/errors.mdx")
        fake = FakeGh([pr(5)], issues=[page, named])
        code, out = self.run_cli(fake, "draft", "--model", "Claude Opus 5.5, claude-opus-5-5")
        self.assertIn(f"comment on {named['url']}", out)
        self.assertIn(f"related open docs issues: {page['url']} (docs/errors.mdx)", out)
        self.fill("api-5")
        self.approve(fake, "api-5")
        code, out = self.run_cli(fake, "open", "api-5")
        comment, _ = self.posts(fake)
        self.assertEqual((code, comment[:3]), (0, ("issue", "comment", named["url"])), out)

    def test_a_changed_destination_needs_a_new_approval(self):
        other = f"https://github.com/{API_DOCS}/issues/77"
        fake = FakeGh([pr(5, docs=PAGES + f"\n```\nDocs issue: {other}\n```\n")])  # an example isn't a backlink
        self.run_cli(fake, "draft", "--model", "Claude Opus 5.5, claude-opus-5-5")
        self.fill("api-5")
        self.approve(fake, "api-5")
        state = self.tasks / "docs-issues/api-5.json"
        state.write_text(json.dumps({**json.loads(state.read_text(encoding="utf-8")), "reuse": other}), encoding="utf-8")
        self.assertEqual((self.run_cli(fake, "open", "api-5")[0], self.posts(fake)), (1, []))
        with self.assertRaises(SystemExit):  # the question shows a comment on #77, not a new issue
            self.approve(fake, "api-5", flags=("--new",))
        self.assertEqual(self.approve(fake, "api-5", answer="Approve api-5")[0], 0)
        code, out = self.run_cli(fake, "open", "api-5")  # the cited URL in the body isn't the backlink
        self.assertEqual((code, [c[:2] for c in self.posts(fake)]), (0, [("issue", "comment"), ("api", "-X")]), out)

if __name__ == "__main__":
    unittest.main()
