# skills

The agent skills I use every day. I run them in T3 Code with Claude Code and Codex, on a Mac and a Windows PC. Most of them run my work on `kyegomez/swarms` and its docs repo: they find the day's work, write and prove each change, post the PR, and track what merges. The rest are Theo Browne's PR skills and Lauren Tan's `unslop`, which the swarms skills build on.

## How a day runs

Agents do the work, and I pick what runs and approve what goes out in my name. Times are Eastern. The scheduled jobs live in the swarms project in T3 Code on the Windows PC.

1. **7:45, morning status.** A scheduled job runs `swarms-status`. It gives each of my open swarms and swarms docs PRs a verdict (wait, nudge, rebase, rework or close), and lists my PRs in other repos without one. It writes the report to `tasks/pr-status/<date>.md` and records merges and closes in the outcomes ledger.
2. **8:00, today's picks.** A scheduled job runs `swarms-picks` on Fable 5.2. Its sources are Kye's issues, the last three days of swarms meetings in Wispr Flow, named bounties and the week's merged fixes. It also reads the code for bugs, unused code, lint leads, style rules and slow paths in the main swarm classes, and fuzzes small pure functions. It writes a shortlist of up to 10 small items and up to 3 big PRs, with one lead per item: a paragraph found by reading, not yet proven. Bounties and Kye's direct requests rank first in both. The rest of the shortlist ranks by what merged fastest in the last 30 days, and big PRs by how likely they are to merge. It writes no briefs and opens no issues.
3. **I pick.** I reply in the picks thread with the items to run, such as "run 1, 3 and 5". It starts one T3 thread per item on Opus 5.5 at high effort, each in its own worktree on `upstream/master`, with the message "own it" and the lead.
4. **Owner threads.** Each thread runs `swarms-own` on its lead, through two gates. First it proves the problem on master with `verify-swarms`, writes the item spec, and has Sol review the direction. An item whose problem doesn't reproduce is dropped, with the reason in the ledger. At the direction gate I approve the spec and the issue text, and only then does it open the issue and write code. It makes the smallest change, and shows the spec's check failing on master and passing on the branch. For a deletion, the proof is a search that finds no users and the same test results on both. It runs the test budget, style and copies checks, writes the PR text, and adds a docs PR when users can see the change. Sol reviews the code and the text together for up to three rounds. At the text gate I approve the exact titles and bodies, and only then does `swarms-publish` post them. Then it watches the PR through CI and review and stops with a verdict: ready for Kye, waiting, or blocked. Kye is the only one who merges.
5. **13:30, 16:30 and 19:30, issue watch.** Kye posts most of his issues in the afternoon, and other contributors open PRs on them within hours. Scheduled jobs run the issue watch in `swarms-picks`. For each of Kye's issues from the last 4 hours that no PR names yet, it checks the competition and writes a lead, then sends a phone notification. When there are none, it says so and stops. I pick from the leads the same way.
6. **End of day.** "standup notes" runs `swarms-standup`: a fresh agent per PR I opened today explains it and runs its code to back it up. "swarms prs" runs `swarms-prs` for the list I post in Discord.
7. **Once a week, the retro.** "swarms retro" runs `swarms-retro`. It reads the ledger and the week's Claude and Codex transcripts, from both machines when it can reach the other one, and proposes up to three changes to these skills, `swarms.py` or the instruction files. Each change I approve becomes a PR to this repo.

The outcomes ledger, `tasks/daily-opportunities/outcomes.tsv`, connects the steps. Picks add a row per item, and `publish post` adds the PR to it. `ledger sync` records whether the PR merged and how long it took, and Kye's reason when he closes a PR or asks for changes. The next day's picks rank from it, and the retro reads it for what stalled.

## Who approves what

