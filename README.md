# skills

The agent skills I use every day. I run them in T3 Code with Claude Code and Codex, on Macs, a Windows PC and a Linux desktop. Most of them run my work for Kye on two targets, the framework (`kyegomez/swarms` and `swarms-framework-docs`) and the API (`Swarms-API` and `swarms-api-docs`): they find the day's work, prove each change, post the PR and track what merges. The rest are Theo Browne's PR skills, Lauren Tan's `unslop` and Matt Pocock's `diagnosing-bugs`, which the swarms skills build on.

## How a day runs

Agents do the work. I pick what runs and approve what goes out in my name, at two gates per item. Times are Eastern. The scheduled jobs live in the swarms project in T3 Code on the Windows PC. The one exception is the weekly branch cleanup, which runs on the PC, the MacBook Air and the Linux desktop. Each job covers both targets.

1. **7:45, morning status.** A scheduled job runs `swarms-status`. It opens with `swarms.py rules`, the change in Kye's upstream guidance since I last reviewed it. Then it gives each of my open PRs on both targets a verdict (wait, nudge, rebase, rework or close), lists the ones that credit a model Kye refuses, records merges and closes in the ledger, and reports the 7-day mix of code PRs per target. It asks me once why Kye closed any PR he closed without a word, and then checks each API PR's `Docs:` line. The report lists only the PRs that need me, up to three to raise with Kye, and a count of the rest. It goes to `pr-status/<date>.md` in the tasks root. Then the job rebases the PRs that conflict, and pushes each one whose conflict is mechanical, whose proof passes and whose text stays true. The others wait for me.
2. **8:00, today's picks.** A scheduled job runs `swarms-picks` on Fable 5.2, which the skill pins. For the framework it reads Kye's issues, the last three days of swarms meetings in Wispr Flow, named bounties, the week's merged fixes, and the code for bugs, unused code, lint leads, style rules and slow paths. For the API it reads Kye's API issues, billing, auth and rate limits, and unused code. It splits the 10 shortlist slots evenly, 5 for the API and 5 for the framework. When one target has too few real leads, the other fills its slots. It writes up to 10 small items and up to 3 big PRs, one lead each: a paragraph found by reading, not yet proven. Bounties and Kye's direct requests rank first. The rest rank by what merged fastest in the last 30 days. It writes no briefs and opens no issues.
3. **I pick.** I reply in the picks thread with the items to run, such as "run 1, 3 and 5". It starts one T3 thread per item at high effort, on the model the target's profile names in `models.start`, each in its own worktree on its target's base branch, with the message "own it" and the lead. It spreads the items over the linked machines, at most three at once on the Linux desktop and two on each other machine, and starts the next one when an item's PR opens or the item is dropped. While items wait, `swarms.py tasks wait` also reports a council reviewer that has gone 15 minutes with no verdict. It leaves out a machine that doesn't answer or has no T3 project for the target.
4. **Owner threads.** Each thread runs `swarms-own` on its lead, through two gates. First it proves the problem on the base with `verify-swarms`, writes the item spec, and runs four independent reviews with `swarms-council`. The owner drops unproven items. I decide splits and escalations. Coding can proceed while I review new issue text. The push and the text gate wait for the recorded issue or security exemption. It makes the smallest change, and shows the spec's check failing on the base and passing on the branch. For a deletion, the proof is a search that finds no users and the same test results on both. It runs the test budget, style and copies checks, writes the PR text, and follows the target's docs rule: a docs PR with the code PR when the spec names a docs page, and for the API a body that follows the repo's PR template with a `Docs:` line that links it. Sol reviews the code and the text together for up to three rounds. At the **text gate** I approve the exact titles and bodies, and only then does `swarms-publish` post them. Then it watches the PR through CI and review and stops with a verdict: ready for Kye, waiting, or blocked. Kye is the only one who merges.
5. **13:30, 16:30, 19:30 and 21:30, issue watch.** Kye posts most of his issues in the afternoon, and other contributors open PRs on them within hours. Scheduled jobs run the issue watch in `swarms-picks` on both code repos. For each of Kye's issues from the last 4 hours that no PR names yet, it checks the competition and writes a lead, then sends a phone notification. When there are none, it says so and stops. I pick from the leads the same way.
6. **End of day.** "standup notes" runs `swarms-standup`: a fresh agent per code PR I opened today, on either target, explains it and runs its code to back it up. "swarms prs" runs `swarms-prs` for the lists I post in Discord: one block for the framework channel, one for the API channel and one with the security PRs for the management channel, with a section per repo and the day's mix.
7. **Sundays at 18:00, the retro.** A scheduled job runs `swarms-retro`. It reads the ledger and the week's Claude and Codex transcripts from the PC and every linked machine it can reach. It names any machine that missed its branch cleanup, and proposes up to three changes to these skills, `swarms.py` or the instruction files. Each change I approve becomes a PR to this repo.
8. **Mondays, branch cleanup.** The PC runs `swarms-prune` at 10:00, the MacBook Air at 10:20 and the Linux desktop at 10:40, each from a scheduled job in its own swarms project. It reads from T3 which worktrees and branches live threads and scheduled tasks still use, then `swarms.py prune` deletes what has merged: my fork branches whose PR merged at the same SHA, untouched copies of upstream branches on the forks, and this machine's merged branches and finished worktrees. Every machine runs the fork pass, and the later ones find nothing left. The record of each deletion goes to `spring-cleaning/` in the tasks root. The MacBook Pro has no job, because I don't regularly do Swarms work there.

