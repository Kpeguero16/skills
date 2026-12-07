"""The Target module: each Target's facts, and which Target a repo or a code tree belongs to."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from _load import ROOT, swarms, target

DEMO = target.load(ROOT / "tests/fixtures/profiles")["demo"]


class RepoIdentity(unittest.TestCase):
    def test_every_spelling_of_a_repo_names_it_once(self):
        spellings = {
            "https://github.com/kyegomez/swarms": "kyegomez/swarms",
            "https://github.com/kyegomez/swarms.git": "kyegomez/swarms",
            "https://github.com/kyegomez/swarms/": "kyegomez/swarms",
            "https://github.com/kyegomez/swarms/pull/3124": "kyegomez/swarms",
            "https://github.com/kyegomez/swarms/pull/3124/files": "kyegomez/swarms",
            "github.com/kyegomez/swarms/issues/9": "kyegomez/swarms",
            "git@github.com:The-Swarm-Corporation/Swarms-API.git": "the-swarm-corporation/swarms-api",
            "ssh://git@github.com/The-Swarm-Corporation/Swarms-API": "the-swarm-corporation/swarms-api",
            "KYEGOMEZ/SWARMS": "kyegomez/swarms",
            "kyegomez/swarms.git": "kyegomez/swarms",
            r"C:\x\Kpeguero16\swarms-tasks.git": "kpeguero16/swarms-tasks",
            "C:/x/Kpeguero16/swarms-tasks.git": "kpeguero16/swarms-tasks",
            "/c/x/Kpeguero16/swarms-tasks.git": "kpeguero16/swarms-tasks",
            "/tmp/base/Kpeguero16/swarms-tasks.git": "kpeguero16/swarms-tasks",
            "file:///tmp/base/Kpeguero16/swarms-tasks.git": "kpeguero16/swarms-tasks",
            "https://github.com/kyegomez/swarms-foo": "kyegomez/swarms-foo",
            "https://github.com/x/kyegomez-swarms": "x/kyegomez-swarms",
            "https://github.com/kyegomez/swarms#readme": "kyegomez/swarms",
            "https://github.com/kyegomez/swarms?tab=readme-ov-file": "kyegomez/swarms",
            "ssh://git@ssh.github.com:443/kyegomez/swarms.git": "kyegomez/swarms",
            "kyegomez/swarms/pull/5": "kyegomez/swarms",
            "../base/Kpeguero16/swarms-tasks.git": "kpeguero16/swarms-tasks",
        }
        for spelling, want in spellings.items():
            with self.subTest(spelling):
                self.assertEqual(target.repo_of(spelling), want)

    def test_what_names_no_repo_gives_nothing(self):
        for spelling in ("", "swarms", "origin", "https://github.com/kyegomez", "C:\\swarms",
                         "https://gitlab.com/kyegomez/swarms", "git@gitlab.com:kyegomez/swarms.git"):
            with self.subTest(spelling):
                self.assertEqual(target.repo_of(spelling), "")


def tree(path: Path, remote: str = "", marker: str = "") -> Path:
    """A git repo with one remote and the file a Profile's marker names, each only when given."""
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    if remote:
        subprocess.run(["git", "-C", str(path), "remote", "add", "upstream", remote], check=True)
    if marker:
        (path / marker).parent.mkdir(parents=True, exist_ok=True)
        (path / marker).write_text("", encoding="utf-8")
    return path


