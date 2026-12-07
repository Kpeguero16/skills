# House rules for Swarms work

These are my rules for work on Kye's repos. Kye's own rules live in each repo's `AGENTS.md` and `CLAUDE.md`. Read them in the worktree, at its base commit, before writing code or PR text. This file adds to them and never repeats them, so a rule you don't find here may still be in his.

## Targets

| Target | Code repo | Docs repo | Base |
| --- | --- | --- | --- |
| Framework | `kyegomez/swarms` | `The-Swarm-Corporation/swarms-framework-docs` | `master`, docs `main` |
| API | `The-Swarm-Corporation/Swarms-API` | `The-Swarm-Corporation/swarms-api-docs` | `main` |

The Mac clones are in `~/Documents/Programming/`, one folder per repo. Set `SWARMS_REPO` and `SWARMS_DOCS_REPO` when the framework clones live elsewhere. In `swarms`, `swarms-framework-docs` and `Swarms-API`, `upstream` is Kye's repo and `origin` is my fork.

The skills and `swarms.py` handle the framework only. API PRs are done by hand until the API profile lands.

## The main clones

- Other sessions and scheduled jobs share the main clones. Run no git there except `fetch` and `worktree`. In Claude Code, `claude/hooks/guard.py` blocks the rest in the framework clones.
- Work in a T3 worktree or a detached worktree in a temp folder. `swarms-tools` makes and removes them.
- Local base branches are often behind. Start from `git fetch upstream <base>` and `upstream/<base>`.
- Push from a T3 worktree with `git push origin HEAD:refs/heads/<branch>`, and don't rename the worktree's branch. T3 has replaced worktrees after a rename.
- `tasks/` in the swarms clone is git-ignored. It holds the daily reports, leads, item specs, PR texts and the outcomes ledger.

## What merges

What counts is merged PRs, and Kye is the only one who merges. I open 5 to 10 a day.

- Small PRs. Under 100 changed lines usually merge within a few hours, and bigger ones take a day or more. `swarms.py ledger stats` has the current numbers.
- Framework and API work, and deletions.
- A test budget. Kye flagged long tests on 2026-10-29 and 2026-11-09, since 50 test lines for a 5-line fix only adds code. A PR's non-blank test lines stay within the larger of 20 and its non-blank lines under `swarms/`, which `swarms.py test-budget` checks.
- One helper, not copies. When several places need the same new logic, one PR adds a shared helper and calls it from each place. Kye merged none of the five PRs of 2026-11-22 that each added their own copy of a duplicate-name check. Sibling PRs are for fixes that delete or edit lines in place. `swarms.py copies` checks this, and so does `publish check`.
- "No internal callers" isn't enough to delete public API. Kye kept `Agent.run_batched`, which had docs, a bug-fix history and tests. Lead with what's wrong with the code.
- A framework docs PR goes out with its code PR, never alone.

## PRs

- Titles follow Kye's WARP format. The description says what the change does to the code in plain words. For a new class member, put the class in the symbol slot and name the kind of member, such as `[FEAT][IterativeReflectiveExpansion][Add a usage method]`. A fix leads with the corrected behavior, and keeps a short "instead of" clause when it names the old bug. Don't copy an issue title that describes a result. Kye missed #3707 on 2026-11-23 because its title, copied from his issue, did that.
- A framework body starts with the labels line Kye's `AGENTS.md` asks for, which `publish check` enforces. It then opens with the problem as a user would see it, then the fix, then the evidence: the check that fails on the base and passes on the branch, or for a deletion, the search that shows nothing uses it. Use `Closes #N` for the issue.
- Every PR has an issue, so people can see what I'm working on. Kye asked for this on 2026-11-20. The owner thread opens it after the direction gate. The docs PR names the issue as `kyegomez/swarms#N`. A security fix gets no public issue. `publish check` fails a framework PR that doesn't close an open issue.
- No issue is opened and no code is written for an item until I've approved its item spec and issue text at the direction gate. A security fix, or an item from an existing issue, shows me the spec alone. An item whose problem can't be reproduced is dropped before that, with the reason in its `DROPPED.md` and the ledger.
- No PR goes public until I've approved its exact title and body at the text gate, whatever its size. Sol reviews the code and the text first, but Sol's approval never posts a PR. `publish approve` takes the text gate question, which must show every title and body in full, and my reply, word for word. `publish check` and `post` refuse a task folder without them. "Own it, full send" runs the same two gates as "own it": the `full-send` skill's permission to post and merge never applies to Swarms work.
- After a PR is posted, give me its title on one line and the URL on the next, for the Swarms Discord channel. A security PR goes only to "#management or product channel only", never to a public channel.

## Known noise

- Some `kyegomez/swarms` CI jobs fail on master too. A failing job counts against a PR only when the same job passes on master.
- The label workflows in `kyegomez/swarms` have failed at startup since 2026-12-03, so the labels line in the body is all Kye sees.
- "Bounty guard" in the framework docs repo has failed on every PR since 2026-10-28 without running a step. It never blocks a PR.
- A gh error saying `can't assign requested address` means the Mac ran out of local ports. Wait a minute and run the command once more.

## Running code

- Framework: follow the `verify-swarms` skill. Never import swarms without `SWARMS_TELEMETRY_ON=false`. Master has had telemetry off by default since #3915 (2026-11-30), but an older base or PR head still sends it when the variable is unset. Never call a real model.
- API: don't start the server or run anything that loads its `.env`, since its keys bill real credits. Ask me first.

## T3 scheduled tasks

- `fixed_time` repeats weekly, and there's no run-once type. A one-off job pauses itself as its last step, even after a failure, with `schedule_task` and `enabled=false`. Put the task's ID in its prompt.
- A run missed by more than 10 minutes moves to the next occurrence without a word. Give one-off jobs a date check.
- Bind a scheduled job to a thread that will still exist when it runs.
