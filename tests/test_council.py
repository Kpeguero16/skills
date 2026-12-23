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
        self.gh = self.enterContext(patch.object(swarms, "gh"))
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
        q.write_text(self.council("status") + "\n" + self.draft.read_text())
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

    def test_last_blocker(self):
        for n in (1, 2, 3):
            self.spec.write_text(str(n))
            self.approve(n, proof="CHANGES\nblocker x.py:1 broken" if n == 3 else "APPROVE")
        self.decision("split", fail="split")
        self.save(self.dispatch("proof", "ruling"), "CHANGES\nblocker x.py:1 broken")
        self.council("check", fail="drop")
