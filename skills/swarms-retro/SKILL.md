---
name: swarms-retro
description: Weekly retro on the swarms workflow. Reads the ledger, the week's reports and the week's Claude and Codex transcripts, then proposes up to three changes to skills, scripts or AGENTS.md for Khalil to approve. Use when the user says "swarms retro", or from the weekly scheduled task.
---

# Swarms retro

Once a week, find what cost the most and propose up to three changes to the setup. Propose, don't edit: a change to a skill changes every later run, so I approve each one.

`$T` is `../swarms-tools/scripts/swarms.py`, next to this skill's folder. `<tasks>` is the tasks root, `SWARMS_TASKS` or else `~/Documents/Programming/swarms-tasks`. Run `python3 $T tasks pull` before reading it.

## 1. Read

- `python3 $T ledger sync`, then `python3 $T ledger stats --days 7 --repo all` and `--days 30 --repo all`. The ledger is the union of every machine's file in the tasks root, so every machine's rows are in it. The stats start with the mix, code PRs per target, and a table of each repo's merge rate and median hours to merge: Swarms, Swarms docs and Swarms API. Then come which types, sizes and sources merged this week, which stalled, and what Kye said when he declined or asked for changes. The stats also list merged PRs that were reverted, or that someone's fix changed within 14 days. Read each pair: a real one is the costliest outcome there is, and the rule also catches unrelated edits.
- Ledger rows listed this week with no PR. Find out why from the lead in `<tasks>/leads/<date>/` and the owner thread. For the ones others took first, note how long after the issue they opened their PR.
- Items dropped at the spec step, which the stats list with their reasons and, when the API has any, the count per target. Read each item's `<tasks>/<slug>/DROPPED.md`. A drop costs a spec step but no PR, so many drops from one lead source point at a ranking miss.
- `python3 $T transcripts --days 7 --add <file> <file>`, with one file per other machine. In T3, `t3_environment_links` lists the linked machines. For each one, `delegate_task` with its `environmentId` runs `swarms.py transcripts --days 7 --json -` from that machine's copy of `swarms-tools` and replies with the JSON, which you save here. Put every file after a single `--add`, because a repeated flag keeps only the last one. Name each machine you couldn't reach in the report, and say its sessions are missing. Read the worst five sessions where it matters: the errors, commands repeated by hand, and places where I corrected the agent. Note any mistake made in two sessions.
- `python3 $T kye-edits --days 7` for each target: what Kye changed in my PRs before merging them. The same correction in two PRs is a mistake made twice.
- `python3 $T rules --days 7`: how long each upstream guidance change waited from its commit to the lock move that reviewed it. Put the lines in the report's first section.
- Missed branch cleanups. For each machine in the table under Scheduling in `../swarms-prune/SKILL.md`, look for `<tasks>/spring-cleaning/<date>-<machine>.txt` from the last 7 days. A run that deleted nothing writes no file, so when there is none, find that machine's prune task with `list_scheduled_tasks` and read its thread's last run with `t3_thread_read`, passing `environmentId` for another machine. Report the machine when the task is missing or paused, or no run finished this week. If you can't reach it, say its cleanup is unconfirmed.
- This week's `<tasks>/pr-status/` and `<tasks>/daily-opportunities/` reports: run times, Gaps sections and failures.
- The current skills and AGENTS.md.

## 2. Look for

In this order:

1. **A mistake made twice.** The fix is a check: a `swarms.py` command or flag, a lint rule, a test, or a `publish` check.
2. **Ranking misses.** Items ranked high that stalled or were declined, or kinds of work that merged that the picks skip. The fix is a ranking rule in `swarms-picks`.
3. **Expensive work.** Long sessions, and gh or scanning work done by hand that a command could do.
4. **Rules that change nothing.** A line in a skill or AGENTS.md that no session needed, or that a script now enforces. The fix is deleting it.
5. **Missing information.** Something an agent needed and couldn't reach.

## 3. Rules for a proposal

- It traces to something observed: a ledger row such as `kyegomez/swarms#3166`, or a transcript path and what happened there. One odd session is an anecdote, not a rule.
- A check beats a rule. Write a rule only for a judgment call no script can make.
- It says how it will be tested before it ships: replay a saved day's inputs through the changed skill and compare the output, or run the new check against the session that failed.
- Deleting text beats adding it.

## 4. Write

Write `<tasks>/retro/<date>.md`, run `python3 $T tasks sync`, and give the file as your final message:

```
# Swarms retro, <date>
<PRs merged this week, merge rate and median hours per repo (Swarms, Swarms docs, Swarms API), against the last 30 days, the week's mix, the items dropped at the spec step, and how many were reverted or changed by a later fix>
<Each machine whose sessions are missing, and each machine that missed its branch cleanup or couldn't be checked>

## Proposals
### 1. <the change in a few words>
- Evidence: <ledger rows or transcript paths, and what happened>
- Change: <the file and the edit; a diff when it's short>
- Kind: check, ranking, deletion or rule
- Test: <how it will be shown to work before it ships>

## Seen, no change yet
<Things seen once, or that need more weeks of data.>
```

Then ask me with the question tool which proposals to make. For each one I approve, work in a new worktree of the skills repo (`Kpeguero16/skills`), make the change, run `python3 scripts/check_skills.py` and `python3 -m unittest discover -s tests`, run the test the proposal named, and open a PR with `file-pr`.

## Council decisions

Each week match Kye's closes to item.json through the ledger. Compare his reason with each seat's verdict, evidence and outcome on the approved revision. Report recurring misses by seat and propose a specific brief change. Count missing records separately. After two weeks compare Kye's closes with all code PRs he decided. If the share exceeds 12%, return direction approval to Khalil until the briefs are fixed.
