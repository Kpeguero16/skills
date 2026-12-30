---
name: swarms-own
description: Take one swarms lead or PR from start to ready for Kye. The thread proves the problem, writes an item spec and runs swarms-council before coding. Khalil approves the exact PR text at the text gate. "Own it, full stop" and "own it, full send" run the same flow. Use when the user says "own it", as "own it, full stop" or "own it, full send", with a lead path from tasks/leads or a PR number.
---

# Own it

One thread, the owner thread, carries one item, a lead in `tasks/leads/<date>/` or an existing PR, until it's ready for Kye or dropped. It's Theo's `full-stop` with the swarms rules below. Kye merges; this thread never does, in either mode.

The owner checks direction and public text separately.

- At the **direction gate** the council approves the current spec. I decide splits and escalations, including 'own it, ask me'. I approve each new issue separately.
- At the **text gate** (step 10) I approve the exact title and body. No PR posts before it.

"Own it", "own it, full stop" and "own it, full send" all run this flow. The house rules' PRs section says who approves what.

The thread runs at high effort on the model `python3 $T models --start` prints, which `swarms-picks` sets when it starts it. On another accepted model or effort, say so in the text gate question. On a model the target's profile doesn't accept (`models.accepted`), stop before any edit, commit or rebase and tell me to start the thread again: Kye closes the PR for it, and the guard hook blocks the push.

Read `../full-stop/SKILL.md`, next to this skill's folder, if it isn't loaded. Where they differ from this file, this file wins. `$T` is `../swarms-tools/scripts/swarms.py`. `tasks/` below is the tasks root, as `swarms-tools` describes under Records. The item's task folder is `tasks/<slug>/`, where the slug is the lead's file name without its number.

## Subagents

Send evidence runs to subagents: the repro, scans, test comparisons on both trees, and CI log reading. Keep their result lines, the command, the tree and the verdict, so this thread's context holds the spec, the diff and the gates. Use the harness's own subagent (`Agent` in Claude Code, `spawn_agent` in Codex), and tell each one it may write only to the verify-swarms run folder and `tasks/<slug>/evidence/`: no edits to this worktree, no git, no gh writes and no subagents of its own. Sol's reviews aren't evidence runs. They follow `sol-loop`.

## Steps

1. **Restate.** For a lead, run `python3 $T tasks pull` first, since another machine may have written it: a path like `leads/<date>/<file>` is relative to this machine's tasks root. Then run `git fetch upstream <base>` and `git merge --ff-only upstream/<base>` in this worktree, so a clone that was behind doesn't matter. Read the lead, then Kye's `AGENTS.md` and `CLAUDE.md` in this worktree. In two or three sentences, give the goal and the smallest change that meets it. Run `python3 $T competition <issue> <symbol>`, and say so if someone has opened a PR since the lead was written.
2. **Prove the problem by running it**, on the base, before writing the spec. Follow `verify-swarms`, and put the repro in the run folder, not this worktree. The proof depends on the kind of item:
   - A bug: follow phases 1 and 2 of `../diagnosing-bugs/SKILL.md` to build a check that goes red on the base, then minimise it. Its other phases wait for step 6.
   - A deletion: `python3 $T scan <name> --tree <base tree> --docs <docs tree>` across code, tests, examples and docs, plus the module's tests on the base for step 6 to compare.
   - A speed item: a count that the fix changes, such as pools or copies made per run, with the agents stubbed. The check asserts the count the fix should reach, so it exits 1 on the base. Never a time.
   - Anything else: a check that is red on the base, such as the call a missing method fails, or the `style --all` lines for a style batch.

   An item whose problem can't be reproduced is dropped here, as "Dropping an item" says. No issue exists yet.
3. **Write the item spec** to `tasks/<slug>/spec.md`, sized to the change: half a page for a small fix. Fill the Merge case from `python3 $T ledger stats --days 30`, whose "Closed, with the reason" rows are the precedents, and from the lead's history. When the item has no issue and isn't a security fix, also draft the issue to `tasks/<slug>/issue.md`. Its first line is a WARP title that names what's wrong, as Kye's #3584 and #3552 do. The body follows Kye's issues: the problem as a user sees it, the evidence from step 2 (file:line, the input, what comes back and what should), and the cause. End it with the disclosure line Kye's `AGENTS.md` asks for, which `open-issue` checks against the profile. Apply `unslop`, then `python3 $T lint` on both files.

   ```
   # <WARP title>
   Target, base commit, issue (or "new"), estimated lines.
   ## Current behavior     what happens now, with the command that shows it and its output
   ## New behavior         what happens after, as a caller sees it
   ## Change               files and symbols, and the helper or method to call
   ## Extra parts          each part of the Change that the title's problem stays fixed without, and why it ships here, or none
   ## Success check        the check that is red on the base and green on the branch
   ## Boundaries           out of scope; what needs Khalil's say (public API, new dependency, over 100 lines)
   ## Tests                the existing test to extend, or none for a deletion
   ## Docs                 the pages to change, or none; for the API, whether the change is public (see step 7)
   ## Merge case           why Kye merges this, and what got similar PRs closed (ledger rows)
   ## Open questions
   ```

   One spec fixes the one problem its title names. When an issue lists several fixes, spec one and put the others under Boundaries, since Kye has cut parts that his own issues asked for. Leave existing code the fix doesn't need as the base has it.
