## Context

A call's original identity, its origin, is the hash of its idempotency key and its argument digest (`writer_lease.py:5852`). The key's namespace holds the vault and the client binding, which is the issuer and the client id, but not the login (`writer_lease.py:5705-5714`). An implicit key adds the token's issuer and subject when the token carries a subject. Otherwise it adds a digest of the bearer token or the session id, which a new sign-in changes (`command_surface.py:1451-1474`). So two sign-ins of one client share an identical call's origin only when they send the same explicit key or their tokens carry the same subject. Elsewhere each sign-in's identical call is already a new save. An implicit key has a 600 s retry window and an explicit key 24 h (`writer_lease.py:113`, `writer_lease.py:175`). The window exists to replay a stored result after a lost reply (`writer_lease.py:107-113`).

Two stores hold a claim on an origin.

- The intake row. A failed row with an unresolved effect gets an unbounded retry deadline (`write_intake_access.py:598-621`). So `_stored_answer` answers every identical call with the failed receipt (`write_intake.py:3204-3215`, `write_intake.py:3872-3883`). That answer says "The earlier queued save failed" (`write_intake.py:3845-3848`), which is not what happened.
- The idempotency claim of the identity that ran. A queued save replays under `intake:<id>` or `intake:<id>:<gen>` (`write_intake.py:1715`), which no client call reuses. An open receipt replays under the call's own key (`write_intake.py:3520-3525`, `writer_lease.py:7432-7436`), and an interactive covered save runs under it. An unknown terminal never expires (`writer_lease.py:4969-4970`, `writer_lease.py:5024-5025`). Its text says that every identical retry stays fail-closed (`writer_lease.py:3399-3406`, `cli_ops.py:156-160`). A claim row keeps only its last update time (`writer_lease.py:3709-3711`).

The intake can keep a call when `write_intake_kept.capture` returns its input: a covered save of a scoped caller, outside a replay or a redeem, on a cell that is not read-only (`write_intake_kept.py:1051-1086`). The dispatcher computes that capture for a keyed call (`writer_lease.py:7531`). Every synchronous exit of a covered save passes one seam, which keeps its input (`writer_lease.py:10296-10304`). An unknown outcome there takes the target check and is kept as a row marked outcome unknown (`write_intake_kept.py:1118-1120`, `write_intake_kept.py:1177-1197`). Applied rows are pruned after 7 days (`write_intake.py:114`, `write_intake.py:2602-2617`).

A leaf that returns without a durable receipt leaves its claim `executing` with its owner released (`writer_lease.py:4513-4517`). The start sweep skips such claims (`writer_lease.py:3790-3800`). The first identical call then abandons the claim and writes its unknown terminal at that time, after the save's row (`writer_lease.py:4874-4878`).

The notice tells the agent to send an unknown queued save again if it did not land, and to have the person dismiss it if it did (`write_intake_settle.py:52-54`). It tells the agent to have the person settle an unknown kept save (`write_intake_notice.py:136-138`). A settlement is prepared for the person (`write_intake_settle.py:80-135`). A failed queued save takes a dismissal only (`write_intake_settle.py:259-260`). A Cloud cell refuses both (`write_intake_settle.py:67`, `write_intake_settle.py:91`), and its row stays listed as not confirmed (`write_intake_kept.py:878-883`, `write_intake.py:4336-4338`). Redeem refuses an unknown row only while it is `failed` (`write_intake_redeem.py:451-462`). Decision 15 of `keep-every-write-attempt` supersedes a kept row without the person: it keeps its arguments and leaves the notice.

Evidence reaches few unknown saves. The target check proves a create's absence only inside the sweep window, and it matches only collection rows that carry values (`write_intake_target.py:109-119`, `write_intake_target.py:174-184`). A queued unknown save records no call digest (`write_intake_kept.py:1224-1226`) and no target key (`write_intake_kept.py:1267-1281`, `write_intake_kept.py:233-243`). So neither its own call nor a later save to its target can reach it. A later save marks only a definite failure of its own scope (`write_intake_kept.py:1366-1388`).

An edit states an exact version only when its call holds one.

- A Records edit always does: the leaf refuses a missing or stale item version (`records.py:6031-6033`).
- A manifest edit always does, because its hashes are required (`operation_entries.py:194-197`).
- An observation edit does when it names its unit by a versioned unit id, `part_id(unit_ref, fingerprint)` (`observe_memory.py:1234-1236`), which the leaf refuses once stale (`observe_memory.py:1330-1336`). It also does when it sends a fingerprint, a revision or a page id. One that names its unit by a reference sends none (`public_tools.py:633-645`, `observe_memory.py:292-296`).
- `replace_memory` states none: its `checked` guard is one read just before a redeem dispatches (`operation_entries.py:1099-1101`).

The custody registry declares guards as data, with a closed set of readings (`operation_entries.py:49-51`). `_UNIT_GUARD` holds only the `expected_*` arguments (`operation_entries.py:198-202`), although the observation custodies name `unit` as a target (`operation_entries.py:1016-1023`). A part id has a page id's shape, so `_states_version` accepts it (`page_ids.py:73-79`, `operation_entries.py:136-149`). An append or a create carries a pin only when the caller sends one (`operation_entries.py:203-204`).

A stored call can hold up to 4 MiB of arguments (`write_intake.py:113`). The `unsettled_writes` read has a 100 ms budget (`write_intake.py:134`) and names up to five saves (`write_intake.py:4122`), and the notice names up to five more.

