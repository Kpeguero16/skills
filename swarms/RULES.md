# House rules for Swarms work

These are my rules for work on Kye's repos. Kye's upstream guidance lives in each repo's `AGENTS.md` and `CLAUDE.md`. Read those files in the worktree, at its base commit, before writing code or PR text. This file adds to them and never repeats them, so a rule you don't find here may still be in them. The checks keep their own copy of what they need from those files in each target's profile, `swarms/profiles/<target>.json`, and `swarms.py rules` shows what he changed since I last reviewed it. Why a rule here exists, with the date Kye said it, is in `swarms/DECISIONS.md`.

## Targets

| Target | Code repo | Docs repo | Base |
| --- | --- | --- | --- |
| Framework | `kyegomez/swarms` | `The-Swarm-Corporation/swarms-framework-docs` | `master`, docs `main` |
| API | `The-Swarm-Corporation/Swarms-API` | `The-Swarm-Corporation/swarms-api-docs` | `main` |

The Mac clones are in `~/Documents/Programming/`, one folder per repo. `swarms-tools` lists the variables that point elsewhere. In `swarms`, `swarms-framework-docs` and `Swarms-API`, `upstream` is Kye's repo and `origin` is my fork. The skills and `swarms.py` cover both targets.

## The main clones

- Other sessions and scheduled jobs share the main clones. Run no git there except `fetch` and `worktree`. In Claude Code, `claude/hooks/guard.py` blocks the rest in every target's clones.
- The one exception is `swarms.py prune`, run by the `swarms-prune` skill. It deletes merged branches, finished worktrees and stale tracking refs in the main clones. Run it, never those git commands by hand.
- Work in a T3 worktree or a detached worktree in a temp folder. `swarms-tools` makes and removes them.
- Local base branches are often behind. Start from `git fetch upstream <base>` and `upstream/<base>`.
- Push from a T3 worktree with `git push origin HEAD:refs/heads/<branch>`, in its own call after the commit or rebase, and don't rename the worktree's branch. T3 has replaced worktrees after a rename.
- The tasks root, a clone of my private `Kpeguero16/swarms-tasks` (`SWARMS_TASKS`), holds the daily reports, leads, item specs, PR texts, evidence and the ledger. `swarms.py` pulls it before reading and pushes after writing.

## What merges

What counts is merged PRs, and Kye is the only one who merges. I open 5 to 10 a day.

- Small PRs. Under 100 changed lines usually merge within a few hours, and bigger ones take a day or more. `swarms.py ledger stats` has the current numbers.
- Framework and API work, and deletions.
- A test budget. A PR's non-blank test lines stay within the budget the target's profile sets, which `swarms.py test-budget` checks.
- One helper, not copies. When several places need the same new logic, one PR adds a shared helper and calls it from each place. Sibling PRs are for fixes that delete or edit lines in place. `swarms.py copies` checks this, and so does `publish check`.
- "No internal callers" isn't enough to delete public API that has docs, a bug-fix history and tests. Lead with what's wrong with the code.
- Tests that call a real model stay, even when they fail in CI for lack of a key. Kye closed #4085, which deleted some, saying he needs those suites. Don't delete them or make them skip without a key.

## PRs

- Titles follow Kye's WARP format. The description says what the change does to the code in plain words. For a new class member, put the class in the symbol slot and name the kind of member, such as `[FEAT][IterativeReflectiveExpansion][Add a usage method]`. A fix leads with the corrected behavior, and keeps a short "instead of" clause when it names the old bug. Don't copy an issue title that describes a result.
- Labels, the issue link and the disclosure line follow the target's profile, which `publish check` enforces and quotes in each `FAIL` line. After any labels line, a body opens with the problem as a user would see it, then the fix, then the evidence: the check that fails on the base and passes on the branch, or for a deletion, the search that shows nothing uses it.
- Only the models in the profile's `models.accepted` work on a branch, on all four repos. A rebase counts, and so does a one-line fix: Kye closed eight PRs on 2026-12-21 that Sonnet had mostly only rebased. Start threads on the model `swarms.py models --start` prints. `swarms.py models` checks a PR or a tree, and in Claude Code the guard hook runs it on every push. Codex has no hook, so run it there before each push. When it fails, redo the work on an accepted model. Never remove or change a credit to pass.
- Every PR has an issue, so people can see what I'm working on. The owner thread opens it after the direction gate. The framework's docs PR names the issue as `kyegomez/swarms#N`, and the API's names its API PR. A security fix gets no public issue. `publish check` fails a framework PR that doesn't close an open issue.
- Drop unreproducible items with evidence in DROPPED.md and the ledger. Before coding or opening an issue, run swarms-council. Four independent approvals pass the current direction revision. I decide qualifying splits. I also approve escalations for public API changes, new dependencies, changes over 100 lines, client-visible security changes and "own it, ask me".
- I approve each new issue's exact text while coding proceeds. A wording change needs fresh text approval. A behavior change returns to council. Before pushing or asking the text gate question, check direction again and require the recorded issue or security exemption.
- No PR goes public until I've approved its exact title and body at the text gate, whatever its size. Sol reviews the code and the text first, but Sol's approval never posts a PR. `publish approve` takes the text gate question, which must show every title and body in full, and my reply, word for word. `publish check` and `post` refuse a task folder without them. "Own it, full send" runs the same two gates as "own it": the `full-send` skill's permission to post and merge never applies to Swarms work.
- After a PR is posted, give me its title on one line and the URL on the next, for the Swarms Discord channel. A security PR goes only to "#management or product channel only", never to a public channel.

## Known noise

- Some `kyegomez/swarms` CI jobs fail on master too. A failing job counts against a PR only when the same job passes on master.
- "Bounty guard" in the framework docs repo has failed on every PR since 2026-10-28 without running a step. It never blocks a PR.
- A gh error saying `can't assign requested address` means the Mac ran out of local ports. Wait a minute and run the command once more.

## Running code

- Framework: follow the `verify-swarms` skill. Never import swarms without `SWARMS_TELEMETRY_ON=false`, because an older base or PR head sends telemetry when it's unset. Prove changes offline. A real model call needs my yes for that run, under the paid-run rule in `global/AGENTS.md`.
- API: starting the server, or running anything that loads its `.env`, needs my yes for that run under the same rule, because its keys bill real credits.

## T3 scheduled tasks

- `fixed_time` repeats weekly, and there's no run-once type. A one-off job pauses itself as its last step, even after a failure, with `schedule_task` and `enabled=false`. Put the task's ID in its prompt.
- A run missed by more than 10 minutes moves to the next occurrence without a word. Give one-off jobs a date check.
- Bind a scheduled job to a thread that will still exist when it runs.
