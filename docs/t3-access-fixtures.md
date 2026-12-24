# Verify disposable T3 threads after restart

Both hosts used standalone T3 0.1.9. Windows used Codex CLI 0.180.0.
Keep #91 in needs-info. The check covers known fixtures. It cannot prove
that a listing includes every thread or that two machines can communicate.

## Original Windows fixtures

Use a fresh temporary directory for the projects and T3 state. Put the
installed Codex executable on PATH with its normal sign-in. Run every T3
command from the temporary directory with the same explicit base. Keep
all test output there. Never publish it.

1. Run `t3 serve --no-browser --host 127.0.0.1 --port PORT --base-dir BASE`.
   Use a free port. Run `t3 project add PATH --base-dir BASE` for A and B.
   Require two distinct IDs. Run `t3 thread list --project KEY --json --base-dir BASE`
   for each path and each ID. Require four empty arrays before any start.
2. With authorization, run `t3 thread start PATH PROMPT --provider codex --model gpt-6.3-astra --wait --json --base-dir BASE`
   once per fixture. Count each attempt before launch. Windows used four
   attempts, zero retries and zero sends. A1 and B1 asked for the exact
   reply ACK followed by a hyphen and the marker, without tools or files.
   A2 and B2 asked for one request_user_input call and no other tools.
3. Match each start ID to the project's list row and save its link.
   Stop the server and restart with the same base. Compare the temporary
   base's environment-id file with the prior value. This is a local
   implementation detail. Do not infer the local environment from a link.
   For each project, list by path and ID again. Match each row to its
   original project ID, thread ID and link. Check the environment and
   thread IDs in the link against the independently recorded values.
   Run `t3 thread show ID --json --base-dir BASE` and check the returned
   thread ID, original prompt, reply and pending count. Repeat with
   the saved link in place of the ID and record the exit code.
4. Stop the test server and remove the temporary directory.

| Marker | Start result | After restart |
| --- | --- | --- |
| WIN-A1 | Exit 0, exact ACK | Original prompt and ACK, zero pending |
| WIN-B1 | Exit 0, exact ACK | Original prompt and ACK, zero pending |
| WIN-A2 | Exit 2, asked for "[ORDINARY WIN-A2] Pick a fruit?" | Completed, one pending |
| WIN-B2 | Exit 0, asked for "Which next?" | Completed, one pending |

Both listings returned the two expected rows per project. Each URL
encoded the local environment and thread ID. All four URL reads exited 1.
All four links failed the identity check when the expected environment
changed. Reads by ID recovered all four original prompts.
No browser or app navigation was tested.

The installed thread help listed list, start, send and show. List rejected
both --limit 1 and --cursor 1. The [CLI reference](https://t3.codes/docs/cli)
also describes versions with additional commands. I found no supported
external question answer command or way to force a second thread page
in this build. An empty linked environment list gave no remote access.

Show returned pendingRequestCount and messages with role, runId and text.
Neither a run ID nor a prompt tag identifies a pending request. The two
counts cannot distinguish ordinary questions from gates. Use the validated
read to locate the conversation locally. Leave all decisions to the
operator in T3. Permission status stays unknown even at zero. No answer,
resolution, stale ID rejection or UI handoff was tested.

## Windows follow-up in a separate base

The installed Codex catalog listed `gpt-6.3-astra` as supported. After the
four empty checks above, the agent used exactly two authorized starts.
The first used the explicit provider and model above in A. The agent
checked the exact ACK and zero pending requests before spending the
second start on the same thread.

```text
t3 thread send ID "Reply only with ACK-<fresh-marker>. No tools or file access." --wait --json --base-dir BASE
```

Both commands exited 0. Send returned the original thread ID. Before and
after restart, show returned exactly the two unique prompts and their
matching ACKs in order, once each, with zero pending requests. Both path
and ID listings showed the same thread and link in A and no rows in B.
The environment ID stayed stable. The agent removed the temporary base.
There were no retries or resends. This tested an idle thread. It did
not exercise queueing or recovery from a lost live acknowledgement.

## Mac question fixtures

The Mac agent reported two earlier starts that the provider rejected
for `gpt-6.3-astra`. T3 retained both failed rows. The agent registered
two fresh projects and confirmed empty listings by path and ID for each.
One `gpt-5.6-luna` start per project asked for `request_user_input`.
MAC-A1 and MAC-B1 both completed and reported that the tool was
unavailable in default mode. Before and after restart, list omitted the
pending count and show returned `pendingRequestCount` of 0 for both.
Both runs required manual review in T3. Permission status was unknown.
The Mac CLI rejected `--limit`. The agent made no sends.

## Repeat the local pagination check

After restart, each host checked its own threads against the original
markers and read its environment ID independently. The agents exchanged
only the project aliases and markers below by hand.

| Host | Project A | Project B |
| --- | --- | --- |
| Windows | WIN-A1, WIN-A2 | WIN-B1, WIN-B2 |
| Mac | MAC-A1 | MAC-B1 |

To repeat the check, record the expected markers before listing threads.
Compare the full list for each host and project with that inventory before
selecting a page. A marker missing from both lists will go undetected.
Keep the host with each project alias so the two A projects stay separate,
as do the two B projects.

A separate local helper validated the snapshot and checked pagination.
This repository does not include the helper.

Both hosts combined the lists. On Windows, swapping the host labels failed
the check. Removing WIN-B2 also failed, even when requesting only page 1.
To reproduce the page order, read the table row by row, left to right,
and take two markers at a time. Pages 1 and 2 held the Windows A and B
pairs respectively. Page 3 held both Mac markers. Page 4 returned `[]`.
Reading page 2 again returned the same pair.

These pages cover a fixed local snapshot. Neither client authenticated
the other host, discovered remote threads or proved that T3 listed every
source row. No browser or app handoff was tested.