class CodeTrees(unittest.TestCase):
    def setUp(self):
        self.targets = target.load()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def of(self, path: Path) -> tuple[str, str]:
        found, side = self.targets.of_tree(path)
        return (found.name, "code" if side is found.code else "docs") if found else ("", "")

    def test_a_remote_names_the_target_and_the_side(self):
        code = tree(self.tmp / "a", "git@github.com:The-Swarm-Corporation/Swarms-API.git")
        docs = tree(self.tmp / "b", "https://github.com/The-Swarm-Corporation/swarms-framework-docs/")
        (code / "api").mkdir()
        self.assertEqual(self.of(code / "api"), ("api", "code"))
        self.assertEqual(self.of(docs), ("framework", "docs"))

    def test_the_marker_file_names_a_code_tree_without_a_target_remote(self):
        self.assertEqual(self.of(tree(self.tmp / "a", "https://github.com/x/copy", "swarms/structs/__init__.py")),
                         ("framework", "code"))
        self.assertEqual(self.of(tree(self.tmp / "b", marker="api/deductions_utils.py")), ("api", "code"))

    def test_a_remote_wins_over_another_targets_marker(self):
        mixed = tree(self.tmp / "a", "https://github.com/kyegomez/swarms", "api/deductions_utils.py")
        self.assertEqual(self.of(mixed), ("framework", "code"))

    def test_other_trees_belong_to_no_target(self):
        self.assertEqual(self.of(tree(self.tmp / "a", "https://github.com/kyegomez/swarms-foo")), ("", ""))
        self.assertEqual(self.of(self.tmp), ("", ""))  # not a git repo


class FixtureTarget(unittest.TestCase):
    """swarms.py follows the Target it's handed, here one built from tests/fixtures/profiles/demo.json."""

    def test_the_test_budget_reads_the_targets_folders_and_floor(self):
        self.assertEqual(swarms.budget_for(DEMO, [("src/a.py", 3), ("spec/t.py", 4), ("swarms/x.py", 9)]), (3, 4, 5))

    def test_the_labels_line_uses_the_targets_types_areas_and_ai_label(self):
        self.assertEqual(swarms.labels_line(DEMO, "[FEAT][X][Y]", ["src/core/a.py"]),
                         "Labels: enhancement, core, made-by-ai")

    def test_the_disclosure_rule_is_the_targets(self):
        self.assertEqual(swarms.disclosure_problem(DEMO, "Made with Claude Code (Claude Opus 5.5, claude-opus-5-5)"), "")
        self.assertIn("no model ID", swarms.disclosure_problem(DEMO, "Made with Claude Code"))
        self.assertIn("'Made with'", swarms.disclosure_problem(DEMO, "🤖 Generated with Claude Code"))

    def test_the_issue_link_sits_in_the_targets_first_lines(self):
        self.assertIsNotNone(swarms.issue_ref(DEMO, "Labels: x\nFixes #4\n"))
        self.assertIsNone(swarms.issue_ref(DEMO, "Labels: x\n\nWhy\nFixes #4\n"))
        self.assertIsNone(swarms.issue_ref(DEMO, "Closes #4\n"))


class Profiles(unittest.TestCase):
    def test_each_profile_becomes_a_target(self):
        targets = target.load()
        self.assertEqual(list(targets), ["api", "framework"])
        api = targets["api"]
        self.assertEqual((api.code.repo, api.code.source, api.docs.base), ("The-Swarm-Corporation/Swarms-API", "api", "main"))
        self.assertEqual(api.title_types["IMPROVEMENT"], ["enhancement", "performance"])
        self.assertEqual(targets["framework"].title_types["FIX"], ["bug"])  # one label becomes a list of one
        self.assertIn("Bounty guard", targets["framework"].docs.noise_checks)

    def test_a_repo_belongs_to_the_target_that_names_it(self):
        targets = target.load()
        found, side = targets.owning("https://github.com/The-Swarm-Corporation/swarms-framework-docs/pull/358")
        self.assertEqual((found.name, side), ("framework", found.docs))
        found, side = targets.owning("the-swarm-corporation/SWARMS-API")
        self.assertEqual((found.name, side), ("api", found.code))
        self.assertEqual(targets.owning("kyegomez/swarms-foo"), (None, None))

    def test_a_broken_profile_fails_with_its_file_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "bad.json").write_text("{", encoding="utf-8")
            with self.assertRaises(target.ProfileError) as e:
                target.load(Path(tmp))
            self.assertIn("bad.json", str(e.exception))
            with self.assertRaises(target.ProfileError) as e:
                target.load(Path(tmp, "missing"))
            self.assertIn("swarms/profiles", str(e.exception))


if __name__ == "__main__":
    unittest.main()
