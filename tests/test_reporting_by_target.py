"""swarms-prs, swarms-standup and swarms-retro cover every target. Offline: gh is faked."""
from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from _load import swarms
from _repos import MainClone, git

SWARMS, DOCS = "kyegomez/swarms", "The-Swarm-Corporation/swarms-framework-docs"
API, API_DOCS = "The-Swarm-Corporation/Swarms-API", "The-Swarm-Corporation/swarms-api-docs"
# A full day: 6 framework PRs with their docs PRs and 4 API PRs, with long WARP titles.
DAY = {SWARMS: 6, DOCS: 6, API: 4}


def fake_search(*args, **kwargs):
    repo = args[args.index("--repo") + 1]
    return [{"number": 4100 + i, "createdAt": f"2026-12-07T1{i}:00:00Z", "state": "OPEN",
             "url": f"https://github.com/{repo}/pull/{4100 + i}",
             "title": f"[FIX][ConcurrentWorkflow.run_with_dashboard][Keep each agent's output when one of them raises {i}]"}
            for i in range(DAY.get(repo, 0))]


class DiscordList(unittest.TestCase):
    def test_each_target_gets_its_own_channel_block_split_under_the_limit_with_the_mix_on_the_count_line(self):
        out, err = io.StringIO(), io.StringIO()
        # 8 framework PRs and their docs PRs are too many for one message, so the framework channel splits.
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(DAY, {SWARMS: 8, DOCS: 8}), \
                mock.patch.object(swarms, "gh", fake_search), redirect_stdout(out), redirect_stderr(err):
            swarms.main(["discord", "--date", "2026-12-07", "--out", str(Path(tmp) / "list.md"), "--target", "framework"])
            read = {f.name: f.read_text(encoding="utf-8").rstrip("\n") for f in Path(tmp).iterdir()}
        self.assertEqual(sorted(read), ["list-api.md", "list-framework-2.md", "list-framework.md"])
        self.assertTrue(all(len(m) < 2000 for m in read.values()), {n: len(m) for n, m in read.items()})
        framework = read["list-framework.md"] + "\n" + read["list-framework-2.md"]
        self.assertEqual(sum(framework.count(f"/pull/{n}>") for n in range(4100, 4108)), 16)
        heads = [line for line in framework.splitlines() if line.startswith("**")]
        self.assertEqual(list(dict.fromkeys(heads)), ["**Swarms**", "**Swarms docs**"])
        self.assertTrue(read["list-framework-2.md"].startswith("**"))  # it repeats its section's heading
        self.assertTrue(read["list-api.md"].startswith("**Swarms API**\n"))
        self.assertNotIn("Swarms docs", read["list-api.md"])
        self.assertEqual(read["list-api.md"].count("/pull/"), 4)
        printed = out.getvalue()
        self.assertLess(printed.index("===== Framework channel"), printed.index("===== API channel"))
        self.assertIn("Framework channel: 2 messages, ", err.getvalue())
        self.assertIn("Swarms: 8, Swarms docs: 8, Swarms API: 4. Day's mix: api 4 (33%), framework 8 (67%)",
                      err.getvalue())
        self.assertEqual(swarms.report_repos(), [SWARMS, DOCS, API, API_DOCS])  # the API's docs PRs come with its PRs

    def test_api_docs_prs_go_in_the_api_channel(self):
        out = io.StringIO()
        with mock.patch.dict(DAY, {SWARMS: 0, DOCS: 0, API: 1, API_DOCS: 1}), \
                mock.patch.object(swarms, "gh", fake_search), redirect_stdout(out), redirect_stderr(io.StringIO()):
            swarms.main(["discord", "--date", "2026-12-07", "--target", "framework"])
        self.assertNotIn("Framework channel", out.getvalue())
        api = out.getvalue().split("===== API channel: Swarms API and Swarms API docs =====\n")[1]
        self.assertEqual([line for line in api.splitlines() if line.startswith("**")],
                         ["**Swarms API**", "**Swarms API docs**"])

    def test_security_prs_go_only_in_a_management_channel_block(self):
        def search(*args, **kwargs):
            prs = fake_search(*args)
            if prs and SWARMS in args:  # a framework PR a reviewer labeled security
                prs[0]["labels"] = [{"name": "security"}]
            if prs and API in args:
                prs[1]["title"] = "[SECURITY][welcome.yml][Grant only the write scopes the workflow uses]"
            return prs

        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(DAY, {SWARMS: 2, DOCS: 2, API: 3}), \
                mock.patch.object(swarms, "gh", search), redirect_stdout(out), redirect_stderr(err):
            swarms.main(["discord", "--date", "2026-12-07", "--out", str(Path(tmp) / "list.md"), "--target", "framework"])
            read = {f.name: f.read_text(encoding="utf-8").rstrip("\n") for f in Path(tmp).iterdir()}
        self.assertEqual(sorted(read), ["list-api.md", "list-framework.md", "list-management.md"])
        self.assertEqual(read["list-management.md"],
                         f"**Swarms**\n- [FIX][ConcurrentWorkflow.run\\_with\\_dashboard][Keep each agent's output when "
                         f"one of them raises 0] - <https://github.com/{SWARMS}/pull/4100>\n\n**Swarms API**\n"
                         f"- [SECURITY][welcome.yml][Grant only the write scopes the workflow uses] - "
                         f"<https://github.com/{API}/pull/4101>")
        self.assertNotIn(f"{SWARMS}/pull/4100>", read["list-framework.md"])
        self.assertEqual(read["list-framework.md"].count("/pull/"), 3)
        self.assertNotIn("SECURITY", read["list-api.md"])
        self.assertEqual(read["list-api.md"].count("/pull/"), 2)
        printed = out.getvalue()
        self.assertLess(printed.index("===== API channel"), printed.index("===== Management channel: security PRs ="))
        self.assertIn("Management channel: ", err.getvalue())
        self.assertIn("Swarms: 2, Swarms docs: 2, Swarms API: 3. Day's mix: api 3 (60%), framework 2 (40%)",
                      err.getvalue())

    def test_a_rerun_at_the_same_out_drops_the_earlier_runs_channel_files(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            out = str(Path(tmp) / "list[dec].md")  # brackets, which a glob would read as a character class
            with mock.patch.dict(DAY, {SWARMS: 8, DOCS: 8}), mock.patch.object(swarms, "gh", fake_search):
                swarms.main(["discord", "--date", "2026-12-07", "--out", out, "--target", "framework"])
            (Path(tmp) / "notes.md").write_text("mine", encoding="utf-8")
            (Path(tmp) / "list[dec]-management.md").write_text("an earlier day's security PR", encoding="utf-8")
            with mock.patch.dict(DAY, {SWARMS: 1, DOCS: 0, API: 0}), mock.patch.object(swarms, "gh", fake_search):
                swarms.main(["discord", "--date", "2026-12-08", "--out", out, "--target", "framework"])
            self.assertEqual(sorted(f.name for f in Path(tmp).iterdir()), ["list[dec]-framework.md", "notes.md"])

    def test_a_line_longer_than_the_limit_is_flagged(self):
        long = lambda *args, **kwargs: [{**p, "title": "x" * 2100} for p in fake_search(*args)][:1]
        err = io.StringIO()
        with mock.patch.object(swarms, "gh", long), redirect_stdout(io.StringIO()), redirect_stderr(err):
            swarms.main(["discord", "--date", "2026-12-07", "--target", "framework"])
        self.assertIn("OVER THE LIMIT", err.getvalue())


class Standup(unittest.TestCase):
    def test_the_run_folder_gets_api_prs_but_no_docs_prs_and_checks_each_out_from_its_own_clone_and_base(self):
        def fake_gh(*args, **kwargs):
            if args[:2] == ("pr", "view"):
                c = clones[SWARMS if SWARMS in args else API]
                return {"baseRefName": c.base, "headRefOid": heads[c]}
            return fake_search(*args)[:1]

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            clones = {SWARMS: MainClone(run.parent, SWARMS, "master"), API: MainClone(run.parent, API, "main")}
            bases = {c: git(c.up, "rev-parse", c.base) for c in clones.values()}
            heads = {c: c.pr(4100) for c in clones.values()}
            with mock.patch.object(swarms, "gh", fake_gh), redirect_stdout(io.StringIO()), \
                    mock.patch.dict("os.environ", {"SWARMS_REPO": str(clones[SWARMS].path),
                                                   "SWARMS_API_REPO": str(clones[API].path)}):
                swarms.main(["prs-today", "--out", str(run), "--date", "2026-12-07", "--target", "framework"])
                made = sorted(p.name for p in run.iterdir())
                swarms.main(["checkout", "--run", str(run), "--target", "framework"])
            trees = {c: [git(run / f"{kind}-{short}-4100", "rev-parse", "HEAD") for kind in ("wt", "base")]
                     for c, short in ((clones[SWARMS], "swarms"), (clones[API], "swarms-api"))}
        self.assertEqual(made, ["swarms-4100.json", "swarms-api-4100.json"])
        self.assertEqual(trees, {c: [heads[c], bases[c]] for c in clones.values()})


class Retro(unittest.TestCase):
    def test_stats_give_merge_rate_and_hours_per_target_and_the_drops_per_target(self):
        def row(repo, n, state, hours=""):
            return {"listed": "2026-12-01", "item": f"x{n}", "pr": f"{repo}#{n}", "state": state, "hours": hours}

        rows = [row(SWARMS, 1, "merged", "1"), row(SWARMS, 2, "merged", "3"), row(SWARMS, 3, "merged", "2"),
                row(SWARMS, 4, "closed"), row(DOCS, 5, "merged", "5"), row(API, 6, "merged", "10"), row(API, 7, "open"),
                {"listed": "2026-12-01", "item": "a", "state": "dropped", "reason": "no repro", "target": "api"},
                {"listed": "2026-12-01", "item": "b", "state": "dropped", "reason": "already fixed", "target": ""}]
        stats = swarms.ledger_stats(rows, None, SWARMS)  # --repo picks the rows of the other tables only
        self.assertIn("| Repo | PRs | merged | open | closed | merge rate | median hours to merge |\n"
                      "| --- | --- | --- | --- | --- | --- | --- |\n"
                      "| Swarms | 4 | 3 | 0 | 1 | 75% | 2.0 |\n"
                      "| Swarms docs | 1 | 1 | 0 | 0 | 100% | 5.0 |\n"
                      "| Swarms API | 2 | 1 | 1 | 0 | 50% | 10.0 |", stats)
        self.assertIn("Dropped at the spec step: 2 (api 1, framework 1).\n- a: no repro\n- b: already fixed", stats)


if __name__ == "__main__":
    unittest.main()
