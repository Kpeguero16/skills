# Kpeguero16/skills

This repo holds my agent skills, the `swarms-tools` CLI they share, the Claude Code hooks and my instruction files. `README.md` is the public overview, and the pages it links in `docs/` describe each part.

## Where things go

- `global/AGENTS.md` is how I work, loaded in every session on every machine. Keep it to those rules and the pointer to the house rules.
- `swarms/RULES.md` is the house rules, printed by `claude/hooks/session.py` in a Swarms repo. It stays under 10,000 characters and never repeats Kye's own `AGENTS.md` or `CLAUDE.md`.
- `skills/<name>/` is one skill. A folder with its own `LICENSE` is someone else's. Change it only where `docs/credits.md` lists my edits.
- `docs/images/` is drawn by `scripts/readme_images.py diagrams`. Change the script, not the SVGs. The results charts live on the `charts` branch, which a weekly workflow overwrites. The Swarms API repo is private, so the README, its charts and its pages give only a count of PRs merged there, never their titles or links.
- `claude/` is the Claude Code settings fragment and its hooks.

## Checks

Run both before a PR. CI runs them on Linux, macOS and Windows.

```bash
python3 scripts/check_skills.py
python3 -m unittest discover -s tests
```

## Agent skills

### Issue tracker

Issues live in GitHub Issues on `Kpeguero16/skills`, through `gh`. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