| Action | Approved by | Enforced by |
| --- | --- | --- |
| Opening an issue for an item | Me, at the direction gate, on the item spec and the issue text | `swarms-own` opens it only after step 5. `open-issue` refuses a placeholder or a missing 🤖 line, and opens nothing when I already have an open issue with that title. |
| Posting any PR, with its docs PR | Me, at the text gate, on the exact titles and bodies | `publish approve` needs the text gate question, showing every title and body, and my reply. It hashes them with the text and `publish.json`. `publish check` and `post` fail when any of them changed after approval, or when no reply is recorded. That the reply came from me, and not from Sol or the agent, rests on the agent's honesty. |
| Merging a swarms or swarms docs PR | Kye only | The guard hook blocks `gh pr merge` on both repos. |
| Closing a PR or an issue | Me | `swarms-status` recommends closes, and `swarms-own` closes an issue only after I say so. |

## The tasks folder

`tasks/` in the swarms clone is git-ignored. The reports, leads, item specs, PR text and ledger go there. Proof runs and standup checkouts use temp folders that the skills remove.

| Path | Written by | What it holds |
| --- | --- | --- |
| `pr-status/<date>.md` | `swarms-status` | The verdicts, with the raw facts in `<date>.json` |
| `daily-opportunities/<date>.md` | `swarms-picks` | The day's report, and `<date>-watch-<HHMM>.md` for each issue watch |
| `daily-opportunities/outcomes.tsv` | `swarms-tools` | The outcomes ledger |
| `leads/<date>/` | `swarms-picks` | One lead per item, and fuzz and bench scripts |
| `<slug>/` | `swarms-own` | The item spec, the issue draft, the PR text, `publish.json`, the approval hash, `evidence/`, and `DROPPED.md` when the thread drops the item |
| `retro/<date>.md` | `swarms-retro` | The week's proposals |

## Install

Clone this repo once per machine and run the installer from the clone:

```bash
git clone https://github.com/Kpeguero16/skills ~/skills
python3 ~/skills/scripts/install.py --dry-run   # print what it would change
python3 ~/skills/scripts/install.py
```

It links each skill in `~/.agents/skills` (Codex) and `~/.claude/skills` (Claude Code) to the clone: a symlink on macOS, a directory junction on Windows, which needs no admin rights. A copy that was there before moves to `~/.agents/replaced-<time>/`, and so does a `~/.codex/AGENTS.md` that isn't a link. It also writes the Claude import and the Codex link (see [Instruction files](#instruction-files)) and merges the Claude Code settings (see [Claude Code guards](#claude-code-guards)). Run it again after a skill is added or `claude/settings.json` changes. It refuses a linked worktree or a clone in a temp folder, since every skill and hook would break when that folder goes. Pass `--force` to install one anyway.

After that, the clone keeps itself current. Each Claude Code session starts by fetching `origin/main` and fast-forwarding the clone when it's clean and on `main`, so a merged PR is live in the next session. The fetch gets 4 seconds. A slower one finishes in the background, and the next session uses it. A dirty, diverged or off-`main` clone is left alone. The next session in a Swarms repo says so, and sessions in other projects stay silent, so they show no Swarms text. `swarms.py doctor` fails when the clone is dirty, diverged or behind `origin/main`, or a skill isn't linked to it. Codex runs no hook, so a Codex-only machine stays current through Claude sessions or `git pull`.

The installer links every skill, because they call each other by folder: every `swarms-*` skill runs `swarms-tools`, several read `unslop` and `verify-swarms`, `swarms-own` reads Theo's tstack skills, and `full-stop` reads `full-send`.

Skills start in two ways. Most start when you say the phrase in their description, such as "own it, full stop", so one sentence can load two skills. `swarms-publish` and `unslop` start only by name: `/name` in Claude Code, or `$name` in Codex and T3 Code.

Each machine needs Python 3.10 or newer, `gh` logged in as `Kpeguero16`, clones of both framework repos with `upstream` and `origin` remotes, and a `.venv` in the swarms clone. Set `SWARMS_REPO` and `SWARMS_DOCS_REPO` when the clones aren't in `~/Documents/Programming/`. `python3 ~/.agents/skills/swarms-tools/scripts/swarms.py doctor` checks the `gh` login, a remote pointing at each upstream repo, the venv, the tasks folder and the skills clone that `~/.agents/skills/swarms-tools` links to, from whatever folder it runs in.

