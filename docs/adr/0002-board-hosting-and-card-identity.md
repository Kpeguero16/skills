# Keep one private card record per project across machines

Proposed for [#97](https://github.com/Kpeguero16/skills/issues/97), pending Khalil's review.
[The spec](https://github.com/Kpeguero16/skills/issues/89) requires acceptance,
the #95 baseline and verified access before [#91](https://github.com/Kpeguero16/skills/issues/91).

## Access still blocks #91

The [#90 probe at 854b020](https://github.com/Kpeguero16/skills/blob/854b020588f1204ca77132021568c227554d2e8b/docs/t3-access.md) listed empty projects by path
through the standalone T3 0.1.9 CLI on Windows over loopback. The Mac
candidate is the same CLI against its local T3 server. Even two successful
empty lists cannot prove that either client sees all the work.

Keep #91 in `needs-info`. On both machines, find known threads in two
populated test projects across page boundaries, verify environment,
project and thread IDs after reconnect and reopen the original threads
by saved link. Neither machine has a verified connection for that work.
Also verify ordinary question classification, replies by request ID and
follow-up delivery before enabling them. Missing required operations need
a verified alternative or an explicit scope change.

## Where the board runs

Run a local board client on each machine. Put a project-specific adapter
beside each local T3 server. It calls the local CLI and reports only that
project's observations over an authenticated outbound connection. Avoid
exposing a desktop server to the other machine. This costs an adapter per
host. When a host sleeps, its threads can go stale even while the other
client is online.

For #91, run one writer per project on a designated machine, initially
Windows for Swarms. Both clients read committed records from a private
board service on a separate, always-on host. Route changes through the
designated writer. Only its project credential can commit. Hosting the
service on Windows would save a host but leave the Mac without committed
history whenever Windows sleeps. Until #92, a sleeping writer leaves that
project read-only even if the service is up.

Grant Khalil's clients read access to each enrolled project. Scope each
adapter, writer and local cache to its project. The service checks project
membership on every read and write. Only Khalil's client combines views.
An unrelated project gets no Swarms records, credentials or tasks root.
Hand off project records only to an authorized machine. Keep raw transcripts,
private proof and drafts at their sources. Resolve references with the
reader's own access and show unavailable details when access fails.

## What #91 must persist on day one

Back the service with PostgreSQL. A transaction can enforce uniqueness and
check a revision across machines. This adds a database to operate and back
up. Two local files synced through Git could both accept a conflicting
change or send a reply before either sees the other's commit.

Allocate a permanent card ID once under a unique project and source key.
For Swarms use the Target and stable lead ID, then bind the picked item
to that card. For an unclassified thread use its environment, project and
thread IDs. Keep it unmapped until evidence identifies the work. Attach
owner changes, evidence runs and companion PRs as links. Never infer a
match from a path or title. On restart look up the existing binding before
creating a card. This works without instructions or takeover.

Commit the bindings, source revisions, last successful refresh per source,
stage history and request results with the project revision. Deduplicate
events by stable event ID. Keep the latest valid transition, check conflicts
against the source and show unknown when evidence is missing. Track pending
decisions, holds and missed runs separately. Without verified schedule
history show unknown and skip automatic catch-up.

- T3 owns activity, ordinary questions and delivery. Leave gates, permissions
  and ambiguous questions in T3. An empty queue leaves permission status
  unknown. Offer original thread links only after verification.
- GitHub owns issue and PR identity, revisions, reviews, checks and outcomes.
  Look there for companion PRs even if the ledger lists only one.
- The private Swarms tasks root owns leads, proposals, specs, evidence,
  council records, drafts, ledger and agent-reported manual decisions.
  Other projects supply their own records. Follow [ADR-0001](0001-no-active-target.md).
  Pass the Target explicitly, honor the publish manifest and reject an
  explicit mismatch. Filters never select a global Target.
- Store only references to owner decisions on the board. Authenticated
  decisions belong in a separate owner-only store outside agent write
  access. Stage events and cached replies grant no authority. Keep board
  approvals and outage exceptions disabled without verified owner identity.

## One card through a disconnect

1. Windows binds a lead to card C at project revision 12. After restart
   the Mac reads C and its owner link from the service. The Mac disconnects
   while Khalil drafts an answer. Show the last confirmed stage, stale
   sources and refresh times. Keep the draft local. Refuse commits and
   sends while disconnected.
2. Windows records a handoff on C at revision 13. On reconnect the service
   rejects a new change expecting 12. Show the draft and current record
   together. Require reconciliation and a fresh check that the original
   ordinary question is still pending before Khalil can send.
3. In one transaction the service checks the writer and expected revision
   and reserves a unique project request ID before delivery. Bind it to
   the payload, thread and T3 question ID. Allow only one reservation per
   question. An identical retry returns the recorded status or result
   before checking the old revision. Reject ID reuse with different content.
4. If the writer crashes after sending, both clients see an uncertain
   request. Reconcile against T3 by ID. Record confirmed delivery or retry
   only after proving non-delivery and rechecking the question. If proof
   is unavailable, leave it unknown and do not resend. Apply the same
   rule to follow-ups. Queue acceptance alone cannot prove receipt.

## What #92 adds

Save each instruction in the project with its filter, author, effective
time and revision. Match current and future cards until lifted. Link
acknowledgements and application evidence to the existing card ID, agent
and instruction revision. Keep schedule history in the same project.

Add a writer lease with an increasing generation and use the service clock.
After release or expiry the Mac can acquire the next generation, reload
committed state and reconcile outstanding requests before acting. Check
the generation on every commit and before dispatch. Reject the old Windows
writer on wake. A lease cannot recall an in-flight send.

Manual reassignment alone leaves a waking writer able to race its successor.
Leases require the service to be reachable. If it cannot confirm ownership,
refuse writes. Prove takeover in observation mode before enforcing any
new checks on existing posts.
