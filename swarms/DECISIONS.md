# What Kye said

Dated notes on what Kye said or did that shaped the house rules and the skills. The rules and skills keep the rule. This file keeps why, so a rule can be checked against what he said when it starts to look wrong.

Upstream guidance isn't here. It lives in each target's own `AGENTS.md` and `CLAUDE.md`, and `swarms.py rules` shows what changed in it since the lock.

A source of "recorded in skills commit `<sha>`" means the commit that added the note names no meeting, comment or PR. Before 2026-12-07 these notes sat inside `swarms/RULES.md` and `skills/swarms-picks/SKILL.md`.

| Date | What Kye said or did | Where it shows up | Source |
| --- | --- | --- | --- |
| Before 2026-11-04 | Kept `Agent.run_batched` when a PR deleted it for having no internal callers. It had docs, a bug-fix history and tests. | House rules: "No internal callers" isn't enough | Recorded in skills commit `785a3fd` |
| 2026-10-29, 2026-11-09 | Flagged long tests: 50 test lines for a 5-line fix only adds code. | `swarms.py test-budget`, house rules | Recorded in skills commit `6a6de98` |
| 2026-11-20 | Asked for an issue behind every PR, so people can see what each contributor is working on. In meetings he has asked contributors to open more issues, so he isn't the only one. | House rules: every PR has an issue; `publish check` | Recorded in skills commit `8db65e5` |
| 2026-11-21 | Merged the ten `trace_run` PRs, each a separate PR that deleted lines or edited a line in place, on the same day. | Picks source g): siblings that delete or edit in place are listed as separate items | Recorded in skills commit `7e159f8` |
| 2026-11-22 | Merged none of the five PRs that each added their own copy of a duplicate-name check, or the sixth that added a helper for three older copies. He wanted one helper. | `swarms.py copies`, house rules, picks source g) | Recorded in skills commit `7e159f8` |
| 2026-11-23 | Missed #3707 because its title, copied from his issue, described a result instead of the change. | House rules: PR titles | Recorded in skills commit `c543d9b` |
| 2026-11-23 | Said the reworked duplicate-name PR still needed work, because it called an existing function that does something else. | Picks source g): the helper is a new function named for what it checks | Recorded in skills commit `de52399` |
| 2026-11-24 | Said the new `check_duplicate_agent_names` looked mergeable. | Picks source g) | Daily Swarms Team Call, 2026-11-24 |
| 2026-11-24 | Called the `ReasoningAgentRouter` usage PR not mergeable, because it added up every run's tokens itself instead of calling the usage method of the class it routes to. | Picks source g): a wrapper's new method calls the wrapped object's method | Daily Swarms Team Call, 2026-11-24 |
| 2026-11-24 | Said he would post 10 to 20 framework issues that day. | Picks source c): his issues from the last 3 days rank with his direct requests | Daily Swarms Team Call, 2026-11-24 |
| 2026-11-24 | Asked for deletions in tests and examples too, saying there are many of each. Is keeping the prompt files until they move to the marketplace. | Picks source e) | Recorded in skills commit `de52399` |
| 2026-11-24 | Called making the main swarm architectures run faster a big priority, naming `ConcurrentWorkflow`, `SequentialWorkflow` and `HierarchicalSwarm`. | Picks source j) | Recorded in skills commit `de52399` |
| 2026-11-26 | Said taking older issues whose only PRs are outside contributors' is fine when no new issues are open, and that he rarely merges a PR from someone who isn't a daily contributor, and an old one even less often. The record agreed: of the 112 outside PRs that waited 7 days unmerged between 2026-09-07 and 2026-11-26, 8 merged later. | `swarms.py outside-claims`, picks source c) | Recorded in skills commit `57a9f8f` |
| 2026-12-07 | Required a `swarms-api-docs` PR beside each API PR that changes the API, linked on a `Docs:` line, and dropped the docs issue after the merge. He moved the PR template to `.github/pull_request_template.md` and removed the Docs Check workflow, so review enforces it. Moved the lock 2026-12-08. | API profile (`docs_rule` `docs-pr-linked`, `body_sections`), `publish check`, `status` signals; the `docs-issues` command is gone | Swarms-API commits `55b8872` and `fb4768e`, 2026-12-07 |
| 2026-12-07 | Renamed `hiearchical_swarm.py` and `hybrid_hiearchical_peer_swarm.py` to the `hierarchical` spelling, and CLAUDE.md follows. Nothing here named the old paths. Moved the lock 2026-12-08. | None | kyegomez/swarms#4114, 2026-12-07 |
| 2026-12-09 | Stopped auto-deploying the API from `main`. Production deploys only when someone runs `deploy/aws/update.sh`, which needs Kye's go-ahead, so a merged API PR isn't live until then, and the ECS image tag names the running commit. Moved the lock 2026-12-12. | None: no skill, check or script runs `update.sh` or says a merged PR is live, and the docs PR still merges right after its API PR | Swarms-API #1250 (`be70b4e`), 2026-12-09 |
