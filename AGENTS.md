# Kpeguero16/skills

This repo holds my agent skills, the `swarms-tools` CLI they share, the Claude Code hooks and my instruction files. `README.md` describes each part.

## Where things go

- `global/AGENTS.md` is how I work, loaded in every session on both machines. Keep it to those rules and the pointer to the house rules.
- `swarms/RULES.md` is the house rules, printed by `claude/hooks/session.py` in a Swarms repo. It stays under 10,000 characters and never repeats Kye's own `AGENTS.md` or `CLAUDE.md`.
- `skills/<name>/` is one skill. A folder with its own `LICENSE` is someone else's. Change it only where `README.md` lists my edits.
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
