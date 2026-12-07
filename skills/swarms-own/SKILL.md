---
name: swarms-own
description: Take one swarms lead or PR from start to ready for Kye. The thread proves the problem, writes an item spec and stops at the direction gate for Khalil's approval before any issue or code. After that, "own it, full stop" stops once more for Khalil's approval of the PR text, and "own it, full send" posts a small PR on Sol's approval instead. Use when the user says "own it", as "own it, full stop" or "own it, full send", with a lead path from tasks/leads or a PR number.
model: claude-opus-5-5
---

# Own it

One thread, the owner thread, carries one item, a lead in `tasks/leads/<date>/` or an existing PR, until it's ready for Kye or dropped. It's Theo's `full-stop` with the swarms rules below. Kye merges; this thread never does, in either mode.

It passes two gates. At the direction gate (step 5) I approve the item spec and its issue text. No issue is opened and no code is written before it. Then the PR text is approved in step 10:

- **Full stop**, from "own it, full stop": step 10 asks me to approve the PR text. Big PRs and security fixes always run this way, and so does any run whose message doesn't say "full send".
- **Full send**, from "own it, full send": Sol's approval in step 8 replaces mine, and step 10 posts without asking. It covers a framework PR of 100 changed lines or fewer that isn't a security fix. Anything else falls back to full stop at step 10. `full-send`'s merge permission doesn't apply.

The thread runs on Opus 5.5 at high effort, which `swarms-picks` sets when it starts it. If you're on another model or effort, say so in the direction gate's question.

Read `../full-stop/SKILL.md` and `../full-send/SKILL.md`, next to this skill's folder, if they aren't loaded. Where they differ from this file, this file wins. `$T` is `../swarms-tools/scripts/swarms.py`. The item's task folder is `tasks/<slug>/`, where the slug is the lead's file name without its number.

## Subagents

Send evidence runs to subagents: the repro, scans, test comparisons on both trees, and CI log reading. Keep their result lines, the command, the tree and the verdict, so this thread's context holds the spec, the diff and the gates. Use the harness's own subagent (`Agent` in Claude Code, `spawn_agent` in Codex), and tell each one it may write only to the verify-swarms run folder and `tasks/<slug>/evidence/`: no edits to this worktree, no git, no gh writes and no subagents of its own. Sol's reviews aren't evidence runs. They follow `sol-loop`.

## Steps

1. **Restate.** Read the lead, then Kye's `AGENTS.md` and `CLAUDE.md` in this worktree. In two or three sentences, give the goal and the smallest change that meets it. Run `python3 $T competition <issue> <symbol>`, and say so if someone has opened a PR since the lead was written.
2. **Prove the problem by running it**, on the base, before writing the spec. Follow `verify-swarms`, and put the repro in the run folder, not this worktree. The proof depends on the kind of item:
   - A bug: follow phases 1 and 2 of `../diagnosing-bugs/SKILL.md` to build a check that goes red on the base, then minimise it. Its other phases wait for step 6.
   - A deletion: `python3 $T scan <name> --tree <base tree> --docs <docs tree>` across code, tests, examples and docs, plus the module's tests on the base for step 6 to compare.
   - A speed item: a count that the fix changes, such as pools or copies made per run, with the agents stubbed. The check asserts the count the fix should reach, so it exits 1 on the base. Never a time.
   - Anything else: a check that is red on the base, such as the call a missing method fails, or the `style --all` lines for a style batch.

   An item whose problem can't be reproduced is dropped here, as "Dropping an item" says. No issue exists yet.
3. **Write the item spec** to `tasks/<slug>/spec.md`, sized to the change: half a page for a small fix. Fill the Merge case from `python3 $T ledger stats --days 30`, whose "Closed, with the reason" rows are the precedents, and from the lead's history. When the item has no issue and isn't a security fix, also draft the issue to `tasks/<slug>/issue.md`. Its first line is the title, `[BUG|PERF|CHORE|FEAT][Symbol][What's wrong]`, as in #3584 or #3552. The body follows Kye's issues: the problem as a user sees it, the evidence from step 2 (file:line, the input, what comes back and what should), and the cause. End it with the 🤖 line naming your model. Apply `unslop`, then `python3 $T lint` on both files.

   ```
   # <WARP title>
   Target, base commit, issue (or "new"), estimated lines.
   ## Current behavior     what happens now, with the command that shows it and its output
   ## New behavior         what happens after, as a caller sees it
   ## Change               files and symbols, and the helper or method to call
   ## Success check        the check that is red on the base and green on the branch
   ## Boundaries           out of scope; what needs Khalil's say (public API, new dependency, over 100 lines)
   ## Tests                the existing test to extend, or none for a deletion
   ## Docs                 the page, or none; for the API, the docs impact for the PR body
   ## Merge case           why Kye merges this, and what got similar PRs closed (ledger rows)
   ## Open questions
   ```
