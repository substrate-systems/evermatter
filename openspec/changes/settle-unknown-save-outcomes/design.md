## Context

A call's original identity, its origin, is the hash of its idempotency key and its argument digest (`writer_lease.py:5852`). The key's namespace holds the vault and the client binding, which is the issuer and the client id, but not the login (`writer_lease.py:5705-5714`). An implicit key adds the token's issuer and subject when the token carries a subject. Otherwise it adds a digest of the bearer token or the session id, which a new sign-in changes (`command_surface.py:1451-1474`). So two sign-ins of one client share an identical call's origin only when they send the same explicit key or their tokens carry the same subject. Elsewhere each sign-in's identical call is already a new save. An implicit key has a 600 s retry window and an explicit key 24 h (`writer_lease.py:113`, `writer_lease.py:175`). The window exists to replay a stored result after a lost reply (`writer_lease.py:107-113`).

Two stores hold a claim on an origin.

- The intake row. A failed row with an unresolved effect gets an unbounded retry deadline (`write_intake_access.py:598-621`). So `_stored_answer` answers every identical call with the failed receipt (`write_intake.py:3204-3215`, `write_intake.py:3872-3883`). That answer says "The earlier queued save failed" (`write_intake.py:3845-3848`), which is not what happened.
- The idempotency claim of the identity that ran. A queued save replays under `intake:<id>` (`write_intake.py:1714-1715`), which no client call reuses. An open receipt replays under the call's own key (`write_intake.py:3520-3525`, `writer_lease.py:7432-7436`), and an interactive covered save runs under it. An unknown terminal never expires (`writer_lease.py:4969-4970`, `writer_lease.py:5024-5025`). Its text says that every identical retry stays fail-closed (`writer_lease.py:3399-3406`, `cli_ops.py:156-160`).

The notice tells the agent to send an unknown queued save again if it did not land, and to have the person dismiss it if it did (`write_intake_settle.py:52-54`). It tells the agent to have the person settle an unknown kept save (`write_intake_notice.py:136-138`). A settlement is prepared for the person (`write_intake_settle.py:80-135`). A failed queued save takes a dismissal only (`write_intake_settle.py:259-260`). A Cloud cell refuses both (`write_intake_settle.py:67`, `write_intake_settle.py:91`), and its row stays listed as not confirmed (`write_intake_kept.py:878-883`, `write_intake.py:4336-4338`).

Evidence reaches few unknown saves. The target check proves a create's absence only inside the sweep window, and it matches only collection rows that carry values (`write_intake_target.py:109-119`, `write_intake_target.py:174-184`). A queued unknown save records no call digest (`write_intake_kept.py:1224-1226`) and no target key (`write_intake_kept.py:1267-1281`, `write_intake_kept.py:233-243`). So neither its own call nor a later save to its target can reach it.

Every covered edit carries a version guard. A Records edit refuses a missing or stale item version (`records.py:6031-6033`). An observation edit names its unit by an id that changes with the unit (`observe_memory.py:1330-1336`). A manifest edit requires its hashes (`operation_entries.py:194-197`). An append or a create carries a pin only when the caller sends one (`operation_entries.py:203-204`).

A resend whose newest retained row belongs to another sign-in raises `SAVE_ALREADY_SENT`, whatever the row's state (`write_intake.py:3194-3199`). An authorization session gets the same answer (`write_intake.py:3120-3123`). Its next step names two local commands (`write_intake.py:4759-4772`). A refusal that carries `retry_after_ms` or a retryable status becomes a structured retry of the same tool (`agent_refusal.py:390-401`).

## Goals / Non-Goals

**Goals:** the agent can always finish an unknown save without the person: it reads the target, then settles the save as landed or sends the same call again. A resend never overwrites a later save that Evermatter saw. Another sign-in hears the earlier save's state. More unknown saves settle by evidence, including those that an earlier release left.

**Non-Goals:** a new intake table. A change to the projection triggers. A run of an unknown save by the drainer or the sweep. A change to how a definite outcome is recorded. The unknown claim of a mutation that no intake row records, which stays fail-closed.

## Decisions

### 1. No hold once the unknown outcome is recorded

