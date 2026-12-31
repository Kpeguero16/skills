"""The Council record through its own interface, then the CLI commands that reach it."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from _load import ROOT, swarms
from _repos import TasksRemote, git

council = swarms.council
github = swarms.github
ME, CODE = "Kpeguero16", "kyegomez/swarms"
SEATS = dict(proof="sol", kye="opus", minimalist="hydrogen", portfolio="sonnet")


class Record(unittest.TestCase):
    """A task folder with a spec, an issue draft and a new record. Nothing here reaches GitHub."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.task = self.folder(Path(tmp.name).resolve())
        self.spec = self.task / "spec.md"
        self.spec.write_text("Issue: new\nFix lookup")
        self.draft = self.task / "issue.md"
        self.draft.write_text("[FIX][lookup][Fails]\nBroken lookup")
        self.init()

    def folder(self, tmp):
        """The task folder, somewhere under this test's temp folder."""
        return tmp

    def ask(self, question, *args, fail=None, **kwargs):
        """The record's answer, or with `fail` its refusal, which must name that word."""
        try:
            answer = question(self.task, *args, **kwargs)
        except SystemExit as refusal:
            if fail is None:
                self.fail(str(refusal))
            self.assertIn(fail, str(refusal))
            return None
        if fail is not None:
            self.fail(f"expected a refusal naming {fail!r}, got {answer!r}")
        return answer

    def item(self):
        return json.loads((self.task / "item.json").read_text(encoding="utf-8"))

    def set_item(self, item):
        (self.task / "item.json").write_text(json.dumps(item), encoding="utf-8")

    def init(self, issue="new", owner="astra", **kwargs):
        (self.task / "item.json").unlink(missing_ok=True)
        self.ask(council.init, "framework", "lead", owner, issue, **kwargs)

    def dispatch(self, seat, number=1, model=None, **kwargs):
        return self.ask(council.dispatch, seat, number, model or SEATS[seat], **kwargs)

    def save(self, header, verdict="APPROVE", **kwargs):
        return self.ask(council.save, header + "\n" + verdict, **kwargs)

    def approve(self, number=1, **votes):
        for seat in SEATS:
            self.save(self.dispatch(seat, number), votes.get(seat, "APPROVE"))

    def retry(self, seat, model, **kwargs):
        return self.ask(council.retry, seat, model, **kwargs)

    def update(self, **kwargs):
        return self.ask(council.update, **kwargs)

    def status(self):
        return "\n".join(self.ask(council.status))

    def check(self, **kwargs):
        return self.ask(council.check, **kwargs)

    def decision(self, kind, result="approve", fail=None):
        question = self.status() + "\n" + self.draft.read_text(encoding="utf-8")
        self.ask(council.decide, kind, result, question, "My reply", fail=fail)