The ledger connects the steps. Picks add a row per item, `swarms-own` records why an item was dropped, and `publish post` adds the PR. `ledger sync` records whether the PR merged and how long it took, and Kye's reason when he closes a PR or asks for changes. The next day's picks rank from it, item specs cite its closed PRs, and the retro reads it for what stalled.

## Who approves what

| Action | Approved by | Enforced by |
| --- | --- | --- |
| Coding or changing a PR's direction | Four seats on the current revision, or my approval of a qualifying split. I also approve escalations and "own it, ask me". | The owner runs `council check` before coding and again with `--push` before pushing. I pick leads manually. |
| Opening an issue | Me, on the current title and body | `open-issue` checks both revisions and records the number. It adopts my open issue only when title and body match. |
| Posting any PR, with its docs PR | Me, at the text gate, on the exact titles and bodies | `publish approve` needs the text gate question, showing every title and body and the `rules` lines, and my reply. It hashes them with the text and `publish.json`. `publish check` and `post` fail when any of them changed after approval, when upstream guidance changed after it, or when no reply is recorded. That the reply came from me, and not from Sol or the agent, rests on the agent's honesty. |
| Moving the rules lock | Me, in a PR to this repo | `rules --update` refuses the installed clone's lock. |
| Merging a PR on a target's code or docs repo | Kye only | The guard hook blocks `gh pr merge` on all four repos. |
| Force-pushing a morning rebase of my own PR | Me, once for all of them, on 2026-12-30 | `swarms-status` lists the conditions, and the agent checks them. In Claude Code the guard hook also runs the models check on each push, and the style and test-budget checks on a code PR's. |
| Closing a PR or an issue | Me | `swarms-status` recommends closes, and `swarms-own` closes an issue only after I say so. |

## The tasks root

The tasks root is a clone of the private repo `Kpeguero16/swarms-tasks`, one per machine, at `~/Documents/Programming/swarms-tasks` or `SWARMS_TASKS`. `swarms.py` pulls it before reading and commits and pushes after writing, so every machine sees the same reports, leads, item specs, PR text and ledger. Proof runs and standup checkouts use temp folders that the skills remove.

| Path | Written by | What it holds |
| --- | --- | --- |
| `pr-status/<date>.md` | `swarms-status` | The PRs that need me and up to three to raise with Kye, with every open PR's facts in `<date>.json` |
| `daily-opportunities/<date>.md` | `swarms-picks` | The day's report, and `<date>-watch-<HHMM>.md` for each issue watch |
| `meeting-YYYY-MM-DD.md` | `swarms-picks` | Kye's requests and priority changes for the Eastern date, or a note that no meeting occurred or the lookup failed |
| `leads/<date>/` | `swarms-picks` | One lead per item, and fuzz and bench scripts |
| `<slug>/` | `swarms-own` | The council record in item.json, the item spec, the issue draft, the PR text, `publish.json`, the approval hash, `evidence/`, and `DROPPED.md` when the thread drops the item |
| `ledger/<machine>.tsv` | `swarms-tools` | This machine's ledger rows. Reads take the union of every machine's file |
| `docs-issues/` | nothing now | Docs issue drafts from before 2026-12-08, kept as a record. The API's docs PRs replaced them |
| `retro/<date>.md` | `swarms-retro` | The week's proposals |
| `spring-cleaning/<date>-<machine>.txt` | `swarms-prune` | Every branch, worktree and tracking ref deleted that day on that machine, with its full SHA and how to restore it |

## Install

Clone this repo once per machine and run the installer from the clone:

```bash
git clone https://github.com/Kpeguero16/skills ~/skills
python3 ~/skills/scripts/install.py --dry-run   # print what it would change
python3 ~/skills/scripts/install.py
```