Once an intake row records an unresolved effect, the row holds no identical call. `_stored_answer` (`write_intake.py:3173-3216`) treats such a row as no claim, unless a later save marked it (decision 3) or the claim that it settles through still runs (decision 5). The call runs as a new save. When it applies, it closes the earlier save (decision 6).

The retry window replays a stored result after a lost reply. An unknown outcome has no result to replay, so a hold of any length only refuses. Its usual victim is the resend that the agent sends seconds after it reads the target and finds the save missing. A hold cannot tell that resend from a client's transport retry, because both are the same call within seconds. So this change has no hold and no setting for one.

These take the hold's place:

- Evidence settles what it can before the row is named (decision 5).
- The next step asks for one read before any resend (decision 7).
- A version guard refuses an edit whose target changed since the call was made, whether the earlier save or another write changed it. So an identical edit cannot write over newer data.
- A later save to the target stops the resend (decision 3).
- When the earlier save adds content, the reply that closes it tells the agent once to tell the person if the target holds it twice.

What remains is a blind identical retry of an append or a create that carries no pin, after its earlier attempt landed. It writes a second copy, and the reply says so. Today the same save is lost for good, because nothing can send it again.

The projection keeps storing an unbounded deadline for an unresolved row, so no trigger changes and no stored row is rewritten. The drainer keeps unresolved origins in its cache (`write_intake.py:1414-1444`), so an identical call still reads the row and finds a mark or a running claim. A rollback restores today's permanent hold for rows that are still unresolved.

### 2. The claim ends only where a row records the outcome

Three kinds of row name an idempotency claim: a sweep crash row by `claim_key`, an open receipt by `replay_key`, and, with this change, an unknown row that the seam writes, by `claim_key`. Both columns are indexed (`write_intake_kept.py:400`, `write_intake_kept.py:102`).

When an identical call meets an unknown terminal, the dispatcher reads the intake for a row that names the claim, before it takes the claim again. The row decides:

| Row that names the claim | Answer |
|---|---|
| Unresolved, not marked | The terminal is deleted and a new attempt is taken in one `BEGIN IMMEDIATE` transaction, as for an expired row (`writer_lease.py:4548-4561`). The call runs. |
| Unresolved, marked by a later save | Nothing runs. The answer is decision 3's. |
| Applied, by evidence or a `landed` settlement | Nothing runs: "Saved: an identical save already landed." |
| Failed with `committed: false`, after a `not_landed` settlement | The call runs. |
| None | The claim stays fail-closed. |

No row exists when keeping failed (`kept: unavailable`), before the sweep writes a crash row for a dead claim, and for every mutation outside custody. That fail-closed answer leads with the read and keeps today's code. A dismissal deletes its row, so it ends the claim that the row names once the dismissal commits. If that write fails, the claim stays fail-closed and the failure is logged. The background prune keeps every unknown terminal (`writer_lease.py:4969-4970`). So a claim ends only when the same identity calls again or the person dismisses its row.

Command coverage (`writer_lease.py:7527-7540`) decides nothing here. A covered call whose row could not be written stays fail-closed.

### 3. A later save stops the resend

Today a later save marks only a failure that proves nothing committed (`write_intake_kept.py:1366-1388`, `write_intake_kept.py:233-243`). It supersedes only kept rows whose failure is known (`write_intake_kept.py:224-230`). An unknown save is never marked, so its line keeps asking for a resend after a later save changed its target. `keep-every-write-attempt` decision 12 names this trap: the target cannot tell "not applied" from "applied, then changed again".

This change keys a queued unknown row by its target when the row ends, as `record_failure_target` keys a definite failure (`write_intake_kept.py:1267-1281`). `failure_target` already skips appends, whose target is a container (`write_intake_kept.py:1255`). A kept unknown row has its key already. The settlement of a committed save then marks unknown rows of the same scope and target, queued or kept, in the seeks that it runs today (`write_intake_kept.py:1372-1447`). A marked row stays named and counts once, in the not-confirmed group.

A marked row takes no resend. Its identical call runs nothing and answers: "Not sent again: a later save changed <title> after an identical save that was never confirmed. Read <title> and tell the person what it holds now." Its line says the same. It adds the two ways that the row closes: a `landed` settlement if the target holds what it sent, or a dismissal that the person confirms.

The critic's case runs like this:

