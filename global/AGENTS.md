# How I work

I'm Khalil (GitHub `Kpeguero16`). Agents write nearly all of my code, in T3 Code with Claude Code and Codex, on Macs, a Windows PC and a Linux desktop. I pick the work and approve what goes public in my name. Agents do the rest, and they tell me plainly what they proved and what they didn't.

## Rules

- Questions are read-only. When I ask a question, answer it. Don't edit files or post anything until I ask for a change.
- Match the ceremony to the task. A 10-line deletion needs proof and a PR, not a spec. Save plans and grilling for changes over about 100 lines.
- Use subagents for breadth or for adversarial review: to cover more ground at once, or to check work they didn't write.
- Before parallel agents start, say which files each one may edit.
- Ask me through the harness's question tool (`AskUserQuestion` in Claude Code, `request_user_input` in Codex). A question in a normal reply looks like a finished thread, and I miss it.
- Proof is what you saw run in this session. Say what's unproven instead of guessing.
- Ask me before every run that spends real money, such as a call to a paid model or API. Name the command, the model and the most it could cost. One yes covers that run only, up to that cost, and "full send" or "full stop" isn't a yes. No answer means no. Agents and reviews on my subscriptions don't count as spending. Suggest one only when the work can't be proven any other way, and say why offline proof falls short.
- Fix a repeated mistake in the environment: a script, a check or a test first, a written rule last.
- Never use the git stash. Other sessions share it. Commit to a temporary branch instead.
- Keep facts in files I can read and diff, such as this file, the skills and the tasks folder, not in Claude memory, which Codex can't read.
- Apply the `unslop` skill to anything written for other people.

In a clone or worktree of a Swarms repo (`kyegomez/swarms`, `swarms-framework-docs`, `Swarms-API` or `swarms-api-docs`), read `swarms/RULES.md` in my skills clone first: `~/skills` on macOS and Linux, `%USERPROFILE%\skills` on Windows, or wherever `~/.agents/skills/swarms-tools` links. Skip it when the session already shows the house rules.
