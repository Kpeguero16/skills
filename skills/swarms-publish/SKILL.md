---
name: swarms-publish
description: Post swarms PRs whose exact title and body Khalil approved at the text gate, from a task folder, now or at a scheduled time, after read-only checks. Start it only by name, after approval.
disable-model-invocation: true
---

# Swarms publish

Posts one PR, or a code PR with its docs PR, to any target, whose exact text I approved at `swarms-own`'s text gate, as the house rules' PRs section says. Every check before `gh pr create` is read-only, so a failed check posts nothing.

`$T` is `../swarms-tools/scripts/swarms.py`, next to this skill's folder.

## The task folder

`<tasks root>/<slug>/`, where the tasks root is the clone of `Kpeguero16/swarms-tasks` (`SWARMS_TASKS`, or `~/Documents/Programming/swarms-tasks`) and `<slug>` is the lead's file name without its number. Run `$T tasks sync` after writing its files by hand.

| File | What it holds |
| --- | --- |
| `publish.json` | The PRs to open, in order: repo, `owner:branch` head, the pushed SHA, the file names, competition terms |
| `pr_title.txt`, `pr_body.md` | The approved text |
| `pr_body_relabel.md` | The same body with one real wording change, used once if the labeler's AI label doesn't appear. Only for a target whose profile has one (`labels.ai`) |
| `docs_title.txt`, `docs_body.md` | The docs PR's text, when there is one |
| `item.json` | Current council record with the issue number or security exemption, or the exact legacy PRs |
| `text-gate.md` | The text gate question I answered, copied in by `publish approve` |
| `approved.sha256` | Written by `publish approve` when I approve |

Start it with:

```bash
python3 $T publish init <task dir> --branch <branch> [--docs-branch <branch>] \
  --item "<shortlist title>" --lead <lead path> --source "<source>" --est <lines> [--target api]
```

`init` records the target and each fork branch's current SHA, and the other commands read the target from `publish.json`. Then fill in `competition` for each PR:

- `terms`: the issue number and the symbol names.
- `removed`: for a deletion, a regex for lines the PR removes. Someone else's PR that removes the same lines blocks the post.
- `allow`: PR numbers you've judged that don't compete.

Without `removed`, a PR mentioning the terms blocks the post only if it was opened after the approval, since nobody has judged it yet.

Optional fields per PR: `"drift": "warn"` when the PR's files change often on master and it merges cleanly around them (the default, `fail`, asks for a rebase); `"commits": 1` to require an exact commit count; `"base_counts": [{"path": ..., "needle": ..., "count": ...}]` to check that master still has what the PR changes; `"copies_allow": ["name"]` for a function that should share its name with one in another file, which `check` otherwise fails as a copy (see `copies` in `swarms-tools`). At the top level, `"security": true` marks a security PR. It needs no issue, but when its council record names one that was already public, the body closes that issue. A code PR whose title type is `SECURITY` or that carries the `security` label fails until `publish.json` says so too. Any other code PR fails the checks when a body doesn't close an open issue, and its docs PR fails when the body doesn't name that issue as `<code repo>#N`, except under the linked rule below. The link uses one of the profile's `issue_link` words. When the profile sets `issue_link_lines`, as the API's does, the link must sit in that many first non-blank lines. A target whose `docs_rule` is `docs-pr-linked` (the API) asks more, and each FAIL line says what to write:

- A code body has the headings in the profile's `body_sections`, in that order, and a `Docs:` line. The line links the docs PR, as `Docs: {{docs.url}}` when the docs PR is in `publish.json` or its URL when it exists already, or says no update is needed. A linked docs PR that was closed without merging fails.
- A body that says no update is needed also needs `"public_api": false` on its PR in `publish.json`, set after you've checked that the change touches no route, field, default, limit, status code, error body, price, rate limit, model, agent type or auth. A PR that touches one has a docs PR: add it with `--docs-branch`, push that branch to my fork of the docs repo first, and link it. `publish approve` refuses a question that doesn't show the line `public_api: false`, so I see the claim I approve. `"public_api": true` marks a change the paths don't show, and refuses a body that says no update is needed.
- A security PR has no docs PR, even for a status code, an error body or a limit a client can see. Its `Docs:` line is the profile's `security_docs_line`, which the FAIL line quotes, and a docs PR in its `publish.json` fails.
- The docs PR goes second in `publish.json`. Its body opens `Docs for <code repo>#{{<code id>.number}}. Merge after it.`, which `post` fills in, and the code body gets its `Docs:` link in an edit right after. A docs PR names its code PR and not the issue.
- The merge order, and what happens to a docs PR whose code PR closes, are in the API's `AGENTS.md`. `swarms-status` reports each docs PR as wait, ready or close by the state of its code PR.

