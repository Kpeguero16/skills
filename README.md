# skills

This is the pipeline behind my pull requests to [Swarms](https://github.com/kyegomez/swarms), an open-source multi-agent framework with over 7,000 stars. Coding agents find work, prove each problem, make the change and review it. I choose what runs and approve the exact text of every pull request before it posts.

More than 475 of my pull requests have merged since October 2026, across the framework, a private API codebase and the docs for both.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Kpeguero16/skills/charts/totals-dark.svg">
  <img alt="Merged pull requests in total, split into code and docs, with the median time to merge" src="https://raw.githubusercontent.com/Kpeguero16/skills/charts/totals-light.svg">
</picture>

## How one item moves

An item is one small, provable change, such as a bug fix or a deletion. It gets its own agent thread and its own copy of the code. If the agent can't reproduce the problem, it drops the item before writing any code.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/flow-dark.svg">
  <img alt="Flow of one item through four phases: find, decide, build and ship. I pick the item, settle split decisions and approve the PR text. The maintainer merges." src="docs/images/flow-light.svg">
</picture>

## Results

A weekly job redraws these charts from public GitHub data. The private repo shows up only as a count in the totals above.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Kpeguero16/skills/charts/weekly-dark.svg">
  <img alt="Pull requests merged per week in the public repos, split into code and docs" src="https://raw.githubusercontent.com/Kpeguero16/skills/charts/weekly-light.svg">
</picture>

Every merged PR in the framework is [public on GitHub](https://github.com/kyegomez/swarms/pulls?q=is%3Apr+is%3Amerged+author%3AKpeguero16). An open PR is waiting for the maintainer, or for changes from me.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Kpeguero16/skills/charts/outcomes-dark.svg">
  <img alt="Merged, open and closed pull requests in each public repo" src="https://raw.githubusercontent.com/Kpeguero16/skills/charts/outcomes-light.svg">
</picture>

The same numbers are [in tables](https://github.com/Kpeguero16/skills/blob/charts/README.md).

## A day on the pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/day-dark.svg">
  <img alt="Timeline of a day: morning status at 7:45, picks at 8:00, issue watches at 13:30, 16:30, 19:30 and 21:30, and notes at the end of the day" src="docs/images/day-light.svg">
</picture>

The Sunday retro reads the week's records and agent transcripts, then proposes changes to this repo. The ones I approve become pull requests here. [How a day runs](docs/daily-run.md) covers every job.

## How it catches mistakes

- **Proof comes before opinion.** A fix ships with a check that fails on the original code and passes on the branch. A deletion ships with a search that finds no users and matching test results on both.
- **Four reviewers judge the direction before any code.** They work separately, so an early opinion can't steer the others. They normally run on GPT, Claude and Gemini models, and never on the model that wrote the spec.
- **My approval covers exact text.** The publish step hashes the title and body I approved, and refuses to post if either one changed afterward.
- **Hooks block what can't be undone.** In Claude Code, a hook stops an agent from merging a Swarms PR, pushing to its default branch or running its code where it could call a paid model. Codex runs no hooks, so there the written rules have to do.
- **The pipeline has its own tests.** More than 350 run on Linux, macOS and Windows for every change to this repo.

[Who approves what](docs/approvals.md) and [the guards](docs/guards.md) have the details.

## What's in the repo

| Path | What it holds |
| --- | --- |
| [`skills/`](docs/skills.md) | 20 agent skills: 11 that run the pipeline and 9 general ones for PRs, reviews, debugging and writing |
| [`skills/swarms-tools/scripts/`](skills/swarms-tools/scripts) | The Python CLI the pipeline skills share for PR facts, proof runs, the ledger and publishing |
| [`claude/`](docs/guards.md) | The Claude Code settings and hooks |
| [`global/`](global/AGENTS.md) and [`swarms/`](swarms/RULES.md) | The instructions my agents load, and the house rules for Swarms work |
| [`docs/adr/`](docs/adr) | Decisions and why I made them |
| [`GLOSSARY.md`](GLOSSARY.md) | What the pipeline's terms mean |

Reports, evidence and the ledger live in a private repo, laid out in [the tasks root](docs/tasks-root.md).

## Use a skill

The general skills work in any repo. Copy the folder you want, for example `diagnosing-bugs` for Claude Code:

```bash
git clone https://github.com/Kpeguero16/skills
mkdir -p ~/.claude/skills
cp -R skills/skills/diagnosing-bugs ~/.claude/skills/
```

For Codex, copy it to `~/.agents/skills/` instead. The `swarms-*` skills and `verify-swarms` depend on my forks, folders and accounts, so read those for ideas. `scripts/install.py` sets up my own machines and also adds my instructions and settings. [Setup](docs/setup.md) explains it.

## About me

I'm Khalil Peguero, an Agent Engineer Intern at Swarms studying computer science at FIU, class of 2027. I'm on [LinkedIn](https://www.linkedin.com/in/khalilpeguero).

## Credits

Eight of the general skills come from [Theo Browne's tstack](https://github.com/t3dotgg/tstack) and [Lauren Tan's pstack](https://github.com/cursor/plugins/tree/main/pstack/skills/unslop), and `diagnosing-bugs` comes from [Matt Pocock's skills](https://github.com/mattpocock/skills). All are MIT licensed, and each folder keeps its license. [Credits](docs/credits.md) lists what I changed.