A resend whose newest retained row belongs to another sign-in raises `SAVE_ALREADY_SENT`, whatever the row's state (`write_intake.py:3194-3199`). An authorization session gets the same answer (`write_intake.py:3120-3123`). Its next step names two local commands (`write_intake.py:4759-4772`). A refusal that carries `retry_after_ms` or a retryable status becomes a structured retry of the same tool (`agent_refusal.py:390-401`).

## Goals / Non-Goals

**Goals.** The agent checks the target before it settles or resends an unknown save. If a read-first change is absent, it tells the person what the target holds. After a save that it sent in this conversation, it ends its reply there; otherwise the person's current request decides. Another sign-in hears the earlier save's state. The service settles more unknown saves by evidence, including rows that an earlier release left.

**Non-Goals:** a change to the projection triggers. A run of an unknown save by the drainer or the sweep. A change to how a definite outcome is recorded. The unknown claim of a call that the intake cannot keep, which stays fail-closed.

## Decisions

### 1. No hold once the unknown outcome is recorded

Once an intake row records an unresolved effect, the row holds no identical call. `_stored_answer` (`write_intake.py:3173-3216`) treats such a row as no claim, with two exceptions:

- A read-first save holds its identical call for one retry window (decision 3).
- A claim of the save that may still commit holds the call until that claim is final (decision 5).

Otherwise the call runs as a new save. When it applies, it closes the earlier save (decision 6).

The retry window replays a stored result after a lost reply. An unknown outcome has no result to replay, so a hold of any length only refuses. Its usual victim is the resend that the agent sends seconds after it reads the target and finds the save missing. A hold cannot tell that resend from a client's transport retry, because both are the same call within seconds. So this change has no general hold and no setting for one.

These take the hold's place:

- Evidence settles what it can before the row is named (decision 5).
- The next step asks for one read before any resend (decision 7).
- A save whose target may have changed is read-first: no step asks for its resend, and its identical call runs nothing for one window (decision 3).
- An edit that states a version is refused by its guard when its target changed since the call was made.
- When the earlier save adds content, the reply that closes it tells the agent once to tell the person if the target holds it twice.

Without a current store proof (decision 2), what remains is a blind identical retry of an append or a create that carries no pin, after its earlier attempt landed. It writes a second copy, and the reply says so. Today the same save is lost for good, because nothing can send it again.

The projection keeps storing an unbounded deadline for an unresolved row, so no trigger changes and no stored row is rewritten. The drainer keeps unresolved origins in its cache (`write_intake.py:1414-1444`), so an identical call still reads the row and finds whether it is read-first or has a claim that may still commit. A rollback restores today's permanent hold for rows that are still unresolved.

### 2. Check the store before ending an unknown claim

This proof covers keyed saves in store mode that create or edit a note, change an observation, or add or edit one record. It excludes replacing a note outright, creating entities, accepting relations, plans, removing rows, saving rows in bulk, defining collections, episodes, requests with no retry key, batches with no single main page, moves, deletes, and files.

**Store rows.** Both keys are text in `store_meta`. The suffix of `core.outcome.<token>` and `core.result.<token>` is the same 32 lowercase hexadecimal digits, with no hyphens. The token is UUIDv7. Its high 48 bits are Unix wall-clock milliseconds in big-endian order, followed by version 7, 12 random bits, the two variant bits `10`, and 62 random bits. The caller's claim records the token before the writer opens its transaction.

The first write inserts `core.outcome.<token>` with the literal text `saved`. A conflict stops the transaction before it changes the content. A writer must also refuse to start with a token past the six-day window, so a pruned cancellation cannot admit a stalled attempt. The same commit inserts the result as a JSON object with these fields.

| Field | Type and meaning |
|---|---|
| `kind` | String, `page` or `record`. The kind of saved item. |
| `revision` | Integer, the vault store revision at commit. |
| `by` | String, `python` or `rust`. The engine that saved the change. |
| `call_digest` | String or null. Lowercase SHA-256 hex of the UTF-8 caller scope, one zero byte, and the argument digest's text, which matches an identical call under a later retry key. Null where this binding is unavailable. |
| `page_id` | Page results only. The page's canonical UUID string, or null if unavailable. |
| `page_version` | Page results only. Lowercase SHA-256 hex of the committed page bytes. |
| `unit_ref` | Page results only. The saved observation's stable reference if known at commit, or null. |
| `collection_id` | Record results only. The collection's stable identifier string. |
| `item_key` | Record results only. The row's stable key string inside the collection. |
| `row_version` | Record results only. The committed row's opaque version string. |

`saved` with no result still proves the save landed. The reply details were lost. A replay resolves the page's identity to its current title and path with the caller's current access. An observation can name its page and the stored unit reference while the page still matches the committed version. A missing or withheld page receives the same reply, “Saved. The page cannot be shown now.” The result contains no page title, path, body, or error text. Neither proof row travels in the vault-side collection replica.

**Recovery.** Verify caller scope, input and owner before asking the store, including when a claim already says its outcome is unknown. A present outcome is proof at any age. For the six days after the token's timestamp, one transaction inserts the literal text `cancelled` with `ON CONFLICT DO NOTHING` and reads the outcome and result. `saved` wins if the original writer committed first. `cancelled` proves that attempt wrote nothing and prevents a late writer using that token from committing. It has no result row. A busy or unreadable store leaves the claim open. After six days an absent row proves nothing and the token alone cannot authorize an identical retry.

