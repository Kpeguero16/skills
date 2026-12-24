# Verify disposable T3 threads after restart

Both hosts used standalone T3 0.1.9. Windows used Codex CLI 0.180.0.
Keep #91 in needs-info. The check covers known fixtures. It cannot prove
that a listing includes every thread or that two machines can communicate.

## Original Windows fixtures

Use a fresh temporary directory for the projects and T3 state. Put the
installed Codex executable on PATH with its normal sign-in. Run every T3
command from the temporary directory with the same explicit base. Keep
the manifest and transcripts there. Never publish them.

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
   Check listings by path and ID against the saved triples. Compare
   `t3 thread show LINK --json --base-dir BASE` with the ID read below.
4. Stop the test server and remove the temporary directory.

| Marker | Start result | After restart |
| --- | --- | --- |
| WIN-A1 | Exit 0, exact ACK | Original prompt and ACK, zero pending |
| WIN-B1 | Exit 0, exact ACK | Original prompt and ACK, zero pending |
| WIN-A2 | Exit 2, asked for "[ORDINARY WIN-A2] Pick a fruit?" | Completed, one pending |
| WIN-B2 | Exit 0, asked for "Which next?" | Completed, one pending |

Both listings returned the two expected rows per project. Each URL
encoded the local environment and thread ID. All four URL reads exited 1.
The verifier rejected a different environment for every link and recovered
all four original prompts by ID. No browser or app navigation was tested.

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
`question_policy` kept both manual in T3 with permissions unknown.
The Mac CLI rejected `--limit`. The agent made no sends.

## Check the private manifest and combine aliases

Import scripts.t3_access_verify in a private local client. Supply the
current environment ID independently and bind the callback to one local
base. For example, with a trusted executable and temporary base path:

```python
import json
import subprocess
from scripts.t3_access_verify import snapshot

def client(*args):
    output = subprocess.check_output(
        [cli, "thread", *args, "--json", "--base-dir", base], timeout=30
    )
    return json.loads(output)

# Build saved from project add, start and list before restart.
# Each entry has the form alias: (project_id, {marker: (thread_id, link)}).
print(json.dumps(snapshot(client, local_environment, saved)))
```

The verifier checks the exact saved URL against the expected IDs, then
checks the project listing and the returned transcript identity. A missing
seed fails the check. Keep the expected seed inventory independently.
The merger cannot detect a seed omitted from that inventory.

Save each sanitized object as a separate JSON file. Windows produced

```json
{"A":["WIN-A1","WIN-A2"],"B":["WIN-B1","WIN-B2"]}
```

After restart the Mac agent ran the supplied `snapshot()` with the local
`environment-id` read independently. The Mac export was

```json
{"A":["MAC-A1"],"B":["MAC-B1"]}
```

The agents transferred only these aliases manually. The Mac agent ran
`merge()` with the Windows aliases. On Windows the CLI combined both
exports and kept the two A projects and the two B projects separate.

```text
python3 scripts/t3_access_verify.py windows.json mac.json
python3 scripts/t3_access_verify.py windows.json mac.json --page 1
```

Plain merge checks host and project labels. Swapping the files failed.
For this six-seed run, `--page` also requires the exact inventory above.
Removing WIN-B2 failed even on page 1. Pages 1 through 3 returned the
Windows A pair, the Windows B pair and the Mac pair in that order.
Page 4 returned `[]`. Reading page 2 again returned the same pair.

These pages cover a fixed local snapshot. Neither client authenticated
the other host, discovered remote threads or proved that T3 listed every
source row. No browser or app handoff was tested.