1. A queued save sets a record's status to done and ends unknown.
2. A later save of the same login sets the status to blocked. Its settlement marks the done save.
3. The done save's line says not to send it again. The agent reads blocked and tells the person.
4. An identical done call runs nothing. The status stays blocked.

Evermatter cannot mark a change that it did not see as later: an edit made outside it, or a later save that applied before the unknown outcome was recorded. There, the identical edit carries its old version guard, and the leaf refuses it with `committed: false`. That refusal is kept as `keep-every-write-attempt` keeps every refusal.

### 4. Another sign-in hears the earlier save's state

A resend that may not read the newest retained row shares that row's origin (see Context). The intake answers it from the receipt metadata that `_RETRY_BINDING_COLUMNS` already reads (`write_intake.py:142-148`): the state, the unresolved mark, `finished_at` and the retry deadline. It never reads the stored arguments for this answer.

The newest retained row of the origin decides first, whichever login sent it.

| Earlier save | Answer | What runs |
|---|---|---|
| Queued, its login valid or unreadable | `SAVE_ALREADY_SENT`, `committed: null`: "Already sent: an identical save is queued, so this call did not send it again." | Nothing |
| Queued, its login ended, its commit never reached | The earlier save ends refused, then the new save's own reply | The call, as a new save |
| Applying | `SAVE_ALREADY_SENT`, `committed: null`: "Already sent: an identical save is being applied now, so this call did not send it again." | Nothing |
| Applied, within its retry window | Success, `committed: true`: "Saved: an identical save already landed." | Nothing |
| Refused with `committed: false`, or gave up with no effect | The new save's own reply | The call, as a new save |
| Unresolved, not marked | The new save's own reply | The call, as a new save |
| Unresolved, marked | Decision 3's answer | Nothing |

No answer promises that a queued save will land. A queued save fails at its replay when its login has ended (`write_intake.py:2213-2226`), and that is the usual reason why a second sign-in sends the call. So the intake checks the earlier login with `login_state` (`write_intake.py:699-712`), one session-store read on this path only. When the login has ended and the commit was never reached, the intake ends the row with the refusal that the replay would give. A conditional write on the row's state and generation does this, and it records the call digest in the same transaction. Then the intake runs the call, whose landing closes the refused row (decision 6). If the drainer took the row first, the answer is "being applied".

A refused save runs again for another sign-in because its refusal can depend on the sign-in. `INTAKE_LOGIN_REVOKED` tells the person to sign in again and send the save again (`write_intake.py:2224`). Nothing committed, so a second run cannot write twice.

A give-up from another sign-in runs under the caller's own login. Queueing the earlier row again would replay it as the earlier login, which may have ended. Before `_queue_again` (`write_intake.py:3218-3252`) queues a give-up for its sender, two reads guard it. First, an applied row of the origin within its retry window answers, as above. Second, a new read of the idempotency store, `completed_claim(origin)`, returns the original identity's completed result within its retry window, or nothing. `has_retained_claim` cannot do this: it returns true for a claim in any state and false past the retry window (`writer_lease.py:3944-3960`). A completed result answers "Saved".

The stored outcome of an applied save goes only to a caller whose scope lies in the row's client registration (`write_intake_access.py:475-510`) and that passes `_stored_details_admitted` (`write_intake.py:4449-4465`). That is the basis on which the notice already names an earlier sign-in's failures (`write_intake.py:4468-4475`). The outcome passes the egress filter with the caller's own arguments, as `_applied_answer` does (`write_intake.py:3254-3263`), and loses its reference. Any other caller, an authorization session included, gets the state alone.

### 5. Evidence settles what it can

- **The target check at the verdict.** A queued save whose replay ends with an unresolved effect (`write_intake.py:2299-2311`, `write_intake.py:2450-2456`) takes the target check of its effect kind. This is the check that a kept save takes at the seam (`write_intake_kept.py:1177-1197`). It reads under the row's principal, within a bounded read budget, in the drainer. A match ends the row applied and marked inferred.
- **The claim read.** An open receipt replays through an earlier claim, its `replay_key`. That claim can run in another process and record its outcome after the intake recorded an unknown one. While it still runs, an identical call meets it and waits or answers "Not confirmed yet". A resend whose newest row is such a row reads the claim first. The sweep does the same in one bounded step of its 30 s pass: up to 64 such rows, newest first.
  - A completed claim settles the row as the replay would have: applied, or `SAVE_INCOMPLETE` when the result names parts that it left out (`write_intake.py:2040-2045`).
  - A committed failure, or a refusal with `committed: false`, ends the row failed with that outcome.
  - A pending, unknown or missing claim leaves the row.

  Each settlement is a conditional write on the row's state and generation. A partial index covers failed rows with an unresolved effect and a `replay_key`. The first such row creates it, as the first recorded digest creates `intake_failed_call` (`write_intake_kept.py:1221-1223`).
