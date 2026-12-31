"""An API PR and its issue through publish and open-issue, against GitHub held in memory. Nothing here posts."""
from __future__ import annotations

import contextlib
import dataclasses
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
ME = "Kpeguero16"
github = swarms.github
# The one commit a fixture's branch holds, and its head against the base.
COMMIT = github.Commit("a" * 40, "x\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>")
AHEAD = github.Comparison(ahead=1, merge_base="c" * 40, commits=(COMMIT,), files=tuple(PR_1185["files"]))


def hub(*prs, labelers=(API, API_DOCS), issues=()):
    """GitHub as the fixture needs it: both branches pushed, issue #1172 open, PR #1203 closing it, and
    whatever PRs and issues a test adds."""
    return github.Memory(
        login=ME, labelers=labelers, next_number=1201,
        heads={(f"{ME}/Swarms-API", branch): "a" * 40 for branch in (PR_1185["head"], "x", "bugf/sec")}
        | {(f"{ME}/swarms-api-docs", branch): "a" * 40 for branch in ("docs/log-500", "y")},
        comparisons={(repo, "main", f"{ME}:{'a' * 40}"): AHEAD for repo in (API, API_DOCS)},
        issues=[github.Issue(repo=API, number=1172), *issues],
        prs=[github.PR(repo=API, number=1203, url=github.pr_url(API, 1203), body="Closes #1172"), *prs])


