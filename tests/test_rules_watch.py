"""The rules watch: upstream guidance since the lock, and approvals that saw it. A fake gh; nothing here calls GitHub."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("swarms_rules_cli", ROOT / "skills/swarms-tools/scripts/swarms.py")
swarms = importlib.util.module_from_spec(spec)
spec.loader.exec_module(swarms)
CODE, DOCS = "kyegomez/swarms", "The-Swarm-Corporation/swarms-framework-docs"
OLD, NEW = "1" * 40, "2" * 40


class FakeUpstream:
    """Answers the gh calls the rules watch makes from {repo: {commit: {path: text}}} and {repo: head}."""

    def __init__(self, files: dict, heads: dict):
        self.files, self.heads, self.calls = files, heads, []

    def __call__(self, *args, json_out=True, **kwargs):
        args = tuple(map(str, args))
        self.calls.append(args)
        path = args[-1]
        repo = "/".join(path.split("/")[1:3])
        if "/commits/" in path:
            return self.heads[repo] + "\n"
        if "/git/trees/" in path:
            sha = path.split("/git/trees/")[1].split("?")[0]
            return {"truncated": False, "tree": [{"path": p, "type": "blob", "sha": hashlib.sha1(t.encode()).hexdigest()}
                                                 for p, t in self.files[repo][sha].items()]}
        if "/contents/" in path:
            name, ref = path.split("/contents/")[1].split("?ref=")
            if name not in self.files[repo][ref]:
                raise swarms.GhError("HTTP 404: Not Found")
            return self.files[repo][ref][name]
        raise AssertionError(f"unexpected gh call {args}")


def upstream(new_agents: str) -> FakeUpstream:
    old = {"AGENTS.md": "# Rules\n\nOpen an issue first.\n", "README.md": "hi\n"}
    new = {"AGENTS.md": new_agents, "README.md": "changed, but not guidance\n"}
    docs = {"CONTRIBUTING.md": "Be kind.\n"}
    return FakeUpstream({CODE: {OLD: old, NEW: new}, DOCS: {OLD: docs}}, {CODE: NEW, DOCS: OLD})


class RulesWatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lock = Path(self.tmp.name, "rules.lock")
        self.lock.write_text(json.dumps({"framework": {CODE: OLD, DOCS: OLD}}), encoding="utf-8")
        self.saved = swarms.gh
        self.addCleanup(setattr, swarms, "gh", self.saved)
        self.addCleanup(self.tmp.cleanup)

    def rules(self, fake, *flags):
        swarms.gh = fake
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = swarms.main(["rules", "--target", "framework", "--lock", str(self.lock), *flags])
        return code, out.getvalue()

    def test_prints_the_guidance_diff_since_the_lock_and_nothing_else(self):
        code, out = self.rules(upstream("# Rules\n\nOpen an issue first.\nLabels: list every label.\n"))
        self.assertEqual(code, 0, out)
        self.assertIn(f"rules framework {CODE}: lock {OLD[:12]} -> master {NEW}, 1 guidance file changed", out)
        self.assertIn("+Labels: list every label.", out)
        self.assertIn(f"rules framework {DOCS}: lock {OLD[:12]} -> main {OLD}, no change", out)
        self.assertNotIn("README", out)


    def test_check_fails_when_guidance_changed_after_the_approval(self):
        task = Path(self.tmp.name, "task")
        task.mkdir()
        (task / "t.txt").write_text("[FIX][a][b]\n", encoding="utf-8")
        (task / "b.md").write_text("Labels: bug, ai-generated\n\nCloses #1.\n\n🤖 Generated with Claude Code\n", encoding="utf-8")
        (task / "publish.json").write_text(json.dumps({"target": "framework", "prs": [
            {"id": "framework", "repo": CODE, "head": "Kpeguero16:fix", "sha": "a" * 40, "title": "t.txt", "body": "b.md"}]}))
        fake = upstream("# Rules\n\nLabels: list every label.\n")
        texts = (task / "t.txt").read_text(encoding="utf-8") + (task / "b.md").read_text(encoding="utf-8")
        question = Path(self.tmp.name, "q.md")

        def approve(text):
            question.write_text(text, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                swarms.main(["publish", "approve", str(task), "--question", str(question), "--answer", "Approve"])

        with self.assertRaises(SystemExit) as stop:  # the question didn't show the rules diff
            approve(texts)
        self.assertIn("swarms.py rules --target framework", str(stop.exception))
        approve(texts + self.rules(fake)[1])

        def checks():
            def answer(*args, **kwargs):
                try:
                    return fake(*args, **kwargs)
                except (AssertionError, KeyError):
                    raise swarms.GhError("offline")
            swarms.gh = answer
            return [line for line in swarms.publish_checks(task, swarms.load_manifest(task), None) if "guidance" in line]

        self.assertEqual(checks(), [f"PASS {CODE} guidance unchanged since the approval",
                                    f"PASS {DOCS} guidance unchanged since the approval"])
        fake.files[CODE]["3" * 40] = {"AGENTS.md": "# Rules\n\nLabels: none.\n"}
        fake.heads[CODE] = "3" * 40
        self.assertIn(f"FAIL {CODE} changed its guidance (AGENTS.md) after Khalil approved the text; run `swarms.py rules --target "
                      "framework`, ask the text gate question again with its output, and approve again", checks())


if __name__ == "__main__":
    unittest.main()
