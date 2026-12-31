# Skills

| Skill | What it does | Requirements |
| --- | --- | --- |
| `swarms-status` | Shows what changed upstream, gives each of my open PRs a verdict (wait, nudge, rebase, rework or close), checks each API PR's `Docs:` line and its docs PR, and reports the ones that need me. In the morning run it also rebases and pushes the PRs with a mechanical conflict. | `gh`, local clones, each code clone's venv, T3 Code |
| `swarms-picks` | Finds the day's PR opportunities, ranks them by what has merged before, and writes one lead per item. It writes no briefs and opens no issues. Its issue watch writes leads for Kye's new issues. When I pick items, it starts one owner thread per item. | `gh`, the Wispr Flow connector, T3 Code and Codex for the Sol review |
| `swarms-council` | Records independent reviews and checks direction. The owner reports who ran each seat and who answered each question on trust. | T3 Code |
| `swarms-own` | Takes one lead or PR from proof to a PR that's ready for Kye. It runs the council before coding and asks me before publishing. | T3 Code, Codex for the review |
| `verify-swarms` | Runs framework or API code offline and proves a change: a check that fails on the base and passes on the branch, or for a deletion, a search and matching test results. | Local clones, each code clone's venv, `uv` for the API |
| `swarms-publish` | Posts approved PR text after read-only checks, now or at a scheduled time. | `gh` |
| `swarms-prs` | Builds the end-of-day Discord messages that list the PRs I opened today, one per channel. | `gh` |
| `swarms-standup` | Writes standup notes for each code PR I opened today, docs PRs left out. A fresh agent explains each PR and runs the code to back it up. | Anthropic models only, because it runs its subagents through Claude Code. `gh`, local clones. |
| `swarms-prune` | Deletes merged branches and finished worktrees once a week, on the forks and on each machine, and keeps what live threads use. | `gh`, T3 Code for the protect list |
| `swarms-retro` | Proposes up to three changes a week to these skills, from the ledger, every linked machine's transcripts and how long upstream changes waited for review. | `gh`. T3 Code to reach the other machines. The report names any it couldn't reach. |
| `swarms-tools` | The shared CLI for both targets: PR facts, worktrees, proof runs, code scans, the ledger, the rules watch, issues and publishing. | Python 3.10+, `gh` |
| `full-stop` | Takes a change to a PR that's ready to merge, without merging. | `gh` |
| `full-send` | The same, and merges. For repos I can merge in, such as this one. | `gh` |
| `sol-loop` | Reviews a change with GPT Sol in a loop, up to three rounds. | T3 Code or another way to run Sol |
| `file-pr` | Files a short PR that leads with the problem. | `gh` |
| `babysit-pr` | Watches a PR through CI and review bots, and fixes the real findings. | `gh`, `python3` for `pr-wait` outside T3 |
| `modernize` | Rebases an old PR and decides whether it should still exist. | `gh` |
| `leaving-pr-comments` | Formats comments an agent posts for me. | None |
| `unslop` | Removes AI tells from writing. | None |
| `diagnosing-bugs` | Runs a diagnosis loop on hard bugs and performance regressions. | None |

All swarms skills run on macOS, Windows and Linux. Use `py -3` for `python3` on Windows.
