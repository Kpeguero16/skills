# T3 access from a separate client

Keep #91 in `needs-info`. Both hosts listed disposable projects by path
and ID and recovered local Codex transcripts after restart. Both rejected
saved URLs as arguments to `thread show`. The [fixture checks](t3-access-fixtures.md)
verified local reads by ID and a Windows follow-up with an exact ACK.
Each host combined the other host's manually supplied aliases with its
own. Windows paged the six saved seeds locally. Source pagination,
remote discovery, browser or app handoff and safe replies remain open.
The spec also requires the #95 baseline. Khalil accepted
[ADR-0002](adr/0002-board-hosting-and-card-identity.md)
for #97. This investigation grants no rollout approval.

## Repeat the Windows check

On 2026-12-22 I used Python 3.12 and the standalone Windows executable from
[the T3 CLI package](https://www.npmjs.com/package/t3/v/0.1.9). The installed
desktop executable reported 0.1.9.0. The probe needs permission to execute
the binary, write a temporary directory and bind loopback. The Windows
sandbox denied access to new temporary directories, so I ran it outside
that sandbox as the local user. No pairing, provider credentials, agent
session API or custom bridge was needed.

With Node installed, run these commands in PowerShell from the repo root.
The first command installs the pinned runtime in the npm launcher's cache.

```powershell
npx.cmd --yes t3@0.1.9 --help
$cli = "$HOME/.t3/runtime/versions/0.1.9/t3.exe"
& $cli thread --help
& $cli thread list --help
& $cli thread start --help
python3 scripts/t3_access.py $cli
```

Use the standalone binary, since the probe gives each run a fresh home and
an empty PATH. The Windows check passed with the original probe at
`854b020` and again with the first-add retry on Python 3.12.10 and T3 0.1.9.

## Repeat the macOS check

The remote agent tested the probe on macOS 27.2.1
arm64 with Node 24.5.0, npm 11.18.0 and Python 3.14.7. It used a temporary
HOME and npm cache. To repeat the empty-project check, copy
`scripts/t3_access.py` to `probe.py` in a temporary
directory. In a subshell with HOME and npm_config_cache set to fresh
directories, run the following commands there.

```sh
npx --yes t3@0.1.9 --help
cli="$HOME/.t3/runtime/versions/0.1.9/t3"
"$cli" --version
python3 -B probe.py "$cli"
```

The binary reported 0.1.9. At `854b020` the first add failed once for
an unknown reason. At `764d5cd` the server sometimes accepted TCP
connections before the CLI could add a project. The first add exited 78
with an ownership error. With the retry below, the remote agent reported
three consecutive passes in the same environment. A separate instrumented
run confirmed that the probe retried the first add.

## What the probe checks

The probe starts `t3 serve` on 127.0.0.1 with a temporary base directory.
Separate CLI processes use that same directory. They add empty directories
a and b with `project add`, then run `thread list --project PATH --json`
twice per project. Finally `thread show probe-90-missing --json` tries an
invented ID. The probe discards raw output and stops the server on exit.
A startup attempt with port 0 exited early. The probe now selects a free
port. At `854b020` it waited three seconds and checked whether the process
was still running. The revised probe waits up to 20 seconds for a loopback
connection while checking for early exit. A listening port alone cannot
prove that T3 can add a project. Only the first add can retry. It must
exit 78 and print both `ServerAlreadyRunningError: A T3 Code server already owns`
and `server-owner.sqlite is the ownership lock` on stdout. The probe waits
100 ms between attempts while the server runs. All attempts share the
first add's 20-second deadline.
Without optional flags it exits zero only for the following sequence.

```text
a added
b added
a empty
b empty
a empty
b empty
missing thread show exit 1
```

| Observation | Windows | macOS |
| --- | --- | --- |
| Add a and b | Pass, both commands exited 0 | Pass, both succeeded in three consecutive runs with the revised probe |
| List by path | Pass, both returned [] | Pass, both returned [] |
| Repeat in fresh client processes | Pass, both returned [] again | Pass, both returned [] again |
| Read an absent thread | Failed as expected, exit 1 | Failed as expected, exit 1 |

Exit 1 alone gives no reason for the failed read.

## Repeat the populated check

Use the same standalone 0.1.9 executable and script on either host. Append
`--populated` to the Python command above. On macOS the copied script still
uses the name `probe.py`. On Windows I ran this twice on 2026-12-22.

```powershell
python3 scripts/t3_access.py $cli --populated
```

Use only a disposable home with no provider executable or credentials
available to T3. The script supplies a fresh home, an empty PATH and an
allowlist of environment variables. It does not enforce network isolation.
An invented provider instance left the list empty in a separate Windows
trial. The repeatable check uses `thread start PATH SEED --provider codex
--model probe-invalid --wait --json` after the empty checks. It requires
exit 1, a failed run and a Codex session-open error. No provider session
opened for either seed. Each project gets a different random message.

Each CLI invocation reconnects to the same running server. The probe
matches the ID printed by `project add` and the thread ID returned by
`start` against the sole row from `thread list --project PATH --json`.
It reads the seed with `thread show ID --messages 100 --json`, lists
again by project ID and checks both transcripts again. It also tries
`thread show URL --json` with the first saved link. A nonzero URL exit
is a reported observation and does not stop the messaging checks.
Exit zero for the script means the checks reached the final copy count.

For the first follow-up, `thread send ID MARKER --json` must return the
target ID, a message ID and `delivery` of `started`. For a different marker,
the client discards stdout and ignores the exit status. After each send,
the probe compares the ordered user messages in both threads with the
expected messages. It never retries a send. This simulates a lost client
acknowledgement, without interrupting the server or testing a network fault.

## Windows follow-up with project defaults for #90

This separate check skipped `--populated`. It used standalone T3 0.1.9
and Codex CLI 0.179.0 with two fresh temporary project folders in a
disposable local T3 base directory. The setup referenced the existing
Codex sign-in without reading any secrets.

Both `thread start` attempts relied on project defaults. Neither project
had a default model, so both commands exited 1 before creating a thread.
Listing threads by project path and by project ID returned `[]` for both
projects. The CLI help confirmed the flags for a retry. Specify
`--provider codex --model <available slug>` explicitly. These attempts
provide no evidence that a live worker received or answered a message.

Both project IDs and the local environment ID stayed the same after a
server restart with the same base directory.

## Authorized live Windows test for #90

The Windows agent used T3 0.1.9's bundled `t3.cmd`, the installed
`codex.exe` on PATH and the default `CODEX_HOME`. The model catalog
listed `gpt-6.3-astra` as supported. This test ran separately from the
isolated probe.

The agent started one local server and added two empty temporary
directories as projects. It ran `thread start` once per project with
a different marker and a 90-second limit per start.

```text
t3.cmd serve --host 127.0.0.1 --port <port> --base-dir <base>
t3.cmd project add <path> --base-dir <base>
t3.cmd thread start <path> "Reply only with ACK-<unique marker>, no tools or file access." --provider codex --model gpt-6.3-astra --wait --json --base-dir <base>
```

Both runs completed without error. Each reply matched its requested
ACK exactly. Before and after restarting the server with the same base
directory, the agent checked both projects.

- `thread list --project <path-or-ID> --json --base-dir <base>` returned
  only the matching thread for each project, by both path and ID.
- `thread show <ID> --json --base-dir <base>` showed one run with exactly
  the original prompt and the matching assistant reply.
- `thread show <returned-URL> --json --base-dir <base>` exited 1 with
  `Thread <URL> is no longer available.` The help documents a thread ID.

The environment ID, project IDs, thread IDs and saved links stayed the
same. This run didn't compare the environment ID with the URL segment.
The [later Windows check](t3-access-fixtures.md#original-windows-fixtures)
confirmed a match for all four fixture URLs.
The agent verified cleanup. It did not open links in a browser, send
follow-ups or answer gates. The replies confirm only that Codex received
and answered the initial prompts.

## Earlier offline and sandbox checks on macOS for #90

One agent ran `npx --yes t3@0.1.9 --help` with a disposable HOME and npm
cache, then used the standalone binary with an empty PATH. The server
listened on loopback. Every command used the same temporary `--base-dir`,
including after the agent restarted the server.

The agent ran `project add <path>` for a and b, then tried
`thread start <path> "hello a" --provider offline-probe --model dummy --json`
for a and the equivalent command with `"hello b"` for b. Both starts
rejected the disabled provider, exited 1 and created no thread. The
diagnostics gave distinct project IDs that stayed the same across the
restart. Before and after the restart, `thread list --project <path or id> --json`
returned `[]` for each project by both path and ID. The CLI rejected
`thread list --limit 1` and `thread list --cursor 1` in separate attempts.

Another agent ran the `--populated` probe at `0cde73e` twice under
`sandbox-exec` with loopback allowed and external network access denied.
Both runs exited 1 before seeding any threads and printed the same output.

```text
a added
b added
a list failed
```

The diagnostic reported `spawn EPERM` in `OpenCodeServerLedger.make`.
A separate attempt to run `/bin/ps` also failed with permission denied
even when the sandbox restricted only network access. Neither agent
opened a provider session.

## Live macOS test for #90

Register both projects before starting either thread. In the first Mac
test, the start for a failed because the project was unregistered. The
agent then registered both projects and used the remaining start for b.
Only b had a thread, and Codex returned its exact ACK.

For the next test, the Mac agent used T3 0.1.9 and Codex CLI 0.179.0
with `gpt-6.3-astra`. It ran the server in a separate terminal and
registered two new empty temporary directories.

```text
t3 serve --no-browser --host 127.0.0.1 --port <port> --base-dir <base>
t3 project add <path-a> --base-dir <base>
t3 project add <path-b> --base-dir <base>
```

The projects had distinct IDs. Before either start, the agent ran
`thread list --project <path-or-ID> --json --base-dir <base>` by path
and ID for each project. All four calls returned `[]`.

The agent made exactly two additional authorized starts with different
random markers. Both succeeded within the 90-second limit per start.

```text
t3 thread start <path-a> "Reply only with ACK-<marker-a>, no tools or file access." --provider codex --model gpt-6.3-astra --wait --json --base-dir <base>
t3 thread start <path-b> "Reply only with ACK-<marker-b>, no tools or file access." --provider codex --model gpt-6.3-astra --wait --json --base-dir <base>
```

Before and after restarting the server with the same base directory,
the agent checked both projects.

- Listing by path and project ID returned only each project's own thread.
- `thread show <thread-ID> --json --base-dir <base>` returned the exact
  prompt and ACK for each thread. Neither transcript contained the other
  project's marker.
- Both URLs encoded the correct environment and thread IDs. All four
  `thread show <returned-URL> --json --base-dir <base>` calls exited 1
  with `Thread <URL> is no longer available.`

The environment ID, both project IDs, both thread IDs and both links
stayed the same. The agent verified cleanup. It made no retries, sent no
follow-ups and did not test browser links, cross-host access or gates.

## Later fixture checks

In a separate Windows run, two question threads showed one pending
request each. On the Mac, the provider rejected two `gpt-6.3-astra`
starts and T3 kept both failed rows. In two fresh projects verified
empty by path and ID, both `gpt-5.6-luna` runs reported that
`request_user_input` was unavailable in default mode. Before and after
restart, list omitted the count and show returned zero for each. Keep
questions manual in T3 and permissions unknown on both hosts.

The Mac agent verified the supplied `snapshot()` after restart with an
independent environment ID and ran `merge()` with the Windows aliases.
The Mac CLI rejected `--limit`. The Windows verifier rejected swapped
hosts and, in local page mode, a missing seed. It returned three stable
pairs and an empty fourth page. See the [fixture procedure](t3-access-fixtures.md)
for the exact inputs and the separate two-start Windows delivery check.

## Results and remaining checks

On Windows, `thread --help` listed only list, start, send and show.
`thread list --help` offered no cursor, offset or page size. The message
count on show limits transcript history. It cannot select a thread page.
`environment list --json` returned an empty list of linked environments.
The two saved URLs shared a stable path segment before the encoded thread
ID. The thread JSON supplied no separate environment ID to compare with it.
The Windows `--populated` probe never opened a browser, restarted the
server or linked machines.

| Operation | Windows | macOS |
| --- | --- | --- |
| Discover one seeded thread per local project | Pass after failed starts and after live replies, by path and ID | Pass, each project listed only its own thread by path and ID before and after restart. |
| Combine manually transferred aliases | CLI merged both exports | Mac agent merged both exports |
| Discover across hosts automatically | Untested | Untested |
| Force a second T3 source page and recover the last seed | Untested | Untested |
| Compare explicit environment IDs after reconnect | Local ID survived restarts with empty and populated projects | Local ID survived the live restart |
| Compare project IDs after reconnect | Both matched add and resolved by ID. Both stayed stable across restarts with empty and populated projects. | Both IDs stayed stable in the offline and live restart checks |
| Compare thread IDs after reconnect | Pass, both matched start. Both live IDs survived the restart. | Both live threads kept their IDs |
| Compare saved links after reconnect | Pass, both unchanged, including across the live restart | Both links stayed the same and encoded the correct environment and thread IDs |
| Reopen by thread ID | Pass, both seeds matched. Both live transcripts matched before and after restart. | Both prompts and ACKs matched before and after restart. Neither transcript contained the other marker. |
| Open the saved URL with thread show | Exit 1 on the first synthetic URL and on live URLs before and after restart. Help specifies an ID. | All four lookups exited 1 before and after restart with `Thread <URL> is no longer available.` |
| Open the original thread in the app by link | Untested | Untested |
| Read a pending ordinary question and its request ID | Untested | Untested |
| Separate it from a synthetic gate on the same mechanism | Untested | Untested |
| Answer only the classified ordinary request by ID | Untested | Untested |
| Observe resolution on a fresh read | Untested | Untested |
| Replay the stale request ID and verify rejection | Untested | Untested |
| Detect a known permission separately and leave it pending | Untested | Untested |
| Send a unique marker to a busy test thread and observe queue acceptance | Untested | Untested |
| Send to a failed test thread | Pass, CLI reported started | Untested |
| Read the marker in thread history | Both live prompts appeared once each before and after restart. The control stayed empty. | No sends |
| Verify worker receipt | Initial prompts and one idle follow-up reached Codex. | Both initial prompts reached Codex. No sends. |
| Verify a matching worker response | Initial ACKs and the idle follow-up ACK matched before and after restart. | Both initial ACKs matched. No sends. |
| Drop the acknowledgement and count copies before any retry | Pass, once in a and absent from b | Untested |
| Compare due times with starts within ten minutes | Untested | Untested |
| Omit a start with complete history and detect the miss | Untested | Untested |
| Deny history access and verify unknown status | Untested | Untested |
| Compare an agent reply with a test owner's identical reply | Untested | Untested |
| Verify a separate decision store accepts the test owner | Untested | Untested |
| Verify the same store rejects an agent | Untested | Untested |
| Reserve an enforceable maximum before launch | Untested | Untested |
| Reconcile measured parent spend with billing | Untested | Untested |
| Reconcile proof worker charges separately | Untested | Untested |
| Reconcile each retry separately | Untested | Untested |
| Reconcile Sol charges separately | Untested | Untested |
| Count every child start against an independent launch log | Untested | Untested |
| Time out the caller while a worker keeps running | Untested | Untested |
| Stop that worker at its deadline | Untested | Untested |
| Confirm termination independently after reconnect | Untested | Untested |

## Consequences

Keep each affected feature in `needs-info` until a check passes or the
owner changes scope. The local read fallback does not establish UI access.

- #91 and later work need discovery and links. Keep inline replies off.
  Handle gates and ambiguous questions in T3. Show permission status as
  unavailable even when the ordinary queue is empty. Offer links once verified.
- Hold #91 follow-ups and #92 group sends pending busy-thread and delivery
  checks. Treat uncertain delivery as unknown and reconcile before retrying.
- Show schedule history as unknown in #91. Hold automatic catch-up in #93
  and #94 pending verified history or an independent schedule log.
- Disable #92 outage exceptions and #94 board approvals. Keep the existing
  manual gate. An agent's account of a reply cannot authenticate the owner.
- Claim no monetary cap for #93 or #94. Count and duration limits require
  explicit selection and proof of child accounting and termination.
  Hold unattended starts. A caller timeout proves neither shutdown nor spend.
