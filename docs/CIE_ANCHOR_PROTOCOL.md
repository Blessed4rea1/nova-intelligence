# CIE anchor protocol

How CIE keeps its audit log (in SQLite) and its external anchor (a file) consistent when it can stop at any moment. For commands, see the README.

## The ordering rule

A SQLite commit and a file change can't be made together, so CIE never relies on both happening. Every operation uses the same order:

1. **Stage** the next anchor in a temporary file and flush it.
2. **Commit** the audit record, together with the change it describes.
3. **Publish** the staged anchor over the real one.

A stop before step 2 saves nothing and leaves a staged file. A stop after step 2 leaves the anchor one step behind. The anchor is never published before its record is committed, so **an interruption can't leave it ahead of the database**. If it ever is ahead, records have been lost or removed, and every command refuses.

Migration, recovery and resolution then take the write lock again while they publish. That second transaction changes nothing. It stops other writers moving the chain, and it does not matter if it fails to end cleanly.

## Files

| File | Purpose |
|---|---|
| `<db>.audit-head` | The anchor: record count and head hash |
| `<db>.audit-head.tmp` | Next anchor staged by an ordinary audit write |
| `<db>.migration.audit-head.tmp` | Anchor that `migrate-anchor` is about to publish |
| `<db>.recovery.audit-head.tmp` | Anchor that `recover-anchor` is about to publish |
| `<db>.before-recovery-COUNT-HASH.audit-head` | Copy of the anchor that a recovery replaced |
| `<db>.staged-evidence-HASH.audit-head` | Copy of a staged file |
| `<db>.new-RANDOM.audit-head.tmp` | Scratch for creating a file in one step. Never evidence |

Any of the first three `.tmp` files stops CIE from running. Staged files are created exclusively, never overwritten, and only removed after an identical copy is flushed and compared.

## State machines

The state is worked out from the database and files each time. **To restart after any interruption, run the same command again.** A retry finishes the event already recorded and does not add another, so the audit log keeps the first operator and reason. The retrying operator is not recorded.

### migrate-anchor

| State | Recognised by | Next step |
|---|---|---|
| Legacy | Valid chain, no anchor, last record is not a baseline event. A staged target may remain from an attempt that never committed | Stage target, commit `anchor_baseline` |
| Intent | `anchor_baseline` is the last record, no anchor | Publish that event's anchor, refusing if any anchor exists. A lost or damaged target is rebuilt from the event |
| Published | Anchor matches the baseline event | Remove an identical leftover target, report `already_complete` |

Refused: any other anchor, a broken chain, an unfinished recovery, or a chain that changed after the target was staged.

An ordinary staged file that was already there is copied, classified in the event (`malformed`, `possible_uncommitted_write`, `matches_existing_record` or `not_in_this_chain`) and left in place. CIE stays closed until it is resolved.

If an anchor is deleted straight after a completed migration, with no later records, the result looks like the Intent state. Running the command again recreates the same anchor from the same event.

### recover-anchor

| State | Recognised by | Next step |
|---|---|---|
| Interrupted | Exactly one record after the anchor, matching the staged file | Copy anchor and staged file, commit `anchor_recovery` |
| Recorded | Recovery event is last; anchor, staged file and target all match it | Check both copies, publish the target |
| Published | Anchor matches, staged file is the one in the event | Check the copy of the original anchor, remove the staged file |
| Done | Anchor matches, nothing left over | Report `already_complete` |

### resolve-staged-anchor

| State | Recognised by | Next step |
|---|---|---|
| Abandoned | Anchor matches, but a staged file remains | Copy it, swap in the next anchor, commit `staged_anchor_resolved` |
| Recorded | Resolution event is last and its anchor is staged | Publish it |
| Done | Anchor matches, nothing left over | Report `already_complete` |

`recover-anchor` and `resolve-staged-anchor` each refuse a state left by the other and name the right command.

## Other logs

`AuditLog` holds the write protocol, and `Guardian` inherits it. The orchestrator's `TaskLog` uses it too, in its own database with its own anchor, so everything here about writes, states and recovery applies to both. `TaskLog` also holds a lock file while it is open, which CIE does not. The recovery commands don't check that lock.

## Registry changes

Each change goes through `Guardian.audit(..., mutate=...)`. That checks the anchor, then saves the change and its audit record in one SQLite transaction, so neither can exist alone.

- `register()` only adds candidates. They need no authorisation, because nothing serves one until it is promoted.
- `set_status()` only records why a candidate was not promoted. It refuses any config that has been in production.
- Production changes only through `promote()` (single-use Guardian token), `rollback()` (to a config promoted earlier) and `confirm_canary()`.

| Status | Meaning |
|---|---|
| `rejected_guardian` | Broke a Guardian rule |
| `rejected_experiment` | Did not improve on production in the experiment |
| `outranked` | Improved, but another candidate in the same cycle did at least as well |
| `rejected_gate` | The best candidate of its cycle, but blocked by the Critic or another gate check |

These describe decisions and never influence them. `outranked` records name the other candidate in `outranked_by`. Before `outranked` was added, those candidates were usually recorded as `rejected_experiment`. Older records are not rewritten, so for them compare the `experiments` table, where the verdict is `improved`.

Spending a token is a separate step before promotion. If promotion then fails, production is unchanged and a new authorisation is needed.

Each approval records the newest `production` entry for its agent. `promote()` checks, in the same transaction as the change, that the config is still a `candidate` and that no newer entry exists. If either check fails, the token is spent, nothing changes, and `promote_denied` records why. Approvals made before this was recorded count as expired.

A cycle that stops early can leave configs with the status `candidate`. The next cycle that looks for improvements tests them first, up to its usual number of candidates.

## Durability

- **Files:** contents are flushed with `fsync`. On POSIX the folder is flushed too. On Windows, moves use `MOVEFILE_WRITE_THROUGH`, and sharing violations are retried for about half a second.
- **SQLite:** audit transactions use `synchronous=EXTRA` and `journal_mode=TRUNCATE`. SQLite's default of deleting the journal could let a power cut undo a finished commit, which would leave the anchor ahead.

## What this does not guarantee

- **Power loss is not tested.** The tests end the process at each step. They don't cut power, and drives can report a flush that has not happened.
- **Windows folder entries can't be flushed.** File creation and deletion rely on NTFS journalling. If a deletion is undone, a staged file reappears and CIE refuses to run.
- **Losing the recovery target** after its event is committed makes recovery refuse. Restore the database and anchor together from a backup.
- **Write access defeats it.** Someone who can write to both the database and its folder can forge all of this evidence. Python code in the same process can also bypass the registry.
- **Telemetry, proposals and experiments** are not individually audited.
- **One writing CIE process at a time.** Others may be refused while a write is in progress.
