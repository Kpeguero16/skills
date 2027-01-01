# The tasks root

The tasks root is a clone of the private repo `Kpeguero16/swarms-tasks`, one per machine, at `~/Documents/Programming/swarms-tasks` or `SWARMS_TASKS`. `swarms.py` pulls it before reading and commits and pushes after writing, so every machine sees the same reports, leads, item specs, PR text and ledger. A council round is pushed when it opens and when it closes. Between those two pushes, new replies are only on the machine running the council. Proof runs and standup checkouts use temp folders that the skills remove.

| Path | Written by | What it holds |
| --- | --- | --- |
| `pr-status/<date>.md` | `swarms-status` | The PRs that need me and up to three to raise with Kye, with every open PR's facts in `<date>.json` |
| `daily-opportunities/<date>.md` | `swarms-picks` | The day's report. The `<date>-watch-<HHMM>.md` files come from an afternoon run that stopped on 2026-12-31 |
| `meeting-YYYY-MM-DD.md` | `swarms-picks` | Kye's requests and priority changes for the Eastern date, or a note that no meeting occurred or the lookup failed |
| `leads/<date>/` | `swarms-picks` | One lead per item, and fuzz and bench scripts |
| `<slug>/` | `swarms-own` | The council record in item.json, the item spec, the issue draft, the PR text, `publish.json`, the approval hash, `evidence/`, and `DROPPED.md` when the thread drops the item |
| `ledger/<machine>.tsv` | `swarms-tools` | This machine's ledger rows. Reads take the union of every machine's file |
| `docs-issues/` | nothing now | Docs issue drafts from before 2026-12-08, kept as a record. The API's docs PRs replaced them |
| `retro/<date>.md` | `swarms-retro` | The week's proposals |
| `spring-cleaning/<date>-<machine>.txt` | `swarms-prune` | Every branch, worktree and tracking ref deleted that day on that machine, with its full SHA and how to restore it |