- **Unknown saves that an earlier release left.** They carry no call digest and no target key. One sweep step brings them up to date. For up to 64 queued unresolved rows that hold their arguments and no digest, it records the digest and the target key, and runs the target check once. It works under the row's principal and a bounded read budget. It finds them through the index of unknown rows (`write_intake_kept.py:325-326`). A row leaves the step's set when it gets its digest, so the step ends when none remain. Kept unknown rows carry their argument digest and their target key already.

The sweep's existing steps do not change, and the sweep never runs a save.

### 6. Three closings that need no person

- **The same call lands.** `record_failed_call` records the call digest of an unresolved queued row too (`write_intake_kept.py:1224-1226`). The settlement of a committed save closes unresolved rows of the same call. Queued rows close through `_failed_by_call` (`write_intake_kept.py:1313-1340`). Kept rows close through the kept lookup, which also matches a kept row of the same call whose outcome is unknown (`write_intake_kept.py:1358-1373`). The reach is that of a definite failure: the caller's own scope, or its client registration when the caller may read stored details (`write_intake_kept.py:1393-1397`). A closed row leaves the notice and stays in owner review as replaced. When the closed save's `Custody.effect`, a closed registry value, is `append` or `create`, the reply adds one sentence for the agent: "An identical save sent earlier was never confirmed. If <title> now holds this twice, tell the person." An edit sets state, so a second run leaves no second copy.
- **Evidence.** A target check match or a definite claim ends the row applied (decision 5).
- **The agent finds it.** `decide_review_item` with `settle` and `landed` on an unresolved row completes in the same call. It writes the state that a target check match writes: applied, marked inferred, with the arguments kept, and the agent's reason. It writes nothing to the vault and runs nothing, so it cannot duplicate a write, which decision 12 guards against. It reaches the rows that a dismissal reaches (`write_intake_redeem.reaches`), a failed queued row included. It needs no person, so it runs on a Cloud cell while the switch is off. A `not_landed` settlement and a dismissal still go to the person. The first makes a save redeemable, and the second deletes content.

A wrong `landed` settlement loses the save. The row keeps its arguments and stays readable by its reference. The real-model proof (task 5.4) checks that the agent reads before it settles.

A later save with other content to the same target still closes nothing. It marks the row (decision 3).

### 7. One next step, and no retry in a reply that runs nothing

One constant in `write_intake_settle.py` replaces `UNCONFIRMED_NEXT_STEP` (`write_intake_settle.py:52-54`) and `cloud_unknown_help` (`write_intake_kept.py:878-883`): "Read <title> once. If it holds this save, settle it as landed with <call>. If it does not, send the same call again, unchanged." The marked variant comes from decision 3. Every place that names an unknown save uses it:

- the seam's first reply (`write_intake_kept.py:1552-1571`);
- the notice's line for queued and kept saves (`write_intake_notice.py:134-138`);
- the `unsettled_writes` entry, on a personal install and on Cloud (`write_intake.py:4336-4338`);
- the agent refusal's Cloud branch (`agent_refusal.py:366-373`).

The seam's reply drops the generic remediation, which says that every identical retry fails (`cli_ops.py:156-160`). That text stays for a claim that no row records.

A reply that runs nothing carries no `retry_after_ms` and no retryable status, so `agent_refusal` builds no same-tool retry (`agent_refusal.py:390-401`). Its first sentence says what the agent reads or tells the person. Codes, the earlier reference where the caller may read it, and local commands stay in diagnostics.

### 8. Cloud cells

A Cloud cell gets the same next step, the same resend and the same `landed` settlement as a personal install. Its switch still holds the notice, the snapshot checks, and the person's settlement and dismissal. So on Cloud a marked unknown save that is not on its target stays listed until the switch is on. Its line says that nothing more is needed from the agent after it tells the person. Open receipts stay off on Cloud, so no Cloud save settles through an earlier claim.

