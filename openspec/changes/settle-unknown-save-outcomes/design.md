## Context

A call's original identity, its origin, is the hash of its idempotency key and its argument digest (`writer_lease.py:5852`). The key's namespace holds the vault and the client binding (`writer_lease.py:5705-5714`). An implicit key adds the token's issuer and subject (`command_surface.py:1451-1463`). So every sign-in of one user on one client shares the origin, and the idempotency key, of an identical call. An implicit key has a 600 s retry window and an explicit key 24 h (`writer_lease.py:113`, `writer_lease.py:175`).

Two stores hold a claim on that origin:

- The intake row. A failed row with an unresolved effect gets an unbounded retry deadline (`write_intake_access.py:598-621`). The projection triggers store that deadline (`write_intake_access.py:725-729`, `write_intake_access.py:794-806`).
- The idempotency claim of the identity that ran. A queued save replays under `intake:<id>` (`write_intake.py:1714-1715`). An open receipt replays under the call's own key (`write_intake.py:3520-3525`, `writer_lease.py:7432-7436`). An interactive covered save runs under its own key. An unknown terminal never expires (`writer_lease.py:4969-4970`, `writer_lease.py:5024-5025`).

A resend whose newest retained row belongs to another sign-in raises `SAVE_ALREADY_SENT`, whatever the row's state (`write_intake.py:3194-3199`). An authorization session gets the same answer (`write_intake.py:3120-3123`). Its next step names two local commands (`write_intake.py:4759-4772`). The sender's own resend of an unknown save answers "The earlier queued save failed" (`write_intake.py:3872-3878`, `write_intake.py:3838-3851`), which is not what happened.

The notice tells the agent to send an unknown queued save again if it did not land (`write_intake_settle.py:52-54`). It tells the agent to have the person settle an unknown kept save (`write_intake_notice.py:134-137`). Neither resend can run.

## Goals / Non-Goals

**Goals:** an unknown save holds its identical call for a bounded time. Another sign-in of the same client hears the earlier save's state. More unknown saves settle by evidence. An unknown save closes when its own call lands. The agent gets one next step.

**Non-Goals:** a new intake table. A change to the projection triggers. A change to how a definite outcome is recorded. A run of an unknown save by the drainer or the sweep. The unknown claim of a mutation that neither the intake nor the kept-save seam records, which stays fail-closed.

## Decisions

### 1. The hold is the retry window, and a setting can lengthen it

The hold of an unknown save is the save's own retry window or `EVERMATTER_UNCONFIRMED_SAVE_HOLD_SECONDS`, whichever is longer. It counts from the time that the outcome was recorded. The setting defaults to 600 s. So an implicit-key save is held for 10 minutes and an explicit-key save for 24 hours.

The reason is the applied case. An identical call to a save that is proven applied runs again once its retry window ends (`write_intake.py:3204-3206`, `writer_lease.py:5011-5033`). A longer hold for an unknown save prevents no duplicate that the applied case prevents. It only delays the resend that the agent sends after it reads the target. Inside the retry window an identical call is a retry of the same request, by the key's contract. So the setting cannot shorten the hold below that window.

`unconfirmed_hold_seconds(retry_window)` reads the setting. It sits in `write_intake.py` beside `head_wait_seconds` (`write_intake.py:221-227`), and the intake and the idempotency store both call it. A value that is not a finite number of seconds gives the default. The caller's retry window equals the save's, because both come from the same key (`writer_lease.py:5841-5852`).

Each held answer logs `unconfirmed_resend_held` with the time left. That count shows whether agents meet the hold after they check the target. If they do, evidence that ends the hold early is the next step, not a shorter hold.

### 2. The hold applies when a resend is read

The intake keeps storing an unbounded deadline for an unknown row. `_stored_answer` (`write_intake.py:3173-3216`) compares `finished_at` plus the hold with the read's one `checked_at`. An unknown row whose hold has ended is no claim, and the call runs.

This needs no trigger rewrite and no backfill. An unknown row that an earlier release left with no end is released by the same read once the upgrade ships. A rollback restores today's unbounded hold, because the stored rows do not change. The cost: an ended unknown row stays in the projection's unbounded range and in the drainer's cache of unresolved origins (`write_intake.py:1414-1434`). An identical call then reads the store once before it runs.