It links each skill in `~/.agents/skills` (Codex) and `~/.claude/skills` (Claude Code) to the clone, and in `~/.gemini/config/skills` on a machine that has Antigravity's `~/.gemini/config` folder: a symlink on macOS, a directory junction on Windows, which needs no admin rights. A copy that was there before moves to `~/.agents/replaced-<time>/`, and so does a `~/.codex/AGENTS.md` that isn't a link. It also writes the Claude import and the Codex link (see [Instruction files](#instruction-files)) and merges the Claude Code settings (see [Claude Code guards](#claude-code-guards)). Run it again after a skill is added or `claude/settings.json` changes. It refuses a linked worktree or a clone in a temp folder, since every skill and hook would break when that folder goes. Pass `--force` to install one anyway.

After that, the clone keeps itself current. Each Claude Code session starts by fetching `origin/main` and fast-forwarding the clone when it's clean and on `main`, so a merged PR is live in the next session. The fetch gets 4 seconds. A slower one finishes in the background, and the next session uses it. A dirty, diverged or off-`main` clone is left alone. The next session in a Swarms repo says so, and sessions in other projects stay silent, so they show no Swarms text. `swarms.py doctor` fails when the clone is dirty, diverged or behind `origin/main`, or a skill isn't linked to it. Codex runs no hook, so a Codex-only machine stays current through Claude sessions or `git pull`.

The installer links every skill, because they call each other by folder: every `swarms-*` skill runs `swarms-tools`, several read `unslop` and `verify-swarms`, `swarms-own` reads Theo's tstack skills, and `full-stop` reads `full-send`.

Skills start in two ways. Most start when you say the phrase in their description, such as "own it, full stop", so one sentence can load two skills. `swarms-publish` and `unslop` start only by name: `/name` in Claude Code, or `$name` in Codex and T3 Code.

Each machine needs Python 3.10 or newer, `gh` logged in as `Kpeguero16`, and clones of `swarms`, `swarms-framework-docs` and `Swarms-API`, each with `upstream` and `origin` remotes and a `.venv` in each code clone. The API's docs changes go through `gh`, so `swarms-api-docs` needs no clone. It also needs a clone of `Kpeguero16/swarms-tasks`. `SWARMS_MACHINE` names each machine's ledger and cleanup record, and it defaults to `mac` on macOS, `pc` on Windows and `linux` on Linux, so a second Mac sets it to its own name, such as `mbp`, before its first run. The defaults are in `~/Documents/Programming/`, and `swarms-tools` lists the variables that move them. `python3 ~/.agents/skills/swarms-tools/scripts/swarms.py doctor` checks the `gh` login, every target's clones and remotes, each venv, the tasks root and the skills clone that `~/.agents/skills/swarms-tools` links to, from whatever folder it runs in.

## Instruction files

Three files, so house rules stay out of my other projects:

- [`global/AGENTS.md`](global/AGENTS.md) is how I work, for both harnesses on every machine. Its last line points to the house rules for sessions in a Swarms repo.
- [`swarms/RULES.md`](swarms/RULES.md) is my house rules for Swarms work. It never repeats Kye's own `AGENTS.md` and `CLAUDE.md`, which agents read in the worktree. In Claude Code, the session hook prints it at the start of a session whose folder has a remote on one of the four Swarms repos, and prints nothing anywhere else. A test keeps it under the hook's 10,000-character limit.
- `AGENTS.md` at the root describes this repo only.

[`swarms/rules.lock`](swarms/rules.lock) records, per target, the commit at which I last reviewed each repo's upstream guidance. `swarms.py rules` prints what changed since. Moving the lock is a PR to this repo, made with `swarms.py rules --update` in a worktree, since it refuses to write the installed clone's lock. The PR also changes a profile or check when the new guidance needs it.

The installer adds `@~/skills/global/AGENTS.md` to `~/.claude/CLAUDE.md`, in place of an older import of the root `AGENTS.md`, and keeps the rest of the file. It links `~/.codex/AGENTS.md` to `global/AGENTS.md`. On Windows without Developer Mode a file symlink isn't allowed, so it copies the file instead, and `doctor` fails once the copy is out of date.

## Claude Code guards

The house rules that can't be undone are enforced in Claude Code, not only written down. The installer merges `claude/settings.json` into `~/.claude/settings.json`, with a `.bak` copy. It adds the entries that aren't there, replaces the clone's hooks and keeps everything else.

- Deny rules block `git stash` and reading `.env` files and `~/.ssh`.
- [`claude/hooks/guard.py`](claude/hooks/guard.py) runs before every Bash and PowerShell call, and before the T3 calls that start a thread or change its model. It reads the targets from `swarms/profiles/` through `skills/swarms-tools/scripts/target.py`, as `swarms.py` and the session hook do, so all three agree on which target a tree belongs to. The same rules cover the framework and the API. It blocks `git stash`, git that changes a target's main clone, merging or `gh ... create` on a target's code or docs repo outside `swarms.py`, a push to a target repo's default branch (the profile's `base`), and python, python3, py, pytest, uv, uvx or uvicorn in a target's code tree, except a python, python3 or py command that runs `swarms.py`, whose `run` keeps telemetry off and model keys blank, and except `uv pip`, which only manages packages. A `git push` of `HEAD` from a swarms worktree first runs `swarms.py test-budget` and `style` and is blocked when either fails. An owner thread can end the push command with `# budget-override: <reason>` to skip them.
- The same hook keeps out models Kye refuses, on all four target repos. Each profile lists the ones he accepts in `models.accepted`. A `git push` from a worktree of a target's code or docs repo is blocked when a commit or the open PR's body names another model or none, when the body leaves out a model its commits credit, or when a refused model edited the tree or ran git in the session, subagents included. That last check reads the session's transcript, so it catches a rebase that nobody credited. That check follows `cd`, `bash -c` and the common ways a shell edits a file. No override skips it. The push has to be its own call, after the commit or rebase, since the hook reads the branch before the call starts. A clone whose only remote is my fork counts as the target's too. The hook also blocks starting a T3 thread for Swarms work on a refused model.
- [`claude/hooks/session.py`](claude/hooks/session.py) runs when a session starts. It fast-forwards the skills clone, as [Install](#install) describes. In a clone or worktree of a Swarms repo it then prints a warning when the session's model is one Kye refuses, any install warning and `swarms/RULES.md` into the session, and elsewhere it prints nothing.
- `autoMode` tells the auto-mode classifier which repos, folders and hosts are trusted, and what to never do. It applies only in auto mode, not in full access.

The hook reads the command text, so it catches mistakes, not a script that runs git on its own. Codex runs none of this, the session hook included, so the house rules still state each rule, and Codex finds them through the pointer line in `global/AGENTS.md`.

## Skills

| Skill | What it does | Requirements |
| --- | --- | --- |
| `swarms-status` | Shows what changed upstream, gives each of my open PRs a verdict (wait, nudge, rebase, rework or close), checks each API PR's `Docs:` line and its docs PR, and reports the ones that need me. In the morning run it also rebases and pushes the PRs with a mechanical conflict. | `gh`, local clones, each code clone's venv, T3 Code |
| `swarms-picks` | Finds the day's PR opportunities, ranks them by what has merged before, and writes one lead per item. It writes no briefs and opens no issues. Its issue watch writes leads for Kye's new issues. When I pick items, it starts one owner thread per item. | `gh`, the Wispr Flow connector, T3 Code and Codex for the Sol review |
| `swarms-council` | Records independent reviews and checks direction. The owner reports who ran each seat and who answered each question on trust. | T3 Code |
| `swarms-own` | Takes one lead or PR from proof to a PR that's ready for Kye. It runs the council before coding and asks me before publishing. | T3 Code, Codex for the review |
| `verify-swarms` | Runs framework or API code offline and proves a change: a check that fails on the base and passes on the branch, or for a deletion, a search and matching test results. | Local clones, each code clone's venv |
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

## Checks

```bash
python3 scripts/check_skills.py            # frontmatter, invocation settings, links, swarms.py calls, writing rules
python3 -m unittest discover -s tests      # the swarms-tools CLI, the guard hook and the installer
```

CI runs both on every pull request and every push to `main`, on Linux, macOS and Windows. A skill folder with its own `LICENSE` is someone else's, and the writing check leaves its text as upstream wrote it.

## Credits

`unslop` comes from [Lauren Tan's pstack](https://github.com/cursor/plugins/tree/main/pstack/skills/unslop) under the MIT license. Her license is in [`skills/unslop/LICENSE`](skills/unslop/LICENSE). The one file added to her folder is `agents/openai.yaml`, which keeps it explicit-only in Codex.

`full-send`, `full-stop`, `sol-loop`, `file-pr`, `babysit-pr`, `modernize` and `leaving-pr-comments` come from [Theo Browne's tstack](https://github.com/t3dotgg/tstack) under the MIT license. His license is in each of those folders. They're unchanged except for these edits. One paragraph in `file-pr` has it apply `unslop` to the title and description, so every PR that `full-send` and `full-stop` file goes through it. `sol-loop` runs Sol at `medium` effort, because T3 starts it at `low`, and it no longer adds its verdict to the PR body. `full-send`'s testing permission, which `full-stop` shares, doesn't cover a run that spends real money. `swarms-own` holds my changes to how they run on swarms, so the copies can be updated from upstream.

`diagnosing-bugs` comes from [Matt Pocock's skills](https://github.com/mattpocock/skills) under the MIT license. His license is in `skills/diagnosing-bugs/LICENSE`, and `SOURCE.md` there says which version. It's unchanged; `swarms-own` uses its phases 1, 2 and 5.

`verify-swarms` follows the Launch, Doctor, Drive, Evidence and Cleanup layout from pstack's `create-verification-skill`. `swarms-retro` draws on Matt Pocock's `retro` skill.