4. **Council.** Follow [swarms-council](../swarms-council/SKILL.md) for the item file, independent reviews and decisions. Use a separate line `Issue: new` for a new issue. Include target, base commit and estimated lines in every spec.
5. **Direction gate.** Run the council check before coding. `item.json` keeps the time direction first passed, and `publish check` fails on a commit written before it. Ask me separately about a new issue as the council skill describes. Coding can proceed while I read it. If work reveals a new trigger, stop before that part, run `python3 $T council update <task> --trigger <trigger>`, revise the spec and repeat steps 4 and 5 with my escalation decision.
6. **Code** the smallest change that meets the spec, in this worktree. For a bug, turn the minimised repro into the test the spec names, as phase 5 of `diagnosing-bugs` says. Show the success check red on the base and green here with `python3 $T prove`. A deletion has nothing to turn red: run the module's tests on both trees and show the pass and fail sets match, as `verify-swarms` describes. Save the evidence in `tasks/<slug>/evidence/`. Check the format and lint of the changed files as `verify-swarms` shows, and fix what they name. Commit with the trailer Kye's `AGENTS.md` asks for, then run `python3 $T test-budget --tree .`, `python3 $T style --tree .`, `python3 $T copies --tree .` and `python3 $T models --tree .`. Fix each line `style` and `copies` name, commit and run them again. On a `copies` failure, never rename the function: put the logic in one shared helper in this PR and call it from every copy. A change that leaves the spec's Boundaries, such as one that needs that helper past 100 lines, goes back to step 4 with the spec updated, before you write it.
7. **Write the PR text** in `tasks/<slug>/`: `pr_title.txt`, `pr_body.md`, and `pr_body_relabel.md` (the same body with one real wording change). Labels, the issue link and the disclosure line follow the target's profile, as `swarms-publish` describes, and step 9's `publish check` gives the exact line or labels when one is wrong. Use `file-pr`'s problem-first body, built from the spec's Current behavior, New behavior and Success check, add the before-and-after evidence, and say whether the change is a one-way or two-way door. Link the issue as closed, or as one part of it for one PR of a split big PR. When the spec's Docs section names a page, write `docs_title.txt` and `docs_body.md` too. The framework's docs PR names the issue as `<code repo>#N`. The API's opens with the line `swarms-publish` gives. An API body follows the profile's `body_sections` and ends them with its `Docs:` line, and `publish check` says what that line needs. An API change that clients can see opens its docs PR with the code PR, which `AGENTS.md` of that repo requires. Branch the docs repo from its base, change the pages there, and run its checks. A security fix has no issue to name and, for the API, no docs PR: set `"security": true` in `publish.json` after step 9's `publish init`, and `publish check` gives its `Docs:` line. Its text says nothing about the check, the limit or the detection it adds. Apply `unslop`, then `python3 $T lint <files>`.
8. **Review with `sol-loop`**: at most three rounds, each finding marked blocker, should or nit, stopping when only nits remain. A finding counts only if rerunning its command, or a repro you write for it, shows the failure. Decline the rest with that evidence. Don't push during the loop. Sol reviews the PR text with the code: add `PR text: <paths>. Item spec: <path>. It goes public in Khalil's name. A claim the diff or the evidence doesn't support is a should.` to the round 1 brief, and keep the text in step with each fix. A text finding counts when the diff or the proof output contradicts the claim. A loop that ends stuck or on its budget goes on to the text gate, and the question says so.
9. Before any push, including later fixes, and before step 10, run `python3 $T council check <task> --push`. Wait for the recorded issue or security exemption. **Push** to my fork after committing every review fix, so the pushed commit is the diff Sol reviewed. A docs PR's branch goes to my fork of the docs repo too. Then run `publish init` and fill in the competition terms, as `swarms-publish` describes.
10. **Text gate.** Include the council line with each seat's verdict, model, rounds and spec changes. Write the question to a file first, then ask me it with the harness's question tool. Put in it, in full, the title and body of each PR in `publish.json`, then the proof in one line (the success check, red on the base and green on the branch), the `test-budget` result line, the `style` line, and Sol's verdict and rounds in one line. For an API PR whose body says no docs update is needed, add the line `public_api: false` and one sentence on why the change touches no route, field, default, limit, status code, error body, price, rate limit, model, agent type or auth. End it with the output of `python3 $T rules --target <target>`, as printed: `publish approve` refuses a question without it and records the commits it names, and `publish check` fails if upstream guidance changes after that. Offer: approve and post now, approve and post at a time I give, or change something. A change goes back through step 8 when it touches the code, and comes back to this question either way. A rebase after I approve changes `publish.json`: push, set the PR's `sha` to the pushed commit, and ask me again, saying what the rebase changed.
11. **Publish** after approval. Read `../swarms-publish/SKILL.md` and follow it, starting with `publish approve --question <that file> --answer "<my reply, word for word>"`.
12. **Babysit** with `babysit-pr` and `watch_pull_request`. Act only on events newer than the last push. Run `swarms.py ci <pr> --wait`. A CI failure belongs to this PR only if it lists it. Fix real findings with proof before each push. Decline scope growth in a comment written with `leaving-pr-comments`. When the PR conflicts with master, rebase and push with `--force-with-lease`. A push is blocked when the PR's body leaves out a model its commits credit, such as a newer one that added a commit: ask me to approve the new disclosure line, edit the body the way the profile's `body_edit` says, then push.
13. **Stop** with `unwatch_pull_request` and one verdict: ready, waiting (on Kye's review, or on the code PR for a docs PR), or blocked (what blocks it, what you tried, what's needed).