## Instruction files

Three files, so house rules stay out of my other projects:

- [`global/AGENTS.md`](global/AGENTS.md) is how I work, for both harnesses on both machines. Its last line points to the house rules for sessions in a Swarms repo.
- [`swarms/RULES.md`](swarms/RULES.md) is my house rules for Swarms work. It never repeats Kye's own `AGENTS.md` and `CLAUDE.md`, which agents read in the worktree. In Claude Code, the session hook prints it at the start of a session whose folder has a remote on one of the four Swarms repos, and prints nothing anywhere else. A test keeps it under the hook's 10,000-character limit.
- `AGENTS.md` at the root describes this repo only.

[`swarms/rules.lock`](swarms/rules.lock) records, per target, the commit at which I last reviewed each repo's upstream guidance. `swarms.py rules` prints what changed since. Moving the lock is a PR to this repo, made with `swarms.py rules --update` in a worktree, since it refuses to write the installed clone's lock. The PR also changes a profile or check when the new guidance needs it.

The installer adds `@~/skills/global/AGENTS.md` to `~/.claude/CLAUDE.md`, in place of an older import of the root `AGENTS.md`, and keeps the rest of the file. It links `~/.codex/AGENTS.md` to `global/AGENTS.md`. On Windows without Developer Mode a file symlink isn't allowed, so it copies the file instead, and `doctor` fails once the copy is out of date.

## Claude Code guards

The house rules that can't be undone are enforced in Claude Code, not only written down. The installer merges `claude/settings.json` into `~/.claude/settings.json`, with a `.bak` copy. It adds the entries that aren't there, replaces the clone's hooks and keeps everything else.

