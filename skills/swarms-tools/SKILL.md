---
name: swarms-tools
description: Reference for swarms.py, the command-line helper the swarms skills share for PR facts, worktrees, offline proof runs, code scans, the ledger and publishing. Use when a swarms skill points here, or when you need one of those facts about kyegomez/swarms or swarms-framework-docs and would otherwise write the gh queries or scanners by hand.
---

# Swarms tools

`scripts/swarms.py` in this folder does the parts of the swarms work that need no judgment. Call it instead of writing gh loops, scanners or date math by hand. It needs Python 3.10 or newer and `gh`, has no other dependencies, and runs on macOS and Windows.

Run it as `python3 <this folder>/scripts/swarms.py <command>`, or `py -3 ...` on Windows. In Claude Code this folder is `${CLAUDE_SKILL_DIR}`. Other swarms skills reach it at `../swarms-tools/scripts/swarms.py`, next to their own folder.

## Targets

A target is a code repo and the docs repo that describes it. Each target's repos, base branches, folders, title types and labels live in `swarms/profiles/<target>.json` at the root of the skills clone, and `swarms.py` reads them from there, so it stops with a message naming that folder when the skills are installed as copies instead of links to the clone. The targets are `framework` (`kyegomez/swarms`) and `api` (`The-Swarm-Corporation/Swarms-API`).

Every command takes `--target NAME`. Without it, the target is the one whose code or docs repo a remote of the working tree names, or of `--tree` when the command has one. Outside any target's tree it is `framework`. An unknown name fails with a list of the known ones. The `--repo swarms` choice means the target's code repo.

`status`, `ledger sync` and `doctor` cover every target, whichever one the command names. They read each PR's facts from the profile of the repo it's in. `rules` covers every target too, unless `--target` names one.

## Commands