class Council(Record):
    def test_blank_lines_in_verdict_survive_save(self):
        header = self.dispatch("proof")
        verdict = "\nCHANGES\n  \nshould lookup.py:4 check input\n"
        self.save(header, verdict)
        run = json.loads((self.task / "item.json").read_text())["runs"][-1]
        self.assertEqual(run["verdict"], "CHANGES")
        self.assertEqual(run["reply"], header + "\n" + verdict)

    def test_current_dispatch_required(self):
        header = self.dispatch("proof", model="hydrogen")
        self.save(header.replace(self.task.name, "another"), fail="dispatch")
        self.save(header.replace(header.split()[-1], "abcd"), fail="dispatch")
        self.save(header, "CHANGES\nnit lookup.py:4 typo")
        self.save(header, fail="dispatch")
        self.check(fail="kye")
        for seat in list(SEATS)[1:]:
            self.save(self.dispatch(seat))
        self.assertIn("hydrogen", self.check())
        self.spec.write_text("Changed")
        self.check(fail="proof")
        self.approve(2)
        self.check()

    def test_split_and_escalation_are_independent(self):
        self.update(triggers=["dependency"])
        self.dispatch("proof", model="astra", fail="model")
        self.dispatch("proof", model="opus", fail="model")
        self.decision("split", fail="split")
        objection = "CHANGES\nshould x.py:1 use helper"
        self.approve(kye=objection)
        self.check(fail="kye")
        self.decision("split", fail="split")
        for n in (2, 3):
            self.save(self.dispatch("kye", n), objection)
        self.decision("split")
        self.check(fail="escalation")
        self.decision("escalation")
        self.check()
        self.spec.write_text("another change")
        self.check(fail="proof")

    def test_the_first_approval_time_is_kept(self):
        def approved_at():
            return self.item().get("approved_at", "no key")

        self.update(ask=True)
        self.approve()
        self.assertIsNone(approved_at())  # the seats agree, but Khalil hasn't answered
        self.decision("escalation")
        self.assertRegex(approved_at(), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        # A trigger found while coding goes back to the council and keeps the first time.
        first = "2026-01-02T03:04:05+00:00"
        self.set_item(dict(self.item(), approved_at=first))
        self.check()
        self.update(triggers=["size"])
        self.spec.write_text("larger change")
        self.approve()
        self.decision("escalation")
        self.check()
        self.assertEqual(approved_at(), first)
        # An item saved before the time was recorded never gets a late one.
        item = self.item()
        del item["approved_at"]
        self.set_item(item)
        self.check()
        self.spec.write_text("changed again")
        self.approve()
        self.decision("escalation")
        self.check()
        self.assertEqual(approved_at(), "no key")

    def test_requested_round(self):
        objection = "CHANGES\nshould x.py:1 use helper"
        self.approve(proof=objection)
        for n in (2, 3):
            self.save(self.dispatch("proof", n), objection)
        self.decision("split", "change")
        self.check(fail="change")
        self.spec.write_text("revision")
        self.approve(4)
        self.check()

    def test_upheld_blocker_ends_review_even_after_an_edit(self):
        blocker = "CHANGES\nblocker x.py:1 broken"
        self.approve(proof=blocker)
        self.save(self.dispatch("proof", 2), blocker)
        self.dispatch("proof", 3, fail="drop")
        self.spec.write_text("changed")
        self.dispatch("kye", 3, fail="drop")
        self.check(fail="drop")

    def test_escalation_change_gets_one_full_round(self):
        self.update(ask=True)
        self.approve()
        self.decision("escalation", "change")
        self.spec.write_text("requested")
        self.dispatch("proof", fail="next round")
        self.approve(2, kye="CHANGES\nshould x.py:1 smaller")
        self.dispatch("kye", 3, fail="invalid round")
        self.decision("split")
        self.decision("escalation")
        self.check()

    def test_early_requested_blocker_is_terminal(self):
        self.update(ask=True)
        self.approve()
        self.decision("escalation", "change")
        self.spec.write_text("requested")
        self.approve(2, proof="CHANGES\nblocker x.py:1 broken")
        self.check(fail="drop")
        self.dispatch("proof", 3, fail="drop")

    def test_escalation_change_after_unanimous_third_round(self):
        self.update(ask=True)
        for n in (1, 2, 3):
            self.spec.write_text(str(n))
            self.approve(n)
        self.decision("escalation", "change")
        self.spec.write_text("requested")
        self.dispatch("proof", fail="next round")
        self.approve(4, proof="CHANGES\nblocker x.py:1 broken")
        self.check(fail="drop")

    def test_resolved_blocker_and_new_blocker_get_one_ruling(self):
        self.approve(proof="CHANGES\nshould x.py:1 smaller")
        self.save(self.dispatch("proof", 2), "CHANGES\nblocker x.py:2 missing check")
        self.save(self.dispatch("proof", 3),
                  "CHANGES\nnote resolved blocker x.py:2 missing check\nblocker x.py:3 wrong result")
        self.save(self.dispatch("proof", "ruling"))
        self.dispatch("proof", "ruling", fail="ruling")
        self.check()

    def test_last_blocker(self):
        for n in (1, 2, 3):
            self.spec.write_text(str(n))
            self.approve(n, proof="CHANGES\nblocker x.py:1 broken" if n == 3 else "APPROVE")
        self.decision("split", fail="split")
        self.save(self.dispatch("proof", "ruling"), "CHANGES\nblocker x.py:1 broken")
        self.check(fail="drop")

    def test_ask_me_and_model_conflict(self):
        self.init(ask=True, owner="GPT Sol")
        self.dispatch("proof", fail="model")
        self.decision("escalation", fail="proof")
        self.save(self.dispatch("proof", model="hydrogen"))
        for seat in list(SEATS)[1:]:
            self.save(self.dispatch(seat))
        self.check(fail="escalation")
        self.decision("escalation")
        self.check()
        self.check(push=True, fail="issue")
        self.spec.write_text("revise")
        for seat in SEATS:
            self.save(self.dispatch(seat, 2, "hydrogen" if seat == "proof" else None))
        self.check(fail="escalation")

    def test_edit_during_dispatch_and_retry(self):
        header = self.dispatch("proof")
        self.spec.write_text("changed during review")
        self.save(header)
        self.check(fail="proof")
        self.dispatch("kye", 2)
        self.dispatch("kye", 2, model="sonnet", fail="retry")
        self.retry("kye", "opus")
        header = self.retry("kye", "sonnet")
        self.save(header)
        self.check(fail="proof")

    def test_khalil_can_name_a_substitute_model(self):
        self.approve(minimalist="CHANGES\nshould x.py:1 smaller change")
        self.dispatch("minimalist", 2)
        self.retry("minimalist", "opus", fail="ask Khalil")
        self.retry("minimalist", "opus", words=" ", fail="ask Khalil")
        self.retry("minimalist", "astra", words="Use astra", fail="invalid model")
        self.save(self.retry("minimalist", "opus", words="Use opus for that seat"))
        self.assertIn("minimalist APPROVE (opus on Khalil's word, round 2)", self.check())
        self.assertEqual(self.item()["runs"][-1]["substitute"], "Use opus for that seat")
        for owner, model in (("Claude Haiku 4.5", "haiku"), ("opus5", "opus"), ("opus", "claudeopus"), ("sol", "gpt")):
            with self.subTest(owner=owner, model=model):
                self.init(owner=owner)
                self.dispatch("portfolio")
                self.retry("portfolio", model, words="Use it", fail="invalid model")

    def test_sonnet_stands_in_when_neither_of_a_seats_models_can_run(self):
        for seat, first, second in (("proof", "sol", "hydrogen"), ("minimalist", "hydrogen", "sol")):
            self.dispatch(seat)
            self.retry(seat, second, fail=f"{first} next")
            self.retry(seat, first)
            self.retry(seat, "sonnet", fail=f"{second} next")
            self.retry(seat, second)
            self.save(self.retry(seat, "sonnet"))
        # A limit skips the second try, but not the fallback.
        self.dispatch("kye")
        self.retry("kye", "sonnet", unavailable=" ", fail="opus next")
        self.save(self.retry("kye", "sonnet", unavailable="usage limit"))
        self.save(self.dispatch("portfolio"))
        line = self.check()
        for seat in ("proof APPROVE (sonnet standing in, round 1)", "kye APPROVE (sonnet, round 1)",
                     "minimalist APPROVE (sonnet standing in, round 1)"):
            self.assertIn(seat, line)
        runs = self.item()["runs"]
        self.assertEqual([r["unavailable"] for r in runs if "unavailable" in r], ["usage limit"])

    def test_a_seat_with_no_model_left_asks_khalil(self):
        for owner, seat, models in (("sonnet", "proof", ("sol", "hydrogen")), ("sol", "proof", ("hydrogen", "sonnet")),
                                    ("opus", "kye", ("sonnet",))):
            with self.subTest(owner=owner, seat=seat):
                self.init(owner=owner)
                self.dispatch(seat, model=models[0])
                for model in models[1:]:
                    self.retry(seat, model, unavailable="not signed in")
                self.retry(seat, owner, unavailable="not signed in", fail="no model left")

    def test_a_split_cannot_skip_an_open_seat_in_the_last_round(self):
        objection = "CHANGES\nshould x.py:1 smaller change"
        self.approve(kye=objection, proof=objection)
        for seat in ("kye", "proof"):
            self.save(self.dispatch(seat, 2), objection)
        self.save(self.dispatch("proof", 3), objection)
        self.decision("split", fail="split")
        self.save(self.dispatch("kye", 3))
        self.decision("split", "drop")
        self.check(fail="drop")

    def test_after_three_rounds_a_new_escalation_starts_fresh(self):
        for n in (1, 2, 3):
            self.spec.write_text(str(n))
            self.approve(n)
        self.update(triggers=["size"])
        self.spec.write_text("larger change")
        self.approve()
        self.check(fail="escalation")

    def test_a_trigger_a_seat_names_needs_khalil_and_no_new_round(self):
        blocker = "blocker x.py:1 broken"
        self.approve(proof=f"CHANGES\n{blocker}\ntrigger security x.py:9 client sees a new error")
        self.check(fail="proof")
        self.decision("escalation", fail="proof")
        self.save(self.dispatch("proof", 2), f"APPROVE\nnote resolved {blocker}")
        self.assertIn("a seat named: security", self.status())
        self.check(fail="escalation")
        self.assertIsNone(self.item()["approved_at"])
        self.decision("escalation")
        self.check()
        # It still counts after the spec changes.
        self.spec.write_text("changed")
        self.approve()
        self.check(fail="escalation")

    def test_a_trigger_line_is_not_a_finding(self):
        header = self.dispatch("proof")
        for line in ("trigger", "trigger speed x.py:1", "trigger size over the limit"):
            self.save(header, "APPROVE\n" + line, fail="trigger needs")
        self.save(header, "CHANGES\ntrigger size `git diff --stat`", fail="invalid findings")
        self.save(header, "APPROVE\ntrigger size `git diff --stat`")

    def test_question_must_show_revision(self):
        self.approve()
        self.ask(council.decide, "issue", "approve", self.draft.read_text(), "yes", fail="revision")
        for answer in ("", " ", None):
            self.ask(council.decide, "issue", "approve", self.status() + self.draft.read_text(), answer, fail="his answer")

    def test_requested_revision_drops_a_blocker_or_returns_a_split(self):
        objection = "CHANGES\nshould x.py:1 smaller"
        self.approve(proof=objection)
        for n in (2, 3):
            self.save(self.dispatch("proof", n), objection)
        self.decision("split", "change")
        self.spec.write_text("first request")
        self.approve(4, proof=objection)
        self.check(fail="proof")
        self.decision("split", "change")
        self.spec.write_text("second request")
        self.approve(5, kye="CHANGES\nblocker x.py:2 broken")
        self.decision("split", fail="split")
        self.check(fail="drop")

    def test_cannot_create_a_verdict_or_cite_an_unsupported_claim(self):
        self.save("no dispatch", fail="dispatch")
        header = self.dispatch("portfolio")
        self.save(header, "CHANGES\nshould duplicate", fail="command")
        self.save(header, "CHANGES", fail="findings")

    def test_only_a_matching_approved_record_may_publish(self):
        prs = [dict(id="framework", repo="kyegomez/swarms", head="Kpeguero16:fix", base="master")]
        self.ask(council.may_publish, "framework", prs, fail="proof missing approval")
        self.approve()
        self.ask(council.may_publish, "framework", prs, fail="missing recorded issue")
        for issue, security, refusal in (("security", True, None), ("security", False, "security exemption mismatch"),
                                         ("7", True, None), ("7", False, None)):
            with self.subTest(issue=issue, security=security):
                self.init(issue=issue)
                self.approve()
                permit = self.ask(council.may_publish, "framework", prs, security, fail=refusal)
                if not refusal:
                    self.assertEqual((permit.legacy, permit.number), (False, 7 if issue == "7" else None))
                    self.assertEqual(permit.approved_at, self.item()["approved_at"])
        self.ask(council.may_publish, "api", prs, fail="item target mismatch")
        self.init()
        self.approve()
        self.set_item(dict(self.item(), number=7))  # a new issue's number never excuses the mark
        self.ask(council.may_publish, "framework", prs, True, fail="security exemption mismatch")
        self.init(issue="7", repo="docs")
        self.approve()
        self.ask(council.may_publish, "framework", prs, fail="code repo's issue")

    def test_a_legacy_mark_covers_only_its_own_prs(self):
        prs = [dict(id="framework", repo="kyegomez/swarms", head="Kpeguero16:fix", base="master")]
        self.ask(council.mark_legacy, "framework", prs, fail="already has an item")
        self.assertIsNone(council.legacy_pr(self.task))
        # A manifest Khalil approved before the council existed.
        (self.task / "item.json").unlink()
        self.assertIsNone(council.legacy_pr(self.task))
        self.ask(council.mark_legacy, "framework", prs)
        self.assertEqual(self.ask(council.may_publish, "framework", prs), (True, None, None))
        self.ask(council.may_publish, "framework", [dict(prs[0], head="Kpeguero16:other")], fail="approved manifest PRs")
        self.assertIsNone(council.legacy_pr(self.task))
        self.check(fail="legacy PR only")
        # One existing PR, judged against what GitHub holds for it.
        (self.task / "item.json").unlink()
        mark = dict(repo="kyegomez/swarms", number=42)
        self.ask(council.mark_legacy, "framework", [mark])
        self.assertEqual(council.legacy_pr(self.task), mark)
        self.assertTrue(self.ask(council.may_publish, "framework", prs, posted=dict(number=42, state="OPEN")).legacy)
        docs = [dict(prs[0], repo="kyegomez/swarms-framework-docs")]
        for posted, these in ((None, prs), (dict(number=41, state="OPEN"), prs), (dict(number=42, state="CLOSED"), prs),
                              (dict(number=42, state="OPEN"), docs), (dict(number=42, state="OPEN"), prs * 2)):
            self.ask(council.may_publish, "framework", these, posted=posted, fail="only the existing PR")
        self.init(issue="8")  # a rework replaces the mark
        self.check(fail="proof")

    def test_each_ruling_is_named_alone_and_leaves_the_rounds_own_line_whole(self):
        blocker = "CHANGES\nblocker broken `x`"
        for n in (1, 2):
            self.spec.write_text(f"Issue: new\nFix {n}")
            for seat in SEATS:
                self.save(self.dispatch(seat, n), "CHANGES\nshould fix `x`")
        self.spec.write_text("Issue: new\nFix 3")
        third = {seat: self.dispatch(seat, 3) for seat in SEATS}
        self.save(third["proof"], blocker)
        early = self.dispatch("proof", "ruling")  # sent before the round closed
        self.assertEqual(council.opening_line(self.task), f"Council round 3 ruling opened for {self.task.name}: proof")
        self.assertIsNone(self.save(third["kye"], blocker))
        self.assertIsNone(self.save(third["minimalist"]))
        self.assertEqual(self.save(third["portfolio"]),
                         f"Council round 3 closed for {self.task.name}: 2 APPROVE, 2 CHANGES (proof, kye)")
        late = self.dispatch("kye", "ruling")
        self.assertEqual(council.opening_line(self.task), f"Council round 3 ruling opened for {self.task.name}: kye")
        for header in (early, late):
            self.assertEqual(self.save(header, "APPROVE\nnote resolved blocker broken `x`"),
                             f"Council round 3 ruling closed for {self.task.name}: 1 APPROVE")

    def test_pending_seats_are_the_newest_revisions_open_dispatches(self):
        self.assertEqual(council.pending_seats(self.task), [])
        self.assertEqual(council.source(self.task), "lead")
        header = self.dispatch("proof")
        self.dispatch("kye")
        self.assertEqual([seat[:2] for seat in council.pending_seats(self.task)], [("proof", "sol"), ("kye", "opus")])
        self.save(header)
        self.retry("kye", "opus")
        self.retry("kye", "sonnet")
        self.assertEqual([seat[:2] for seat in council.pending_seats(self.task)], [("kye", "sonnet")])
        self.spec.write_text("a spec edit replaces the round")
        self.dispatch("minimalist", 2)
        self.assertEqual([seat[:2] for seat in council.pending_seats(self.task)], [("minimalist", "hydrogen")])

    def test_an_issue_opens_only_from_the_approved_draft(self):
        self.ask(council.issue_to_open, "code", self.draft, fail="proof missing approval")
        self.approve()
        self.ask(council.issue_to_open, "code", self.draft, fail="missing issue approval")
        self.decision("issue")
        self.ask(council.issue_to_open, "docs", self.draft, fail="no new issue in this repo")
        self.ask(council.issue_to_open, "code", self.task / "none.md", fail="missing")
        text, revision = self.ask(council.issue_to_open, "code", self.draft)
        self.assertEqual(text, self.draft.read_text())
        self.assertIn(f"Issue {revision}", self.status())
        self.draft.write_text(text + "edited")
        self.ask(council.issue_to_open, "code", self.draft, fail="missing issue approval")
        self.ask(council.record_issue, 9, revision)
        self.assertEqual((self.item()["number"], self.item()["opened"]), (9, revision))
        self.ask(council.issue_to_open, "code", self.draft, fail="no new issue in this repo")
        self.assertEqual(self.ask(council.may_publish, "framework", []).number, 9)
        self.spec.write_text("Issue: #9\nFix lookup")  # naming the new issue leaves the direction revision alone
        self.assertEqual(self.ask(council.may_publish, "framework", []).number, 9)

    def test_commits_written_before_direction_passed_are_early(self):
        commits = [github.Commit(sha, written=date)
                   for sha, date in (("a", "2026-12-23T20:04:00Z"), ("b", "2026-12-23T20:12:00Z"), ("c", "2026-12-23T20:30:00Z"))]
        self.assertEqual(council.early_commits("2026-12-23T20:12:00+00:00", commits), ["a"])
        self.assertEqual(council.early_commits(None, commits), [])  # a record from before the time was kept


class CouncilCli(Record):
    """The commands that reach the record, with GitHub held in memory."""

    def setUp(self):
        super().setUp()
        wire = patch.object(swarms, "gh", side_effect=AssertionError("the publish path must not call swarms.gh"))
        wire.start()
        self.addCleanup(wire.stop)
        self.hub = github.Memory(login=ME)
        nowhere = tempfile.TemporaryDirectory()  # a Tasks root that doesn't hold the task folder
        self.addCleanup(nowhere.cleanup)
        env = patch.dict(os.environ, {"SWARMS_TASKS": str(Path(nowhere.name) / "tasks")})
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *args, fail=None):
        with redirect_stdout(io.StringIO()) as out:
            try:
                status = swarms.main(list(map(str, args)) + ["--target", "framework"], hub=self.hub)
            except SystemExit as e:
                print(e)
                status = 1
        result = out.getvalue()
        if fail is None:
            self.assertEqual(status, 0, result)
        else:
            self.assertNotEqual(status, 0, result)
            self.assertIn(fail, result)
        return result.strip()

    def council(self, action, *args, **kwargs):
        return self.cli("council", action, self.task, *args, **kwargs)

    def with_my_issue(self, body):
        """GitHub with my open issue #9 under the draft's title."""
        return github.Memory(login=ME, issues=[github.Issue(
            repo=CODE, number=9, url=f"https://github.com/{CODE}/issues/9", author=ME, title="[BUG][X][Fails]", body=body)])

    def test_issue_wording_and_adoption(self):
        self.draft.write_text("[BUG][X][Fails]\nBroken\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        self.approve()
        self.cli("open-issue", self.draft, fail="approval")
        self.decision("issue")
        self.draft.write_text(self.draft.read_text(encoding="utf-8").replace("Broken", "Fails"), encoding="utf-8")
        self.check()
        self.cli("open-issue", self.draft, fail="approval")
        self.decision("issue")
        self.hub = self.with_my_issue("Different")
        self.cli("open-issue", self.draft, fail="body")
        self.hub = self.with_my_issue(self.draft.read_text(encoding="utf-8").partition("\n")[2])
        self.assertEqual(self.cli("open-issue", self.draft), "EXISTS https://github.com/kyegomez/swarms/issues/9")
        self.spec.write_text("Issue: #9\nFix lookup")
        self.check(push=True)
        self.cli("open-issue", self.draft, fail="new issue")
        self.assertEqual(self.hub.opened_issues, [])  # every refusal and the adoption opened nothing

    def test_pr_thread_legacy_requires_open_owned_pr_and_empty_record(self):
        sdk = self.task / "sdk"
        sdk.mkdir()
        (sdk / "agent_armor_verdict.py").touch()
        def with_pr(state, author):
            return github.Memory(login=ME, prs=[github.PR(repo=CODE, number=11, state=state, author=author)])

        self.hub = with_pr("OPEN", ME)
        self.council("legacy", 11, fail="already")
        (self.task / "item.json").unlink()
        for state, login in (("CLOSED", ME), ("MERGED", ME), ("OPEN", "another")):
            self.hub = with_pr(state, login)
            self.council("legacy", 11, fail="my open PR")
        self.hub = with_pr("OPEN", ME)
        self.council("legacy", 11)
        self.council("init", "--source", "lead", "--owner", "astra", "--issue", "8")  # a rework replaces the mark
        self.check(fail="proof")

    def test_existing_and_security_do_not_open_issues(self):
        for mode in ("security", "4"):
            self.init(issue=mode)
            self.cli("open-issue", self.draft, fail="new issue")
        self.assertEqual(self.hub.opened_issues, [])

    def test_a_security_pr_passes_with_an_exemption_or_an_issue_that_was_already_public(self):
        body = self.task / "pr_body.md"
        pr = dict(id="framework", repo="kyegomez/swarms", head="Kpeguero16:fix", base="master",
                  title="pr_title.txt", body="pr_body.md", relabel_body=None)
        t = swarms.TARGETS["framework"]
        open_issue = swarms.IssueFacts(github.Issue(repo=CODE, number=7))
        for issue, security in (("security", True), ("7", True), ("7", False)):
            with self.subTest(issue=issue, security=security):
                self.init(issue=issue)
                self.approve()
                m = dict(security=security, prs=[pr])
                recorded = swarms.direction_permit(self.hub, t, self.task, m).number
                body.write_text("Closes #8\n")
                fails = [line for line in swarms.issue_lines(t, m, swarms.manifest_texts(self.task, m), recorded, open_issue)
                         if line.startswith("FAIL")]
                self.assertEqual(bool(fails), issue == "7", fails)
                body.write_text("Closes #7\n")
                self.assertFalse([line for line in swarms.issue_lines(t, m, swarms.manifest_texts(self.task, m), recorded, open_issue)
                                  if line.startswith("FAIL")])

    def test_every_action_reaches_the_record(self):
        self.council("init", "--source", "lead", "--owner", "astra", "--issue", "new", fail="already exists")
        (self.task / "item.json").unlink()
        self.council("init", "--source", "lead", "--owner", "astra", "--issue", "new", "--ask-me")
        self.council("init", fail="--source --owner --issue")
        self.council("update", "--trigger", "size", "--changes", "smaller")
        self.council("dispatch", "proof", fail="seat round model")
        for seat, model in SEATS.items():
            header = self.council("dispatch", seat, 1, model)
            if seat == "proof":
                header = self.council("retry", seat, "hydrogen", "--unavailable", "usage limit")
            reply = self.task / "reply"
            reply.write_text(header + "\nAPPROVE")
            self.council("save", reply)
        self.council("save", self.task / "none", fail="missing")
        self.council("check", fail="escalation")
        question = self.task / "question"
        question.write_text(self.council("status"))
        self.council("decide", "escalation", "approve", "--question", question, fail="--question --answer")
        self.council("decide", "escalation", "approve", "--question", question, "--answer", "Yes")
        self.assertIn("Changes: smaller", self.council("check"))
        with self.assertRaisesRegex(SystemExit, "target mismatch"):
            swarms.main(["council", "status", str(self.task), "--target", "api"])
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()) as said:  # both migrations are finished
            swarms.main(["council", "migrate", str(self.task)])
        self.assertIn("invalid choice", said.getvalue())