- Deny rules block `git stash` and reading `.env` files and `~/.ssh`.
- [`claude/hooks/guard.py`](claude/hooks/guard.py) runs before every Bash and PowerShell call. It reads the targets from `swarms/profiles/`, so the same rules cover the framework and the API. It blocks `git stash`, git that changes a target's main clone, merging or `gh ... create` on a target's code or docs repo outside `swarms.py`, a push to a target repo's default branch (the profile's `base`), and python, python3, py, pytest, uv, uvx or uvicorn in a target's code tree, except a python, python3 or py command that runs `swarms.py`, whose `run` keeps telemetry off and model keys blank. A `git push` of `HEAD` from a swarms worktree first runs `swarms.py test-budget` and `style` and is blocked when either fails. An owner thread can end the push command with `# budget-override: <reason>` to skip them.
- [`claude/hooks/session.py`](claude/hooks/session.py) runs when a session starts. It fast-forwards the skills clone, as [Install](#install) describes. In a clone or worktree of a Swarms repo it then prints any install warning and `swarms/RULES.md` into the session, and elsewhere it prints nothing.
- `autoMode` tells the auto-mode classifier which repos, folders and hosts are trusted, and what to never do. It applies only in auto mode, not in full access.

The hook reads the command text, so it catches mistakes, not a script that runs git on its own. Codex runs none of this, the session hook included, so the house rules still state each rule, and Codex finds them through the pointer line in `global/AGENTS.md`.

## Skills

| Skill | What it does | Requirements |
| --- | --- | --- |
| `swarms-status` | Gives each of my open PRs a verdict: wait, nudge, rebase, rework or close. | `gh` |
| `swarms-picks` | Finds the day's PR opportunities, ranks them by what has merged before, and writes one lead per item. It writes no briefs and opens no issues. Its issue watch writes leads for Kye's new issues. When I pick items, it starts one owner thread per item. | `gh`, the Wispr Flow connector, T3 Code and Codex for the Sol review |
| `swarms-own` | Takes one lead or PR from proof to a PR that's ready for Kye. It stops for my approval at the direction gate, before any issue or code, and at the text gate, before the PR posts. | T3 Code, Codex for the review |
| `verify-swarms` | Runs swarms code offline and proves a change: a check that fails on the base and passes on the branch, or for a deletion, a search and matching test results. | Local clones, the swarms venv |
| `swarms-publish` | Posts approved PR text after read-only checks, now or at a scheduled time. | `gh` |
| `swarms-prs` | Builds the end-of-day Discord message that lists the PRs I opened today. | `gh` |
| `swarms-standup` | Writes standup notes for each PR I opened today. A fresh agent explains each PR and runs the code to back it up. | Anthropic models only, because it runs its subagents through Claude Code. `gh`, local clones. |
| `swarms-retro` | Proposes up to three changes a week to these skills, from the outcomes ledger and both machines' transcripts. | `gh`. T3 Code to reach the other machine, or the report says its sessions are missing. |
| `swarms-tools` | The shared CLI: PR facts, worktrees, proof runs, code scans, the outcomes ledger, issues and publishing. | Python 3.10+, `gh` |
| `full-stop` | Takes a change to a PR that's ready to merge, without merging. | `gh` |
| `full-send` | The same, and merges. For repos I can merge in, such as this one. | `gh` |
| `sol-loop` | Reviews a change with GPT Sol in a loop, up to three rounds. | T3 Code or another way to run Sol |
| `file-pr` | Files a short PR that leads with the problem. | `gh` |
| `babysit-pr` | Watches a PR through CI and review bots, and fixes the real findings. | `gh`, `python3` for `pr-wait` outside T3 |
| `modernize` | Rebases an old PR and decides whether it should still exist. | `gh` |
| `leaving-pr-comments` | Formats comments an agent posts for me. | None |
| `unslop` | Removes AI tells from writing. | None |
| `diagnosing-bugs` | Runs a diagnosis loop on hard bugs and performance regressions. | None |

All swarms skills run on macOS and Windows. Use `py -3` for `python3` on Windows.

## Checks

```bash
python3 scripts/check_skills.py            # frontmatter, invocation settings, links, swarms.py calls, writing rules
python3 -m unittest discover -s tests      # the swarms-tools CLI, the guard hook and the installer
```

CI runs both on every pull request and every push to `main`, on Linux, macOS and Windows. A skill folder with its own `LICENSE` is someone else's, and the writing check leaves its text as upstream wrote it.

## Credits

`unslop` comes from [Lauren Tan's pstack](https://github.com/cursor/plugins/tree/main/pstack/skills/unslop) under the MIT license. Her license is in [`skills/unslop/LICENSE`](skills/unslop/LICENSE). The one file added to her folder is `agents/openai.yaml`, which keeps it explicit-only in Codex.

`full-send`, `full-stop`, `sol-loop`, `file-pr`, `babysit-pr`, `modernize` and `leaving-pr-comments` come from [Theo Browne's tstack](https://github.com/t3dotgg/tstack) under the MIT license. His license is in each of those folders. They're unchanged except for these edits. One paragraph in `file-pr` has it apply `unslop` to the title and description, so every PR that `full-send` and `full-stop` file goes through it. `sol-loop` runs Sol at `medium` effort, because T3 starts it at `low`, and it no longer adds its verdict to the PR body. `swarms-own` holds my changes to how they run on swarms, so the copies can be updated from upstream.

`diagnosing-bugs` comes from [Matt Pocock's skills](https://github.com/mattpocock/skills) under the MIT license. His license is in `skills/diagnosing-bugs/LICENSE`, and `SOURCE.md` there says which version. It's unchanged; `swarms-own` uses its phases 1, 2 and 5.

`verify-swarms` follows the Launch, Doctor, Drive, Evidence and Cleanup layout from pstack's `create-verification-skill`. `swarms-retro` draws on Matt Pocock's `retro` skill.
