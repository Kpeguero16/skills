# skills

The agent skills I use in my day-to-day work. I run them in T3 Code with Claude Code and Codex. The `swarms-*` skills cover my work on the swarms and swarms docs repos, and `unslop` removes AI tells from what my agents write.

## Install

```bash
npx skills add Kpeguero16/skills -g
```

The [skills CLI](https://github.com/vercel-labs/skills) asks which agents to install to, such as Claude Code, Codex or Cursor. Drop `-g` to install into the current project only.

Install all of them. The skills call each other by folder: every `swarms-*` skill runs `swarms-tools`, several read `unslop` and `verify-swarms`, `swarms-own` reads Theo's tstack skills, and `full-stop` reads `full-send`. If you pick skills with `--skill`, take the ones they name too.

Skills start in two ways. Most start when you say the phrase in their description, such as "own it, full stop", so one sentence can load two skills. `swarms-publish` and `unslop` start only by name: `/name` in Claude Code, or `$name` in Codex and T3 Code.

## One instruction file

`AGENTS.md` holds how I work and the swarms facts every agent needs, for both harnesses on both machines. Link it once per machine from a clone of this repo:

```bash
printf '@%s\n' "$PWD/AGENTS.md" > ~/.claude/CLAUDE.md   # Claude Code imports it
ln -s "$PWD/AGENTS.md" ~/.codex/AGENTS.md                # Codex reads it directly
```

On Windows, write the same `@<path>` line to `%USERPROFILE%\.claude\CLAUDE.md`, and copy `AGENTS.md` to `%USERPROFILE%\.codex\AGENTS.md` (or link it with `New-Item -ItemType SymbolicLink` in Developer Mode).

## Claude Code guards

The AGENTS.md rules that can't be undone are enforced in Claude Code, not only written down. Merge them into `~/.claude/settings.json` once per machine, and again after `claude/settings.json` changes:

```bash
python3 scripts/install_claude.py --dry-run   # print the merged settings
python3 scripts/install_claude.py             # write them, with a .bak copy
```

- Deny rules block `git stash` and reading `.env` files and `~/.ssh`.
- [`claude/hooks/guard.py`](claude/hooks/guard.py) runs before every Bash and PowerShell call. It blocks `git stash`, git that changes a swarms main clone, merging or `gh ... create` on the swarms repos outside `swarms.py`, and python or pytest in a swarms tree outside `swarms.py run`. A `git push` of `HEAD` from a swarms worktree first runs `swarms.py test-budget` and `style` and is blocked when either fails. A full stop run can end the push command with `# budget-override: <reason>` to skip them.
- `autoMode` tells the auto-mode classifier which repos, folders and hosts are trusted, and what to never do. It applies only in auto mode, not in full access.
- On macOS and Linux, the sandbox limits every shell command's network access to GitHub, PyPI and npm, so swarms code can't reach a model provider, and keeps `~/.ssh` and cloud credentials out of reach. Claude Code has no sandbox on native Windows, where the hook's `swarms.py run` rule does that job.

Codex runs none of this, so AGENTS.md still states each rule.

## Skills

| Skill | What it does | Requirements |
| --- | --- | --- |
| `swarms-status` | Gives each of my open PRs a verdict: wait, nudge, rebase, rework or close. | `gh` |
| `swarms-picks` | Finds the day's PR opportunities, ranks them by what has merged before, writes a brief for each, and opens an issue for each finding that has none. | `gh`, the Wispr Flow connector |
| `swarms-own` | Takes one brief from proof to a PR that's ready for the maintainer. "Full stop" stops once for my approval of the text, and "full send" posts a small PR on Sol's approval. | T3 Code, Codex for the review |
| `verify-swarms` | Runs swarms code offline and proves a change red on the base and green on the branch. | Local clones, the swarms venv |
| `swarms-publish` | Posts approved PR text after read-only checks, now or at a scheduled time. | `gh` |
| `swarms-prs` | Builds the end-of-day Discord message that lists the PRs I opened today. | `gh` |
| `swarms-standup` | Writes standup notes for each PR I opened today. A fresh agent explains each PR and runs the code to back it up. | Anthropic models only, because it runs its subagents through Claude Code. `gh`, local clones. |
| `swarms-retro` | Proposes up to three changes a week to these skills, from the outcomes ledger and the week's transcripts. | `gh` |
| `swarms-tools` | The shared CLI: PR facts, worktrees, proof runs, code scans, the outcomes ledger, issues and publishing. | Python 3.10+, `gh` |
| `full-stop` | Takes a change to a PR that's ready to merge, without merging. | `gh` |
| `full-send` | The same, and merges. For repos I can merge in. | `gh` |
| `sol-loop` | Reviews a change with GPT Sol in a loop, up to three rounds. | T3 Code or another way to run Sol |
| `file-pr` | Files a short PR that leads with the problem. | `gh` |
| `babysit-pr` | Watches a PR through CI and review bots, and fixes the real findings. | `gh`, `python3` for `pr-wait` outside T3 |
| `modernize` | Rebases an old PR and decides whether it should still exist. | `gh` |
| `leaving-pr-comments` | Formats comments an agent posts for me. | None |
| `unslop` | Removes AI tells from writing. | None |

All swarms skills run on macOS and Windows. Set `SWARMS_REPO` and `SWARMS_DOCS_REPO` when the clones aren't in `~/Documents/Programming/`.

## Checks

```bash
python3 scripts/check_skills.py            # frontmatter, invocation settings, links, swarms.py calls, writing rules
python3 -m unittest discover -s tests      # the swarms-tools CLI, the guard hook and the installer
```

CI runs both on every pull request and every push to `main`. A skill folder with its own `LICENSE` is someone else's, and the writing check leaves its text as upstream wrote it.

## Credits

`unslop` comes from [Lauren Tan's pstack](https://github.com/cursor/plugins/tree/main/pstack/skills/unslop) under the MIT license. Her license is in [`skills/unslop/LICENSE`](skills/unslop/LICENSE). The one file added to her folder is `agents/openai.yaml`, which keeps it explicit-only in Codex.

`full-send`, `full-stop`, `sol-loop`, `file-pr`, `babysit-pr`, `modernize` and `leaving-pr-comments` come from [Theo Browne's tstack](https://github.com/t3dotgg/tstack) under the MIT license. His license is in each of those folders. They're unchanged except for these edits. One paragraph in `file-pr` has it apply `unslop` to the title and description, so every PR that `full-send` and `full-stop` file goes through it. `sol-loop` runs Sol at `medium` effort, because T3 starts it at `low`, and it no longer adds its verdict to the PR body. `swarms-own` holds my changes to how they run on swarms, so the copies can be updated from upstream.

`verify-swarms` follows the Launch, Doctor, Drive, Evidence and Cleanup layout from pstack's `create-verification-skill`. `swarms-retro` draws on Matt Pocock's `retro` skill.