class CouncilSync(CouncilCli):
    """The same commands on a task folder inside a real Tasks root: a clone of a local bare repo."""

    def folder(self, tmp):
        self.remote = TasksRemote(tmp)
        self.root = self.remote.clone("mac")
        (self.root / "lookup").mkdir()
        return self.root / "lookup"

    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                                      "SWARMS_MACHINE": "mac", "SWARMS_TASKS": str(self.root)})
        env.start()
        self.addCleanup(env.stop)

    def other_machine_pushes(self, file):
        pc = self.root.parent / "pc"
        git(pc, "pull", "-q", "--rebase") if pc.exists() else self.remote.clone("pc")
        (pc / file).parent.mkdir(parents=True, exist_ok=True)
        (pc / file).write_text("pc\n", encoding="utf-8")
        git(pc, "add", "-A")
        git(pc, "commit", "-qm", f"pc wrote {file}")
        git(pc, "push", "-q", "origin", "HEAD")

    def test_a_record_in_the_tasks_root_is_pulled_before_a_read_and_pushed_after_a_write(self):
        self.other_machine_pushes("lookup/note.md")
        self.council("status")
        self.assertTrue((self.task / "note.md").exists())  # pulled first
        self.assertEqual(self.remote.subjects()[0], "pc wrote lookup/note.md")  # and a read pushes nothing
        self.council("dispatch", "proof", 1, "sol")
        # The round isn't open yet, so this sends only what the pull above committed.
        self.assertEqual(self.remote.subjects()[0], "Files written on mac")
        self.assertNotIn("proof", git(self.remote.bare, "show", "main:lookup/item.json"))
        self.council("retry", "proof", "sol")
        self.assertEqual(self.remote.subjects()[0], "Council retry for lookup")
        self.assertIn("proof", git(self.remote.bare, "show", "main:lookup/item.json"))
        sent = self.remote.head()
        self.council("dispatch", "proof", 1, "sol", fail="pending")
        self.assertEqual(self.remote.head(), sent)  # a refused write commits nothing
        script = ROOT / "skills/swarms-tools/scripts/swarms.py"
        for action in ("approve", "check", "post"):  # each its own process, since a process pulls once
            self.other_machine_pushes(f"lookup/{action}.md")
            run = subprocess.run([sys.executable, str(script), "publish", action, str(self.task), "--target", "framework"],
                                 capture_output=True, text=True)
            self.assertIn("publish.json", run.stdout + run.stderr)
            self.assertTrue((self.task / f"{action}.md").exists(), action)

    def test_a_folder_outside_the_tasks_root_takes_no_part_in_the_sync(self):
        elsewhere = self.remote.clone("elsewhere")
        self.other_machine_pushes("lookup/note.md")
        with patch.dict(os.environ, {"SWARMS_TASKS": str(elsewhere)}):
            self.council("status")
            self.council("dispatch", "proof", 1, "sol")
        self.assertIn("proof", (self.task / "item.json").read_text(encoding="utf-8"))
        self.assertFalse((elsewhere / "lookup").exists())  # no pull there
        self.assertEqual(self.remote.subjects()[0], "pc wrote lookup/note.md")  # and no push from either folder

    def test_an_adopted_issue_is_recorded_and_pushed_and_a_refused_one_is_not(self):
        self.draft.write_text("[BUG][X][Fails]\nBroken\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        self.approve()
        self.decision("issue")
        self.hub = self.with_my_issue("Different")
        self.cli("open-issue", self.draft, fail="body")
        self.assertNotIn("Record issue for lookup", self.remote.subjects())
        self.hub = self.with_my_issue(self.draft.read_text(encoding="utf-8").partition("\n")[2])
        self.assertIn("EXISTS", self.cli("open-issue", self.draft))
        self.assertEqual(self.remote.subjects()[0], "Record issue for lookup")
        self.assertEqual(json.loads(git(self.remote.bare, "show", "main:lookup/item.json"))["number"], 9)