The idempotency store applies the same hold to an unknown terminal, but only for a client call of a command that the intake or the kept-save seam covers (`writer_lease.py:7527-7540`). Intake replays never qualify. For such a call, `_expired_row` (`writer_lease.py:5011-5033`) treats the unknown terminal as expired once its `updated_at` plus the hold has passed. `_claim_or_inspect` already deletes an expired row and takes a new attempt in the same `BEGIN IMMEDIATE` transaction (`writer_lease.py:4548-4561`). The background prune keeps every unknown terminal (`writer_lease.py:4969-4970`), so a claim ends only when the same identity calls again. Every other mutation keeps its fail-closed unknown claim, because nothing else records that outcome for the person.

The intake row records its outcome after the claim's terminal, so the claim's hold normally ends first. If a later call wrote the claim's terminal, the call meets the claim's own held refusal, which names its own wait.

### 3. Another sign-in is recognised by the origin and the client registration

A resend that may not read the newest retained row already shares that row's origin: the same client, the same user and the same arguments. The intake answers it from the receipt metadata that `_RETRY_BINDING_COLUMNS` reads (`write_intake.py:142-148`): the state, the unresolved mark, `finished_at` and `origin_ttl`. It never reads the stored arguments for this answer.

The stored outcome of an applied save goes only to a caller whose scope lies in the row's client registration (`write_intake_access.py:475-510`) and that passes `_stored_details_admitted` (`write_intake.py:4449-4465`). That is the basis on which the notice already names an earlier sign-in's failures (`write_intake.py:4468-4475`). The outcome passes the egress filter with the caller's own arguments, as `_applied_answer` does (`write_intake.py:3254-3263`), and loses its reference. Any other caller, an authorization session included, gets the state alone.

### 4. Each state has one answer

| Earlier save | Answer to a caller that may not read its receipt | What runs |
|---|---|---|
| Queued or applying | `SAVE_ALREADY_SENT`, `committed: null`: "Already sent: an identical save is on its way and will land on its own." | Nothing |
| Applied, within its retry window | Success, `committed: true`: "Saved: an identical save already landed." | Nothing |
| Refused with `committed: false`, or gave up with no effect | The new save's own reply | The call, as a new save |
| Unknown, within its hold | Retryable `SAVE_ALREADY_SENT` with `retry_after_ms`: "Not confirmed: an identical save sent earlier may already have saved this, so this call did not send it again." | Nothing |
| Unknown, after its hold | The new save's own reply | The call, as a new save |

The sender's own answers stay as they are, with one change. Within its hold, an unknown save answers with the refusal that the kept-save seam gives: `MUTATION_OUTCOME_UNKNOWN`, its own reference in diagnostics and `retry_after_ms`. It no longer says "failed". One constant in `write_intake_settle.py` holds the held sentence for the intake and the seam. No first sentence names a command or an error code. Codes, references and local commands stay in diagnostics.

A refused save runs again for another sign-in because its refusal can depend on the sign-in. For example, `INTAKE_LOGIN_REVOKED` tells the person to sign in again and send the save again (`write_intake.py:2216-2226`). Today that resend gets `SAVE_ALREADY_SENT` within the retry window. Nothing committed, so a second run cannot write twice.

A give-up from another sign-in runs under the caller's own login. Queueing the earlier row again would replay it as the earlier login, which may have ended. `_queue_again` (`write_intake.py:3218-3252`) runs before the login that sent a give-up queues it again. It first checks the call's original identity with `has_retained_claim` (`writer_lease.py:3944-3960`). A completed outcome there answers instead. Every sign-in of the same client and user shares that key, so the check sees another sign-in's identical commit.

### 5. Evidence settles an unknown save before the notice names it

- **The target check at the verdict.** A queued save whose replay ends with an unknown effect (`write_intake.py:2299-2311`, `write_intake.py:2450-2456`) takes the target check of its effect kind (`write_intake_target.py:109-119`). This is the check that a kept save takes at the seam (`write_intake_kept.py:1178-1197`). It reads under the row's principal, within a bounded read budget, in the drainer. A match ends the row applied and marked inferred. The check runs once, because after the verdict nothing runs the save, so the target cannot later show its effect.
- **The claim read.** An open receipt replays through an earlier claim, its `replay_key`. That claim can run in another process and record its outcome after the intake recorded an unknown one. A resend whose newest row is such a row reads that claim first. The sweep does the same in one bounded step of its 30 s pass (`write_intake_sweep.py:59-73`): up to 64 such rows, newest first, while each row's hold lasts.
  - A completed claim settles the row as the replay would have settled it: applied, or `SAVE_INCOMPLETE` when the result names parts that it left out (`write_intake.py:2040-2045`).
  - A committed failure, or a refusal with `committed: false`, ends the row failed with that outcome.
  - A pending, unknown or missing claim leaves the row.

  Each settlement is a conditional update on the row's state and generation. A partial index covers failed rows that have an unresolved effect and a `replay_key`. The first such row creates it, as the first recorded digest creates `intake_failed_call` (`write_intake_kept.py:1221-1223`).