A saved claim that a sweep settled still answers its first identical request throughout the six-day window. That answer starts the ordinary retry window. A fenced rollback ends the dead claim while preserving its input binding. A queued attempt can run with its retained input and a dead redeem returns its row to the person with its input intact. If a queued replay already gave up with an unknown outcome, the identical call can queue its retained input again. A swept interactive rollback keeps its input in the receipt. An identical later landing or ambiguous newer proof still governs whether that receipt offers a resend.

Both store writers prune on commit. A proof row qualifies only after seven days by the token clock and outside the newest 2,000 store metadata row numbers, for either prefix. Python removes at most 32 qualified rows per prefix per commit. The time floor protects all proofs during the claim window even during a backlog.

The intake rules below apply where no current store token decides the claim, including file mode and earlier releases.

The idempotency claim of a call that the intake can keep no longer stays fail-closed on its own. When the identical call meets its unknown terminal, the dispatcher reads the intake for a hold before it takes the claim again. Two reads look for one:

- the newest row that names the claim, by `claim_key` or by an open receipt's `replay_key` (`write_intake_kept.py:400`, `write_intake_kept.py:102`);
- the kept rows of the same call in the claim's client registration, through `intake_kept_attempt` (`write_intake_kept.py:394-395`) and `registration_range` (`write_intake_access.py:475`). A local owner has no registration, so its own scope is read. The claim key's namespace holds the client binding (see Context), so no row outside that registration can belong to the claim.

| Row found | Answer |
|---|---|
| Unresolved and read-first, within its window | Nothing runs. The answer is decision 3's. |
| Applied, by evidence or a `landed` settlement, within the call's retry window from that settlement | Nothing runs: "Saved: an identical save already landed." |
| With a claim that may still commit | Decision 5's answer. |
| Any other row, or none | The terminal is deleted and a new attempt is taken in one `BEGIN IMMEDIATE` transaction, as for an expired row (`writer_lease.py:4548-4561`). The call runs. |

The reads take state columns only. A caller that may not read stored details gets the state alone, as in decision 4. A read that cannot finish answers with the retryable busy refusal and runs nothing. When the call that runs is an append or a create, its reply carries decision 6's sentence about a second copy once. It leaves the sentence out when every row that the hold read found has a known outcome: applied, or failed with `committed: false`. Any unresolved or superseded row, or no row at all, keeps it, because the earlier attempt may have landed.

A call that the intake cannot keep keeps today's fail-closed claim, because no row can record or hold it. That answer leads with the read (decision 7). The background prune keeps every unknown terminal (`writer_lease.py:4969-4970`).

**Why a hold, not a record.** Each hold lasts at most one retry window from a time that the row holds: its read-first mark or its settlement. A row that is gone holds nothing, and the call runs. That is what the row itself would answer:

- a dismissed row, which the dismissal deletes (`write_intake_settle.py:318-320`);
- a superseded row, which `intake_kept_attempt` does not hold and whose settlement ends its window;
- an applied row, which the prune removes after 7 days, past every retry window.

No time is compared with the claim's terminal. A late abandonment writes that terminal after the row (`writer_lease.py:4874-4878`), and that changes nothing here.

**Why a call with no row or current proof runs.** A row is missing when keeping failed (`kept: unavailable`), or when an identical call abandons a dead claim before the sweep writes its crash row. A rule that ended the claim only where a row records it would not hold either call for good. The fail-closed refusal passes the seam (`writer_lease.py:10296-10304`), which keeps a new unknown row for it (`write_intake_kept.py:1118-1120`). So such a claim refuses one identical call, then lets the next one run. It also brings back a save that the person dismissed or superseded, as a new not-confirmed row. Running at once follows the save's own next step (decision 7). It is the blind case that decision 1 accepts: a stated version refuses a changed target, and the reply names a possible second copy.

**One attempt, one row.** `_keep` returns the row that a claim key names and writes no second row (`write_intake_kept.py:624-629`). That stops a sweep that resumes after a crash from writing its row twice. A claim can now take new attempts, so that return would also fold a later attempt's outcome into an earlier row, which may be closed. The return now requires the row's `write_attempt` to be the attempt's own, as the fold below it does (`write_intake_kept.py:645-646`). A capture carries one attempt id, and a resumed sweep decodes the same one (`write_intake_kept.py:1084`, `write_intake_kept.py:937-949`). The fold of identical attempts into one row (`write_intake_kept.py:638-653`) records no key, and needs none: the hold read finds the row by its call.

The windows count from the settlement and from the mark, never from the call. So a Cloud cell, which cannot dismiss while its switch is off, holds no call for good.

### 3. A save whose target may have changed is read-first

`keep-every-write-attempt` decision 12 names the trap: the target cannot tell "not applied" from "applied, then changed again". Today no unknown save is ever marked by a later save. So its line keeps asking for a resend after the target changed, and the resend can overwrite the newer value.

**When.** An unknown save is read-first in three cases:

- **A later save of any scope applied to its target.** The settlement of every committed save marks it, in the seeks that the settlement runs today (`write_intake_kept.py:1372-1447`). Those seeks lead with the target columns, so dropping the scope from their predicate keeps them seeks. A queued unknown row is keyed by its target when it ends, as `record_failure_target` keys a definite failure (`write_intake_kept.py:1267-1281`). `failure_target` already skips appends, whose target is a container (`write_intake_kept.py:1255`). A kept unknown row has its key already.
- **An update whose call states no exact version.** "States a version" means that the stored call holds a value at a custody guard path whose reading is not `checked`. An `item_ref` value counts only when `_states_version` accepts it.
- **An update that an earlier release left.** That release never marked unknown saves, so a later save before the upgrade left no trace.

**The registry.** A versioned unit id is declared in the registry, as data: `_UNIT_GUARD` gains `unit` with the reading `item_ref`. So an observation edit by unit id states a version and keeps its resend step. An edit by reference with no fingerprint, revision or page id does not. The `id` target path is the wire's `anchor` (`public_tools.py:516`), not a version, so it gets no guard.

`item_ref` also drives `names_row_by_key_alone` (`operation_entries.py:119-133`). `_fill_field` uses that check to offer a collection row-id slot to fill (`write_intake_kept.py:1089-1100`). So `names_row_by_key_alone` gains one condition: the custody has a collection `profile`. The guard binder needs no other change. `_written` already drops `unit` once explicit guards are recorded (`write_intake_guard.py:360-380`), which is what the binder does with it (`write_intake_bound_target.py:141-147`). `_states_another_version` now also compares the sent unit id. An `as_sent` reading would make `_written` put `unit` back beside the `unit_ref` that the binder writes.

**Rows recorded without a unit id.** A kept observation that an earlier release wrote recorded no `unit` guard. Neither does a row whose call named its unit by reference. `_states_another_version` reads a sent value with no recorded guard as another version (`write_intake_guard.py:355`). So each such row would answer `KEPT_SAVE_TARGET_CHANGED` to its redeem, a definite refusal's included (`write_intake_guard.py:270-274`). On the bound path only, the comparison skips an `item_ref` guard that the recorded guards lack. This loses no refusal:

- `_hold_bound` reaches the comparison only when the page's content hash is recorded (`write_intake_guard.py:263-264`).
- It refuses when the page's current hash, or the unit's current fingerprint, differs from the recorded one (`write_intake_guard.py:270-274`).
- A unit keeps its id through an edit elsewhere on its page, but the page hash changes (`tests/test_write_intake_guards.py:65-100`). So the recorded hash refuses every change that a unit id would refuse.
- A stale unit id fails to resolve, and the resolve's refusal answers as changed (`write_intake_bound_target.py:123-128`, `write_intake_guard.py:253-258`).

The collection path keeps the strict comparison. There, a missing `item_ref` guard means that the call stated its version by `as_sent` guards (`write_intake_guard.py:49-70`). `_written` would replace a newly stated row id with them (`write_intake_guard.py:360-380`), so the stated version would be dropped without a word.

**Stored once.** The intake classifies a row once, when it writes the unknown outcome: at the seam, at finish and in a sweep crash row. The arguments are in memory then. Two nullable columns hold the result: `read_first` (1 or 0) and `read_first_at`, the time from which its window counts. A later save sets both. Rows that an earlier release left have `read_first` null. Decision 5's sweep step classifies them, and each earlier-release update becomes read-first from that time. Until then, a reply gives such a row the read-first line. An identical call or a `superseded` settlement that meets one classifies that row first. No reply parses stored arguments to decide this.

A read-first row counts once, in the not-confirmed group.

**What a read-first save does.**

- The agent reads the target and tells the person what it holds. It settles the earlier save as `landed` if the change is present.
- If the change is absent, the rule depends on where the save came from. The service cannot see the conversation, so the read-first line gives the agent both conversation cases and the agent applies the one that fits (`READ_FIRST_PAUSE` and `READ_FIRST_CONFIRMATION` in `write_intake_settle.py`).
  - **A save that the agent sent in this conversation.** The agent tells the person only what the target says now and ends its reply. The first write may still land late, so a resend in the same reply could apply it twice. The person's next message decides. If they ask for the change again or say to drop it, the agent settles the kept save as `superseded` first, then sends the change once only if they asked for it.
  - **A save that an earlier conversation left.** The person's current request decides. If it asks for the change or says to drop it, the agent settles the earlier save as `superseded` first, then sends the change once only if the request asks for it.
  - **A save that no row keeps.** The agent tells the person what the target says and ends its reply. The line carries no settlement and no resend step, because there is no row to settle and nothing holds the call.
- A request in a later conversation is a fresh instruction. Writing what it asks over a value that another login set is what any ordinary write of that request does. This decision guards against replaying a stale save, not against a new request.
- The rule has this shape because two simpler wordings failed with real models. A line keyed on whether the person "has heard what the target holds since this save" asks the agent for a fact that an agent in a later conversation cannot know, so agents paused even when the person had asked. A line keyed on the current request alone let agents resend their own save in the same reply.
- For the call's retry window from `read_first_at`, an identical call runs nothing. The window is 600 s for an implicit key and 24 h for an explicit one. The owning login gets the receipt reference in diagnostics and the read-first instructions. Other logins see the state and a read step.
- A `superseded` settlement ends the window, so the change that the person asked for again runs instead of looping. That route works for every effect. A call that states the current version would also run, as a different call, but `replace_memory` and a create have no version to state.
- After the window, the identical call runs as a new save, as an identical call to an applied save does after its own window.

The critic's case runs like this:

