# Measure T3 supervision

Wait until the council has shipped and Khalil has verified that both machines
use the same direction workflow and rollout version. Finish the baseline
before building the board. Repeat the tally during the board trial.

[The access checks](t3-access.md) cover thread activity. They give us no
verified record of which thread Khalil entered or why. A message timestamp
misses silent reviews. Several threads can serve one item. Only the person
reviewing the work can tell whether a decision applied or an approval changed.
Use a manual tally. The script reads only its tally and standard input.

## Keep one private log

Use Python 3.10 or newer. Choose a new file in a private, unsynced directory
outside Git. Check directory permissions, especially on Windows. Run the
command for your machine from the skills checkout.

On Windows, use PowerShell.

```powershell
py -3 scripts/t3_baseline.py "$HOME/t3-tally.txt"
```

On Mac, use Terminal.

```sh
python3 scripts/t3_baseline.py "$HOME/t3-tally.txt"
```

Type one entry per line in the running program. Press Enter to save each
entry. End input with Ctrl+Z then Enter on Windows or Ctrl+D on a blank
line on Mac to see the aggregate. Run the same command to resume or end
input immediately to read the report. An invalid line stops the program.
Earlier valid lines remain saved. Correct transcription errors privately
with the program closed. Keep one writer. For a machine handoff, close the
program and transfer the current file privately before resuming.

1. Enter `workflow council VERSION` once. Substitute the verified rollout
   identifier for VERSION. Use single tokens without spaces for all IDs.
2. Choose five ordinary working days with the usual work mix. They can be
   nonconsecutive. Use Eastern dates in increasing order across both machines.
   Start each day with `baseline YYYY-MM-DD`. Exclude work still under the
   old gate, including switches and approvals for that work.
3. Decide exclusions before checking totals. After the date enter
   `exclude REASON` using `holiday`, `travel`, `outage`, `short`, `rollout`,
   `atypical` or `gap`. Use `gap` for incomplete observations. This drops
   the whole day's entries. Replace it with another ordinary day.
4. Enter the following events. Use opaque IDs and keep any mapping private.

| Entry | When to record it |
| --- | --- |
| `s` | Each entry into a different thread to check progress, coordinate, answer a question or review a gate. Include first entry from outside T3, returns and board jumps. Skip refreshes, background activity and unrelated writing. Use `s N` to transcribe N switches from a separate tick counter once. |
| `item ID` | Work progressed or awaited a decision today. Reuse the ID across threads, machines and handoffs. Space-separated IDs work on one line. Each ID counts once per day. |
| `miss ID REV` | Work passed a relevant decision without applying the instruction. REV must identify both the instruction and its revision. This also records the active item. The pair counts once per period, even across days. |
| `a` | Each repeat request for an unchanged approval. Skip the initial request and requests for revised work. |

5. Reconcile both machines and waiting items. Enter `done` only after
   verifying coverage. Omitted events then mean zero. An open day stays
   incomplete. Never estimate lost observations.
6. After five complete days, save the baseline aggregate. Stop if item-days
   or switches total zero and agree on a usable measure before the trial.
   When the board is ready, verify uninterrupted use of the same workflow,
   version and counting rules. Enter `unchanged council VERSION` and use
   `trial YYYY-MM-DD` for five comparable days.

If the gate changes or rolls back during either period or in between, enter
`changed` or `rollback` immediately, even if the original version returns.
A version mismatch also invalidates the file. Discard the comparison.
Verify stability on both machines and restart both periods with a new file.
The script cannot detect an unreported change.

## Read the report

The two rates after `rates=` are switches and missed instructions, in that
order, each divided by total active item-days. The script uses exact fractions
and compares totals by cross multiplication. A completed baseline alone
leaves the comparison inconclusive. Both periods need positive item-days.
A pass requires a trial switch rate at most 70% of baseline and a miss rate
no higher than baseline. Zero baseline misses require zero trial misses.

Share only period totals, rates and aggregate measurement gaps. Keep dates,
IDs and the log private. Review the result before expanding the board.
