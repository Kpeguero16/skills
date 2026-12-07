# Hackathon skills kit

Written 2026-10-01. Target event: PlutoHacks 2026, November 6 to 7.

## Problem statement

How might we get a team of up to 4 people running Claude Code on Macs from a raw idea to a demo that wins judging in 24 hours, without the agent spending hours on production process?

## Recommended direction

Treat the whole event as prototype mode. The three source repos (pstack, addyosmani/agent-skills, mattpocock/skills) each contain a prototype mode that drops tests, abstractions, and error handling. The kit makes that the default for 24 hours, with one change: the prototype is the deliverable.

The kit ships as a Claude Code plugin. A `SessionStart` hook prints the hack-mode rules and the hours left until the deadline into every session, so nothing is copied into the hackathon project. Curated skills from the three repos cover scoping, shaping, slicing, research, credentials, and handoff. Original skills cover what no source repo covers: writing the demo script first, preparing the pitch, and debugging in the browser.

Browser debugging runs on Copper, a WebKit browser for macOS with a local MCP server. Jev drives the page from a plain-language goal, Claude reads the console and page state to diagnose, and both run inside a subagent so page dumps stay out of the main session. The demo script is stored as a list of Jev goals, so it doubles as the only test suite.

Plumbing is handled by sequence, not by a template. The rules require a deployed "hello world" on a public URL before any feature work, so deploy problems appear in hour 1.

## Decisions made

| Decision | Choice |
|---|---|
| Audience | Me and teammates first, public later |
| Win condition | Win the judging |
| Agent | Claude Code only |
| Platform | Apple Silicon Macs, macOS 14 or later (all teammates confirmed) |
| Stack | Agnostic, general web development, no template |
| Browser tooling | Copper with Jev, falling back to Copper's `browser_*` tools |
| Sources | Vendor and edit, with attribution. All three repos are MIT |

## Event constraints (PlutoHacks guide)

- 24 hours, in person at Broward College, teams of 1 to 4.
- Judging is science-fair style: 3 minutes of presentation and 2 minutes of questions at the table.
- Submission needs a demo video of at most 3 minutes, a Devpost entry, and a GitHub link.
- AI tools are encouraged, but teams must show their own understanding and not rely solely on them.
- Boilerplate is allowed unless the project centres on it. Judges can disqualify for that.
- No rubric and no start or deadline times are published. Best Overall is described as "innovation, execution, and impact".
- Tracks: Best Overall, Best Emergency Preparedness, First Time Hack, Broward Health challenge, UKG GenAI challenge ($500 per member plus an internship). One idea could enter four of them.

## Key assumptions to validate

- [ ] `jev_run` works on a localhost dev server at a useful speed and cost. Test with a one-hour trial on a toy app in week 1. Blocked until a TypeSafe key is obtained.
- [ ] A TypeSafe key can be obtained before the event. Get it in week 1.
- [ ] The `SessionStart` rules stop over-engineering. Run the same small task with and without the plugin, then compare diff size and count of test files.
- [ ] Writing the demo script first cuts scope. In the practice run, count features built that never appear in the demo.
- [ ] Deploy-first keeps plumbing under one hour without a template. Time it in the practice run on a less familiar stack.
- [ ] A teammate can install the plugin and connect Copper in under 10 minutes. Have one do it cold.
- [ ] Copper stays stable through a multi-hour session. Watch for this in the practice run.

## MVP scope

| Part | Contents | Source |
|---|---|---|
| Hooks | `SessionStart` (hack-mode rules plus hours left), `git-guardrails` | pstack principles `laziness-protocol`, `subtract-before-you-add`, `experience-first`, `never-block-on-the-human`; mattpocock |
| As-is | `grilling`, `research`, `wizard`, `unslop` | mattpocock, pstack |
| Edited | `prototype` (variants become the product), `to-tickets` (local file, no tracker), `handoff` (saves into the repo) | mattpocock |
| Original | `demo-first`, `pitch`, `web-debug`, `demo-check`, `preflight` | new |
| Subagent | `browser-debugger` | new |

Notes on the originals:

- `demo-first` runs in hour 0. It checks the idea against every prize track, writes the 3-minute demo script, and cuts anything that is not a beat in it.
- `web-debug` reproduces with a Jev goal, collects console messages and the server log, tests one hypothesis at a time, reruns the same goal, and confirms by re-reading the page. Jev's "DONE" is a claim and is never trusted alone.
- `demo-check` runs the demo script beats as Jev goals after each slice and before submitting.
- `pitch` prepares seed data, the table demo, the 3-minute video, the Devpost text, and a one-page "how it works" with a quiz for each teammate, because judges ask questions.
- `preflight` runs the day before. It checks Copper, Jev readiness, git, and deploy logins.

Layout:

```
.claude-plugin/plugin.json, marketplace.json
skills/<name>/SKILL.md
agents/browser-debugger.md
hooks/hooks.json, session-start.sh
rules/hack-mode.md
CREDITS.md
```

Schedule:

1. Week 1 (October 1 to 7): move `unslop` into `skills/`, plugin skeleton, `SessionStart` hook and rules, TypeSafe key, the Jev trial.
2. Week 2 (October 8 to 14): as-is skills, the three edits, `git-guardrails`.
3. Week 3 (October 15 to 21): `web-debug`, `browser-debugger`, `demo-check`.
4. Week 4 (October 22 to 28): `demo-first`, `pitch`, `preflight`, then a timed 6 to 8 hour practice run with a teammate.
5. Week 5 (October 29 to November 5): fixes from the practice run only.

## Known limits of Copper

- It has no tool that lists network requests. `web-debug` reads the server log and, when needed, injects a fetch wrapper through `browser_evaluate`.
- Jev calls an outside TypeSafe endpoint. If `copper health` reports Jev is not ready, the skills drive with `browser_click` and `browser_type`.
- The project is days old and its builds are ad-hoc signed. Its tools use Playwright MCP's names, so Playwright MCP is the fallback.
- It drives the signed-in browser and is not a sandbox. Use a separate Space with its own profile, and leave password sharing with agents off.
- It is WebKit only. Do one manual pass in Chrome before submitting.

## Not doing (and why)

- A default stack template. It risks the boilerplate rule and was declined. Revisit if the practice run shows plumbing over two hours.
- Codex or Cursor support. Dropping them is what allows hooks, subagents, and plugin packaging.
- Porting pstack `arena` and `swarm`. Useful later, not needed to test the kit.
- A full clock pipeline with a shared event file, and a judge simulator. Untestable before one real event.
- TDD, code review, security, performance, CI/CD, specs. They pay off after week one of a product, not inside 24 hours.
- Vendoring a third-party debugging skill. `web-debug` replaces it.
- Public docs and marketplace listing. Publish after the kit has survived one event.

## Open questions

- What are the hacking start time, the submission deadline, and the judging rubric? Ask the organisers.
- Is planning an idea before the event allowed? The guide only says the project must be made during the event.
- Which deploy targets should `preflight` check, given no fixed stack?
- What does a Jev run cost per demo beat, and how many runs fit a 24-hour budget?
