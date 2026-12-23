"""An API PR and its issue through publish and open-issue, against a fake gh. Nothing here posts."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _load import ROOT, swarms

PR_1185 = json.loads((ROOT / "tests/fixtures/api_pr_1185.json").read_text(encoding="utf-8"))
API = "The-Swarm-Corporation/Swarms-API"
API_DOCS = "The-Swarm-Corporation/swarms-api-docs"
ROBOT = PR_1185["body"].splitlines()[-1]
# PR 1185's text laid out as the repo's PR template asks: the issue, What changed and why, Checks, then Docs.
BODY = ("Closes #1172\n\n## What changed and why\n\n" + PR_1185["body"].split("\n\n", 1)[1].split("\n\nDocs: checked")[0]
        + "\n\n## Checks\n\nNot run: the local server smoke test, since this machine has no .env.\n\n"
        "## Docs\n\nDocs: checked, no update needed\n\n" + ROBOT + "\n")
# What the compare call returns for the one commit a fixture's branch holds.
COMMITS = [{"sha": "a" * 40, "parents": [{}],
            "commit": {"message": "x\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"}}]


class FakeGh:
    """Answers the gh calls publish and open-issue make, and records them."""

    def __init__(self, files=(), permission="triage", issues=(), docs_state="OPEN"):
        self.calls, self.files, self.permission, self.issues = [], list(files), permission, list(issues)
        self.docs_state = docs_state  # what `gh pr view` says about a docs PR the body links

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
            return "" if not json_out else {"ahead_by": 1, "behind_by": 0, "commits": COMMITS, "merge_base_commit": {"sha": "c" * 40},
                                            "files": [{"filename": f} for f in self.files]}
        if args[0] == "api" and args[1].count("/") == 2:  # repos/<owner>/<name>
            return {"permissions": {p: p in ("pull", self.permission) for p in ("pull", "triage", "push")}}
        if args[0] == "api" and "/issues/" in args[1] and "-X" not in args:
            return {"state": "open", "labels": [{"name": n} for n in PR_1185["labels"]]}
        if args[:2] == ("pr", "view"):
            return {"state": self.docs_state, "body": "Closes #1172"}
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
        (self.task / "pr_body.md").write_text(BODY, encoding="utf-8")
        self.manifest = {"target": "api", "prs": [
            {"id": "api", "repo": API, "head": f"Kpeguero16:{PR_1185['head']}", "sha": "a" * 40,
             "title": "pr_title.txt", "body": "pr_body.md", "labels": PR_1185["labels"], "public_api": False}]}
        self.docs_state = "OPEN"
        self.env = mock.patch.dict(os.environ, {"SWARMS_TASKS": str(Path(self.tmp.name) / "tasks")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def save(self):
        (self.task / "publish.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def approve(self, *flags, claim="\npublic_api: false [api]"):
        """Approve with a text gate question that shows the title and body, and Khalil's answer."""
        from _load import approved_item
        approved_item(self.task, "api", "security" if self.manifest.get("security") else "1172")
        question = Path(self.tmp.name) / "question.md"
        names = [n for pr in self.manifest["prs"] for n in (pr["title"], pr["body"])]
        question.write_text("\n\n".join((self.task / n).read_text(encoding="utf-8") for n in names) + claim
                            + "".join(f"\nrules api {r}: lock {'d' * 12} -> main {'d' * 40}, no change"
                                      for r in (API, "The-Swarm-Corporation/swarms-api-docs")),
                            encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            swarms.main(["publish", "approve", str(self.task), "--question", str(question), "--answer", "Approve", *flags])

    def check(self, fake=None):
        self.save()
        self.approve()
        with mock.patch.object(swarms, "gh", fake or FakeGh(PR_1185["files"], docs_state=self.docs_state)):
            m, t = swarms.load_manifest(self.task, swarms.TARGETS["framework"])  # publish.json's api wins
            return swarms.publish_checks(t, self.task, m, None)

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
        (self.task / "pr_body.md").write_text(BODY.replace("Closes #1172", ""), encoding="utf-8")
        self.assertTrue(any("closes no issue" in f for f in self.fails()))

    def test_check_wants_a_docs_line_and_the_issue_link_in_the_first_lines(self):
        for text, want in ((BODY.replace("Docs: checked", "Checked"), "no Docs: line"),
                           (BODY.replace("Docs: checked", "Docs only: checked"), "no Docs: line"),
                           (BODY.replace("Docs: checked", "<!-- Docs: checked -->"), "no Docs: line"),
                           (BODY.replace("Closes #1172\n", "") + "\nCloses #1172", "in its first 3 lines"),
                           (BODY.replace("Closes #1172", "Fixes #1172"), "closes no issue")):
            (self.task / "pr_body.md").write_text(text, encoding="utf-8")
            self.assertTrue(any(want in f for f in self.fails()), (want, self.fails()))

    def test_check_wants_the_templates_headings_in_order(self):
        for text, off in ((BODY.replace("## Checks", "## Tests"), "## Checks"),
                          (BODY.replace("## What changed and why", "What changed and why"), "## What changed and why"),
                          (BODY.replace("## Docs\n\nDocs: checked, no update needed\n\n", ""), "## Docs"),
                          (BODY.replace("## Checks", "## X").replace("## Docs", "## Checks").replace("## X", "## Docs"),
                           "## Docs")):  # Docs and Checks swapped
            (self.task / "pr_body.md").write_text(text, encoding="utf-8")
            fails = [f for f in self.fails() if "PR template" in f]
            self.assertTrue(fails and fails[0].endswith(f"missing or out of order: {off}"), (off, fails))
        (self.task / "pr_body.md").write_text(BODY.replace("## Checks", "## Checks ##"), encoding="utf-8")  # a closed ATX heading
        self.assertEqual(self.fails(), [])

    def test_no_update_needed_is_refused_for_a_change_to_the_public_api(self):
        for public in (None, True):
            with self.subTest(public_api=public):
                self.manifest["prs"][0].pop("public_api", None)
                if public:
                    self.manifest["prs"][0]["public_api"] = public
                fails = [f for f in self.fails() if "no docs update is needed" in f]
                self.assertTrue(fails and "a route, a request or response field" in fails[0], self.fails())
                self.assertIn('set "public_api": false on [api] in publish.json', fails[0])

    def test_approve_needs_the_question_to_show_a_public_api_false_claim(self):
        self.save()
        with self.assertRaises(SystemExit) as stop:
            self.approve(claim="")
        self.assertIn("the claim public_api: false for [api]", str(stop.exception))
        self.approve()  # the question says it, so Khalil saw what he approves
        self.assertEqual(self.fails(), [])

    def add_docs_pr(self, docs_line="Docs: {{docs.url}}", opening=f"Docs for {API}#{{{{api.number}}}}. Merge after it."):
        """The docs PR beside the API PR, and the Docs: line in the API PR's body that names it."""
        (self.task / "docs_title.txt").write_text("[DOCS][errors][Say the handler logs each 500]\n", encoding="utf-8")
        (self.task / "docs_body.md").write_text(f"{opening}\n\n## API change\n\nThe handler logs each 500.\n\n{ROBOT}\n",
                                                encoding="utf-8")
        (self.task / "pr_body.md").write_text(BODY.replace("Docs: checked, no update needed", docs_line), encoding="utf-8")
        self.manifest["prs"][1:] = [{"id": "docs", "repo": API_DOCS, "head": "Kpeguero16:docs/log-500", "sha": "a" * 40,
                                     "title": "docs_title.txt", "body": "docs_body.md"}]

    def test_named_api_pr_must_link_the_recorded_issue(self):
        self.add_docs_pr(opening=f"Docs for {API}#1203. Merge after it.")

        class WrongIssue(FakeGh):
            def __call__(self, *args, **kwargs):
                if args[:2] == ("pr", "view"):
                    return {"body": "Closes #1173", "state": "OPEN"}
                return super().__call__(*args, **kwargs)

        self.assertTrue(any("recorded issue #1172" in line for line in self.check(WrongIssue(PR_1185["files"]))))

    def test_a_docs_pr_goes_with_the_api_pr_and_the_body_links_it(self):
        self.add_docs_pr()
        lines = self.check()
        self.assertEqual([line for line in lines if line.startswith("FAIL")], [])
        self.assertIn("PASS [api] pr_body.md follows the PR template", lines)
        self.assertIn("PASS [api] pr_body.md Docs: links the docs PR [docs]", lines)
        self.assertIn("PASS [docs] docs_body.md opens by naming the PR it documents", lines)
        # a docs PR that exists already is linked by URL, and must not be closed without merging
        self.add_docs_pr(f"Docs: https://github.com/{API_DOCS}/pull/20")
        self.manifest["prs"].pop()
        self.assertEqual(self.fails(), [])
        self.docs_state = "CLOSED"
        self.assertTrue(any("closed without merging" in f for f in self.fails()), self.fails())
        self.docs_state = "MERGED"  # a merged docs PR can't document an API PR that hasn't merged
        self.assertTrue(any("is merged" in f for f in self.fails()), self.fails())

    def test_check_refuses_a_docs_line_that_links_no_docs_pr(self):
        cases = ((dict(docs_line="Docs: checked, no update needed"), "publish.json has the docs PR [docs]"),
                 (dict(docs_line="Docs: checked, no update needed but a route changed"), "Docs: says"),
                 (dict(docs_line="Docs: {{nope.url}}"), "Docs: says '{{nope.url}}'"),
                 (dict(docs_line="Docs: https://github.com/kyegomez/swarms/pull/20"), "Docs: says"),
                 (dict(opening=f"Tracks {API}#1."), "must open with `Docs for"),
                 (dict(opening=f"Docs for {API}#{{{{other.number}}}}. Merge after it."), "must open with `Docs for"),
                 (dict(opening=f"Docs for {API}#1203."), "must open with `Docs for"))
        for kwargs, want in cases:
            with self.subTest(**kwargs):
                self.add_docs_pr(**kwargs)
                self.assertTrue(any(want in f for f in self.fails()), (want, self.fails()))
        self.add_docs_pr(opening=f"Docs for {API}#1203. Merge after it.")  # a PR number that exists is fine
        self.assertEqual(self.fails(), [])

    def test_a_security_fix_gets_no_docs_pr_and_its_docs_line_says_so(self):
        security_line = "Docs: " + swarms.TARGETS["api"].security_docs
        (self.task / "pr_title.txt").write_text("[SECURITY][register_exception_handlers][Hide the error]\n", encoding="utf-8")
        self.manifest["prs"][0]["labels"] = ["security", "errors"]
        self.manifest["security"] = True
        body = BODY.replace("Closes #1172\n\n", "")  # a security fix has no public issue
        (self.task / "pr_body.md").write_text(body.replace("Docs: checked, no update needed", security_line), encoding="utf-8")
        self.assertIn("PASS [api] pr_body.md Docs: none, no docs for security fixes, since a security fix gets no docs PR",
                      self.check())
        self.assertEqual(self.fails(), [])
        (self.task / "pr_title.txt").write_text(PR_1185["title"] + "\n", encoding="utf-8")  # publish.json alone isn't enough
        self.manifest["prs"][0]["labels"] = PR_1185["labels"]
        fails = self.fails()
        self.assertTrue(any("no Swarms API title or label does" in f for f in fails), fails)
        self.assertTrue(any("mark it a security fix" in f for f in fails), fails)
        (self.task / "pr_title.txt").write_text("[SECURITY][register_exception_handlers][Hide the error]\n", encoding="utf-8")
        self.manifest["prs"][0]["labels"] = ["security", "errors"]
        (self.task / "pr_body.md").write_text(body, encoding="utf-8")  # no update needed is not the security line
        self.assertTrue(any("instead of `Docs: checked, no update needed`" in f for f in self.fails()), self.fails())
        self.add_docs_pr()  # nor is a docs PR beside it
        (self.task / "pr_body.md").write_text(body.replace("Docs: checked, no update needed", security_line), encoding="utf-8")
        self.assertEqual([f.split(" a security fix")[0] for f in self.fails()], ["FAIL [docs]"])
        self.manifest["prs"].pop()
        self.manifest["security"] = False  # the title and label alone make it one, and publish.json must agree
        fails = self.fails()
        self.assertTrue(any('set "security": true' in f for f in fails), fails)
        self.assertFalse(any("Docs:" in f for f in fails), fails)

    def test_only_a_security_fix_takes_the_security_docs_line(self):
        line = "Docs: " + swarms.TARGETS["api"].security_docs
        (self.task / "pr_body.md").write_text(BODY.replace("Docs: checked, no update needed", line), encoding="utf-8")
        self.assertTrue(any("mark it a security fix" in f for f in self.fails()), self.fails())
        # beside a security PR in the same folder, an ordinary PR is still judged by its own title and labels
        (self.task / "sec_title.txt").write_text("[SECURITY][a][Hide the error]\n", encoding="utf-8")
        (self.task / "sec_body.md").write_text(BODY.replace("Closes #1172\n\n", "").replace(
            "Docs: checked, no update needed", line), encoding="utf-8")
        self.manifest["security"] = True
        self.manifest["prs"].append({"id": "sec", "repo": API, "head": "Kpeguero16:bugf/sec", "sha": "a" * 40,
                                     "title": "sec_title.txt", "body": "sec_body.md", "labels": ["security", "errors"]})
        fails = [f for f in self.fails() if "Docs" in f]
        self.assertEqual([f.split(" ")[1] for f in fails], ["[api]"], fails)

    def test_post_opens_the_docs_pr_second_and_each_body_names_the_other(self):
        self.add_docs_pr()
        self.save()
        bodies = {}

        class Spy(FakeGh):
            def __call__(self, *args, **kwargs):
                args = tuple(map(str, args))
                if args[:2] == ("pr", "create"):
                    bodies[args[args.index("--repo") + 1]] = Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8")
                if "PATCH" in args:
                    bodies[args[3]] = Path(args[-1][len("body=@"):]).read_text(encoding="utf-8")
                return super().__call__(*args, **kwargs)

        fake, out = Spy(), io.StringIO()
        with mock.patch.object(swarms, "gh", fake), contextlib.redirect_stdout(out):
            m, t = swarms.load_manifest(self.task, swarms.TARGETS["framework"])
            self.assertEqual(swarms.publish_post(t, self.task, m, label_wait=0), 0, out.getvalue())
        opened = dict(line.split()[1:] for line in out.getvalue().splitlines() if line.startswith("OPENED"))
        number = opened["api"].rsplit("/", 1)[1]
        self.assertEqual([c[c.index("--repo") + 1] for c in fake.calls if c[:2] == ("pr", "create")], [API, API_DOCS])
        self.assertTrue(bodies[API_DOCS].startswith(f"Docs for {API}#{number}. Merge after it.\n"))
        self.assertIn(f"Docs: {opened['docs']}\n", bodies[f"repos/{API}/pulls/{number}"])  # the API body, edited once

    def test_post_resumes_after_the_pr_a_stopped_post_opened(self):
        # #1263: the API PR opened, then gh failed, so the docs PR and the Docs: link were never made.
        self.add_docs_pr()
        self.save()
        opened = {"number": 1263, "url": f"https://github.com/{API}/pull/1263", "state": "OPEN",
                  "headRepositoryOwner": {"login": "Kpeguero16"}, "headRefOid": "a" * 40, "baseRefName": "main"}

        class Stopped(FakeGh):
            def __call__(self, *args, **kwargs):
                args = tuple(map(str, args))
                if args[:2] == ("pr", "list") and PR_1185["head"] in args:
                    return [opened]
                return super().__call__(*args, **kwargs)

        self.assertIn(f"PASS [api] already posted from the approved head as {opened['url']}; post resumes after it",
                      self.check(fake=Stopped(PR_1185["files"])))
        (self.task / "spec.md").write_text("changed direction")
        stale = Stopped(PR_1185["files"])
        with mock.patch.object(swarms, "gh", stale), contextlib.redirect_stdout(io.StringIO()) as report:
            self.assertEqual(swarms.main(["publish", "post", str(self.task), "--target", "api"]), 1)
            self.assertIn("proof", report.getvalue())
        self.assertFalse(any(c[:2] == ("pr", "create") for c in stale.calls))
        self.approve()
        fake, out = Stopped(), io.StringIO()
        with mock.patch.object(swarms, "gh", fake), contextlib.redirect_stdout(out):
            m, t = swarms.load_manifest(self.task, swarms.TARGETS["framework"])
            self.assertEqual(swarms.publish_post(t, self.task, m, label_wait=0), 0, out.getvalue())
        self.assertEqual([c[c.index("--repo") + 1] for c in fake.calls if c[:2] == ("pr", "create")], [API_DOCS])
        self.assertTrue(any("PATCH" in c and c[3] == f"repos/{API}/pulls/1263" for c in fake.calls))
        self.assertTrue(any("POST" in c and c[3] == f"repos/{API}/issues/1263/labels" for c in fake.calls))
        opened["baseRefName"] = "dev"  # a PR into another branch is not this approval's
        self.assertIn(f"FAIL [api] PR already exists: {opened['url']}", self.check(fake=Stopped(PR_1185["files"])))
        opened["baseRefName"] = "main"
        opened["headRefOid"] = "b" * 40  # a PR from another commit is not this approval's
        self.assertIn(f"FAIL [api] PR already exists: {opened['url']}", self.check(fake=Stopped(PR_1185["files"])))

    def test_an_improvement_may_take_the_performance_label(self):
        self.manifest["prs"][0]["labels"] = ["performance", "errors"]
        (self.task / "pr_title.txt").write_text(PR_1185["title"].replace("CLEANUP", "IMPROVEMENT"), encoding="utf-8")
        self.assertEqual(self.fails(), [])
        self.manifest["prs"][0]["labels"] = ["performance", "enhancement", "errors"]
        self.assertTrue(any("and no other category" in f for f in self.fails()))

    def test_check_fails_a_disclosure_line_without_the_model_id(self):
        body = BODY.replace("(Claude Opus 5.5, claude-opus-5-5)", "(Claude Opus 5.5)")
        (self.task / "pr_body.md").write_text(body, encoding="utf-8")
        self.assertTrue(any("names no model ID" in f for f in self.fails()), self.fails())

    def test_post_sets_labels_over_rest_and_edits_a_body_through_the_api(self):
        # A split: the first PR's body links the second, so it is edited once the second exists.
        (self.task / "pr_body.md").write_text(PR_1185["body"] + "\nSee {{api2.url}}.\n", encoding="utf-8")
        self.manifest["prs"].append({**self.manifest["prs"][0], "id": "api2", "head": "Kpeguero16:x"})
        self.save()
        fake, out = FakeGh(), io.StringIO()
        with mock.patch.object(swarms, "gh", fake), contextlib.redirect_stdout(out):
            m, t = swarms.load_manifest(self.task, swarms.TARGETS["framework"])
            code = swarms.publish_post(t, self.task, m, label_wait=0)
        self.assertEqual(code, 0, out.getvalue())
        create = next(c for c in fake.calls if c[:2] == ("pr", "create"))
        self.assertNotIn("--label", create)  # gh pr create --label needs updatePullRequest, which Swarms-API refuses
        add = next(c for c in fake.calls if c[-1].startswith("labels[]"))
        self.assertEqual([a for a in add if a.startswith("labels[]=")], ["labels[]=cleanup", "labels[]=errors"])
        self.assertFalse([c for c in fake.calls if c[:2] in (("pr", "edit"), ("pr", "view"))])
        patch = next(c for c in fake.calls if "PATCH" in c)
        first = next(line.split()[2] for line in out.getvalue().splitlines() if line.startswith("OPENED api ")).rsplit("/", 1)[1]
        self.assertEqual(add[3], f"repos/{API}/issues/{first}/labels")
        self.assertEqual(patch[3], f"repos/{API}/pulls/{first}")
        self.assertIn("LABEL [api] cleanup, errors set", out.getvalue())

    def test_init_records_the_target_and_takes_the_docs_branch_too(self):
        task = Path(self.tmp.name) / "new"
        with mock.patch.object(swarms, "gh", FakeGh()), contextlib.redirect_stdout(io.StringIO()):
            swarms.main(["publish", "init", str(task), "--branch", "x", "--docs-branch", "y", "--target", "api"])
        m = json.loads((task / "publish.json").read_text(encoding="utf-8"))
        self.assertEqual((m["target"], m["prs"][0]["id"], m["prs"][0]["labels"], m["prs"][0]["relabel_body"]),
                         ("api", "api", [], None))
        self.assertEqual([(p["id"], p["repo"], p["head"], p["body"]) for p in m["prs"][1:]],
                         [("docs", API_DOCS, "Kpeguero16:y", "docs_body.md")])

    def test_open_issue_on_the_code_and_docs_repos(self):
        draft = self.task / "issue.md"
        draft.write_text("# [Docs][errors][Point to the handler] (tracks API #1185)\n\nIt moved.\n\n"
                         f"{PR_1185['body'].splitlines()[-1]}\n", encoding="utf-8")

        def run(*flags, fake):
            from _load import approved_item
            approved_item(self.task, "api", "new", draft, "docs" if "docs" in flags else "code")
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
        code, out, created = run(fake=FakeGh(issues=[{"title": title, "url": "x/issues/7",
                                          "body": draft.read_text(encoding="utf-8").partition("\n")[2].strip()}]))
        self.assertEqual((code, created, out.strip()), (0, [], "EXISTS x/issues/7"))


if __name__ == "__main__":
    unittest.main()
