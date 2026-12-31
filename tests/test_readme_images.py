"""Unit tests for scripts/readme_images.py. No network."""
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from unittest import mock

from _load import ROOT, script

images = script("readme_images", ROOT / "scripts/readme_images.py")
FRAMEWORK_DOCS = "The-Swarm-Corporation/swarms-framework-docs"


def pr(created, merged=None, repo=images.CODE, state=None):
    return dict(state=state or ("MERGED" if merged else "OPEN"), createdAt=f"{created}:00Z",
                mergedAt=f"{merged}:00Z" if merged else None, repository=dict(nameWithOwner=repo))


PRS = [pr("2026-12-01T10:00", "2026-12-01T12:00"), pr("2026-12-15T10:00", "2026-12-15T14:00"),
       pr("2026-12-15T10:00", "2026-12-16T10:00", FRAMEWORK_DOCS), pr("2026-12-16T10:00"),
       pr("2026-12-16T10:00", state="CLOSED"), pr("2026-12-29T10:00", "2026-12-29T20:00")]


class ReadmeImages(unittest.TestCase):
    def setUp(self):
        self.summary = images.summarize(PRS, 7, date(2026, 12, 31))

    def test_committed_diagrams_match_the_script(self):
        for name, body in images.diagrams().items():
            saved = (ROOT / "docs/images" / name).read_text(encoding="utf-8")
            self.assertEqual(saved, body, f"{name} is stale; run scripts/readme_images.py diagrams")

    def test_totals_add_the_private_count_to_code(self):
        s = self.summary
        self.assertEqual((s["total"], s["code"], s["docs"], s["private"]), (11, 10, 1, 7))
        self.assertEqual(s["median_hours"], 4)
        self.assertEqual(s["states"][images.CODE], {"merged": 3, "open": 1, "closed": 1})

    def test_weeks_keep_an_empty_one_and_leave_out_the_unfinished_one(self):
        self.assertEqual(self.summary["weeks"], [(date(2026, 11, 30), 1, 0), (date(2026, 12, 7), 0, 0),
                                                 (date(2026, 12, 14), 1, 1), (date(2026, 12, 21), 0, 0)])

    def test_charts_are_valid_svg_and_never_ask_for_the_private_repo(self):
        for name, body in images.charts(self.summary).items():
            if name.endswith(".svg"):
                ET.fromstring(body)
        self.assertNotIn("The-Swarm-Corporation/Swarms-API", images.REPOS)

    def test_a_partial_search_draws_nothing(self):
        reply = '{"data":{"search":{"issueCount":2,"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[{}]}}}'
        with mock.patch.object(images.subprocess, "run", return_value=mock.Mock(stdout=reply)):
            with self.assertRaisesRegex(SystemExit, "nothing drawn"):
                images.fetch_prs(date(2026, 10, 31))


if __name__ == "__main__":
    unittest.main()