| Command | What it does |
| --- | --- |
| `doctor` | Read-only checks: gh login and rate limits, every target's code and docs clones and their remotes, each target's venv, and the tasks root, which fails unless it's a clone of `Kpeguero16/swarms-tasks`. Run it first when anything looks off. |
| `today [--date D]` | The local-midnight range for `gh search --created`. Each end gets its own UTC offset, so DST days work. |
| `discord [--date D] [--out F]` | The Discord lists of PRs opened that day, one per target, since each target has its own channel: its code repo and its docs repo, escaped, one section per repo. Security PRs, by a `[SECURITY]` title or the `security` label, leave those lists for a last one, for the management channel. Each channel's list is written beside `F` as `<name>-<channel>`: `list-framework.md`, `list-api.md` and `list-management.md`. A list of 2,000 characters or more is split at line breaks into messages under 2,000, the next ones as `<name>-<channel>-2`, `-3`. On stderr, the characters per message in each channel, the PR count per repo and the day's mix, and `OVER THE LIMIT` when one line alone is too long. |
| `prs-today --out DIR [--date D]` | Facts JSON for each PR opened that day in every target's code and docs repo, one file per PR, named `<short>-<n>.json` after the repo's `short` in its profile. |
| `checkout --run DIR [3166 docs#400 master SHA]` | Detached worktrees under DIR at each PR head and its merge base, with one fetch per clone. A merged PR's base is the base branch as it was before the merge commit. With no targets it uses every facts JSON in DIR, each PR from its own repo's clone and base branch, whatever target the command names. |
| `cleanup --run DIR` | Removes every worktree under DIR from every target's clones, then DIR. It touches no other worktree. |
| `run --tree T [--log F] -- CMD` | Runs CMD in T with the pinned offline environment, after checking that the target's package (`swarms` or `api`) comes from T. `python`, `pytest`, `black` and `ruff` run from the venv in the target's code clone. In an API tree it also blanks every variable with a `KEY`, `KEYS`, `TOKEN`, `SECRET`, `PASSWORD` or `DSN` part in its name, and refuses to start when a `.env` exists in T's `api/`, in T or in a folder above T. |
| `prove --base B --head H [--copy F...] [--evidence DIR] -- CMD` | Runs CMD in both trees, as `run` does, with the target taken from H. It prints `PROOF` and exits 0 only when CMD fails on base and passes on head. |
| `test-budget [N] [--tree T] [--base REF]` | Non-blank test lines added, against the larger of 20 and the non-blank lines added under the target's source folder (`swarms/` or `api/`), for PR N or for T's commits since `upstream/<the target's base branch>`. Exits 1 when the tests are over. |
| `copies [N] [--tree T] [--base REF] [--allow NAME...]` | Functions that PR N or T's commits add under the target's source folder when the same name is already defined in another file on the base, added by another of my open swarms PRs, or added to two files at once. A private or module-level function is compared with all three, and a public method only with the open PRs and the change itself, since classes share names like `run`. Exits 1 on any finding. The fix is one shared helper that every place calls, in one PR, never a new name for the copy. `publish check` runs it too. |
| `style [N] [--tree T] [--base REF] [--all PATH...] [--only KIND]` | The style rules in the swarms `CLAUDE.md`, checked on the lines that PR N or T's commits add: a backtick in a docstring, a comment block or a divider comment, and under the target's source folder a new definition with no docstring, or with a parameter or return value that has no type. Each finding names the fix. Exits 1 on any finding. `--all` checks every line of the paths inside T, which lists old code to clean up, and `--only` keeps one kind: `backtick`, `comment`, `docstring` or `type`. |
| `status [--out F]` | Facts, signals and a verdict hint (wait, nudge, rebase, rework, close) for every open PR, with its target, plus PRs merged in the last 24 hours. On a target whose profile says `"ci": "none"` (the API), checks count neither for nor against a PR. A profile whose `labels.ai` is null gets no missing-label signal. On a profile whose `docs_rule` is `docs-pr-linked` (the API), a code PR's signals say what its `Docs:` line says or that it has none, or for a security PR that the line isn't the profile's `security_docs_line`, and a docs PR whose code PR was closed without merging gets the hint `close`. The `Code PRs opened in the last 7 days` line is the mix: code PRs per target, docs PRs left out. |
| `ci N [--repo docs] [--wait [MINUTES]]` | For each failing check on the PR, the failing tests and lint findings that the same job didn't have on the base commit the run tested, as named in its log's merge line. Only `RESULT clean` exits 0. `--wait` first waits for running jobs to finish, checking every minute for up to 20 minutes. `RESULT pending` means a job is still running, so run it again when the watch reports. `RESULT unknown` means a log named nothing or a job had no base run, so read that job yourself. |
| `snapshot --dest DIR` | Fresh shallow clones of both repos' default branches. |
| `scan NAME... --tree T [--docs D]` | Where each identifier appears: swarms, tests, examples, docs. |
| `unused PATH... --tree T [--docs D]` | Functions, classes, methods, constants and `self.` attributes that nothing reads. |
| `leads PATH... --tree T [--select RULES] [--limit N]` | What ruff finds with rules the swarms lint job doesn't run: a parameter a method never reads, a dropped exception, a mutable default argument and a loop closure. It uses ruff from the swarms venv, from PATH or through `uvx`. |
| `merged [--days N] [--repo docs] [--type T...]` | Every PR merged in the last N days, anyone's, with the files it touched outside tests and examples. |
| `kye-issues [--hours N] [--now ISO]` | Kye's issues from the last N hours (default 4) that no PR names yet, on every target's code repo. Each line starts with the issue's repo. `--now` answers as of a past time, to replay a day. |
| `kye-open` | Kye's open, unassigned issues in the target's code repo, newest first, each with the open PRs that name it and their authors and sizes. Picks takes API leads from `kye-open --target api` first. |
| `slots TARGET=N... [--total 10]` | Shortlist slots per target by the mix, 5 API in every 10, given each target's real leads. A target with too few gives its spare slots to the others, and an `INFO` line says who fell short and who fills the slots. |
| `outside-claims [--days N]` | Open, unassigned issues whose only open PRs come from outside contributors and are N days old or more (default 7), Kye's issues first. It leaves out an issue that a merged PR names. A daily contributor has merges on 5 or more days in the last 30, and Kye and Khalil always count. It prints who counts today. |
| `competition TERM... [--removed REGEX] [--allow N...]` | PRs that mention the terms, whether each author is a daily contributor or an outside one, the date each PR opened, and whether each removes the same lines. |
| `ledger sync`, `ledger add`, `ledger stats` | The ledger, kept in the tasks root as described under Records. `--ledger FILE` uses that one file instead, with no git. `add` fails for a dropped item (see `ledger reason`), and for a source that isn't one of the `swarms-picks` step 6 forms. Variants such as "Kye issue #N" or "kyegomez/swarms#N" become `issue #N` there and in `sync`. `sync` fills the `later` column for a merged PR that Kye reverted, or whose added lines someone else's fix removed within 14 days, and `stats` counts them. `sync` also marks a listed item `taken` when someone else's PR closes its issue, and `stats` lists those with the hours from the issue to their PR. `stats --add <file>` also counts a ledger file from outside the tasks root, one row per PR or item. `sync` records when each closed PR closed. When Kye closed a PR without a word, the reason column says "closed with no comment from Kye", and no later `sync` replaces a reason once it's stored. `stats` lists every closed PR with its reason. `sync` covers every target's code and docs repos, and a repo that fails gets a `WARN` line and exit 1 while the others still sync. `stats` starts with the mix, code PRs per target over the rows it counts, and a table of each repo's PRs, merge rate and median hours to merge, both whatever `--repo` picks. Its count of items dropped at the spec step gives the count per target when a target other than the framework has one. |
| `ledger unexplained [--since DATE]`, `ledger reason --pr REPO#N --reason TEXT [--dropped] [--force]`, `ledger reason --lead LEAD --reason TEXT` | `unexplained` lists every PR closed since 2026-12-05, or `--since`, that has neither a reason from Kye nor one from Khalil, until one is stored. `reason --pr` stores Khalil's answer for one PR, and refuses to replace a stored reason without `--force`. "Unknown" is stored as `unknown` and counts as answered. `reason --lead` records why an owner thread dropped a listed item, once its `DROPPED.md` is written, and marks the row `dropped`. `reason --pr ... --dropped` does the same for an owner thread started from a PR. `sync` keeps a dropped row dropped unless its PR merges, `add` refuses a lead whose issue number or slug matches a dropped row, and `stats` lists the drops with their reasons. `--brief` still works as the old name of `--lead`. |
| `tasks pull`, `tasks sync [-m MESSAGE]` | `pull` commits whatever is lying in the tasks root, then rebases it on the remote. `sync` commits and pushes. Run `sync` after writing reports, leads, specs or PR text by hand, and `pull` before reading them. |
| `tasks migrate --source OLD [--ledger-only]` | Runs once per machine. It copies the old tasks folder into the tasks root, leaving behind files over 2 MB and git checkouts, and lists what stayed. Its `daily-opportunities/outcomes.tsv` becomes this machine's ledger file, each row's target taken from its PR's repo. `--ledger-only` moves only the ledger, for a second machine. |
| `rules [--lock F] [--update]`, `rules --days N` | For each target, or the one `--target` names, a line per code and docs repo with the locked commit and the base branch's head, then the diff of each guidance file that changed between them. The guidance files are the ones the repo's block in the profile lists under `guidance`. The lock is `swarms/rules.lock` in the skills clone. `--update` moves it to the heads it printed. It refuses the installed clone's lock, the one every session reads, so run it in a worktree of the skills repo and open a PR. `--days N` prints instead how long each guidance change waited for review: from its upstream commit to the lock move, in this clone's history, that passed it, over lock moves in the last N days. |
| `publish init`, `approve`, `check`, `post` | The publish flow. See the `swarms-publish` skill. `approve` records the upstream commits named by the `rules` lines in the gate question, and `check` fails when a guidance file changed after them. For a `docs-pr-linked` target `check` also holds a code body to the repo's PR template and its `Docs:` line, and a docs PR to its opening line. A security PR's line is the profile's `security_docs_line`, and it has no docs PR. |
| `open-issue DRAFT [--repo code\|docs] [--label L]` | Opens an issue in the target's code repo, or its docs repo with `--repo docs`, from a draft whose first line is the title. It refuses a placeholder, or a 🤖 line that misses what the target's profile asks of it, such as the model ID. `--label` sets a label and can be repeated. It fails and opens nothing when Khalil can't set labels on that repo, instead of opening the issue without them. When Khalil already has an open issue with that title there, it prints `EXISTS` with the URL and opens nothing, so a retry can't post twice. |
| `lint FILE... [--discord]` | Em dashes, curly quotes and unslop's rule 7 words. `--discord` adds the 2,000-character limit. |
| `transcripts [--days 7] [--match swarms] [--json F] [--add F...]` | Claude and Codex sessions from the last N days, the ones with the most errors first. `--json` saves them for another machine (`-` prints them), and `--add` reads what another machine saved, so one retro covers both. |