### 9. Crash windows and races

- **A crash between the verdict and the target check** leaves the row applying with its commit reached. The drainer replays the same identity, which answers unknown again, and the check runs then.
- **A crash between a definite claim and its settlement** leaves the row unknown for the next resend or sweep pass.
- **A crash after the new save commits and before the closing write** leaves the unknown row named. The next identical call replays the stored result within the window under the shared key, so it writes nothing twice. The settlement then closes the row. The bookkeeping bound can also miss, as `name-every-failed-save` states.
- **Two identical calls at once.** The drainer admits one send of an origin at a time in a process (`write_intake.py:1313-1354`). The idempotency claim is exclusive across processes, so the second call waits and replays the first call's result.
- **The drainer takes a queued row while another sign-in ends it.** The conditional write misses, and the answer is "being applied".
- **A dismissal and an identical call at once.** The call either meets the row and runs, or meets no row and the fail-closed claim. The dismissal then ends the claim.
- **A rollback to an earlier release** restores the permanent hold for rows that are still unresolved. Rows that this release closed stay closed.

## Load

- A save that meets no retained row reads nothing more. The uncontended path adds no read.
- An identical call of an unresolved row reads that row, as today. A row with a `replay_key` adds one point read of the idempotency store.
- An unknown terminal adds two indexed point reads of the intake, on that path only.
- The later-save mark widens the predicates of seeks that the settlement of every committed covered save runs today. It adds no seek.
- Another sign-in's identical call of a queued save adds one session-store read. A give-up queued again adds one point read of the idempotency store.
- The sweep adds two bounded steps of at most 64 rows each, while such rows exist. Each backfilled row costs one target key read and one target check, within a read budget, once.
- A `landed` settlement is one conditional write.

## Risks / Trade-offs

- **A second copy after a blind retry.** An identical retry of an append or a create without a pin, sent without the read, writes a second copy when the earlier attempt landed. The reply then tells the agent once to tell the person.
- **A wrong `landed` settlement.** The save is then lost and marked applied. The row keeps its arguments and stays readable by its reference.
- **A change that Evermatter did not see.** The version guard refuses the identical edit, and `keep-every-write-attempt` keeps the refusal with a redeem that asks for the row's current id. An agent that supplies the id after it reads the row writes the old value over the newer one. The read-and-check step of a definite failure after a later save says "send only what is missing again" (`write_intake.py:4141-4149`), which can do the same. Both are earlier contracts, reported as debt and not changed here.
- **The cache.** Unresolved origins stay in the drainer's cache of 256 until their rows close (`write_intake.py:141`). Past 256, every save takes the durable lookup, as today. Closing by evidence, by the same call and by the agent shrinks the set.
- **Answers show state.** Another sign-in learns that an identical save exists and whether it is queued, applying, applied or unknown.
- **Copies can drift.** This change carries the full text of eleven requirements from four active changes. An edit to one of them before this change archives must be repeated here. The strict gate does not catch a missed copy.

## Alternatives rejected

- **Keep the permanent hold and let the person settle.** The agent cannot follow its own next step, and every unknown save needs the person.
- **Hold for the retry window, with a setting to lengthen it.** It blocks the read-then-resend path for 10 minutes, or a day for an explicit key. No caller needed the setting.
- **A short fixed hold.** A transport retry and the agent's resend after a read both arrive within seconds. Any hold long enough for one blocks the other.
- **Let the agent redeem an unknown save by reference.** Redeem serves kept rows only, and a queued unknown save is not kept. Widening redeem changes the custody and the caps of `keep-every-write-attempt`.
- **A new decision for the agent's report.** It still contradicts "Only the person completes a settlement or dismissal". So it saves one modified requirement and adds a second word for "landed".
- **Close an unknown save when a later save writes its target.** The later save may not carry what the earlier one sent. `name-every-failed-save` keeps a definite failure named for the same reason.
- **Expire every unknown terminal in the idempotency store.** A mutation that no row records would lose the only record of its outcome.
- **Queue a held resend to run later.** It accepts a save that can fail later, and it runs a save that nobody sent again.
- **A target check at every resend.** After the verdict, the target cannot show the earlier save's effect, except through a claim that still runs, which the claim read covers.