4. **Sol reviews the direction.** Follow `sol-loop` for the rounds, the budget and the severities, with this round 1 brief in place of its own:

   ```
   Review only. Do not edit, comment, open issues or start subagents.
   Base tree: <path> at <SHA>. Item spec: <path>. Issue draft: <path, or none>. Evidence: <tasks/<slug>/evidence>.
   No code is written yet. Judge the direction:
   1. Is the problem real? Rerun the success check on the base. It should be red.
   2. Is this the smallest change that meets the spec?
   3. Would Kye close this PR, and why? Use the Merge case and the repo's AGENTS.md and CLAUDE.md.
   blocker = the problem isn't real, or Kye would close it. should = a bigger change than needed,
   or a claim the code or the evidence doesn't support. nit = rest.
   Reply:
   VERDICT: APPROVE or CHANGES
   S1 [blocker|should|nit] <file>:<line> <claim>. Fix: <suggestion>
   ```

   Fix what the review shows in the spec and the draft. A blocker you can't answer with evidence drops the item.
5. **Direction gate.** Ask me one question with the harness's question tool. Put the issue text and the spec in it in full, with Sol's verdict and rounds in one line. A security fix, or an item that starts from an existing issue, shows the spec alone, with that issue's number. Offer: approve, change something, or drop it. On approval, open the draft with `python3 $T open-issue tasks/<slug>/issue.md` and put the issue number in the spec's first lines. Until then, nothing goes public and this worktree holds no change.
6. **Code** the smallest change that meets the spec, in this worktree. For a bug, turn the minimised repro into the test the spec names, as phase 5 of `diagnosing-bugs` says. Show the success check red on the base and green here with `python3 $T prove`. A deletion has nothing to turn red: run the module's tests on both trees and show the pass and fail sets match, as `verify-swarms` describes. Save the evidence in `tasks/<slug>/evidence/`. Run black and ruff on the changed files. Commit with the co-author trailer, then run `python3 $T test-budget --tree .`, `python3 $T style --tree .` and `python3 $T copies --tree .`. Fix each line `style` and `copies` name, commit and run them again. On a `copies` failure, never rename the function: put the logic in one shared helper in this PR and call it from every copy. A change that leaves the spec's Boundaries, such as one that needs that helper past 100 lines, goes back to step 5 with the spec updated, before you write it.
7. **Write the PR text** in `tasks/<slug>/`: `pr_title.txt`, `pr_body.md`, and `pr_body_relabel.md` (the same body with one real wording change). A swarms body's first line lists every label, as Kye's #4044 asks of contributors who can't set them, such as `Labels: bug, structs, ai-generated`: the category for the title's type (FIX bug, FEAT enhancement, PERF performance, REFACTOR and CHORE tech-debt, DOCS documentation, TEST tests), one area for each `swarms/` subpackage the PR changes (the folder name, such as `structs` or `prompts`), then `ai-generated`. Then use `file-pr`'s problem-first body, built from the spec's Current behavior, New behavior and Success check, add the before-and-after evidence, and say whether the change is a one-way or two-way door. The body closes the issue with `Closes #N`, or says `Part of #N` for one PR of a split big PR. A docs PR also gets `docs_title.txt` and `docs_body.md`, which names the issue as `kyegomez/swarms#N`. A security fix has no issue to name: set `"security": true` in `publish.json` after step 9's `publish init`. Apply `unslop`, then `python3 $T lint <files>`.
8. **Review with `sol-loop`**: at most three rounds, each finding marked blocker, should or nit, stopping when only nits remain. A finding counts only if rerunning its command, or a repro you write for it, shows the failure. Decline the rest with that evidence. Don't push during the loop. Sol reviews the PR text with the code: add `PR text: <paths>. Item spec: <path>. It goes public in Khalil's name. A claim the diff or the evidence doesn't support is a should.` to the round 1 brief, and keep the text in step with each fix. A text finding counts when the diff or the proof output contradicts the claim. In full send, this review is the approval, so it has to end in APPROVE on the final diff and text: a text change after Sol's last APPROVE, even a wording fix that `sol-loop` would let pass, goes to Sol in one more round. A loop that ends stuck or on its budget falls back to full stop.
9. **Push** to my fork after committing every review fix, so the pushed commit is the diff Sol reviewed. Then run `publish init` and fill in the competition terms, as `swarms-publish` describes.
10. **Ask me, or go on in full send.** In full stop, ask me with the harness's question tool. Put the full title and body in the question, with the proof in one line and the `test-budget` and `style` lines, and offer: approve and post now, approve and post at a time I give, or change something. In full send, skip the question when step 8 ended in APPROVE and `test-budget` passes: run `python3 $T publish approve <task dir> --by sol`, then `python3 $T publish check <task dir>`. When it passes, go on to step 11 and post now. When step 8 didn't end in APPROVE, `test-budget` fails, or `check` refuses Sol's approval (a framework PR over 100 changed lines, or one marked security), ask me as full stop does, and after I approve, run `publish approve` again without `--by sol`. Any other FAIL, such as a gh error or a needed rebase, isn't a reason to ask: fix it, then run `approve --by sol` and `check` again. After a rebase, push, set the PR's `sha` in `publish.json` to the pushed commit, and send the rebased diff and the text to Sol for one round. A text fix goes to Sol the same way. Run `approve --by sol` again only on that round's APPROVE. Any other verdict falls back to full stop.
11. **Publish** after approval. Read `../swarms-publish/SKILL.md` and follow it, starting with `publish approve`. In full send, step 10 already ran `approve` and `check`.
12. **Babysit** with `babysit-pr` and `watch_pull_request`. Act only on events newer than the last push. Run `swarms.py ci <pr> --wait`. A CI failure belongs to this PR only if it lists it. Fix real findings with proof before each push. Decline scope growth in a comment written with `leaving-pr-comments`. When the PR conflicts with master, rebase and push with `--force-with-lease`.
13. **Stop** with `unwatch_pull_request` and one verdict: ready, waiting (on Kye's review, or on the framework PR for a docs PR), or blocked (what blocks it, what you tried, what's needed).

