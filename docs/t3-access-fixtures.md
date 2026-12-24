# Verify disposable T3 threads after restart

This Windows check used standalone T3 0.1.9 and Codex CLI 0.180.0.
Keep #91 in needs-info. The check covers known fixtures. It cannot prove
that a listing includes every thread or that two machines can communicate.

## Repeat on one host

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
resolution, stale ID rejection, UI handoff or follow-up delivery was tested.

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

The simulated Mac input was

```json
{"A":["MAC-A1"],"B":["MAC-B1"]}
```

Run `python3 scripts/t3_access_verify.py windows.json mac.json` with
the actual Mac export when available. Use MAC-A1, MAC-B1 and successive
numbers for additional fixtures. The output keeps both hosts separate.
Only the Windows rows came from a live server. This offline comparison
does not authenticate either source or exercise a network adapter.