For a PR number, reuse the task folder linked by its ledger row. Without one, create `<target>-pr-<N>` under the tasks root and run `python3 $T ledger add --target <target> --pr <repo>#<N> --lead <task> --item "<title>"` before proof. For a changed direction run steps 2 to 5, using council init to replace any legacy mark or updating an existing ordinary record. Otherwise start at step 6 on its branch. Keep an existing record. If none exists run `python3 $T council legacy <task> <N> --target <target>`. Only for the listed legacy PRs, verify scope against item.json in place of council checks and identify the exemption in the text question.

## Tests

Kye's `AGENTS.md` and `CLAUDE.md` say when a test earns its place and how to write it, and the house rules set the size. To stay inside both:

- Add the new assertions to an existing test that already builds the object, when one fits. Write a new test function only when none does.
- Reuse the stubs and fixtures already in the test file. A new fake model is where most extra lines come from.
- `test-budget` must print PASS. On FAIL, shorten the test by reusing setup and dropping cases that repeat each other, with one statement per line, and keep the assertion that goes red on master. If it still fails, say why in the approval question, and end the push command with `# budget-override: <reason>`, since in Claude Code the guard hook blocks a push that fails `test-budget` or `style`.
- Undo each part of the fix in turn and check that a test fails each time. A case you dropped that nothing else catches goes back in.
- A longer repro written for your own confidence stays in the verify-swarms run folder and doesn't ship.
- A sol-loop finding that asks for more cases is like any other finding: it counts only when the case fails on the branch.

## When to ask me

Ask as the council and text gate require. Also ask when

- you can't prove the change after the direction gate;
- the change would leave the spec's Boundaries (step 6 sends it back to the direction gate);
- someone else's PR now does the same thing.

Before the direction gate, a lead that is wrong or stale goes into the spec, or the item is dropped. Decide everything else and list the decisions in the report.

## Dropping an item

An item is dropped when step 2 can't reproduce its problem, when a council blocker stands, or when I choose it at the gate. The first two need no question. Write the reason and the evidence to `tasks/<slug>/DROPPED.md`, then record the reason in the ledger with `python3 $T ledger reason --lead <lead path> --reason "<one line>"`. A thread started from a PR number records it on that PR's row instead, with `ledger reason --pr <repo>#<n> --reason "<one line>" --dropped`. The row's state becomes `dropped`, and `swarms-picks` doesn't list the item again, under any lead name that shares its issue number or slug. When the item is dropped after its issue was opened, the question that tells me also offers closing the issue with the reason. Close it only after I say so.

## Report

The PR link, the verdict, the proof in one line, the sol-loop rounds and what they changed, and anything unproven. End with the Discord lines from the publish output. A dropped item reports the reason and the path to `DROPPED.md` instead.