## Output

Exit 0 is success and 1 is a failed check or missing proof. Exit 2 is a gh error that survived three tries, with backoff, on network errors such as a reset connection; read it before retrying. Exit 3 is a partial publish: some PRs exist, and the `RESULT PARTIAL` line says what's left. Lines that start with `FAIL`, `WARN`, `PASS`, `INFO`, `RESULT` or `PROOF` are meant to be quoted as they are.

## Paths

The defaults are the Mac layout, from each target's profile. Set these to override them, for example on the PC:

| Variable | Default |
| --- | --- |
| `SWARMS_REPO` | `~/Documents/Programming/swarms` |
| `SWARMS_DOCS_REPO` | `~/Documents/Programming/swarms-framework-docs` |
| `SWARMS_API_REPO` | `~/Documents/Programming/Swarms-API` |
| `SWARMS_API_DOCS_REPO` | `~/Documents/Programming/swarms-api-docs` |
| `SWARMS_TASKS` | `~/Documents/Programming/swarms-tasks`, a clone of `Kpeguero16/swarms-tasks` |
| `SWARMS_MACHINE` | `mac` on macOS, `pc` on Windows. It names this machine's ledger file. |

## Records

The tasks root is a clone of the private repo `Kpeguero16/swarms-tasks`, one per machine. It holds the reports, leads, specs, PR text, evidence and the ledger. swarms.py pulls before it reads them, and it commits and pushes after it writes, holding a lock so two commands on one machine take turns. When the other machine pushed first, it rebases and pushes again. A push that still fails prints a `WARN` and leaves the commit for the next write to send. A rebase that stops on a conflict means both machines edited the same file. It aborts the rebase and fails, so fix that file by hand in the tasks root.