An existing PR, named by number, starts at step 6 on its branch, unless the work would change what the PR does. Then it goes through steps 2 to 5 first, with the spec describing the new direction.

## Tests

The swarms `CLAUDE.md` section "Tests: only where they earn their place" says how to write one, and the house rules set the size. To stay inside it:

- Add the new assertions to an existing test that already builds the object, when one fits. Write a new test function only when none does.
- Reuse the stubs and fixtures already in the test file. A new fake model is where most extra lines come from.
- `test-budget` must print PASS. On FAIL, shorten the test by reusing setup and dropping cases that repeat each other, with one statement per line, and keep the assertion that goes red on master. If it still fails, say why in the approval question, and end the push command with `# budget-override: <reason>`, since in Claude Code the guard hook blocks a push that fails `test-budget` or `style`.
- Undo each part of the fix in turn and check that a test fails each time. A case you dropped that nothing else catches goes back in.
- A longer repro written for your own confidence stays in the verify-swarms run folder and doesn't ship.
- A sol-loop finding that asks for more cases is like any other finding: it counts only when the case fails on the branch.

## When to ask me

At the two gates, and otherwise only when:

- you can't prove the change after the direction gate;
- the change would leave the spec's Boundaries (step 6 sends it back to the direction gate);
- someone else's PR now does the same thing.

Before the direction gate, a lead that is wrong or stale goes into the spec, or the item is dropped. Decide everything else and list the decisions in the report.

## Dropping an item

An item is dropped when step 2 can't reproduce its problem, when a Sol blocker stands, or when I choose it at the gate. The first two need no question. Write the reason and the evidence to `tasks/<slug>/DROPPED.md`, then record the reason in the ledger with `python3 $T ledger reason --brief <lead path> --reason "<one line>"`. The row's state becomes `dropped`, and `swarms-picks` doesn't list the item again. When the item is dropped after its issue was opened, the question that tells me also offers closing the issue with the reason. Close it only after I say so.

## Report

The PR link, the verdict, whose approval posted it (mine or Sol's), the proof in one line, the sol-loop rounds and what they changed, and anything unproven. End with the Discord lines from the publish output. A dropped item reports the reason and the path to `DROPPED.md` instead.
