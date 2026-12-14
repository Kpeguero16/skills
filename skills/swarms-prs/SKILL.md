---
name: swarms-prs
description: Build the end-of-day Discord messages listing every PR I opened today in swarms, swarms docs, the Swarms API and the API docs, one block per channel, with security PRs in their own block for the management channel. Use when the user says "swarms prs" or asks for today's PR list for Discord.
---

# Swarms PRs

Build the Discord messages with every PR I opened today, ready to paste. Each target has its own channel, so each target gets its own block, and security PRs get a third:

1. **Framework channel**: Swarms and Swarms docs PRs.
2. **API channel**: Swarms API and Swarms API docs PRs.
3. **Management channel**: every security PR from any repo, which a `[SECURITY]` title or the `security` label marks. A security PR goes only here, never in a public channel.

`$T` is `../swarms-tools/scripts/swarms.py`, next to this skill's folder. Use `py -3` for `python3` on Windows.

## Process

1. `python3 $T discord --out <temp folder>/list.md`. Add `--date yesterday` or `--date YYYY-MM-DD` for another day. It writes each channel's message beside `--out`, named by channel: `list-framework.md`, `list-api.md` and `list-management.md`. A channel with no PRs gets no file. On stderr it prints the count line: the characters in each channel's messages, the PR count per repo and the day's mix, which counts code PRs per target and leaves docs PRs out. A `FAIL gh` line means the list is incomplete: rerun before going on.
2. Discord rejects messages of 2,000 characters or more, so `discord` splits a longer channel list at line breaks into messages under 2,000: `list-framework.md`, then `list-framework-2.md`, `list-framework-3.md`. A section that continues repeats its heading. `OVER THE LIMIT` on the count line means one title alone is too long: shorten it as in step 3. One message per channel: go to step 4.
3. Split: try to fit each channel's list in one message. Join that channel's messages back into its first file without the repeated heading, then shorten the longest titles: keep the `[TYPE][Scope]` prefix, cut the description to a few words, and never cut the link. Recount with `python3 $T lint --discord <file>` after each change, and don't estimate by eye. If it still doesn't fit with every description shortened, rerun step 1 and post the messages it writes.
4. Output one section per channel in the order framework, API, management, under a plain heading such as `Framework channel`, `API channel` or `Management channel`. Put each message in its own fenced code block so it copies verbatim, with no trailing blank lines. Below them, give the count line. Skip a channel with no PRs, and if there were none at all that day, say so.

## Format

Framework channel:

```
**Swarms**
- [FIX][Agent.\_run][End each loop's request with a user turn] - <https://github.com/kyegomez/swarms/pull/3166>

**Swarms docs**
- [DOCS][GraphWorkflow][Document the on\_error policy] - <https://github.com/The-Swarm-Corporation/swarms-framework-docs/pull/388>
```

API channel:

```
**Swarms API**
- [CLEANUP][api.py][Drop the BackgroundTasks error logs, since the HTTPException handler already logs each 500] - <https://github.com/The-Swarm-Corporation/Swarms-API/pull/1185>

**Swarms API docs**
- [DOCS][Agents][Document the max\_loops limit] - <https://github.com/The-Swarm-Corporation/swarms-api-docs/pull/52>
```

Management channel:

```
**Swarms API**
- [SECURITY][welcome.yml][Grant only issues and pull-requests write instead of write-all on pull\_request\_target] - <https://github.com/The-Swarm-Corporation/Swarms-API/pull/1359>
```

- Within a channel, the code repo comes before its docs repo. A repo with no PRs gets no heading.
- The management channel's sections follow the same repo order: Swarms, Swarms docs, Swarms API, Swarms API docs.
