---
name: swarms-publish
description: Post swarms PRs whose exact title and body Khalil approved at the text gate, from a task folder, now or at a scheduled time, after read-only checks. Start it only by name, after approval.
disable-model-invocation: true
---

# Swarms publish

Posts one PR, or a framework PR with its docs PR, whose exact text I approved at `swarms-own`'s text gate, as the house rules' PRs section says. Every check before `gh pr create` is read-only, so a failed check posts nothing.

`$T` is `../swarms-tools/scripts/swarms.py`, next to this skill's folder.

## The task folder

`<swarms clone>/tasks/<slug>/`, where `<slug>` is the lead's file name without its number.

| File | What it holds |
| --- | --- |
| `publish.json` | The PRs to open, in order: repo, `owner:branch` head, the pushed SHA, the file names, competition terms |
| `pr_title.txt`, `pr_body.md` | The approved text |
| `pr_body_relabel.md` | The same body with one real wording change, used once if the `ai-generated` label doesn't appear |
| `docs_title.txt`, `docs_body.md` | The docs PR's text, when there is one |
| `text-gate.md` | The text gate question I answered, copied in by `publish approve` |
| `approved.sha256` | Written by `publish approve` when I approve |

Start it with:

```bash
python3 $T publish init <task dir> --branch <branch> [--docs-branch <branch>] \
  --item "<shortlist title>" --lead <lead path> --source "<source>" --est <lines>
```

`init` records each fork branch's current SHA. Then fill in `competition` for each PR:

- `terms`: the issue number and the symbol names.
- `removed`: for a deletion, a regex for lines the PR removes. Someone else's PR that removes the same lines blocks the post.
- `allow`: PR numbers you've judged that don't compete.

Without `removed`, a PR mentioning the terms blocks the post only if it was opened after the approval, since nobody has judged it yet.

Optional fields per PR: `"drift": "warn"` when the PR's files change often on master and it merges cleanly around them (the default, `fail`, asks for a rebase); `"commits": 1` to require an exact commit count; `"base_counts": [{"path": ..., "needle": ..., "count": ...}]` to check that master still has what the PR changes; `"copies_allow": ["name"]` for a function that should share its name with one in another file, which `check` otherwise fails as a copy (see `copies` in `swarms-tools`). At the top level, `"security": true` marks a security PR, which needs no issue. Any other framework PR fails the checks when a body doesn't close an open issue, and its docs PR fails when the body doesn't name that issue as `kyegomez/swarms#N`. Every framework body and relabel body, security fixes included, fails when its first line isn't the `Labels:` line Kye's #4044 asks for: the category for the title's TYPE, an area for each `swarms/` subpackage the PR changes, then `ai-generated`. The FAIL line gives the exact line to use.

A title or body can name another PR in the folder: `{{framework.url}}`, `{{framework.number}}`, `{{docs.url}}`. A reference to an earlier PR is filled in when the PR is posted. A body that names a later PR gets the link in an edit right after.

## Steps

1. Only after I approve the exact text in this thread: `python3 $T publish approve <task dir> --question <question file> --answer "<my reply, word for word>"`. It refuses a question that doesn't show every title and body in full. It stores my reply in `publish.json`, copies the question to `text-gate.md`, and records the hashes of the text, the question and `publish.json`, so any later edit fails the checks. `check` and `post` refuse a folder with no recorded reply, such as one approved before this rule: ask me, then approve again.
2. `python3 $T publish check <task dir>`. If fixing a failure changes the text, show me the new text and approve again only after I do.
3. Post now, or schedule it (below). Now: run `python3 $T publish post <task dir>` once, with a 10-minute timeout. It reruns the checks, opens the PRs, waits for the `ai-generated` label and makes the relabel edit once if needed, records the ledger row, and prints the Discord lines.
4. After `RESULT posted` or `RESULT PARTIAL`, call `link_pull_request` for each URL on an `OPENED` line, as your next call.
5. Report the `FAIL`, `WARN` and `LABEL` lines, then end with the lines after `DISCORD`, exactly as printed.

`RESULT checks failed` means nothing was posted: quote the `FAIL` lines and stop. Don't rebase, edit the approved text, retry the post or post another way. `RESULT PARTIAL` (exit 3) means some PRs exist and their ledger row is written. Say which, and don't run it again, since the checks refuse a PR that exists. When a body still says "(linked in a moment)", the line gives the `gh pr edit` command and the saved body with the links filled. Show me that command and run it only after I say so. When a create failed partway, a posted body that names the missing PR keeps "(linked in a moment)" with no command: fix its link once that PR exists.

## Scheduling

Ask me whether the Mac will be awake at that time. Then create a `fixed_time` task in the swarms project with `bindToCurrentThread: true`, and edit its prompt to include the task ID it returns:

```
Read <absolute path to this SKILL.md> and follow it to post <task dir>, using --on <YYYY-MM-DD> with check and post. This is scheduled task <id>. Last step, even after a failure: pause this task with schedule_task, scheduledTaskId <id>, enabled false. If that call errors, retry it once and report the result.
```

`--on` fails the checks on any other date.
