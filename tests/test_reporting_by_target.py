"""swarms-prs, swarms-standup and swarms-retro cover every target. Offline: GitHub is a github.Memory."""
from __future__ import annotations

import dataclasses
import datetime as dt
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from _load import swarms
from _repos import MainClone, git

github = swarms.github

SWARMS, DOCS = "kyegomez/swarms", "The-Swarm-Corporation/swarms-framework-docs"
API, API_DOCS = "The-Swarm-Corporation/Swarms-API", "The-Swarm-Corporation/swarms-api-docs"
# A full day: 6 framework PRs with their docs PRs and 4 API PRs, with long WARP titles.
DAY = {SWARMS: 6, DOCS: 6, API: 4}


REPOS = (SWARMS, DOCS, API, API_DOCS)
TITLE = "[FIX][ConcurrentWorkflow.run_with_dashboard][Keep each agent's output when one of them raises {}]"


def opened(repo, count):
    return [github.PR(repo=repo, number=4100 + i, created=f"2026-12-07T1{i}:00:00Z", title=TITLE.format(i),
                      url=f"https://github.com/{repo}/pull/{4100 + i}") for i in range(count)]


def day_hub(counts=DAY, change=lambda repo, prs: prs, day=dt.date(2026, 12, 7), **state):
    """GitHub where a search for the PRs I opened on `day`, from its first second to its last here, finds
    `counts` of them per repo. A search for any other range has no answer."""
    created = "..".join(swarms.day_range(day))
    return github.Memory(searches={github.query(author="@me", repo=repo, created=created): change(repo, opened(repo, counts.get(repo, 0)))
                                   for repo in REPOS}, **state)


def discord(*argv, hub):
    return swarms.main(["discord", *argv, "--target", "framework"], hub=hub)


class DiscordList(unittest.TestCase):
    def test_each_target_gets_its_own_channel_block_split_under_the_limit_with_the_mix_on_the_count_line(self):
        out, err = io.StringIO(), io.StringIO()
        # 8 framework PRs and their docs PRs are too many for one message, so the framework channel splits.
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(out), redirect_stderr(err):
            discord("--date", "2026-12-07", "--out", str(Path(tmp) / "list.md"), hub=day_hub({**DAY, SWARMS: 8, DOCS: 8}))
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
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            discord("--date", "2026-12-07", hub=day_hub({API: 1, API_DOCS: 1}))
        self.assertNotIn("Framework channel", out.getvalue())
        api = out.getvalue().split("===== API channel: Swarms API and Swarms API docs =====\n")[1]
        self.assertEqual([line for line in api.splitlines() if line.startswith("**")],
                         ["**Swarms API**", "**Swarms API docs**"])

    def test_a_day_with_no_prs_says_so(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(discord("--date", "2026-12-07", hub=day_hub({})), 0)
        self.assertEqual(out.getvalue(), "No PRs opened on 2026-12-07.\n")

    def test_security_prs_go_only_in_a_management_channel_block(self):
        def marked(repo, prs):
            if repo == SWARMS:  # a framework PR a reviewer labeled security
                prs[0] = dataclasses.replace(prs[0], labels=("security",))
            if repo == API:
                prs[1] = dataclasses.replace(prs[1], title="[SECURITY][welcome.yml][Grant only the write scopes the workflow uses]")
            return prs

        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(out), redirect_stderr(err):
            discord("--date", "2026-12-07", "--out", str(Path(tmp) / "list.md"), hub=day_hub({SWARMS: 2, DOCS: 2, API: 3}, marked))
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
            discord("--date", "2026-12-07", "--out", out, hub=day_hub({**DAY, SWARMS: 8, DOCS: 8}))
            (Path(tmp) / "notes.md").write_text("mine", encoding="utf-8")
            (Path(tmp) / "list[dec]-management.md").write_text("an earlier day's security PR", encoding="utf-8")
            discord("--date", "2026-12-08", "--out", out, hub=day_hub({SWARMS: 1}, day=dt.date(2026, 12, 8)))
            self.assertEqual(sorted(f.name for f in Path(tmp).iterdir()), ["list[dec]-framework.md", "notes.md"])

    def test_a_line_longer_than_the_limit_is_flagged(self):
        long = lambda repo, prs: [dataclasses.replace(p, title="x" * 2100) for p in prs][:1]
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            discord("--date", "2026-12-07", hub=day_hub(DAY, long))
        self.assertIn("OVER THE LIMIT", err.getvalue())


class Standup(unittest.TestCase):
    def test_the_run_folder_gets_api_prs_but_no_docs_prs_and_checks_each_out_from_its_own_clone_and_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            clones = {SWARMS: MainClone(run.parent, SWARMS, "master"), API: MainClone(run.parent, API, "main")}
            bases = {c: git(c.up, "rev-parse", c.base) for c in clones.values()}
            heads = {c: c.pr(4100) for c in clones.values()}
            hub = day_hub({SWARMS: 1, DOCS: 1, API: 1}, views={
                (repo, 4100): {"number": 4100, "baseRefName": c.base, "headRefOid": heads[c]} for repo, c in clones.items()})
            with redirect_stdout(io.StringIO()), \
                    mock.patch.dict("os.environ", {"SWARMS_REPO": str(clones[SWARMS].path),
                                                   "SWARMS_API_REPO": str(clones[API].path)}):
                swarms.main(["prs-today", "--out", str(run), "--date", "2026-12-07", "--target", "framework"], hub=hub)
                made = sorted(p.name for p in run.iterdir())
                written = json.loads((run / "swarms-4100.json").read_text(encoding="utf-8"))
                swarms.main(["checkout", "--run", str(run), "--target", "framework"], hub=github.Memory())
            trees = {c: [git(run / f"{kind}-{short}-4100", "rev-parse", "HEAD") for kind in ("wt", "base")]
                     for c, short in ((clones[SWARMS], "swarms"), (clones[API], "swarms-api"))}
        self.assertEqual(made, ["swarms-4100.json", "swarms-api-4100.json"])
        self.assertEqual(written, {"number": 4100, "baseRefName": "master", "headRefOid": heads[clones[SWARMS]]})
        self.assertEqual(trees, {c: [heads[c], bases[c]] for c in clones.values()})

    def test_checkout_reads_a_pr_it_has_no_facts_file_for_and_keeps_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp).resolve() / "run"
            c = MainClone(run.parent, API, "main")
            seen = {"number": 7, "baseRefName": "main", "headRefOid": c.pr(7)}
            with mock.patch.dict("os.environ", {"SWARMS_API_REPO": str(c.path)}):
                made, = swarms.checkout(github.Memory(views={(API, 7): seen}), run, [(API, "pr:7")])
            self.assertEqual(made["head_sha"], seen["headRefOid"])
            self.assertEqual(json.loads((run / "swarms-api-7.json").read_text(encoding="utf-8")), seen)


if __name__ == "__main__":
    unittest.main()