The sweep's existing steps do not change. It still reads only dead claims that keep an input (`write_intake_sweep.py:79`), and it never runs a save.

### 6. The same call that lands closes an unknown save

`record_failed_call` (`write_intake_kept.py:1209-1231`) records the call digest of a queued unknown save too. The settlement of a committed save (`write_intake_kept.py:1343-1450`) then closes unknown rows of the same call, queued or kept. It uses the reach of a definite failure (`write_intake_kept.py:1313-1340`): the caller's own scope, or its client registration when the caller may read stored details. A closed row leaves the notice and stays in owner review as replaced.

Some closed rows add content: their `Custody.effect`, a closed registry value, is `append` or `create`. For those, the reply that applied the call adds one sentence for the agent: "An identical save sent earlier was never confirmed. Read <title> once and remove a second copy if there is one." An update or a delete sets state, so a second run leaves no second copy, and the reply says nothing more.

A later save with other content to the same target still closes nothing (`name-every-failed-save`).

The not-confirmed line, queued or kept, names one next step. Read the target once. If the save is missing, send the same save again. If it is there, nothing more is needed. The line does not ask the person to settle it. This is the wording that a Cloud cell already gives (`write_intake_kept.cloud_unknown_help`).

### 7. Crash windows and races

- **A crash between the verdict and the target check** leaves the row applying with its commit reached. The drainer replays the same identity, which answers unknown again, and the check runs then.
- **A crash between a definite claim and its settlement** leaves the row unknown for the next resend or sweep pass.
- **A crash after the new save commits and before the closing write** leaves the unknown row named. The next identical call finds the ended row and runs. The shared key replays the stored result, and the settlement then closes the row. The bookkeeping bound can also miss, as `name-every-failed-save` states.
- **Two identical calls at the end of a hold.** The drainer admits one send of an origin at a time in a process (`write_intake.py:1313-1354`). The idempotency claim is exclusive across processes, so the second call waits and replays the result of the first.
- **The wall clock.** The hold uses the wall clock, as retry windows do. A forward step ends it early and a backward step lengthens it. One `checked_at` serves the identity probe and the read (`write_intake.py:2866-2868`).
- **A rollback to an earlier release** restores the unbounded hold for unknown rows that are still failed. Rows that this release closed stay closed. A claim that this release replaced holds the outcome of the run that replaced it.

## Load

A save that meets no retained row reads nothing more. A resend reads `origin_ttl` with the columns that it already reads. Only a resend whose newest row is an unknown row with a `replay_key` adds one point read of the idempotency store. The sweep adds one index seek each pass, and at most 64 point reads while such rows exist. The target check at the verdict adds one bounded read for each queued save that ends unknown, in the drainer. The closing seek is the existing digest seek, which now includes unknown rows.

## Risks / Trade-offs

- **A second copy after the hold.** A resend of a save that adds content can write a second copy when the earlier save landed and no target check could see it. The applied case already allows this after its retry window. The reply then asks the agent to check once.
- **Ended rows stay in the cache.** An ended unknown row stays in the unbounded projection range and in the drainer's cache of 256 unresolved origins until it is closed or dismissed. With more than 256 such rows, every save takes the durable lookup, as it does today.
- **Held replies show timing.** The wait in a held reply tells another sign-in roughly when the earlier outcome was recorded.
- **Copies can drift.** While `scope-queued-write-receipts`, `unify-durable-write-receipts` and `name-every-failed-save` stay active, an edit to a requirement that this change modifies must be repeated here. The strict gate does not catch a missed copy.

## Alternatives rejected

- **Keep the unbounded hold and let the person settle.** The agent cannot follow its own next step, and every unknown save needs the person.
- **A 24-hour hold for every key.** It blocks the resend for a day and prevents no duplicate that the applied case prevents.
- **Store a bounded deadline in the projection.** It needs a trigger rewrite and a backfill, and an earlier release would then drop held rows from its caches.
- **Expire every unknown terminal in the idempotency store.** A mutation that the intake does not record would lose the only record of its outcome.
- **Queue a held resend to run when the hold ends.** It accepts a save and can fail it later, and it runs an unknown save that nobody sent again.
- **An agent-set flag that ends the hold.** `keep-every-write-attempt` rejects it, and a bounded hold leaves it little to add.
- **A target check at every resend.** The target cannot show the earlier save's effect after the verdict. The only exception is a claim that still runs, and the claim read covers that.
