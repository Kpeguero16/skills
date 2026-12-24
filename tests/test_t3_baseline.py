import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class Baseline(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "private.txt"

    def cli(self, data="", ok=True):
        script = Path(__file__).resolve().parents[1] / "scripts/t3_baseline.py"
        result = subprocess.run(
            [sys.executable, str(script), str(self.path)],
            input=data, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0 if ok else 2, result.stderr)
        return result.stdout

    def test_resume_private_tally(self):
        self.cli("workflow council v1\nbaseline 2030-01-01\ns\ns\n")
        output = self.cli("item alpha alpha beta\nmiss alpha r1\nmiss alpha r1\na\n")
        self.assertIn("inconclusive", output)
        self.assertNotIn("alpha", output)
        self.assertIn("miss alpha r1", self.path.read_text())

    def test_resume_after_edit_without_final_newline(self):
        self.path.write_text("workflow council v1\nbaseline 2030-01-01\ns 2")
        resumed = self.cli("s\nitem alpha\ndone\n" + "".join(
            f"baseline 2030-01-0{day}\ndone\n" for day in range(2, 6)
        ))
        reloaded = self.cli()
        self.assertEqual(reloaded, resumed)
        self.assertIn("baseline: switches=3 item-days=1", reloaded)

    def period(self, name="baseline", switches=10, events=""):
        month = "01" if name == "baseline" else "02"
        first = f"{name} 2030-{month}-01\ns {switches}\n{events}done\n"
        return first + "".join(
            f"{name} 2030-{month}-{day:02}\nitem x\ndone\n" for day in range(3, 7)
        )

    def test_period_counts_only_complete_days_and_distinct_misses(self):
        data = "workflow council v1\nbaseline 2029-12-31\ns 100\nexclude gap\n"
        data += self.period(events="item x x y\nmiss x r1\nmiss x r2\na\na\n")
        output = self.cli(data.replace("01-03\n", "01-03\nmiss x r1\n"))
        self.assertIn("baseline: switches=10 item-days=6 misses=2 repeats=2", output)
        self.assertIn("rates=5/3,1/3", output)
        self.assertIn("gap=1", output)
        self.assertNotIn("2030", output)

    def test_exact_cutoff_and_continuity(self):
        data = "workflow council v1\n" + self.period(switches=10**18)
        self.cli(data)
        self.cli("trial 2030-02-01\n", ok=False)
        result = self.cli("unchanged council v1\n" + self.period("trial", 7 * 10**17))
        self.assertTrue(result.endswith("pass\n"), result)
        self.path.unlink()
        result = self.cli(data + "unchanged council v1\n" + self.period("trial", 7 * 10**17 + 1))
        self.assertTrue(result.endswith("fail\n"), result)
        self.assertIn("restart", self.cli("rollback\n"))
        self.cli("unchanged council v1\n", ok=False)

    def test_unusable_baseline_blocks_trial(self):
        for data in (self.period(switches=0), self.period().replace("item x\n", "")):
            output = self.cli("workflow council v1\n" + data)
            self.assertIn("inconclusive", output)
            self.cli("unchanged council v1\n", ok=False)
            self.path.unlink()

    def test_zero_trial_items_and_missing_days_cannot_pass(self):
        data = "workflow council v1\n" + self.period() + "unchanged council v1\n"
        trial = self.period("trial", 0).replace("item x\n", "")
        self.assertIn("inconclusive", self.cli(data + trial.removesuffix("done\n")))
        self.assertIn("inconclusive", self.cli("done\n"))

    def test_first_trial_miss_fails_even_with_no_switches(self):
        data = "workflow council v1\n" + self.period() + "unchanged council v1\n"
        self.assertTrue(self.cli(data + self.period("trial", 0, "miss x r1\n")).endswith("fail\n"))

    def test_different_rollout_invalidates_even_if_restored(self):
        self.cli("workflow council v1\n" + self.period())
        self.assertIn("restart", self.cli("unchanged council v2\n"))
        self.cli("unchanged council v1\n", ok=False)

    def test_invalid_day_and_negative_counts_do_not_append(self):
        self.cli("workflow council v1\nbaseline 2030-01-01\n")
        self.cli("s -1\n", ok=False)
        self.cli("done\n")
        self.cli("baseline 2030-01-01\n", ok=False)
        self.assertIn("1/5", self.cli())

    def test_refuses_repository_path(self):
        (self.path.parent / ".git").touch()
        self.cli("workflow council v1\n", ok=False)
        self.assertFalse(self.path.exists())