1. A queued save sets a record's status to done and ends unknown.
2. A later save of another login sets the status to blocked. Its settlement marks the done save.
3. The agent reads blocked and tells the person. If they ask for done again or say to drop it, the agent settles the done save as superseded.
4. An identical done call before that settlement, within the window, runs nothing. The status stays blocked.

What can still overwrite: a rebuilt call, or an identical call after the window or after a `superseded` settlement, of an update whose target changed where Evermatter did not see it. No line asks for either without the person.

### 4. Another sign-in hears the earlier save's state

A resend that may not read the newest retained row shares that row's origin (see Context). The intake answers it from the receipt metadata that `_RETRY_BINDING_COLUMNS` reads (`write_intake.py:142-148`), with `read_first` and `read_first_at` added. It never reads the stored arguments for this answer.

The newest retained row of the origin decides first, whichever login sent it.
When that row lets the call run, a caller that can read its own earlier receipt checks it before writing. Legacy duplicates can put a different login's refused row above this caller's applied save.

| Earlier save | Answer | What runs |
|---|---|---|
| Queued, its login valid or unreadable | `SAVE_ALREADY_SENT`, `committed: null`: "Already sent: an identical save is queued, so this call did not send it again." | Nothing |
| Queued, its login ended, its commit never reached | The earlier save ends refused, then the new save's own reply | The call, as a new save |
| Applying | `SAVE_ALREADY_SENT`, `committed: null`: "Already sent: an identical save is being applied now, so this call did not send it again." | Nothing |
| Applied, within its retry window | Success, `committed: true`: "Saved: an identical save already landed." | Nothing |
| Refused with `committed: false`, or gave up with no effect | The new save's own reply | The call, as a new save |
| Unresolved, not read-first or past its window, no claim that may still commit | The new save's own reply | The call, as a new save |
| Unresolved, read-first, within its window | Decision 3's answer | Nothing |

No answer promises that a queued save will land. A queued save fails at its replay when its login has ended (`write_intake.py:2213-2226`), and that is the usual reason why a second sign-in sends the call. So the intake checks the earlier login with `login_state` (`write_intake.py:699-712`), one session-store read on this path only. When the login has ended and the commit was never reached, the intake ends the row with the refusal that the replay would give. A conditional write on the row's state and generation does this, and it records the call digest in the same transaction. Then the intake runs the call, whose landing closes the refused row (decision 6). If the drainer took the row first, the answer is "being applied".

A refused save runs again for another sign-in because its refusal can depend on the sign-in. `INTAKE_LOGIN_REVOKED` tells the person to sign in again and send the save again (`write_intake.py:2224`). Nothing committed, so a second run cannot write twice.

A give-up from another sign-in runs under the caller's own login. Queueing the earlier row again would replay it as the earlier login, which may have ended. Before `_queue_again` (`write_intake.py:3218-3252`) queues a give-up for its sender, two reads guard it. First, an applied row of the origin within its retry window answers, as above. Second, a new read of the idempotency store, `completed_claim(origin)`, returns the original identity's completed result within its retry window, or nothing. `has_retained_claim` cannot do this: it returns true for a claim in any state and false past the retry window (`writer_lease.py:3944-3960`). A completed result answers "Saved".

The stored outcome of an applied save goes only to a caller whose scope lies in the row's client registration (`write_intake_access.py:475-510`) and that passes `_stored_details_admitted` (`write_intake.py:4449-4465`). That is the basis on which the notice already names an earlier sign-in's failures (`write_intake.py:4468-4475`). The outcome passes the egress filter with the caller's own arguments, as `_applied_answer` does (`write_intake.py:3254-3263`), and loses its reference. Any other caller, an authorization session included, gets the state alone.

### 5. Evidence settles what it can

- **The target check at the verdict.** A queued save whose replay ends with an unresolved effect checks its claims before looking at its target. A claim that can still write, a partial result or a refusal leaves the save to claim settlement below. Otherwise the replay can check its target under the row's principal and within a bounded read budget. A match ends the row applied and marked inferred. A timeout leaves the effect unknown and the drainer continues.
- **A claim that may still commit.** Two claims can record an outcome after the intake recorded an unknown one:
  - the earlier claim that an open receipt settles through, its `replay_key`;
  - the row's own last replay identity, `intake:<id>` or `intake:<id>:<gen>` from the row's id and generation (`write_intake.py:1715`). A replay that gives up on `MUTATION_ACKNOWLEDGEMENT_PENDING` past the head wait ends the row unknown while its request may still commit (`write_intake.py:100-104`, `write_intake.py:2047-2052`, `write_intake.py:2448-2455`).

  An identical call or an agent's settlement reads the claim first. The foreground check reads the idempotency store within the receipt budget. It answers "Not confirmed yet" when the claim may still write or the check runs out of time. The sweep recovers abandoned claims and reads up to 64 rows in one step of its 30 s pass, newest first. The claim's state decides:
  - A completed claim settles the row as the replay would have: applied, or `SAVE_INCOMPLETE` when the result names parts that it left out (`write_intake.py:2040-2045`).
  - A committed failure, or a refusal with `committed: false`, ends the row failed with that outcome.
  - A pending claim leaves the row for the next pass.
  - An unknown or missing claim, or one whose owner lock is provably free, is final. The row then records `claim_read_at` and leaves the step's set. A client call never reuses an intake key, so a final intake claim never changes.

  Each settlement is a conditional write on the row's state and generation. A partial index covers queued unresolved rows with no `claim_read_at`. The first such row creates it, as the first recorded digest creates `intake_failed_call` (`write_intake_kept.py:1221-1223`).
