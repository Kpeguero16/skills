# Swarms contribution workflow

The skills, CLI and guards that find, prove, post and track Khalil's pull requests to the Swarms repos that Kye maintains.

## Language

### Where the work goes

**Swarms**:
The whole programme of work for Kye across every repo. Never one repo.
_Avoid_: using "swarms" for the framework repo alone

**Target**:
A code repo together with the docs repo that describes it. Work is picked, proved, posted and counted per target.
_Avoid_: repo (a target is two repos), project, track

**Framework**:
The target made of `kyegomez/swarms` and `swarms-framework-docs`.
_Avoid_: swarms, master repo, main repo

**API**:
The target made of `The-Swarm-Corporation/Swarms-API` and `swarms-api-docs`.
_Avoid_: Swarms API repo, the backend

**Code repo**:
The repo of a target that holds the software.

**Docs repo**:
The repo of a target that holds its published documentation.

**Code tree**:
A clone or worktree of a target's code repo, on any machine. It's known by a remote that names the code repo, or failing that by the marker file its profile names.
_Avoid_: checkout, clone (a worktree is a code tree too)

**Mix**:
The share of code PRs opened that go to each target, measured per day and reported over seven days. Docs PRs don't count. The goal is half API, 5 in every 10.
_Avoid_: quota, split, 50/50 rule

### Whose rule it is

**Upstream guidance**:
The contribution rules Kye keeps in a target's own files, such as its `AGENTS.md` and `CLAUDE.md`.
_Avoid_: Kye's rules (also used for things he said aloud), master docs

**House rules**:
Khalil's own rules for Swarms work that upstream guidance doesn't state: what merges, who approves what, and known noise.
_Avoid_: my layer, swarms rules, AGENTS.md rules

**Profile**:
The one file per target that holds every fact the checks need about it, including any copy of upstream guidance a check depends on. The lock is the one exception.
_Avoid_: config, constants

**Lock**:
`swarms/rules.lock`, one file for every target: the commit of each repo at which Khalil last reviewed its upstream guidance. Only a PR to the skills repo moves it.
_Avoid_: baseline, snapshot

**Rules watch**:
The check that compares upstream guidance with the version last reviewed, and flags any change before a PR posts.
_Avoid_: drift check, sync

### How an item moves

**Lead**:
A short candidate for work that the picks run found by reading, not yet proven.
_Avoid_: brief, opportunity, candidate

**Item**:
A lead Khalil has picked to run. One owner thread carries it to a posted PR or drops it.
_Avoid_: task, ticket

**Item spec**:
The written statement of an item's proven problem, the exact change, its limits and why Kye would merge it, agreed before any code is written.
_Avoid_: brief, plan, handoff

**Direction gate**:
Approval of the current direction revision before coding or opening an issue. Four approvals or Khalil's decision on a qualifying split pass it. Escalations also need his approval.

**Council**:
Four independent reviewers who judge an item's direction.

**Seat**:
One review assignment, Proof, Kye's seat, Minimalist or Portfolio. Sol names a model.

**Round**:
One pass of the council on one direction revision. It opens when every seat due has been dispatched and closes when each has a verdict. A final ruling is part of round three, not a new round.

**Direction revision**:
The hash of the whole spec and item facts, including target, base and estimated lines. Recording a new issue's number leaves it unchanged. The issue text revision hashes the draft separately.

**Council record**:
The item file, dispatches, saved verdicts and Khalil's decisions in the task folder.

**Escalation**:
A separate request for Khalil to approve a direction after council review because of cost, risk or an explicit request.

**Text gate**:
Khalil's approval of a PR's exact title and body. Posting happens only after it.
_Avoid_: full stop, PR approval, gate 2

**Text gate record**:
The publish manifest, the title and body files it names, the gate question as Khalil saw it and the hashes of what he approved, in the task folder.
_Avoid_: manifest (one file of the record), approval file

**Owner thread**:
The one thread that carries an item through both gates.

### Where the records live

**Tasks root**:
The clone of the private repo `Kpeguero16/swarms-tasks`, one per machine, that holds the reports, leads, item specs, PR text, evidence and ledger for all targets.
_Avoid_: tasks folder (the old one inside the swarms clone)

**Ledger**:
The record of every picked item and posted PR, with its target and what became of it.
_Avoid_: outcomes file, tracker

### How results are counted

**PR total**:
Every PR Khalil has merged across both targets, code and docs. It is the public merged PRs plus the private count, as on Khalil's portfolio.
_Avoid_: contributions, PR count

**Private count**:
The number of PRs merged into the API's code repo, which is private. It is only ever a number and a date, never a list of titles or links.
_Avoid_: hidden PRs, private PRs