Each machine writes only its own ledger file, `ledger/<machine>.tsv`, so the two machines never edit the same lines. Reads take the union of all the files. When two files hold the same PR or item, the copy with the newer `updated` stamp wins, and the older copy fills its empty columns. The `target` column names the profile whose code or docs repo holds the PR. A pick that `ledger add` writes without a PR gets the command's target, and an older row with no PR and no target belongs to the Framework.

Files over 2 MB, such as full test logs, never go into the repo. They stay on the machine that wrote them, listed in `.git/info/exclude`.

## Limits

- `unused` and `scan` count names in text. getattr, string dispatch and framework hooks are invisible to them, so a hit is a lead to read, not proof.
- `leads` reports what a rule matches, not what's wrong. A parameter an interface requires and a `pass` that's meant are both in its list.
- `scan` knows one such reader. `capture_init` reports every constructor parameter by reading it off `self`, so `scan` prints a `WARN telemetry reads` line for a name that is a parameter of a class calling it. That attribute isn't unused.
- `style` reads only what a diff adds, so it never asks for old code to be fixed. It can't judge a comment that narrates the code, a vague name or tight spacing. Those still need a read.
- `status` hints are mechanical. The `swarms-status` skill reads the evidence and decides the verdict.
- In the main clones, only `checkout` and `cleanup` run git, and only `fetch` and `worktree`. Nothing here checks out, stashes or switches a branch there.
- The ledger's `later` column compares lines of text. A fix that removes one of my lines for its own reasons shows up there too, so read both PRs before calling it a miss.

## Changing it

Add a command when agents do the same deterministic work in two sessions. Keep it standard library only. The tests are in the skills repo: `python3 -m unittest discover -s tests`.
