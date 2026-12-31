"""The Text gate record through its own interface: a temp task folder, and no GitHub."""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path

from _load import swarms

text_gate = swarms.text_gate
FW = swarms.TARGETS["framework"]
RULES = {FW.code.repo: "d" * 40, FW.docs.repo: "e" * 40}


class TextGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.task = Path(tmp.name) / "task"
        self.files = {"pr_title.txt": "[FIX][lookup][Return the match]\n", "pr_body.md": "Closes #1.\n\nIt fails.\n",
                      "docs_title.txt": "[DOCS][lookup][Describe it]\n", "docs_body.md": "Tracks the fix.\n"}
        self.manifest = {"target": "framework", "prs": [
            {"id": "framework", "repo": FW.code.repo, "head": "Kpeguero16:fix/lookup", "sha": "a" * 40,
             "title": "pr_title.txt", "body": "pr_body.md"},
            {"id": "docs", "repo": FW.docs.repo, "head": "Kpeguero16:docs/lookup", "sha": "b" * 40,
             "title": "docs_title.txt", "body": "docs_body.md"}]}
        text_gate.create(self.task, self.manifest)
        for name, text in self.files.items():
            (self.task / name).write_text(text, encoding="utf-8")
        self.question = "\n\n".join(self.files.values())

    def load(self):
        return text_gate.load(self.task, FW)

    def refused(self, ask, *args):
        with self.assertRaises(SystemExit) as stop:
            ask(*args)
        self.assertTrue(str(stop.exception).startswith("FAIL "), stop.exception)
        return str(stop.exception)

    def approve(self, question=None, answer="Approve and post now", seen=RULES):
        return text_gate.approve(self.task, FW, self.question if question is None else question, answer, seen)

    def test_the_manifest_loads_with_its_defaults(self):
        code, docs = text_gate.prs(self.load())
        self.assertEqual((code["base"], code["label"], code["labels"], code["drift"]), ("master", True, [], "fail"))
        self.assertFalse(docs["label"])

    def test_the_manifest_says_whether_the_item_is_a_security_fix(self):
        self.assertFalse(text_gate.security(self.load()))  # a manifest from before the flag says nothing
        (self.task / "publish.json").write_text(json.dumps({**self.manifest, "security": True}), encoding="utf-8")
        self.assertTrue(text_gate.security(self.load()))
        self.assertEqual(text_gate.target_name(self.task), "framework")
        self.assertEqual(text_gate.destinations(self.load())[0],
                         {"id": "framework", "repo": FW.code.repo, "head": "Kpeguero16:fix/lookup", "base": "master"})
        self.assertEqual(text_gate.approved_files(self.load()),
                         ["publish.json", "pr_title.txt", "pr_body.md", "docs_title.txt", "docs_body.md"])
        self.manifest["prs"][0]["relabel_body"] = "pr_body_relabel.md"
        self.assertEqual(text_gate.texts(self.manifest["prs"][0]), ["pr_title.txt", "pr_body.md", "pr_body_relabel.md"])

    def test_a_manifest_that_cannot_post_is_refused(self):
        self.assertIn("exists already", self.refused(text_gate.create, self.task, self.manifest))
        code, docs = self.manifest["prs"]
        for prs, word in (([], "at least one PR"), ([code, dict(docs, id="framework")], "unique ids"),
                          ([dict(code, head="fix/lookup")], "owner:branch"), ([dict(code, sha="")], "missing 'sha'")):
            (self.task / "publish.json").write_text(json.dumps({"prs": prs}), encoding="utf-8")
            self.assertIn(word, self.refused(self.load))
            self.assertIsNone(text_gate.target_name(self.task))  # a manifest from before it recorded one
        (self.task / "publish.json").unlink()
        self.assertFalse(text_gate.exists(self.task))
        for ask in (self.load, lambda: text_gate.target_name(self.task)):
            self.assertIn("no publish.json", self.refused(ask))

    def test_only_khalils_answer_to_the_whole_text_approves(self):
        m = self.load()
        self.assertEqual((text_gate.answered(m), text_gate.upstream(m), text_gate.approved_at(self.task)), (False, None, None))
        self.assertIn("missing", self.refused(text_gate.changes, self.task, m))
        self.assertIn("docs_body.md", self.refused(self.approve, self.question.replace("Tracks the fix.", "")))
        for answer in (None, "", " \n"):
            self.assertIn("--answer", self.refused(self.approve, None, answer))
        self.assertIn(f"rules --target framework` for {FW.docs.repo}", self.refused(self.approve, None, "Yes", {FW.code.repo: "d" * 40}))
        (self.task / "docs_body.md").unlink()
        self.assertIn("missing docs_body.md", self.refused(self.approve))
        self.assertFalse((self.task / "approved.sha256").exists() or (self.task / "text-gate.md").exists())
        (self.task / "docs_body.md").write_text(self.files["docs_body.md"], encoding="utf-8")
        # The question may wrap the text differently. The answer is kept word for word, on one line.
        lines = self.approve(self.question.replace(" ", "\n"), " Approve and\npost now ")
        m = self.load()
        self.assertEqual([line.split("  ")[1] for line in lines], text_gate.approved_files(m))
        self.assertEqual(text_gate.approved_files(m)[-1], "text-gate.md")
        self.assertEqual((self.task / "approved.sha256").read_text(encoding="utf-8"), "\n".join(lines) + "\n")
        self.assertEqual((text_gate.answered(m), text_gate.upstream(m), text_gate.changes(self.task, m)), (True, RULES, []))
        self.assertEqual(json.loads((self.task / "publish.json").read_text())["approval"]["answer"], "Approve and post now")
        self.assertLess(abs(text_gate.approved_at(self.task).timestamp() - time.time()), 60)
        (self.task / "text-gate.md").write_text("Sol: APPROVE", encoding="utf-8")
        self.assertEqual(text_gate.changes(self.task, m), ["text-gate.md"])

    def test_a_claim_that_the_change_is_internal_must_be_in_the_question(self):
        api = swarms.TARGETS["api"]  # its docs are linked to the code, so the claim rests on Khalil's reading
        code = dict(self.manifest["prs"][0], repo=api.code.repo, public_api=False)
        (self.task / "publish.json").write_text(json.dumps({"target": "api", "prs": [code]}), encoding="utf-8")
        question = self.files["pr_title.txt"] + self.files["pr_body.md"]
        seen = {side.repo: "d" * 40 for side in api.repos}
        with self.assertRaises(SystemExit) as stop:
            text_gate.approve(self.task, api, question, "Yes", seen)
        self.assertIn("the claim public_api: false for [framework]", str(stop.exception))
        text_gate.approve(self.task, api, question + "\npublic_api: false", "Yes", seen)
        self.approve(question)  # the framework's docs aren't linked, so the same manifest needs no such line there

    def test_records_from_before_the_answer_was_kept_still_load(self):
        self.manifest["approved_by"] = "khalil"  # approved before the gate question was recorded
        (self.task / "publish.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        files = text_gate.approved_files(self.load())
        (self.task / "approved.sha256").write_text("".join(f"{text_gate.sha256(self.task / f)}  {f}\n" for f in files), encoding="utf-8")
        m = self.load()
        self.assertEqual((text_gate.changes(self.task, m), text_gate.answered(m), text_gate.upstream(m)), ([], False, None))
        self.manifest["approval"] = {"question": "text-gate.md", "answer": "Yes"}  # and before the rules watch
        (self.task / "publish.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        m = self.load()
        self.assertEqual((text_gate.answered(m), text_gate.upstream(m)), (True, {}))
        self.assertEqual(text_gate.changes(self.task, m), ["publish.json", "text-gate.md"])
        self.approve()
        self.assertNotIn("approved_by", json.loads((self.task / "publish.json").read_text()))
        self.assertEqual(text_gate.changes(self.task, self.load()), [])

    def test_an_approval_survives_other_line_endings_but_not_an_edit(self):
        self.approve()
        files = text_gate.approved_files(self.load())
        lf = {f: (self.task / f).read_bytes().replace(b"\r\n", b"\n") for f in files}
        ends = {"LF": lf, "CRLF": {f: raw.replace(b"\n", b"\r\n") for f, raw in lf.items()}}
        changed = lambda: text_gate.changes(self.task, self.load())
        written = (self.task / "approved.sha256").read_text(encoding="utf-8")
        approvals = {"new": written}  # and the raw-byte hashes each machine saved before
        for name, side in ends.items():
            approvals[name] = "".join(f"{hashlib.sha256(raw).hexdigest()}  {f}\n" for f, raw in side.items())
        for saved, hashes in approvals.items():
            (self.task / "approved.sha256").write_text(hashes, encoding="utf-8")
            for here, side in ends.items():
                with self.subTest(saved=saved, here=here):
                    for f, raw in side.items():
                        (self.task / f).write_bytes(raw)
                    self.assertEqual(changed(), [])
                    for edit in (b" ", b"\n", b"\r\n"):  # a trailing space or an added blank line is a real edit
                        (self.task / "pr_body.md").write_bytes(side["pr_body.md"] + edit)
                        self.assertEqual(changed(), ["pr_body.md"])
        mixed = b"One.\r\nTwo.\n"  # a raw-byte approval of a file with both endings still holds where it was made
        (self.task / "pr_body.md").write_bytes(mixed)
        (self.task / "approved.sha256").write_text(
            approvals["LF"].replace(hashlib.sha256(lf["pr_body.md"]).hexdigest(), hashlib.sha256(mixed).hexdigest()),
            encoding="utf-8")
        self.assertEqual(changed(), [])
        (self.task / "pr_body.md").unlink()
        self.assertEqual(changed(), ["pr_body.md"])