def docs_pr(state):
    return github.PR(repo=API_DOCS, number=20, url=github.pr_url(API_DOCS, 20), state=state)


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
        self.addCleanup(self.tmp.cleanup)
        for patch in (mock.patch.dict(os.environ, {"SWARMS_TASKS": str(Path(self.tmp.name) / "tasks")}),
                      mock.patch.object(swarms, "gh", side_effect=AssertionError("the publish path must not call swarms.gh")),
                      # the rules watch hasn't moved: each upstream head is where the approval saw it
                      mock.patch.object(swarms, "branch_head", return_value="d" * 40)):
            patch.start()
            self.addCleanup(patch.stop)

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
            swarms.main(["publish", "approve", str(self.task), "--question", str(question), "--answer", "Approve", *flags],
                        hub=hub())

    def check(self, *prs):
        """The check's lines with these PRs on GitHub beside the fixture's."""
        self.save()
        self.approve()
        m, t = swarms.load_manifest(self.task, swarms.TARGETS["framework"])  # publish.json's api wins
        return swarms.publish_checks(hub(*prs), t, self.task, m, None)

    def fails(self, *prs):
        return [line for line in self.check(*prs) if line.startswith("FAIL")]

    def post(self, github_now):
        m, t = swarms.load_manifest(self.task, swarms.TARGETS["framework"])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = swarms.publish_post(github_now, t, self.task, m, label_wait=0)
        return code, out.getvalue()

    def test_check_passes_on_merged_api_pr_1185(self):
        lines = self.check()
        self.assertIn("PASS #1172 is an open issue", lines)
        self.assertIn("PASS [api] labels cleanup, errors", lines)
        self.assertEqual([line for line in lines if line.startswith("FAIL")], [])
        del self.manifest["target"]  # the flag alone picks the API's rules
        self.save()
        self.approve("--target", "api")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(swarms.main(["publish", "check", str(self.task), "--target", "api"], hub=hub()), 0, out.getvalue())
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
        wrong = github.PR(repo=API, number=1203, body="Closes #1173")  # in place of the fixture's #1203
        self.assertIn("FAIL code PR #1203 must name recorded issue #1172", self.check(wrong))
        self.assertFalse(any("recorded issue" in line for line in self.check()))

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
        self.assertEqual(self.fails(docs_pr("OPEN")), [])
        self.assertTrue(any("closed without merging" in f for f in self.fails(docs_pr("CLOSED"))))
        # a merged docs PR can't document an API PR that hasn't merged
        self.assertTrue(any("is merged" in f for f in self.fails(docs_pr("MERGED"))))
        unread = [f for f in self.fails() if "could not be read" in f]  # and one GitHub doesn't have isn't open
        self.assertTrue(unread and unread[0].startswith(f"FAIL [api] pr_body.md Docs: link https://github.com/{API_DOCS}/pull/20"), unread)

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
        now = hub()
        code, out = self.post(now)
        self.assertEqual(code, 0, out)
        opened = dict(line.split()[1:] for line in out.splitlines() if line.startswith("OPENED"))
        self.assertEqual([(pr.repo, pr.url) for pr in now.opened], [(API, opened["api"]), (API_DOCS, opened["docs"])])
        number = now.opened[0].number
        self.assertTrue(now.pr(opened["docs"]).body.startswith(f"Docs for {API}#{number}. Merge after it.\n"))
        self.assertIn(f"Docs: {opened['docs']}\n", now.pr(opened["api"]).body)
        self.assertEqual(now.edits, [(API, number, "gh-api-patch")])  # the API body, edited once

    def test_post_resumes_after_the_pr_a_stopped_post_opened(self):
        # #1263: the API PR opened, then gh failed, so the docs PR and the Docs: link were never made.
        self.add_docs_pr()
        self.save()
        opened = github.PR(repo=API, number=1263, url=github.pr_url(API, 1263), head_owner=ME, branch=PR_1185["head"],
                           sha="a" * 40, base="main")
        self.assertIn(f"PASS [api] already posted from the approved head as {opened.url}; post resumes after it",
                      self.check(opened))
        (self.task / "spec.md").write_text("changed direction")
        stale = hub(opened)
        with contextlib.redirect_stdout(io.StringIO()) as report:
            self.assertEqual(swarms.main(["publish", "post", str(self.task), "--target", "api"], hub=stale), 1)
            self.assertIn("proof", report.getvalue())
        self.assertEqual(stale.opened, [])
        self.approve()
        now = hub(opened)
        code, out = self.post(now)
        self.assertEqual(code, 0, out)
        self.assertIn(f"RESUMED api {opened.url}", out)
        self.assertEqual([pr.repo for pr in now.opened], [API_DOCS])
        self.assertEqual(now.edits, [(API, 1263, "gh-api-patch")])
        self.assertIn(f"Docs: {now.opened[0].url}\n", now.pr(API, 1263).body)
        self.assertEqual(now.labels(API, 1263), tuple(PR_1185["labels"]))  # a resumed PR gets its labels again
        for other in (dataclasses.replace(opened, base="dev"),  # a PR into another branch is not this approval's
                      dataclasses.replace(opened, sha="b" * 40),  # nor is one from another commit
                      dataclasses.replace(opened, state="CLOSED")):
            self.assertIn(f"FAIL [api] PR already exists: {opened.url}", self.check(other))
        self.assertIn("PASS [api] no PR yet for " + PR_1185["head"],
                      self.check(dataclasses.replace(opened, head_owner="someone")))  # another fork's branch of that name
        # A PR whose fork was deleted has no owner. Taking it for someone else's would let post open a second PR.
        self.assertIn(f"FAIL [api] could not list PRs for {PR_1185['head']}: {opened.url} is from a branch named "
                      f"{PR_1185['head']}, but GitHub doesn't say whose fork it came from",
                      self.check(dataclasses.replace(opened, head_owner="")))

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

    def test_post_sets_the_labels_and_edits_a_body_the_way_the_api_allows(self):
        # A split: the first PR's body links the second, so it is edited once the second exists.
        (self.task / "pr_body.md").write_text(PR_1185["body"] + "\nSee {{api2.url}}.\n", encoding="utf-8")
        self.manifest["prs"].append({**self.manifest["prs"][0], "id": "api2", "head": "Kpeguero16:x"})
        self.save()
        now = hub()
        with mock.patch.object(swarms, "wait_for_label") as waited:
            code, out = self.post(now)
        self.assertEqual(code, 0, out)
        waited.assert_not_called()  # the API has no labeler to wait for
        first, second = now.opened
        self.assertEqual(now.labels(API, first.number), ("cleanup", "errors"))
        self.assertEqual(now.edits, [(API, first.number, "gh-api-patch")])  # gh pr edit fails on Swarms-API
        self.assertIn(f"See {second.url}.", now.pr(first.url).body)
        self.assertIn("LABEL [api] cleanup, errors set", out)

    def test_labels_that_did_not_land_are_reported_with_the_command_that_adds_them(self):
        self.save()
        now = hub()
        now.fail("add_labels", API, "HTTP 403")
        code, out = self.post(now)
        number = now.opened[0].number
        self.assertEqual(code, 0, out)
        self.assertIn(f"WARN [api] labels missing after create: cleanup, errors. Add them with gh api -X POST "
                      f"repos/{API}/issues/{number}/labels -f 'labels[]=cleanup' -f 'labels[]=errors'", out)
        now = hub()
        now.fail("labels", API, "HTTP 502")
        self.assertIn("WARN [api] could not read its labels: HTTP 502", self.post(now)[1])

    def test_init_records_the_target_and_takes_the_docs_branch_too(self):
        task = Path(self.tmp.name) / "new"
        with contextlib.redirect_stdout(io.StringIO()):
            swarms.main(["publish", "init", str(task), "--branch", "x", "--docs-branch", "y", "--target", "api"], hub=hub())
        m = json.loads((task / "publish.json").read_text(encoding="utf-8"))
        self.assertEqual((m["target"], m["prs"][0]["id"], m["prs"][0]["labels"], m["prs"][0]["relabel_body"]),
                         ("api", "api", [], None))
        self.assertEqual([(p["id"], p["repo"], p["head"], p["body"], p["sha"]) for p in m["prs"][1:]],
                         [("docs", API_DOCS, "Kpeguero16:y", "docs_body.md", "a" * 40)])

    def test_open_issue_on_the_code_and_docs_repos(self):
        draft = self.task / "issue.md"
        draft.write_text("# [Docs][errors][Point to the handler] (tracks API #1185)\n\nIt moved.\n\n"
                         f"{PR_1185['body'].splitlines()[-1]}\n", encoding="utf-8")
        title, _, body = draft.read_text(encoding="utf-8").partition("\n")

        def run(*flags, now):
            from _load import approved_item
            approved_item(self.task, "api", "new", draft, "docs" if "docs" in flags else "code")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = swarms.main(["open-issue", str(draft), "--target", "api", *flags], hub=now)
            return code, out.getvalue(), [(i.repo, i.title, i.body, i.labels) for i in now.opened_issues]

        code, out, created = run(now=hub())
        self.assertEqual((code, created), (0, [(API, title[2:], body.strip() + "\n", ())]), out)
        self.assertEqual(out.strip(), f"OPENED https://github.com/{API}/issues/1201")
        code, out, created = run("--repo", "docs", "--label", "documentation", now=hub(labelers=()))
        self.assertEqual((code, created), (1, []))
        self.assertIn("can't set labels on The-Swarm-Corporation/swarms-api-docs", out)
        code, out, created = run("--repo", "docs", "--label", "documentation", now=hub())
        self.assertEqual((code, created[0][0], created[0][3]), (0, API_DOCS, ("documentation",)), out)
        code, out, created = run("--repo", "docs", now=hub(labelers=()))
        self.assertEqual((code, created[0][0]), (0, API_DOCS), out)
        mine = github.Issue(repo=API, number=7, url="x/issues/7", author=ME, title=title[2:], body=body.strip())
        code, out, created = run(now=hub(issues=[mine]))
        self.assertEqual((code, created, out.strip()), (0, [], "EXISTS x/issues/7"))


if __name__ == "__main__":
    unittest.main()
