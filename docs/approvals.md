# Who approves what

| Action | Approved by | Enforced by |
| --- | --- | --- |
| Coding or changing a PR's direction | Four seats on the current revision, or my approval of a qualifying split. I also approve escalations and "own it, ask me". | The owner runs `council check` before coding and again with `--push` before pushing. I pick leads manually. |
| Opening an issue | Me, on the current title and body | `open-issue` checks both revisions and records the number. It adopts my open issue only when title and body match. |
| Posting any PR, with its docs PR | Me, at the text gate, on the exact titles and bodies | `publish approve` needs the text gate question, showing every title and body and the `rules` lines, and my reply. It hashes them with the text and `publish.json`. `publish check` and `post` fail when any of them changed after approval, when upstream guidance changed after it, or when no reply is recorded. That the reply came from me, and not from Sol or the agent, rests on the agent's honesty. |
| Moving the rules lock | Me, in a PR to this repo | `rules --update` refuses the installed clone's lock. |
| Merging a PR on a target's code or docs repo | Kye only | The guard hook blocks `gh pr merge` on all four repos. |
| Force-pushing a morning rebase of my own PR | Me, once for all of them, on 2026-12-30 | `swarms-status` lists the conditions, and the agent checks them. In Claude Code the guard hook also runs the models check on each push, and the style and test-budget checks on a code PR's. |
| Closing a PR or an issue | Me | `swarms-status` recommends closes, and `swarms-own` closes an issue only after I say so. |
