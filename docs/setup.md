# Setup

## Install

Clone this repo once per machine and run the installer from the clone:

```bash
git clone https://github.com/Kpeguero16/skills ~/skills
python3 ~/skills/scripts/install.py --dry-run   # print what it would change
python3 ~/skills/scripts/install.py
```

It links each skill in `~/.agents/skills` (Codex) and `~/.claude/skills` (Claude Code) to the clone, and in `~/.gemini/config/skills` on a machine that has Antigravity's `~/.gemini/config` folder: a symlink on macOS, a directory junction on Windows, which needs no admin rights. A copy that was there before moves to `~/.agents/replaced-<time>/`, and so does a `~/.codex/AGENTS.md` that isn't a link. It also writes the Claude import and the Codex link (see [Instruction files](#instruction-files)) and merges the Claude Code settings (see [Claude Code guards](guards.md)). Run it again after a skill is added or `claude/settings.json` changes. It refuses a linked worktree or a clone in a temp folder, since every skill and hook would break when that folder goes. Pass `--force` to install one anyway.

After that, the clone keeps itself current. Each Claude Code session starts by fetching `origin/main` and fast-forwarding the clone when it's clean and on `main`, so a merged PR is live in the next session. The fetch gets 4 seconds. A slower one finishes in the background, and the next session uses it. A dirty, diverged or off-`main` clone is left alone. The next session in a Swarms repo says so, and sessions in other projects stay silent, so they show no Swarms text. `swarms.py doctor` fails when the clone is dirty, diverged or behind `origin/main`, or a skill isn't linked to it. Codex runs no hook, so a Codex-only machine stays current through Claude sessions or `git pull`.

The installer links every skill, because they call each other by folder: every `swarms-*` skill runs `swarms-tools`, several read `unslop` and `verify-swarms`, `swarms-own` reads Theo's tstack skills, and `full-stop` reads `full-send`.

Skills start in two ways. Most start when you say the phrase in their description, such as "own it, full stop", so one sentence can load two skills. `swarms-publish` and `unslop` start only by name: `/name` in Claude Code, or `$name` in Codex and T3 Code.

Each machine needs Python 3.10 or newer, `gh` logged in as `Kpeguero16`, `uv` to compare the API's venv with its `uv.lock`, and clones of `swarms`, `swarms-framework-docs` and `Swarms-API`, each with `upstream` and `origin` remotes and a `.venv` in each code clone. The API's docs changes go through `gh`, so `swarms-api-docs` needs no clone. It also needs a clone of `Kpeguero16/swarms-tasks`. `SWARMS_MACHINE` names each machine's ledger and cleanup record, and it defaults to `mac` on macOS, `pc` on Windows and `linux` on Linux, so a second Mac sets it to its own name, such as `mbp`, before its first run. The defaults are in `~/Documents/Programming/`, and `swarms-tools` lists the variables that move them. `python3 ~/.agents/skills/swarms-tools/scripts/swarms.py doctor` checks the `gh` login, every target's clones and remotes, each venv, the tasks root and the skills clone that `~/.agents/skills/swarms-tools` links to, from whatever folder it runs in.

## Instruction files

Three files, so house rules stay out of my other projects:

- [`global/AGENTS.md`](../global/AGENTS.md) is how I work, for both harnesses on every machine. Its last line points to the house rules for sessions in a Swarms repo.
- [`swarms/RULES.md`](../swarms/RULES.md) is my house rules for Swarms work. It never repeats Kye's own `AGENTS.md` and `CLAUDE.md`, which agents read in the worktree. In Claude Code, the session hook prints it at the start of a session whose folder has a remote on one of the four Swarms repos, and prints nothing anywhere else. A test keeps it under the hook's 10,000-character limit.
- `AGENTS.md` at the root describes this repo only.

[`swarms/rules.lock`](../swarms/rules.lock) records, per target, the commit at which I last reviewed each repo's upstream guidance. `swarms.py rules` prints what changed since. Moving the lock is a PR to this repo, made with `swarms.py rules --update` in a worktree, since it refuses to write the installed clone's lock. The PR also changes a profile or check when the new guidance needs it.

The installer adds `@~/skills/global/AGENTS.md` to `~/.claude/CLAUDE.md`, in place of an older import of the root `AGENTS.md`, and keeps the rest of the file. It links `~/.codex/AGENTS.md` to `global/AGENTS.md`. On Windows without Developer Mode a file symlink isn't allowed, so it copies the file instead, and `doctor` fails once the copy is out of date.

## Checks

```bash
python3 scripts/check_skills.py            # frontmatter, invocation settings, links, swarms.py calls, writing rules
python3 -m unittest discover -s tests      # the swarms-tools CLI, the guard hook and the installer
```

CI runs both on every pull request and every push to `main`, on Linux, macOS and Windows. A skill folder with its own `LICENSE` is someone else's, and the writing check leaves its text as upstream wrote it.
