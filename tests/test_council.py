import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from _load import swarms


SEATS = dict(proof="sol", kye="opus", minimalist="hydrogen", portfolio="sonnet")


class Council(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.task = Path(tmp.name)
        self.spec = self.task / "spec.md"
        self.spec.write_text("Issue: new\nFix lookup")
        self.draft = self.task / "issue.md"
        self.draft.write_text("[FIX][lookup][Fails]\nBroken lookup")
        fake = patch.object(swarms, "gh")
        self.gh = fake.start()
        self.addCleanup(fake.stop)
        self.init()

    def cli(self, *args, fail=None):
        with redirect_stdout(io.StringIO()) as out:
            try:
                status = swarms.main(list(map(str, args)) + ["--target", "framework"])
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

    def init(self, *args, issue="new", owner="astra"):
        self.council("init", "--source", "lead", "--owner", owner, "--issue", issue, *args)

    def dispatch(self, seat, number=1, model=None, **kwargs):
        return self.council("dispatch", seat, number, model or SEATS[seat], **kwargs)

    def save(self, header, verdict="APPROVE", **kwargs):
        reply = self.task / "reply"
        reply.write_text(header + "\n" + verdict)
        return self.council("save", reply, **kwargs)

    def approve(self, number=1, **votes):
        for seat in SEATS:
            self.save(self.dispatch(seat, number), votes.get(seat, "APPROVE"))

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
        self.council("check", fail="kye")
        for seat in list(SEATS)[1:]:
            self.save(self.dispatch(seat))
        self.assertIn("hydrogen", self.council("check"))
        self.spec.write_text("Changed")
        self.council("check", fail="proof")
        self.approve(2)
        self.council("check")

    def decision(self, kind, result="approve", fail=None):
        q = self.task / "question"
        q.write_text(self.council("status") + "\n" + self.draft.read_text(encoding="utf-8"), encoding="utf-8")
        self.council("decide", kind, result, "--question", q, "--answer", "My reply", fail=fail)

    def test_split_and_escalation_are_independent(self):
        self.council("update", "--trigger", "dependency")
        self.dispatch("proof", model="astra", fail="model")
        self.dispatch("proof", model="opus", fail="model")
        self.decision("split", fail="split")
        objection = "CHANGES\nshould x.py:1 use helper"
        self.approve(kye=objection)
        self.council("check", fail="kye")
        self.decision("split", fail="split")
        for n in (2, 3):
            self.save(self.dispatch("kye", n), objection)
        self.decision("split")
        self.council("check", fail="escalation")
        self.decision("escalation")
        self.council("check")
        self.spec.write_text("another change")
        self.council("check", fail="proof")

    def test_the_first_approval_time_is_kept(self):
        def approved_at():
            return swarms.council.load(self.task).get("approved_at", "no key")

        def set_item(**fields):
            swarms.council.write(self.task, dict(swarms.council.load(self.task), **fields))

        self.council("update", "--ask-me")
        self.approve()
        self.assertIsNone(approved_at())  # the seats agree, but Khalil hasn't answered
        self.decision("escalation")
        self.assertRegex(approved_at(), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        # A trigger found while coding goes back to the council and keeps the first time.
        first = "2026-01-02T03:04:05+00:00"
        set_item(approved_at=first)
        self.council("check")
        self.council("update", "--trigger", "size")
        self.spec.write_text("larger change")
        self.approve()
        self.decision("escalation")
        self.council("check")
        self.assertEqual(approved_at(), first)
        # An item saved before the time was recorded never gets a late one.
        item = swarms.council.load(self.task)
        del item["approved_at"]
        swarms.council.write(self.task, item)
        self.council("check")
        self.spec.write_text("changed again")
        self.approve()
        self.decision("escalation")
        self.council("check")
        self.assertEqual(approved_at(), "no key")

    def test_requested_round(self):
        objection = "CHANGES\nshould x.py:1 use helper"
        self.approve(proof=objection)
        for n in (2, 3):
            self.save(self.dispatch("proof", n), objection)
        self.decision("split", "change")
        self.council("check", fail="change")
        self.spec.write_text("revision")
        self.approve(4)
        self.council("check")

    def test_upheld_blocker_ends_review_even_after_an_edit(self):
        blocker = "CHANGES\nblocker x.py:1 broken"
        self.approve(proof=blocker)
        self.save(self.dispatch("proof", 2), blocker)
        self.dispatch("proof", 3, fail="drop")
        self.spec.write_text("changed")
        self.dispatch("kye", 3, fail="drop")
        self.council("check", fail="drop")

    def test_escalation_change_gets_one_full_round(self):
        self.council("update", "--ask-me")
        self.approve()
        self.decision("escalation", "change")
        self.spec.write_text("requested")
        self.dispatch("proof", fail="next round")
        self.approve(2, kye="CHANGES\nshould x.py:1 smaller")
        self.dispatch("kye", 3, fail="invalid round")
        self.decision("split")
        self.decision("escalation")
        self.council("check")

    def test_early_requested_blocker_is_terminal(self):
        self.council("update", "--ask-me")
        self.approve()
        self.decision("escalation", "change")
        self.spec.write_text("requested")
        self.approve(2, proof="CHANGES\nblocker x.py:1 broken")
        self.council("check", fail="drop")
        self.dispatch("proof", 3, fail="drop")

    def test_escalation_change_after_unanimous_third_round(self):
        self.council("update", "--ask-me")
        for n in (1, 2, 3):
            self.spec.write_text(str(n))
            self.approve(n)
        self.decision("escalation", "change")
        self.spec.write_text("requested")
        self.dispatch("proof", fail="next round")
        self.approve(4, proof="CHANGES\nblocker x.py:1 broken")
        self.council("check", fail="drop")

    def test_resolved_blocker_and_new_blocker_get_one_ruling(self):
        self.approve(proof="CHANGES\nshould x.py:1 smaller")
        self.save(self.dispatch("proof", 2), "CHANGES\nblocker x.py:2 missing check")
        self.save(self.dispatch("proof", 3),
                  "CHANGES\nnote resolved blocker x.py:2 missing check\nblocker x.py:3 wrong result")
        self.save(self.dispatch("proof", "ruling"))
        self.dispatch("proof", "ruling", fail="ruling")
        self.council("check")

    def test_last_blocker(self):
        for n in (1, 2, 3):
            self.spec.write_text(str(n))
            self.approve(n, proof="CHANGES\nblocker x.py:1 broken" if n == 3 else "APPROVE")
        self.decision("split", fail="split")
        self.save(self.dispatch("proof", "ruling"), "CHANGES\nblocker x.py:1 broken")
        self.council("check", fail="drop")

    def test_managed_records_sync_before_reads_and_after_writes(self):
        record = self.task / "item.json"
        with (patch.object(swarms, "tasks_dir", return_value=self.task),
              patch.object(swarms, "tasks_pull") as pull,
              patch.object(swarms, "synced_clone", return_value=True),
              patch.object(swarms, "commit_all") as commit,
              patch.object(swarms, "tasks_push") as push):
            self.council("status")
            pull.assert_called_once()
            push.assert_not_called()
            self.dispatch("proof")
            self.assertEqual(pull.call_count, 2)
            commit.assert_called_once()
            push.assert_called_once_with(self.task)
            self.assertIn("proof", record.read_text())
            self.dispatch("proof", fail="pending")
            push.assert_called_once()
            for action in ("approve", "check", "post"):
                pull.reset_mock()
                self.cli("publish", action, self.task, fail="publish.json")
                pull.assert_called_once()

    def test_private_folder_skips_tasks_sync(self):
        with patch.object(swarms, "tasks_pull") as pull, patch.object(swarms, "tasks_write") as write:
            self.council("status")
            self.dispatch("proof")
            pull.assert_not_called()
            write.assert_not_called()

    def test_issue_wording_and_adoption(self):
        self.draft.write_text("[BUG][X][Fails]\nBroken\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code) (Claude Opus 5.5)\n", encoding="utf-8")
        self.approve()
        self.cli("open-issue", self.draft, fail="approval")
        self.decision("issue")
        self.draft.write_text(self.draft.read_text(encoding="utf-8").replace("Broken", "Fails"), encoding="utf-8")
        self.council("check")
        self.cli("open-issue", self.draft, fail="approval")
        self.gh.assert_not_called()
        self.decision("issue")
        issue = dict(title="[BUG][X][Fails]", body="Different", url="https://github.com/kyegomez/swarms/issues/9")
        self.gh.return_value = [issue]
        with (patch.object(swarms, "tasks_dir", return_value=self.task),
              patch.object(swarms, "tasks_pull") as pull,
              patch.object(swarms, "synced_clone", return_value=True),
              patch.object(swarms, "commit_all") as commit,
              patch.object(swarms, "tasks_push") as push):
            self.cli("open-issue", self.draft, fail="body")
            push.assert_not_called()
            pull.reset_mock()
            issue["body"] = self.draft.read_text(encoding="utf-8").partition("\n")[2]
            self.assertIn("EXISTS", self.cli("open-issue", self.draft))
            pull.assert_called_once()
            commit.assert_called_once()
            push.assert_called_once_with(self.task)
        self.spec.write_text("Issue: #9\nFix lookup")
        self.council("check", "--push")
        self.cli("open-issue", self.draft, fail="new issue")
        self.assertTrue(all(call.args[1] == "list" for call in self.gh.call_args_list))

    def test_pr_thread_legacy_requires_open_owned_pr_and_empty_record(self):
        sdk = self.task / "sdk"
        sdk.mkdir()
        (sdk / "agent_armor_verdict.py").touch()
        self.gh.return_value = dict(state="OPEN", author={"login": "Kpeguero16"})
        self.council("legacy", 11, fail="already")
        (self.task / "item.json").unlink()
        for state, login in (("CLOSED", "Kpeguero16"), ("OPEN", "another")):
            self.gh.return_value = dict(state=state, author={"login": login})
            self.council("legacy", 11, fail="my open PR")
        self.gh.return_value = dict(state="OPEN", author={"login": "Kpeguero16"})
        self.council("legacy", 11)
        self.init(issue="8")
        self.council("check", fail="proof")

    def test_existing_and_security_do_not_open_issues(self):
        for mode in ("security", "4"):
            (self.task / "item.json").unlink()
            self.init(issue=mode)
            self.cli("open-issue", self.draft, fail="new issue")
        self.gh.assert_not_called()

    def test_ask_me_and_model_conflict(self):
        (self.task / "item.json").unlink()
        self.init("--ask-me", owner="GPT Sol")
        self.dispatch("proof", fail="model")
        self.decision("escalation", fail="proof")
        self.save(self.dispatch("proof", model="hydrogen"))
        for seat in list(SEATS)[1:]:
            self.save(self.dispatch(seat))
        self.council("check", fail="escalation")
        self.decision("escalation")
        self.council("check")
        self.council("check", "--push", fail="issue")
        self.spec.write_text("revise")
        for seat in SEATS:
            self.save(self.dispatch(seat, 2, "hydrogen" if seat == "proof" else None))
        self.council("check", fail="escalation")

    def test_edit_during_dispatch_and_retry(self):
        header = self.dispatch("proof")
        self.spec.write_text("changed during review")
        self.save(header)
        self.council("check", fail="proof")
        self.dispatch("kye", 2)
        self.dispatch("kye", 2, model="sonnet", fail="retry")
        self.council("retry", "kye", "opus")
        header = self.council("retry", "kye", "sonnet")
        self.save(header)
        self.council("check", fail="proof")

    def test_khalil_can_name_a_substitute_model(self):
        self.approve(minimalist="CHANGES\nshould x.py:1 smaller change")
        self.dispatch("minimalist", 2)
        self.council("retry", "minimalist", "opus", fail="ask Khalil")
        self.council("retry", "minimalist", "opus", "--answer", " ", fail="ask Khalil")
        self.council("retry", "minimalist", "astra", "--answer", "Use astra", fail="invalid model")
        self.save(self.council("retry", "minimalist", "opus", "--answer", "Use opus for that seat"))
        self.assertIn("minimalist APPROVE (opus on Khalil's word, round 2)", self.council("check"))
        self.assertEqual(swarms.council.load(self.task)["runs"][-1]["substitute"], "Use opus for that seat")
        for owner, model in (("Claude Haiku 4.5", "haiku"), ("opus5", "opus"), ("opus", "claudeopus"), ("sol", "gpt")):
            with self.subTest(owner=owner, model=model):
                (self.task / "item.json").unlink()
                self.init(owner=owner)
                self.dispatch("portfolio")
                self.council("retry", "portfolio", model, "--answer", "Use it", fail="invalid model")

    def test_sonnet_stands_in_when_neither_of_a_seats_models_can_run(self):
        for seat, first, second in (("proof", "sol", "hydrogen"), ("minimalist", "hydrogen", "sol")):
            self.dispatch(seat)
            self.council("retry", seat, second, fail=f"{first} next")
            self.council("retry", seat, first)
            self.council("retry", seat, "sonnet", fail=f"{second} next")
            self.council("retry", seat, second)
            self.save(self.council("retry", seat, "sonnet"))
        # A limit skips the second try, but not the fallback.
        self.dispatch("kye")
        self.council("retry", "kye", "sonnet", "--unavailable", " ", fail="opus next")
        self.save(self.council("retry", "kye", "sonnet", "--unavailable", "usage limit"))
        self.save(self.dispatch("portfolio"))
        line = self.council("check")
        for seat in ("proof APPROVE (sonnet standing in, round 1)", "kye APPROVE (sonnet, round 1)",
                     "minimalist APPROVE (sonnet standing in, round 1)"):
            self.assertIn(seat, line)
        runs = swarms.council.load(self.task)["runs"]
        self.assertEqual([r["unavailable"] for r in runs if "unavailable" in r], ["usage limit"])

    def test_a_seat_with_no_model_left_asks_khalil(self):
        for owner, seat, models in (("sonnet", "proof", ("sol", "hydrogen")), ("sol", "proof", ("hydrogen", "sonnet")),
                                    ("opus", "kye", ("sonnet",))):
            with self.subTest(owner=owner, seat=seat):
                (self.task / "item.json").unlink()
                self.init(owner=owner)
                self.dispatch(seat, model=models[0])
                for model in models[1:]:
                    self.council("retry", seat, model, "--unavailable", "not signed in")
                self.council("retry", seat, owner, "--unavailable", "not signed in", fail="no model left")

    def test_a_split_cannot_skip_an_open_seat_in_the_last_round(self):
        objection = "CHANGES\nshould x.py:1 smaller change"
        self.approve(kye=objection, proof=objection)
        for seat in ("kye", "proof"):
            self.save(self.dispatch(seat, 2), objection)
        self.save(self.dispatch("proof", 3), objection)
        self.decision("split", fail="split")
        self.save(self.dispatch("kye", 3))
        self.decision("split", "drop")
        self.council("check", fail="drop")

    def test_after_three_rounds_a_new_escalation_starts_fresh(self):
        for n in (1, 2, 3):
            self.spec.write_text(str(n))
            self.approve(n)
        self.council("update", "--trigger", "size")
        self.spec.write_text("larger change")
        self.approve()
        self.council("check", fail="escalation")

    def test_a_security_pr_passes_with_an_exemption_or_an_issue_that_was_already_public(self):
        body = self.task / "pr_body.md"
        pr = dict(id="framework", repo="kyegomez/swarms", title="pr_title.txt", body="pr_body.md", relabel_body=None)
        t = swarms.TARGETS["framework"]
        self.gh.return_value = {"state": "open"}
        for issue, security, passes in (("security", True, True), ("security", False, False), ("7", True, True),
                                        ("7", False, True), ("new", True, False)):
            with self.subTest(issue=issue, security=security):
                (self.task / "item.json").unlink()
                self.init(issue=issue)
                self.approve()
                if issue == "new":
                    item = json.loads((self.task / "item.json").read_text())
                    (self.task / "item.json").write_text(json.dumps(dict(item, number=7)))
                m = dict(security=security, prs=[pr])
                if not passes:
                    with self.assertRaisesRegex(SystemExit, "security exemption mismatch"):
                        swarms.publication_item(t, self.task, m)
                    continue
                recorded = swarms.publication_item(t, self.task, m).get("number")
                body.write_text("Closes #8\n")
                fails = [line for line in swarms.issue_checks(t, self.task, m, recorded) if line.startswith("FAIL")]
                self.assertEqual(bool(fails), issue == "7", fails)
                body.write_text("Closes #7\n")
                self.assertFalse([line for line in swarms.issue_checks(t, self.task, m, recorded) if line.startswith("FAIL")])

    def test_a_trigger_a_seat_names_needs_khalil_and_no_new_round(self):
        blocker = "blocker x.py:1 broken"
        self.approve(proof=f"CHANGES\n{blocker}\ntrigger security x.py:9 client sees a new error")
        self.council("check", fail="proof")
        self.decision("escalation", fail="proof")
        self.save(self.dispatch("proof", 2), f"APPROVE\nnote resolved {blocker}")
        self.assertIn("a seat named: security", self.council("status"))
        self.council("check", fail="escalation")
        self.assertIsNone(swarms.council.load(self.task)["approved_at"])
        self.decision("escalation")
        self.council("check")
        # It still counts after the spec changes.
        self.spec.write_text("changed")
        self.approve()
        self.council("check", fail="escalation")

    def test_a_trigger_line_is_not_a_finding(self):
        header = self.dispatch("proof")
        for line in ("trigger", "trigger speed x.py:1", "trigger size over the limit"):
            self.save(header, "APPROVE\n" + line, fail="trigger needs")
        self.save(header, "CHANGES\ntrigger size `git diff --stat`", fail="invalid findings")
        self.save(header, "APPROVE\ntrigger size `git diff --stat`")

    def test_question_must_show_revision(self):
        self.approve()
        q = self.task / "question"
        q.write_text(self.draft.read_text())
        self.council("decide", "issue", "approve", "--question", q, "--answer", "yes", fail="revision")

    def test_requested_revision_drops_a_blocker_or_returns_a_split(self):
        objection = "CHANGES\nshould x.py:1 smaller"
        self.approve(proof=objection)
        for n in (2, 3):
            self.save(self.dispatch("proof", n), objection)
        self.decision("split", "change")
        self.spec.write_text("first request")
        self.approve(4, proof=objection)
        self.council("check", fail="proof")
        self.decision("split", "change")
        self.spec.write_text("second request")
        self.approve(5, kye="CHANGES\nblocker x.py:2 broken")
        self.decision("split", fail="split")
        self.council("check", fail="drop")

    def test_cannot_create_a_verdict_or_cite_an_unsupported_claim(self):
        self.save("no dispatch", fail="dispatch")
        header = self.dispatch("portfolio")
        self.save(header, "CHANGES\nshould duplicate", fail="command")
        self.save(header, "CHANGES", fail="findings")
