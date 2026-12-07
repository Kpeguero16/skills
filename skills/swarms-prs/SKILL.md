---
name: swarms-prs
description: Build the end-of-day Discord message listing every PR I opened today in swarms, swarms docs and the Swarms API. Use when the user says "swarms prs" or asks for today's PR list for Discord.
---

# Swarms PRs

Build a Discord message with every PR I opened today in the code and docs repos of each target, the framework and the API, ready to paste.

`$T` is `../swarms-tools/scripts/swarms.py`, next to this skill's folder. Use `py -3` for `python3` on Windows.

## Process

1. `python3 $T discord --out <temp folder>/list.md`. Add `--date yesterday` or `--date YYYY-MM-DD` for another day. On stderr it prints the count line: the characters in each message, the PR count per repo and the day's mix, which counts code PRs per target and leaves docs PRs out. A `FAIL gh` line means the list is incomplete: rerun before going on.
2. Discord rejects messages of 2,000 characters or more, so `discord` splits a longer list at line breaks into messages under 2,000. The first message goes to `list.md` and the next ones to `list-2.md`, `list-3.md` beside it. A section that continues repeats its heading. `OVER THE LIMIT` on the count line means one title alone is too long: shorten it as in step 3. One message: go to step 4.
3. Split: try to fit the list in one message. Join the messages back into `list.md` without the repeated heading, then shorten the longest titles: keep the `[TYPE][Scope]` prefix, cut the description to a few words, and never cut the link. Recount with `python3 $T lint --discord <file>` after each change, and don't estimate by eye. If it still doesn't fit with every description shortened, rerun step 1 and post the messages it writes.
4. Output each message in its own fenced code block so it copies verbatim, with no trailing blank lines. Below them, give the count line. If there were no PRs that day, say so and skip the message.

## Format

```
**Swarms**
- [FIX][Agent.\_run][End each loop's request with a user turn] - <https://github.com/kyegomez/swarms/pull/3166>

**Swarms docs**
- [DOCS][GraphWorkflow][Document the on\_error policy] - <https://github.com/The-Swarm-Corporation/swarms-framework-docs/pull/388>

**Swarms API**
- [CLEANUP][api.py][Drop the BackgroundTasks error logs, since the HTTPException handler already logs each 500] - <https://github.com/The-Swarm-Corporation/Swarms-API/pull/1185>
```

- Sections come in this order: Swarms, Swarms docs, Swarms API. A repo with no PRs gets no heading.