- **Unknown saves that an earlier release left.** One sweep step takes unresolved rows, queued or kept, whose `read_first` is null, through a partial index on that set.
  - For each row it sets `read_first` from the row's command and stored arguments, as decision 3 says. Every update is read-first from that time.
  - For a queued row that holds its arguments, it also records the call digest and the target key, and runs the target check once, under the row's principal and a bounded read budget. An identical call that gets there first uses the same backfill within its receipt budget.
  - A pass stops at 64 rows or 16 MiB of stored arguments, whichever comes first, and always takes at least one row.
  - A classified row leaves the step's set, so the step ends when none remain.

The sweep's existing steps do not change, and the sweep never runs a save.

### 6. Four closings that need no person

- **The same call lands.**
  - `record_failed_call` records the call digest of an unresolved queued row too (`write_intake_kept.py:1224-1226`).
  - The settlement of a committed save closes unresolved rows of the same call. Queued rows close through `_failed_by_call` (`write_intake_kept.py:1313-1340`). Kept rows close through the kept lookup, which today matches `state = KEPT` only and widens to a kept row of the same call that is `failed` with an unknown outcome (`write_intake_kept.py:1358-1373`).
  - The reach is that of a definite failure: the caller's own scope, or its client registration when the caller may read stored details (`write_intake_kept.py:1393-1397`).
  - A closed row leaves the notice and stays in owner review as replaced.
  - When the closed save's `Custody.effect`, a closed registry value, is `append` or `create`, the reply adds one sentence for the agent: "An identical save sent earlier may have landed already. If <title> now holds this twice, tell the person." An edit sets state, so a second run leaves no second copy.
- **Evidence.** A target check match or a definite claim ends the row applied (decision 5).
- **The agent finds it.** `decide_review_item` with `settle` and `landed` on an unresolved row completes in the same call. It writes the state that a target check match writes: applied, marked inferred, with the arguments kept, and the agent's reason. Its `finished_at` is the settlement time, so the applied answer lasts one retry window. `landed` takes every unresolved row, so it needs no classification.
- **The person's request decides.** `decide_review_item` with `settle` and `superseded` completes in the same call on a read-first row. The agent acts only on a request from the person that asks for the change or says to drop it. For a save that it sent in this conversation, that is the person's next message after the agent told them what the target holds. For a save that an earlier conversation left, it is the person's current request.
  - A row whose `read_first` is null is classified first, as an identical call classifies it. That is one parse of its stored arguments, on this path only, and the result is stored.
  - A read-first row takes the state that a later save gives a queued failure today: `KEPT` with `superseded_at` set. It keeps its arguments, its pinned files, its unknown error code and the agent's reason. It leaves the notice and `unsettled_writes` and stays readable in owner review by its reference.
  - Redeem today refuses an unknown row only while it is `failed` (`write_intake_redeem.py:451-462`). It now refuses a row that carries the unknown error code in any state, so no redeem runs a superseded row. The settlement ends the read-first window (decision 3).
  - A row that is not read-first changes nothing. The reply gives decision 7's next step, with `KEPT_SAVE_NOT_READ_FIRST` in diagnostics and no retry. Such a save may simply be missing, so the read, then `landed` or the resend, is its honest next step.

Decision 12 keeps the agent away from an unknown row because a wrong call duplicates a write and dismissal deletes content. Neither settlement applies or deletes the save. A `superseded` row is what decision 15 already leaves of a kept row that a later save supersedes. Both settlements reach the unresolved rows that a dismissal reaches (`write_intake_redeem.reaches`), including failed queued rows.

A receipt that was already applied when settlement began uses ordinary exact receipt access. A caller who read an unresolved receipt during settlement can hear that the same attempt has landed. Every immediate settlement reply uses the authoritative login check at transport release. That also covers a refusal, a missing receipt, or a reply that tells the caller to wait. Immediate settlements read the receipt again on each call. A generic cached reply would skip the receipt access check on a later sign-in.

Neither settlement needs a confirmation link, so both run on a Cloud cell while its switch is off. A `not_landed` settlement and a dismissal still go to the person. The first makes a save redeemable, and the second deletes content.

The service receives the reference, outcome, and reason. It records the reason and cannot see the conversation. The real-model proof (task 5.4) checks the agent's side of the rule. After an unconfirmed save that it sent in this conversation, it reads, tells the person and ends its reply. After one that an earlier conversation left, it follows the person's current request. The skills lifecycle journey plays both: in the same-conversation session and in the later-conversation session, the tool reply that the agent read carries the read-first line, as the run traces show. The `settle-an-unknown-save` cases were rerun on the current wording and prove the same-conversation rule on their own: after every read-first refusal the agent read the target, told the person and stopped. A judged miss in one draw counted a retry that an earlier validation refusal asked for, made before the hold appeared; it is recorded as a judge finding, not as a read-first failure. The held case plays the reply that another login gets, and its prompt asks the agent to check the note; the owner's held reply adds the settling lines that the journey's same-conversation session read and followed, but no real-model run plays the owner's held reply itself: `unknown-edit-awaits-the-person-before-resending` (fault mode `outcome_unknown`) and `a-read-first-refusal-leads-to-a-read` (fault mode `read_first_hold`) in `benchmarks/membench/outcome/incidents/cases/settle-an-unknown-save.json`. The proof ran on Claude Code with the MCP tools only. ChatGPT-class clients are not yet proven; an OpenAI-actor run waits on an operator decision.

