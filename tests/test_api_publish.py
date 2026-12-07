"""An API PR and its issue through publish and open-issue, against a fake gh. Nothing here posts."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("swarms_api_cli", ROOT / "skills/swarms-tools/scripts/swarms.py")
swarms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(swarms)
PR_1185 = json.loads((ROOT / "tests/fixtures/api_pr_1185.json").read_text(encoding="utf-8"))
API = "The-Swarm-Corporation/Swarms-API"


class FakeGh:
    """Answers the gh calls publish and open-issue make, and records them."""

    def __init__(self, files=(), permission="triage", issues=()):
        self.calls, self.files, self.permission, self.issues = [], list(files), permission, list(issues)

    def __call__(self, *args, json_out=True, **kwargs):
        args = tuple(map(str, args))
        self.calls.append(args)
        if args[0] == "api" and "/commits/" in args[-1]:  # upstream heads, as the approval recorded them
            return "d" * 40 + "\n"
        if args[:2] == ("api", "user"):
            return "Kpeguero16\n"
        if args[0] == "api" and "/git/ref/heads/" in args[1]:
            return "a" * 40 + "\n"
        if args[0] == "api" and "/compare/" in args[1]:
            return "" if not json_out else {"ahead_by": 1, "behind_by": 0, "merge_base_commit": {"sha": "c" * 40},
                                            "files": [{"filename": f} for f in self.files]}
        if args[0] == "api" and args[1].count("/") == 2:  # repos/<owner>/<name>
            return {"permissions": {p: p in ("pull", self.permission) for p in ("pull", "triage", "push")}}
        if args[0] == "api" and "/issues/" in args[1] and "-X" not in args:
            return {"state": "open", "labels": [{"name": n} for n in PR_1185["labels"]]}
        if args[:2] in (("pr", "list"), ("issue", "list")):
            return self.issues
        if args[:2] == ("pr", "create"):
            return f"https://github.com/{args[args.index('--repo') + 1]}/pull/{1200 + len(self.calls)}\n"
        if args[:2] == ("issue", "create"):
            return f"https://github.com/{args[args.index('--repo') + 1]}/issues/7\n"
        if args[0] == "api" and "-X" in args:
            return {}
        raise AssertionError(f"unexpected gh call {args}")


class ApiPublish(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.task = Path(self.tmp.name) / "task"
        self.task.mkdir()
        (self.task / "pr_title.txt").write_text(PR_1185["title"] + "\n", encoding="utf-8")
        (self.task / "pr_body.md").write_text(PR_1185["body"] + "\n", encoding="utf-8")
        self.manifest = {"target": "api", "prs": [
            {"id": "api", "repo": API, "head": f"Kpeguero16:{PR_1185['head']}", "sha": "a" * 40,
             "title": "pr_title.txt", "body": "pr_body.md", "labels": PR_1185["labels"]}]}
        self.env = mock.patch.dict(os.environ, {"SWARMS_TASKS": str(Path(self.tmp.name) / "tasks")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        swarms.use_target("framework")
        self.tmp.cleanup()

    def save(self):
        (self.task / "publish.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def approve(self, *flags):
        """Approve with a text gate question that shows the title and body, and Khalil's answer."""
        question = Path(self.tmp.name) / "question.md"
        question.write_text("\n\n".join((self.task / n).read_text(encoding="utf-8") for n in ("pr_title.txt", "pr_body.md"))
                            + "".join(f"\nrules api {r}: lock {'d' * 12} -> main {'d' * 40}, no change"
                                      for r in (API, "The-Swarm-Corporation/swarms-api-docs")),
                            encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            swarms.main(["publish", "approve", str(self.task), "--question", str(question), "--answer", "Approve", *flags])

    def check(self):
        self.save()
        self.approve()
        with mock.patch.object(swarms, "gh", FakeGh(PR_1185["files"])):
            return swarms.publish_checks(self.task, swarms.load_manifest(self.task), None)

    def fails(self):
        return [line for line in self.check() if line.startswith("FAIL")]

    def test_check_passes_on_merged_api_pr_1185(self):
        lines = self.check()
        self.assertIn("PASS #1172 is an open issue", lines)
        self.assertIn("PASS [api] labels cleanup, errors", lines)
        self.assertEqual([line for line in lines if line.startswith("FAIL")], [])
        del self.manifest["target"]  # the flag alone picks the API's rules
        self.save()
        self.approve("--target", "api")
        with mock.patch.object(swarms, "gh", FakeGh(PR_1185["files"])), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(swarms.main(["publish", "check", str(self.task), "--target", "api"]), 0, out.getvalue())
        self.assertIn("PASS [api] labels cleanup, errors", out.getvalue())

    def test_check_fails_without_a_category_an_area_or_an_issue(self):
        for labels, want in ((["errors"], "needs the category label cleanup"),
                             (["cleanup"], "needs at least one area label")):
            with self.subTest(labels=labels):
                self.manifest["prs"][0]["labels"] = labels
                self.assertTrue(any(want in f for f in self.fails()), self.fails())
        self.manifest["prs"][0]["labels"] = PR_1185["labels"]
        (self.task / "pr_body.md").write_text(PR_1185["body"].replace("Closes #1172", "") + "\n", encoding="utf-8")
        self.assertTrue(any("closes no issue" in f for f in self.fails()))

    def test_check_wants_a_docs_line_and_the_issue_link_in_the_first_lines(self):
        body = PR_1185["body"]
        for text, want in ((body.replace("Docs: checked", "Checked"), "no Docs line"),
                           (body.replace("Docs: checked", "Docs only: checked"), "no Docs line"),
                           (body.replace("Closes #1172\n", "") + "\nCloses #1172", "in its first 3 lines"),
                           (body.replace("Closes #1172", "Fixes #1172"), "closes no issue")):
            (self.task / "pr_body.md").write_text(text + "\n", encoding="utf-8")
            self.assertTrue(any(want in f for f in self.fails()), (want, self.fails()))

    def test_an_improvement_may_take_the_performance_label(self):
        self.manifest["prs"][0]["labels"] = ["performance", "errors"]
        (self.task / "pr_title.txt").write_text(PR_1185["title"].replace("CLEANUP", "IMPROVEMENT"), encoding="utf-8")
        self.assertEqual(self.fails(), [])
        self.manifest["prs"][0]["labels"] = ["performance", "enhancement", "errors"]
        self.assertTrue(any("and no other category" in f for f in self.fails()))

    def test_check_fails_a_disclosure_line_without_the_model_id(self):
        body = PR_1185["body"].replace("(Claude Opus 5.5, claude-opus-5-5)", "(Claude Opus 5.5)")
        (self.task / "pr_body.md").write_text(body + "\n", encoding="utf-8")
        self.assertTrue(any("names no model ID" in f for f in self.fails()), self.fails())

    def test_post_sets_labels_at_create_and_edits_a_body_through_the_api(self):
        # A split: the first PR's body links the second, so it is edited once the second exists.
        (self.task / "pr_body.md").write_text(PR_1185["body"] + "\nSee {{api2.url}}.\n", encoding="utf-8")
        self.manifest["prs"].append({**self.manifest["prs"][0], "id": "api2", "head": "Kpeguero16:x"})
        self.save()
        fake, out = FakeGh(), io.StringIO()
        with mock.patch.object(swarms, "gh", fake), contextlib.redirect_stdout(out):
            code = swarms.publish_post(self.task, swarms.load_manifest(self.task), label_wait=0)
        self.assertEqual(code, 0, out.getvalue())
        create = next(c for c in fake.calls if c[:2] == ("pr", "create"))
        self.assertEqual([create[i + 1] for i, a in enumerate(create) if a == "--label"], ["cleanup", "errors"])
        self.assertFalse([c for c in fake.calls if c[:2] in (("pr", "edit"), ("pr", "view"))])
        patch = next(c for c in fake.calls if "PATCH" in c)
        self.assertEqual(patch[3], f"repos/{API}/pulls/1201")
        self.assertIn("LABEL [api] cleanup, errors set", out.getvalue())

    def test_init_records_the_target_and_takes_no_docs_pr(self):
        task = Path(self.tmp.name) / "new"
        with mock.patch.object(swarms, "gh", FakeGh()), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                swarms.main(["publish", "init", str(task), "--branch", "x", "--docs-branch", "y", "--target", "api"])
            swarms.main(["publish", "init", str(task), "--branch", "x", "--target", "api"])
        m = json.loads((task / "publish.json").read_text(encoding="utf-8"))
        self.assertEqual((m["target"], m["prs"][0]["id"], m["prs"][0]["labels"], m["prs"][0]["relabel_body"]),
                         ("api", "api", [], None))

    def test_open_issue_on_the_code_and_docs_repos(self):
        draft = self.task / "issue.md"
        draft.write_text("# [Docs][errors][Point to the handler] (tracks API #1185)\n\nIt moved.\n\n"
                         f"{PR_1185['body'].splitlines()[-1]}\n", encoding="utf-8")

        def run(*flags, fake):
            with mock.patch.object(swarms, "gh", fake), contextlib.redirect_stdout(io.StringIO()) as out:
                code = swarms.main(["open-issue", str(draft), "--target", "api", *flags])
            return code, out.getvalue(), [c for c in fake.calls if c[:2] == ("issue", "create")]

        code, out, created = run(fake=FakeGh())
        self.assertEqual((code, created[0][3]), (0, API), out)
        code, out, created = run("--repo", "docs", "--label", "documentation", fake=FakeGh(permission="pull"))
        self.assertEqual((code, created), (1, []))
        self.assertIn("can't set labels on The-Swarm-Corporation/swarms-api-docs", out)
        code, out, created = run("--repo", "docs", fake=FakeGh(permission="pull"))
        self.assertEqual((code, created[0][3]), (0, "The-Swarm-Corporation/swarms-api-docs"), out)
        title = draft.read_text(encoding="utf-8").splitlines()[0][2:]
        code, out, created = run(fake=FakeGh(issues=[{"title": title, "url": "u"}]))
        self.assertEqual((code, created, out.strip()), (0, [], "EXISTS u"))


if __name__ == "__main__":
    unittest.main()