Labels follow the target profile's `labels.mode`:

- `body-line`: every code body and relabel body, security fixes included, fails when its first line isn't the `Labels:` line the profile builds from the title and the changed files. The FAIL line gives the exact line to use.
- `at-create`: fill in `labels` for the code PR in `publish.json`, so they're approved with the text. `check` fails unless they hold exactly one category label, one the profile maps the title's TYPE to, and at least one of the profile's area labels. `post` sets them when it creates the PR and prints a `LABEL` line, or a `WARN` line with the command that adds any that didn't land.

Every body fails without the 🤖 disclosure line, and, when the profile's `disclosure.model_id` is true, without the model's name and ID at the end of it. A body or an issue draft also fails when that line names a model the profile's `models.accepted` doesn't hold or gives no version, and a PR fails when one of its commits does, or when the body leaves out a model its commits credit. The fix for a refused model is to redo its work on an accepted one, never to change the credit.

A title or body can name another PR in the folder: `{{framework.url}}`, `{{framework.number}}`, `{{api.url}}`, `{{docs.url}}`: the PR's `id` in `publish.json`. A reference to an earlier PR is filled in when the PR is posted. A body that names a later PR gets the link in an edit right after.

## Steps

1. Only after I approve the exact text in this thread: `python3 $T publish approve <task dir> --question <question file> --answer "<my reply, word for word>"`. It refuses a question that doesn't show every title and body in full, or that lacks the `rules` lines for the target's code and docs repos. It records the commits those lines name, stores my reply in `publish.json`, copies the question to `text-gate.md`, and records the hashes of the text, the question and `publish.json`, so any later edit fails the checks. `check` and `post` refuse a folder with no recorded reply, such as one approved before this rule: ask me, then approve again.
2. `python3 $T publish check <task dir>`. If fixing a failure changes the text, show me the new text and approve again only after I do. When it fails because upstream guidance changed after my approval, or because the approval predates the rules watch, ask the text gate question again with the new `python3 $T rules --target <target>` output, and approve again only after I answer.
3. Post now, or schedule it (below). Now: run `python3 $T publish post <task dir>` once, with a 10-minute timeout. It reruns the checks, opens the PRs with their labels, waits for the AI label and makes the relabel edit once if needed, records the ledger row, and prints the Discord lines. Body edits go through `gh pr edit` or `gh api -X PATCH`, as the profile's `body_edit` says.
4. After `RESULT posted` or `RESULT PARTIAL`, call `link_pull_request` for each URL on an `OPENED` line, as your next call.
5. Report the `FAIL`, `WARN` and `LABEL` lines, then end with the lines after `DISCORD`, exactly as printed.

`RESULT checks failed` means nothing was posted: quote the `FAIL` lines and stop. Don't rebase, edit the approved text, retry the post or post another way. `RESULT PARTIAL` (exit 3) means some PRs exist and their ledger row is written. Say which. When a create failed partway, tell me the error, and after I say so run `publish post` again: it skips the PRs already open from the approved head and posts the rest. When a body still says "(linked in a moment)", the line gives the edit command and the saved body with the links filled. Show me that command and run it only after I say so.

## Scheduling

Ask me whether the Mac will be awake at that time. Then create a `fixed_time` task in the swarms project with `bindToCurrentThread: true`, and edit its prompt to include the task ID it returns:

```
Read <absolute path to this SKILL.md> and follow it to post <task dir>, using --on <YYYY-MM-DD> with check and post. This is scheduled task <id>. Last step, even after a failure: pause this task with schedule_task, scheduledTaskId <id>, enabled false. If that call errors, retry it once and report the result.
```

`--on` fails the checks on any other date.