### 7. One next step, and no retry in a reply that runs nothing

One constant in `write_intake_settle.py` replaces `UNCONFIRMED_NEXT_STEP` (`write_intake_settle.py:52-54`) and `cloud_unknown_help` (`write_intake_kept.py:878-883`): "Read <title> once. If it holds this save, settle it as landed with <call>. If the read does not show this save, tell the person it is not confirmed yet, not that it failed or was not saved; send the same call again, unchanged." The step does not say that the repeat cannot add the change twice, because decision 1 leaves a blind repeat of an append or a create that carries no pin free to write a second copy. A second constant holds the read-first line of decision 3. It carries a pause sentence for every read-first reply and, apart from it, the sentences that settle the earlier save and send the change once. A save that no row keeps gets the pause sentence without the settling ones. Every place that names an unknown save picks between the two by the stored `read_first`:

- the seam's first reply when the save was kept (`write_intake_kept.py:1552-1571`);
- the seam's first reply when the save was not kept (`write_intake_kept.py:1581-1587`). It classifies the arguments in memory, as decision 3 does at write time. With no row to settle, the reply names no settlement. A read-first save names no resend step either: the agent reads the target, tells the person what it holds and ends its reply. Any other save ends with the resend step of decision 7;
- the notice's line for queued and kept saves (`write_intake_notice.py:134-138`);
- the `unsettled_writes` entry, on a personal install and on Cloud (`write_intake.py:4336-4338`);
- the agent refusal's Cloud branch (`agent_refusal.py:366-373`);
- the `superseded` settlement of a row that is not read-first (decision 6).

The seam's reply drops the generic remediation, which says that every identical retry fails (`cli_ops.py:156-160`). That text stays for a call that the intake cannot keep.

A reply that runs nothing carries no `retry_after_ms` and no retryable status, so `agent_refusal` builds no same-tool retry (`agent_refusal.py:390-401`). Its first sentence says what the agent reads or tells the person, and it names the person's route. Codes, the earlier reference where the caller may read it, and local commands stay in diagnostics.

### 8. Cloud cells

A Cloud cell gets the same next step, the same resend, the same read-first line and the same `landed` and `superseded` settlements as a personal install. Its switch still holds the notice, the snapshot checks, and the person's settlement and dismissal. Open receipts stay off on Cloud, so no Cloud save settles through an earlier claim.

### 9. Crash windows and races

- **A crash between the verdict and the target check** leaves the row applying with its commit reached. The drainer replays the same identity, which answers unknown again, and the check runs then.
- **A crash between a definite claim and its settlement** leaves the row unknown for the next resend or sweep pass.
- **A crash after the new save commits and before the closing write** leaves the unknown row named. The next identical call replays the stored result within the window under the shared key, so it writes nothing twice. The settlement then closes the row. The bookkeeping bound can also miss, as `name-every-failed-save` states.
- **A late abandonment.** The first identical call after the owner dies checks the store proof before it can abandon the claim and read for a hold (decision 2).
- **Two identical calls at once.** The drainer admits one send of an origin at a time in a process (`write_intake.py:1313-1354`). The idempotency claim is exclusive across processes, so the second call waits and replays the first call's result.
- **The drainer takes a queued row while another sign-in ends it.** The conditional write misses, and the answer is "being applied".
- **A dismissal and an identical call at once.** The call meets the row, which holds it only as decision 3 says, or no row, which holds nothing.
- **A later save and an identical call at once.** The mark and the call's row read are separate transactions. A call that reads the row before the mark runs, and the version guard of an edit that states one still refuses it.
- **A settlement and an identical call at once.** Each settlement is a conditional write on the row's state. An identical call answers from the row's state at the time it reads it.
- **A rollback to an earlier release** restores the permanent hold for rows that are still unresolved. Rows that this release closed stay closed. A later save made while the earlier release runs sets no mark. Rows that the earlier release writes have `read_first` null after the next upgrade, so the sweep classifies them.

## Load

- A covered store commit adds two proof rows and bounded pruning. Recovery takes a short store write transaction to fence a rollback. A busy store makes the retry wait for another pass. A recovered page's current access and name cost a governed read. The intake adds no read for a save that meets no retained row.
- An identical call of an unresolved row reads that row, as today, with three more columns. Claim checks at resend or replay take one namespace lookup and up to two claim reads, all indexed and bounded by one deadline. An identical call or a `superseded` settlement that meets an unclassified row parses that row's arguments once, up to 4 MiB, on that path only.
- An unknown terminal of a call that the intake can keep adds up to three indexed intake reads. Two seek by the claim's key, and one reads the call over the claim's client registration. A verified family can also need an indexed alias lookup for each of the at most 65 kept candidates. Legacy classification can recheck both claim keys within the same deadline before it records the mark.
- A reply reads `read_first` and `read_first_at` with each row that it names: at most five in `unsettled_writes` and five in the notice. It parses no stored arguments, so read-first adds two integer columns to the 100 ms read.
- The classification at write time works on arguments that are already in memory.
- The later-save mark checks up to two target indexes for an unresolved save. A match updates the unresolved rows on that target across scopes.
- Another sign-in's identical call of a queued save adds one session-store read. A give-up queued again adds one point read of the idempotency store.
- The sweep adds two bounded steps while such rows exist. The claim step takes at most 64 rows per pass and checks at most two claim keys per row. It stops reading the row's claims once they are final. The earlier-release step takes at most 64 rows and 16 MiB of stored arguments per pass. It leaves a row with an open claim for a later pass.
- A `landed` or `superseded` settlement reads a bounded receipt snapshot. An unresolved queued row can need the same claim checks and a conditional update to record their outcome. A legacy `superseded` row can also need the bounded classification. The final settlement uses one conditional write, or reports that the claim already settled it.

## Risks / Trade-offs

- **A second copy after a blind retry.** Without a current store proof, an identical retry of an append or a create without a pin, sent without the read, writes a second copy when the earlier attempt landed. This also holds where no row recorded the earlier attempt. The reply then tells the agent once to tell the person.
- **A wrong settlement.** A `landed` settlement of a save that did not land, or a `superseded` settlement sent without telling the person, closes a save that the person may still want. The row keeps its arguments and stays readable by its reference, and the agent's reason is on it.
- **Superseded rows hold space.** A `superseded` row keeps its arguments, so it counts in the kept caps until the person dismisses it, as a superseded kept row does under decision 15.
- **A hold that no read finds.** A read-first save holds its call only through its row. A save that could not be kept holds nothing, and its identical call runs. So does an earlier release's row written past a cap, which has no argument digest and no claim key. Both need a failed or capped keep first.
- **A change that Evermatter did not see.** For an edit that states a version, the version guard refuses the identical call. `keep-every-write-attempt` keeps that refusal with a redeem that asks for the row's current id. An agent that supplies it after it reads the row writes the old value over the newer one. The read-and-check step of a definite failure after a later save says "send only what is missing again" (`write_intake.py:4141-4149`), which can do the same. Both are earlier contracts, reported as debt and not changed here.
- **The cache.** Unresolved origins stay in the drainer's cache of 256 until their rows close (`write_intake.py:141`). Past 256, every save takes the durable lookup, as today. Closing by evidence, by the same call and by the agent shrinks the set.
- **Answers show state.** Another sign-in of the same client registration learns that an identical save exists and whether it is queued, applying, applied, unknown or read-first.
- **Copies can drift.** This change carries the full text of eleven requirements from four active changes. An edit to one of them before this change archives must be repeated here. The strict gate does not catch a missed copy.

## Alternatives rejected

- **Keep the permanent hold and let the person settle.** The agent cannot follow its own next step, and every unknown save needs the person.
- **Hold for the retry window, with a setting to lengthen it.** It blocks the read-then-resend path for 10 minutes, or a day for an explicit key. No caller needed the setting.
- **A short fixed hold.** A transport retry and the agent's resend after a read both arrive within seconds, so any hold long enough for one blocks the other.
- **Work out read-first when a row is read.** It parses up to 4 MiB of arguments for each named row inside a 100 ms read.
- **Record the earlier release's last sequence in a one-row table.** A rollback and a second upgrade would leave rows from the rollback above the floor, so they would never be classified. A null `read_first` marks them on any upgrade.
- **Declare the versioned unit id with the reading `as_sent`.** `_written` would put `unit` back beside the `unit_ref` that the binder writes.
- **Skip a missing `item_ref` guard on the collection path too.** There it means that the call stated its version by `as_sent` guards, and `_written` would replace a newly stated row id with them.
- **End a claim only where the intake records its outcome.** A dismissal, a supersede and the applied prune each remove the row that such a release looks for, so each needs a record where the row closes. A late abandonment writes the terminal after the row, so a test against its time misses. And the fail-closed refusal keeps a new row at the seam, so the claim holds one call, then runs, and brings back a dismissed save.
- **Keep a record of each unknown outcome that outlives its row.** It survives every deletion, but it still needs a time test, a bridge for an earlier release's rows, and a write wherever an unknown outcome is recorded. The holds already give every answer that a row can give.
- **Mark later saves of the same scope only.** Another login's save to the same target changes it as much.
- **Let the agent supersede any unknown save.** A save that is not read-first may simply be missing, and its honest next step is the resend.
- **A route through a call that states the current version.** `replace_memory` and a create have no version to state, so their renewed change would still loop. The `superseded` settlement serves every effect.
- **Let the agent redeem an unknown save by reference.** Redeem serves kept rows only, and a queued unknown save is not kept. Widening it changes the custody and caps of `keep-every-write-attempt`.
- **A new decision for the agent's settlements.** It still contradicts "Only the person completes a settlement or dismissal", so it saves one modified requirement and adds second words for "landed" and "superseded".
- **Close an unknown save when a later save writes its target.** The later save may not carry what the earlier one sent. `name-every-failed-save` keeps a definite failure named for the same reason.
- **Expire every unknown terminal in the idempotency store.** A call that the intake cannot keep would lose the only record of its outcome.
- **Queue a held resend to run later.** It accepts a save that can fail later, and runs a save that nobody sent again.
- **Key the pause on what the person has heard.** The line asked whether the person had heard what the target holds since the save. An agent in a later conversation cannot know that, so it paused even when the person had asked.
- **Key the line on the current request alone.** Agents then resent their own save in the same reply, and a first write that lands late would apply the change twice.
- **A target check at every resend.** After the verdict, the target cannot show the earlier save's effect, except through a claim that may still commit, which the claim read covers.
