## Context

A knowledge save that Evermatter refuses keeps nothing. The content lives only in the agent's context. These exits keep nothing today:

- a typed tool's wire refusal (`public_surface.py:228-230`) and its translate refusal (`public_surface.py:232-236`);
- an inline refusal while the vault is idle, except a Records refusal that writes a held candidate (`records.py:104-106`, `records.py:5620-5627`);
- a busy save that the intake does not admit: no drainer, `queues_when_busy=False`, no idempotency origin, arguments over 4 MiB or a delegated session (`write_intake.py:2726-2798`);
- an intake that cannot write, and a full queue;
- a busy refusal raised before queueing (`certain_refusal`, `write_intake.py:1978`), which for Records also bypasses the held candidate (`record_memory.py:998-1040`);
- every Planning and note refusal, which never holds (`records.py:5573-5586`).

An inline save that times out keeps its idempotency key, digest and result for 600 s (`writer_lease.py:94`), never its arguments. A process that dies before the commit keeps nothing for an inline save. A failed file batch deletes its fetched bytes (`client_artifacts.py:450-470`), and a held upload expires after an hour (`held_uploads.py:51`).

A busy save that the intake queues answers at once with a receipt. The caller then has to poll for the outcome. Nothing signals a settlement: `note_finished` (`write_intake.py:1053`) bumps a revision and wakes no caller. A queued edit that names a row by its stable record id fails at replay with `ITEM_ID_IS_KEY` (`collection_refs.py:134-143`), and the caller hears of it only in a later full `unsettled_writes` block. Reads carry no sign of a failed save.

The pick-by-problem row "The model keeps misusing a tool/MCP surface" of the engineering primary-source roster points to Anthropic's [Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents): a tool answers with an actionable outcome in its own reply, not one that the agent must poll for. A save that Evermatter accepts and fails later breaks that rule, so this change answers every save in its own reply, within a second.

## Goals and non-goals

Goals:

1. **Nothing lost.** Every knowledge save that Evermatter refuses, or whose outcome it cannot confirm, keeps its full arguments until it is applied, superseded or dismissed, on personal installs and Cloud cells alike (decision 14).
2. **Answer every save within a second.** In the serving process, a covered save answers with its own outcome within the answer budget W from entry, 1000 ms by default: applied, refused with the exact reason, or busy. An interactive save never queues: it absorbs the wait inline, bounded by W, and an overloaded store answers busy with a retry hint and keeps the input. It never accepts a save and fails it later. Normal use needs no queue positions, replay identities, row versions or polling. The answer sits behind one switch that stays off until the measurement gate passes (decision 4).
3. **Trivial mistakes repair themselves.** An exact scalar mismatch is converted. An edit that spells its versioned row id as JSON text binds that row.

Non-goals:

- Shortening long store holds is separate work: `shorten-mutation-critical-section` and the boundary-hold fixes. This change does not do it, and the synchronous answer is not turned on by default until they land (Prerequisites). Under a hold longer than W, a save answers busy with its input kept, where `unify-durable-write-receipts` queues it and it lands later.
- Explicit heavy work keeps its progress receipts: fetched multi-file Source batches (the accept path of `unify-durable-write-receipts`) and file uploads (upload custody). They are the "explicit heavy work" population of `ordinary-write-warm`, and the answer budget does not apply to them.
- Early receipts mode (`EXOMEM_EARLY_WRITE_RECEIPTS`, off by default) keeps its queued receipt. It is an opt-in mode outside this budget (decision 4).
- Reads that fail on a busy store are a separate change.
- The pending-batch outcome work specifies two pieces in the `unify-durable-write-receipts` delta (Prerequisites): the `unapplied` key with `SAVE_INCOMPLETE`, and the retryable `COLLECTION_STORE_BASIS_MOVED`. This change uses both and does not respecify them.
- Authority refusals keep nothing.

## Operator decisions (2026-11-30)

- **Retention.** A refused save's content is kept until the owner dismisses it in review. Identical attempts collapse into one entry. A per-login cap stops new entries, and the reply says "input not kept".
- **Answer every save within a second (2026-11-30, replacing the earlier decision to wait for a settlement).** A queued save that is accepted and then fails at apply time is not acceptable: queueing only patches the failure, and an agent that sees saves fail late uses them less. A save call returns its real outcome (committed, or refused with the exact reason) synchronously, in under a second at p95. An overloaded store answers busy with a retry hint instead of accepting and failing later. An interactive save never queues: the call absorbs the wait inline within that budget. The intake queue stays only for open receipts, explicit heavy work and early receipts mode (decision 4).
- **Edit identity (2026-11-30, replacing the plan-time decision).** An edit names its row by its versioned row id, and the stale-edit check stays: a changed row refuses with `STALE_ITEM` and the current id. A bare record key (a record id or a `plan_id`) is refused before anything queues, and add and edit replies carry the versioned row id. A natural key value is no bare record key: it names no row and fails with `ITEM_NOT_FOUND` (decision 10). No edit binds the current version of a row. The change `make-agent-calls-hard-to-misuse` specifies the key refusal and the reply id, and this change builds on it (Prerequisites).
- **Tool surface.** Every owner reply carries a one-line failure notice: "1 save failed: <title>. See review." Redeem is an operation on `manage_memory`, and settling is a decision on `decide_review_item`. No listed tool is added.
- **Real-model check.** Approved: about US$5-10, run on the built change before release (task 10.1).
- **Cloud retention.** A Cloud cell keeps refused and failed save content until the owner dismisses it, within the per-scope and per-cell caps, as a personal install does. Nothing is deleted by age (decision 14).

## Rulings (2026-11-30)

These rulings change or extend an operator decision. Each is open to challenge.

- **The inline absorb is the whole wait.** One deadline, W from entry, bounds the contention wait, the capture line and the store's `take_before`. An interactive save never queues, so no replay can land after the call answered (decision 4). This replaces an earlier shape in which a busy save queued and the call waited on its row.
- **The synchronous answer ships behind one switch, off by default.** This is an author ruling, and the proposal's open question offers the operator the alternative of shipping it on now. Under a store hold longer than W the answer is busy, where `unify-durable-write-receipts` queues the save and it lands later. The shorter budget fits "subsecond" only if holds shrink, so the switch turns on by default only after the measurement gate passes and the hold-shortening changes land (Load target and Prerequisites).
- **A busy answer releases its retry binding.** The seam deletes the save's idempotency claim, so an identical resend runs. A retained busy outcome would answer every resend with the same refusal for 600 s (decision 4).
- **Early receipts mode keeps its queued receipt.** It is opt-in and off by default. Its purpose is the accepted reference before dispatch, which the inline shape removes, and keeping it needs no change to `unify-durable-write-receipts`' early path (decision 4).
- **An identical resend settles any kept row.** The packet named busy rows. The lookup key of decision 3 (scope, command, argument digest) is the same for every kept row, so the rule covers them all and adds no second key (decision 15).
- **The accepted reference at once is for heavy work and early receipts mode.** `unify-durable-write-receipts` returns it for every covered save that meets a busy store. This change modifies that requirement: with the switch on, an interactive save answers within the budget instead, and only explicit heavy work and early receipts mode keep the reference.
- **The notice starts with counts.** The approved wording was "1 save failed: <title>. See review." The notice reads "1 save failed; see review." (decision 17). A title is stored display text. Showing it on a read needs today's login check and stored-detail disclosure check (`write_intake.py:3111-3123`, `write_intake.py:3143-3158`), which did not fit the `records-query` budget on every read. The change `name-every-failed-save` reverses the count-only rule for a login that passes both checks: its notice follows the count line with a line per failed save, and runs the checks only while such a save exists. Other callers keep the count line alone. The titles also stay in the full `unsettled_writes` block on save replies and recall, which runs both checks.
- **Cloud cells keep inputs now; the person-facing parts wait** (decision 19). Kept rows, redeem and supersede run on Cloud from the start, while the parts that need the person wait for the gateway confirmation assertion. Kept content on Cloud lasts until dismissal, as the retention decisions require; until the switch is on, the owner cannot dismiss there, so the caps alone bound it (decision 14).

## Decisions

### 1. Scope: knowledge saves, after authorization

Custody covers the knowledge-save commands that the intake already serves, and `save_evidence` with files. Each covered operation carries data on its operation entry, next to `queues_when_busy` (`operation_entries.py:645-646`):

- `custody`: the save keeps its input;
- `effect`: `create`, `append` or `update`;
- `target`: the fields that name what the save writes;
- `guard`, on an `update` entry: each argument that carries an exact version guard, as a path into the stored call, with its reading. The redeem reads everything it needs from these, so it has no per-command branch (decision 11).

A path names a nested argument, such as `operation.expected_hash` in the advertised form of `edit_memory` (`edit_operations.py:39-52`). A row stores the call as the seam received it, before `prepare_arguments` binds an id to its guards: the seam wraps `invoke_command` (`writer_lease.py:9622`), and the binding runs later, inside the operation guard (`writer_lease.py:7586-7590`). So a stored `accept-relation` holds what its caller sent: `review_item` on a typed `decide_review_item` row (`public_tools.py:1182`), `item_id` or the explicit `ref` and guards on a leaf-form row, never the bound copy. Rows of `edit_memory` store the operation form; the flat shim form is turned into it before storage (`edit_operations.py:244`), so one path serves both. A wire-form row reads the same guard through the typed tool's spelling (`WireTool.spell`, `public_tools.py:96`): `record` on `edit_record`, `plan_item` on `edit_plan_item` and `note` on `edit_note` each stand for the leaf's guard (`public_tools.py:536`). No table of wire names is kept.

The reading is one of four closed values that the intake implements:

- `item_ref`: the version inside a versioned id of a row, plan item, review item or page, as the call sent it or its binder read it from the id. A call that named its row by a key alone stated no version; its row records the version that one read finds at keep time, only to check the overrides (decision 11).
- `content_hash`: a page's content hash. When the call sent none, the row records the hash that the call read, or reads it once.
- `as_sent`: a guard that the stored call already holds, because the leaf requires it or the caller sent it. The row records the stored value.
- `checked`: the leaf takes no guard argument. The redeem compares one read of the target with the recorded value just before dispatch (`replace_memory` only; Known gaps).

The covered `update` entries today:

| Command | Operations | Guard paths and readings |
|---|---|---|
| `record_memory` | `update`, `retract` | `item_id`: `item_ref`, replacing `item_key`, `expected_item_version` and `expected_container_hash`; `expected_item_version`, `expected_container_hash`: `as_sent` when sent (`operation_entries.py:467-484`) |
| `record_memory` | `bulk_upsert` | `expected_container_hash`: `as_sent`, required (`operation_entries.py:485-490`) |
| `record_memory`, `plan_memory` | `revise`, `rebaseline` | `expected_manifest_hash`, `expected_container_hash`: `as_sent`, required (`operation_entries.py:395-401`, `operation_entries.py:496-503`, `operation_entries.py:588-595`) |
| `plan_memory` | `update`, `triage` | `item_id`: `item_ref`, replacing `plan_id`, `expected_item_version` and `expected_container_hash`; `expected_item_version`, `expected_container_hash`: `as_sent` when sent (`operation_entries.py:524-529`, `operation_entries.py:578-587`) |
| `edit_memory` | its one operation | `operation.expected_hash`: `content_hash` |
| `observe_memory` | `update`, `remove`, `move`, `assess`, `supersede` | `expected_hash`: `content_hash`; `expected_fingerprint`, `expected_revision`: `as_sent` when sent (`operation_entries.py:751-764`) |
| `connect_memory` | `accept-relation` | `expected_hash`: `content_hash`; `expected_fingerprint`: `as_sent` when sent, else `item_ref`, the fingerprint that the review item id bound (`review_ids.py:1-7`); both replacing `item_id` (`operation_entries.py:749`) |
| `capture_source` | a call with `correction` | `correction.expected_hash`: `as_sent`, required (`source_corrections.py:21-26`) |
| `replace_memory` | its one operation | `old_path`: `checked` against the predecessor's content hash |

**Replacement sets.** A leaf refuses an id beside the arguments that it stands for. So each guard path also declares, as data, its replacement set: the arguments that the redeem removes from the merged call when it writes that path.

- `record_memory` and `plan_memory` `update` (and `retract`, `triage`): writing the recorded versioned id into `item_id` removes `item_key` or `plan_id`, `expected_item_version` and `expected_container_hash` (`record_memory.py:207-209`, `plan_memory.py:257-258`). The redeem writes `item_id` only when the stored call named its row by a versioned id and holds no explicit guard. A stored call with `expected_item_version` or `expected_container_hash` keeps its own form, and the redeem writes the recorded values into those paths. A stored call that named its row by a key alone gets no `item_id` (decision 11).
- `accept-relation`: the redeem writes the form that the leaf's own binding produces: `ref`, `path`, `expected_fingerprint` and the recorded `expected_hash` (`commands.py:12630-12633`). That removes `item_id` (`commands.py:12615-12619`). The id form cannot carry the recorded page hash, because the binder reads the page's current hash.

Every other covered write declares `create` or `append`: `remember`, `episode_memory`, `preserve_evidence`, `save_evidence`, `capture_source` without `correction`, the `append` and `add` operations, and `observe_memory` `add`, `insert` and `embed`. `capture_source` splits into two entries on `correction`, as `observe_memory` `supersede` splits on `validate_only`. A `record_memory` `discard` carries no values to keep or revert, so it declares no custody. A registry check refuses a covered `update` entry with no `guard`; with the list above it passes on today's entries.

No second command list exists in code. `_BUSY_INTAKE_COMMANDS` (`commands.py:16317`) is an existing hand-kept list that `custody` can replace. Other writes keep today's refusals.

Custody starts after authorization. Today a typed write tool's wire refusal returns before authorization (`server.py:166-178`). The wire refusal will carry its grouped command, so it reaches `RenderedRefusalMiddleware`, which runs inside authorization (`server.py:194-200`, middleware order `server.py:1300-1314`). That middleware hands the refusal to the seam. A tool with two routes names the route that its raw arguments select, or keeps nothing. A translate refusal (`public_surface.py:232-236`) carries the tool's command in the same way, so custody covers it too.

Authority refusals keep nothing: an invalid credential, the owner check, a session grant, egress and Cloud read-only (`writer_lease.py:9220-9238`). Stored arguments drop `authorization_session_credential` (`governance/authorization_transport.py:62`). Rows stay owner-only (`write_intake.py:467-474`). A delegated session's refusal keeps nothing, because `recorded_scope` gives a non-owner no scope (`write_intake_access.py:149-162`).

### 2. One writer for each exit

The seam `_busy_write_intake` (`writer_lease.py:9244`) writes every synchronous outcome. It is the one place that knows whether the save queued, whether authority refused it, whether it runs as an intake replay (`_REPLAY`, `write_intake.py:613`) and whether the caller still waits. A covered call that leaves with a proven full apply writes no row.

| Exit | Row |
|---|---|
| An uncommitted refusal (`committed: false`) | `kept`, with its arguments |
| A Records refusal that wrote a held candidate (hold on by default, `record_memory.py:501`) | None. The held candidate's resume is the one way back |
| A busy refusal that the absorb loop retries (`writer_lease.py:7912-7934`) | None: the retry is the same call |
| A busy answer of an interactive covered save with the switch on: a wait cap full, a boundary held longer than W, or an absorb that ends at W with its store request not taken (decision 4) | `kept`, by one upsert. No intake row is queued |
| A busy save of explicit heavy work, in early receipts mode, or with the switch off, that the intake queues (`write_intake.py:619-624`, `write_intake.py:2040-2051`) | The queued row, as `unify-durable-write-receipts` specifies; no `kept` row |
| A busy save that the intake cannot queue: unkeyed, signed-link files, `queues_when_busy=False`, no drainer | `kept` |
| The busy Records declared-value refusal (`record_memory.py:998-1040`) | `kept`; it writes no held candidate |
| A busy file capture that stored some files, `committed: null` (`client_artifacts.py:733-743`) | `kept` with each file's state; decision 13 |
| `MUTATION_ACKNOWLEDGEMENT_PENDING` or `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` in the serving process, past the ceiling | An open receipt, written before the reply; decision 5 |
| The same two codes on stdio, the CLI and a Cloud cell | Today's refusal. A later uncommitted refusal writes `kept` (decision 6); a later commit writes nothing |
| `MUTATION_OUTCOME_UNKNOWN` | The target check (decision 9), else `failed`, outcome unknown, with its arguments |
| A partly applied save | `failed` with `unapplied` and its arguments, as the pending-batch work specifies |
| Any exit inside an intake replay | None: the replay's own row is the only entry |
| An authority refusal, a delegated session | None |

No delivery signal decides an ending. `release_receipt` passes even for calls that the edge abandoned (`governance/authorization_transport.py:766-790`), and the CLI has no release point.

### 3. One row per attempt, and the grace

Every row write is one upsert keyed on the caller scope, the command and the digest of the stored arguments. A second identical refusal increments the row's attempt count and records the latest refusal, so identical attempts collapse into one entry. An open receipt and a `kept` row for the same idempotency identity never coexist: the second writer finds the first by that identity.

A row that the caller learned of in a reply waits out a grace of 600 s, the implicit retry window (`writer_lease.py:94`), before it counts in `unsettled_writes` and the notice. This covers a synchronous refusal and a busy answer (decision 4), which the reply marks as told. A row written after the caller stopped waiting has no grace, because no reply carried its reference. This covers a late refusal (decision 6), a sweep row (decision 8) and the replay of an open receipt that fails after "Not confirmed yet" (decision 5).

### 4. Answer within the budget, without queueing

In the serving process, a covered save answers with its own outcome within the answer budget W from entry. W is configuration (`EXOMEM_SAVE_ANSWER_BUDGET_MS`), 1000 ms by default. The answer is one of three outcomes:

| Outcome | Reply |
|---|---|
| Applied | The save's own success reply, rendered from the call's own result, with no reference to poll |
| Refused | "Not saved: <reason>. Your input is kept: Evermatter holds a copy so the save can be recovered, and does not retry it on its own." with the reference and the redeem call in `kept`. The row is marked told |
| Busy | The refusal envelope of the MCP surface (`return-minimal-agent-replies`) with `error.code` `COLLECTION_STORE_BUSY` and `error.message` "Not saved: Evermatter is busy. Your input is kept." The row is marked told |

Two exceptions exist: a save whose store request the store took and that outlives the ceiling C (below), and a refusal whose input waits up to 5 s for a held intake (decision 14).

**The switch.** The synchronous answer sits behind one switch, `EXOMEM_SYNCHRONOUS_SAVE_ANSWER`, off by default until the measurement gate passes (Load target) and the hold-shortening changes land (Prerequisites). Off, a busy covered save behaves as `unify-durable-write-receipts` specifies: the intake queues it and answers an accepted reference. On, this decision holds. The switch gates only the budget, the ceiling, the no-queue rule and the W cap on stdio and the CLI. Kept rows, redeem, the caps and the open receipt of decision 5 do not depend on it.

**An interactive save never queues.** One deadline, W from entry, bounds every wait of the call:

1. The absorb loop's contention wait (`writer_lease.py:5440-5455`, `_run_absorbing_capture_contention`).
2. The call's place in the capture line (`wait_turn`, `writer_lease.py:5163`, `writer_lease.py:5294-5297`), which no longer waits its own 40 s.
3. The store's `take_before` (`collection_store/runtime.py:1688`), which becomes the same deadline in place of the intake wait (`write_intake.busy_wait_cap`).

The intake wait and the 40 s capture wait govern no interactive save. The store already removes a request that it has not taken at its deadline (`collection_store/runtime.py:1709-1745`), so past W the call has nothing in the line, nothing in the store and nothing in the queue.

**Started means taken.** A request has started when the store took it: `request.taken`, set under the store's condition. Waiting in the line, holding a worker or sitting in the absorb is not started. A covered save that does not route to the store (`store_runtime.route` returns `None`, `writer_lease.py:9546-9550`, as for a file-backed collection) has started once it holds the boundary, and it runs to its end; W bounds only its wait for the boundary.

- **Taken before W.** The call waits for the request to end, up to the ceiling C from entry (`EXOMEM_SAVE_ANSWER_CEILING_MS`, 3000 ms by default). An outcome inside C is the reply: applied, or refused with its kept reference. Past C the call writes the open receipt and replies "Not confirmed yet" (decision 5).
- **Not taken by W.** The store drops the request. The call answers busy. Its idempotency claim is deleted, it writes the kept row by the upsert of decision 3, then it replies. It queues no intake row, so nothing can apply later.

**Busy is a refusal, never an acceptance.** The busy reply says "Not saved", never queued or accepted. Its kept row is a refused row: redeemable under decision 11, counted and capped under decision 14. The reply adds no field to the envelope:

- The producer states its wait as `retry_after_ms` in its details, from the age of the current hold, bounded to 1000 to 30000 ms.
- The refusal seam (`agent_refusal.reply`) turns it into `error.retry` with the same tool and `after_s`, which is N in whole seconds, and appends "Try again in about N seconds." itself. `error.retry` carries no arguments, because a plain resend repeats the call. Nothing writes the wait into the message.
- The kept reference stays out of the lead and goes in the diagnostics part: an identical resend settles the row, unless the vault lacks part of its input (decision 15), so the agent has no reason to redeem it by reference.

The agent-facing shape is agreed with the owner of `make-agent-calls-hard-to-misuse`.

**A busy answer releases the retry binding.** An MCP save carries an implicit idempotency key from its scope and argument digest, kept 600 s (`writer_lease.py:94`, `writer_lease.py:5029-5034`). A retained busy outcome would answer every identical resend with the same refusal for that window, and the resend is what the retry hint asks for. So the busy path deletes the claim before it writes the kept row, as the absorbed busy retry does (`writer_lease.py:7912-7934`), and holds no retained outcome. The identical resend runs as a new call. When it commits, it settles the kept row as applied, unless the vault lacks part of its input (decision 15). A crash between the delete and the upsert loses the input, and the caller gets no reply (decision 20). `unify-durable-write-receipts` says a retained failure answers a matching resend without running it; this change modifies that requirement for a busy refusal (Prerequisites).

**Refuse at once when waiting cannot help.** The call answers busy without waiting when its login already holds its share of parked-writer slots, when the process cap is full, or when the current hold of the boundary is already older than W. It keeps its input through the upsert of decision 3 and queues nothing.

- The parked-writer cap is process-wide, half the tool worker pool (`_capture_waiter_cap`, `writer_lease.py:5248-5275`), and has no share per login today. This change adds one: each login holds at most 2 slots, configuration (`EXOMEM_SAVE_ABSORB_PER_LOGIN`). One login's excess saves answer busy at once, so a login that saves faster than the others never takes their slots.
- The absorb holds a tool worker, from the shared pool of 8 by default (`command_surface.py:178`, `runtime_resources.py:88`), for at most W plus the kept-write bound, plus the store's creation on the vault's first refused save. The process cap bounds how many hold one at once, so reads keep the rest of the pool. A refusal that is not busy holds its worker for up to 5 s while the intake is held (decision 14), and the cap does not count it: as many such refusals as the pool has workers, during one hold of the intake, can make reads wait that long. The intake's own holds are short, and the alternative loses the input. Past the cap a save answers busy and holds none.

**Stdio and the CLI.** They run no drainer, so they get no queue, no notice and no kept-row wait. With the switch on, W caps their absorb as it caps the serving process's: a keyed write there absorbs up to W, where today it absorbs up to 40 s, and then answers the busy refusal with its content kept. With the switch off, they keep today's absorb. The in-process caller that sets `absorb_unkeyed` is bound by W the same way. A Cloud cell runs the drainer and the same shape: a busy save there gets the busy refusal with its content kept, where it used to get a receipt to poll. Its notice and the person's settlement still wait for the gateway assertion (decision 19).

**Early receipts mode and heavy work keep their queue.** Early receipts mode (`EXOMEM_EARLY_WRITE_RECEIPTS`, off by default) queues every covered save before dispatch and answers the accepted reference, as `unify-durable-write-receipts` specifies. It is an opt-in mode outside this budget. The inline shape would remove its one purpose, an accepted reference before dispatch, and keeping it is the smaller change. Explicit heavy work keeps its queue the same way. The drainer and the intake queue remain only for open receipts, explicit heavy work and early receipts mode. With the switch on and early receipts mode on, early receipts mode decides.

**No late apply.** No covered interactive save applies after its call answered refused or busy. A busy answer means the store dropped the request, the claim is gone and no queued row exists, so no replay can run. The one answer that leaves a later apply possible is the one for a request that the store took: "Not confirmed yet", or its bare `MUTATION_ACKNOWLEDGEMENT_PENDING` refusal where no open receipt exists (decision 5). A call whose client left still ends by the same deadlines. A request that the store took finishes and its outcome is in the claim, as today.

**A call that finishes inside C answers from its own result**, as a direct call does: its surface, its envelope and its egress filter. Nothing is handed off or re-rendered. So a successful `add_record` carries the same ids as a direct call does.

### 5. Uncertain outcomes in the serving process

`MUTATION_ACKNOWLEDGEMENT_PENDING` and `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` become an open receipt bound to the idempotency origin, as `unify-durable-write-receipts` defines. The receipt's row carries `replay_key`, the identity of the original claim. The call's wait up to the ceiling C (decision 4) resolves the receipt: the call waits for the end of the request that the store took, and the seam writes the receipt only when C passes. A save that meets either code before C, such as a resend of a call whose claim still executes, waits the same way.

**One settler per open receipt.** Two paths could settle the receipt: the store request that still runs in this process, and the drainer. The drainer replays the receipt through the original identity (`writer_lease.py:6601-6603`). The retry path blocks a new execution only when the row is marked `commit_reached` (`existing_only`, `writer_lease.py:4212`, `writer_lease.py:7694`). So:

1. The seam writes the open receipt before it marks the store request abandoned. Then it checks, under the store's condition, whether the request finished. The request records the receipt's id.
2. While the receipt's request still runs in this process, the receipt holds the head of the queue and the drainer waits. The drainer applies rows strictly in arrival order and stops at a head that is not ready (`write_intake.py:1396-1405`).
3. A late commit of the request settles the receipt as applied.
4. A late uncommitted refusal settles nothing. Its claim is deleted, and the drainer's replay runs the save again under the same identity. That is safe, because nothing committed. A replay refusal ends `failed` with `committed: false` and its arguments, which an agent can redeem.
5. Every settlement is a conditional update on the row's state and generation, as the drainer's transitions already are (`write_intake.py:1666-1675`, `write_intake.py:1722-1730`). The first one wins, and a later one changes nothing.

Take the race in which the drainer claims the row just before the late commit settles it. The commit's update then misses. The drainer's replay finds the completed claim through the retry path and settles the row as applied from it. Either way the save writes once and settles once.

Step 2 has a cost that falls only on queued rows: heavy work and early-receipt rows behind the receipt wait with it. An interactive save queues nothing, so it never waits behind the receipt. It absorbs inline, and the store's request line serves it or drops it at W (decision 4).

Step 2 also keeps the replay able to run. Were the drainer to replay the receipt while the request runs, the replay would meet that request's own acknowledgement-pending refusal. That refusal marks the row `commit_reached` (`write_intake.py:1666-1673`), and from then on the replay only reads an existing outcome (`existing_only`). A receipt whose earlier claim runs in another process, such as the CLI, can still take that path. If that claim then refuses uncommitted, the receipt ends outcome unknown, for the owner (decision 12).

Past C, the reply reads "Not confirmed yet: Evermatter is still finishing <title> and will tell you the outcome on your next call." It carries the one reference. It promises the outcome, not a retry: the save runs again only when its first run is proven not to have committed. One call resolves it: `inspect_memory(operation="review.queued_write", arguments={"ref": ...})`.

### 6. A refusal after the caller stopped waiting

A keyed store-routed write runs its whole idempotent invocation inside the store request's work (`writer_lease.py:8238-8262`). A late uncommitted refusal therefore still reaches the claim's delete site (`writer_lease.py:4141-4156`).

The claim site writes a `kept` row only when the running store request is marked abandoned, which happens after `MUTATION_ACKNOWLEDGEMENT_PENDING` without a receipt (stdio, the CLI and a Cloud cell). It writes no row in these cases:

- an absorbed busy retry, which deletes the claim and runs the same call again;
- a save that the drainer owns, which is a queued row of heavy work or early receipts mode;
- a busy answer, whose claim is deleted and whose seam then writes the kept row (decision 4);
- an authority refusal;
- an intake replay;
- a request with an open receipt, which the drainer replays (decision 5);
- any refusal that the caller still waits for, which the seam writes.

An abandonment can race the delete site. The store request then runs a completion hook after it sets `done` (`collection_store/runtime.py:2575`, and `collection_store/runtime.py:2302` for acquisition requests). The hook writes the `kept` row from the arguments that the caller captured, through the same upsert, so a second write is a no-op. Covered unkeyed saves use only the hook, because they have no claim.

### 7. Checks before the save runs

Before a save runs, the service checks what it can from the `read_served` snapshot (`collection_store/runtime.py:1152`). Today's declared-value checks stay. The snapshot also checks:

- unknown fields;
- required fields;
- the binding of the named row and any version the call states (decision 10). A row that the snapshot does not hold refuses with `ITEM_NOT_FOUND`. A stated version that differs from the snapshot's refuses with `STALE_ITEM` and the current id, when no open save names the row. A version only moves forward, so a later commit cannot make a stale version current.

A check refuses only when a snapshot is available and no open save could change the answer. An open save is a queued row or an in-flight covered save of this process. An interactive save queues no row, so the seam keeps the in-flight saves in memory from entry until each answers: its declaration flag and the row that it names, with no store read. Two kinds of open save could change the answer:

- **A declaration change.** `may_change_declaration` (`write_intake.py:366-382`) decides it for a queued row. This change extends it to a Records save that declares new fields or a new collection, such as an `add_record` with `new_fields` or `new_collection`, and the seam applies it to an in-flight save at entry.
- **A save that names the row.** It could move the row's version, so a stated version refuses only when no open save in any scope names the row.

No open add can create the row that an edit names. An edit's versioned id comes from the reply of a committed write or from a query, so the row exists when the edit is sent, and a missing row refuses at once.

Otherwise the save runs, and the leaf runs the check inside the call with the content kept on a refusal. A Cloud cell runs the snapshot checks before the save runs only once its switch is on (decision 19). Today's declared-value checks stay on every cell, Cloud included. Every refusal here keeps its content (decision 2), and implementation adds no new check before kept rows exist.

### 8. Crash cover and the sweep

A keyed save already inserts its idempotency claim before it runs. The same transaction moves the claim from `reserved` to `executing` (`writer_lease.py:4245-4256`). The insert also stores:

- the arguments, up to 4 MiB, in the form of decision 11;
- the receipt vault root of the invocation, when it is an explicit receipt root (`writer_lease.py:6583`).

The terminal update clears both.

**When the sweep runs.** The serving process runs a sweep on its own 30 s timer, because the idle drainer waits up to 300 s. It also runs once at start. With no serving process, the next writer process runs one bounded sweep at start. The sweep reads before it writes and works in bounded batches. It reads only `executing` claims whose owner lock is provably free, and in a separate batch the `held` rows of decision 20. Liveness stays fail-closed, as in `_abandon_if_dead` (`writer_lease.py:4267-4420`).

**What it skips:**

- replay claims in the `intake` namespace (`writer_lease.py:5018-5025`), whose rows the drainer owns;
- claims that an open receipt names by its `replay_key`;
- claims that a `redeeming` row names (decision 11).

**Commit evidence.** `exact_commit_evidence` is a closure inside `LeaseManager.invoke` (`writer_lease.py:7176-7198`). Its body moves into one manager method that takes:

- the root;
- the key digest;
- the expected command digest;
- the attempt id;
- the commit token;
- the commit secret.

The invocation calls it with its bound values. The sweep rebuilds them from the claim:

- the root, from the stored receipt vault root;
- the key digest, as SHA-256 of the claim key (`writer_lease.py:6612`);
- the digest, attempt id and token, from the claim's columns;
- the secret, from `_unprotected_commit_secret` (`writer_lease.py:3829`).

A claim with no stored root has no evidence.

**Order.** For each claim, the sweep:

1. writes the intake row of decision 9 with the claim's arguments;
2. applies the transition that the retry path's `_abandon_if_dead` would apply, with the same evidence: `canonically_committed` when evidence verifies, else `completed` with the outcome-unknown payload;
3. clears the claim's arguments and any signed links in them.

A crash between the steps leaves a row that names the claim key under a unique index, so the next pass resumes at step 2. A later resend of the same key gets the retry path's own answer, as today.

### 9. The target check

Each covered operation declares its effect kind and its target fields as data (decision 1). The sweep, and the settlement of `MUTATION_OUTCOME_UNKNOWN`, compare the target with the intended values by kind:

| Kind | `applied` (inferred) | `failed`, `committed: false` | Otherwise |
|---|---|---|---|
| `create` | The target exists and holds exactly the sent values | The target is missing, read within the sweep window | outcome unknown |
| `update` | Every sent field holds exactly the sent value | Never | outcome unknown |
| `append` | The exact appended entry is present at the target | Never | outcome unknown |

An inferred `applied` keeps the arguments, because a match does not prove that this attempt wrote them. Only verified commit evidence clears them. An outcome-unknown row waits for the owner (decision 12).

**The sweep window bounds the create rule.** A create that applied and was then deleted or renamed also leaves its target missing. The create rule applies only when the sweep reads the target within the window W after the claim became `executing`. W is the mutation timeout (`EXOMEM_MUTATION_TIMEOUT`, 5 s by default, `writer_lease.py:2249`) plus two sweep intervals. A delete or rename would then have to happen within W of the create, by a writer that never saw the create's reply. A claim older than W stays outcome unknown, for example one found at start after a long stop. A negative age, from a clock step, counts as outside W.

### 10. Edit identity

An edit names its row by its versioned row id, which keeps today's strict guard: a changed row refuses with `STALE_ITEM` and its current id (`collection_refs.py:152-160`). No edit binds the current version of a row. A bare record key (a record id or a plan item's `plan_id`) is refused before anything queues, and add and edit replies carry the versioned row id. The change `make-agent-calls-hard-to-misuse` specifies both rules (Prerequisites): its typed model for `edit_record` and `edit_plan_item` refuses a `record` or `plan_item` that `memory_refs.normalize_id` accepts, and reads no page. This change builds on it and does not specify them. Custody keeps a save that the key refusal turns away, as it keeps every refusal of a covered save (decision 1).

**JSON object text.** `edit_record.record` and `edit_plan_item.plan_item` stay strict strings (`public_tools.py:1040-1042`, `public_tools.py:1086-1088`); this change does not widen the public tool surface. So an object at the wire is refused at once with `INVALID_ARGUMENT` and never queues. Today that refusal names no fix. It will name the accepted form, a versioned row id, and custody keeps the save (decision 1).

An edit can carry its row's identity as JSON text inside the `record` string, such as `{"record_id": "rec-1", "item_version": "v1"}`. No row has that text as its id, so today the leaf fails `ITEM_NOT_FOUND`. Today's intake stores the leaf form, where `edit_record` has filled `item_id` from `record`, so the binder reads the text in `item_id`, and the reading below serves the wire and leaf forms alike.

The row binder reads such text as an object, but only after the string named no row. Real ids are tried first, so the reading never takes a row from them, and it uses a JSON parser. The key names are data, not literals in the binder:

- The id key is the collection profile's `item_id_property` (`collection_profiles.py:29`): `record_id` for Records, `plan_id` for Planning. So `edit_plan_item` gets the same reading through its profile, with no Records-only branch.
- The version key is the collection store's `item_version` system column, the column that the binder already reads for every profile (`collection_refs.py:180-186`). Profiles name no version property, so the binder takes the name from that one constant.

Text with exactly the id key and the version key binds as the versioned row id that the two name (`page_ids.part_id`), under that id's strict guard. Text with the id key alone is read as that record id or `plan_id` and gets the reply that the bare key gets: the key refusal reads only the shape of a bare key, so it does not refuse the JSON text, and the binder or the snapshot check of decision 7 answers it. JSON text with any other key, or with no id key, is refused with `INVALID_ARGUMENT`, names the accepted form and is kept. The binder never guesses a row from a partial match.

Object text with a version therefore binds that version when the save runs instead of failing `ITEM_NOT_FOUND`, and a changed row refuses with `STALE_ITEM` and the current id. A record id string fails today with `ITEM_ID_IS_KEY` (`collection_refs.py:134-143`), in the leaf, after any wait. A natural key value names no row and fails with `ITEM_NOT_FOUND` the same way. The key refusal of `make-agent-calls-hard-to-misuse` moves the record id's refusal before the save runs. When the snapshot can prove an identity error, such as a natural key value that no row holds, the save fails before it runs and is kept (decision 7).

### 11. Redeem

Redeem is an operation of the review write command, so it renders as `manage_memory(operation="review.redeem_save", arguments={"ref": ..., "overrides": {...}})`. It adds no listed tool.

- It applies the scope check of a receipt read (`row_matches`, `write_intake_access.py:376`).
- Each row stores one argument form and records which. A row stores the wire form wherever a typed tool spells the call (`WireTool.spell`, `public_tools.py:96`). The typed tool layer puts the spelled wire arguments in the request context, where the claim insert and the seam read them. A row stores the leaf form only for calls that no typed tool spells: the CLI, REST and door operations. `retry_with` and the overrides use the row's names, so wire and leaf names never mix.
- The server merges the overrides, and a null removes a field (`records.py:5652`). It validates the merged call with the tool's own wire model and argument rules.
- A refusal names every failing field, not only the first. Today `_wire_refusal` reports only `errors()[0]` (`public_surface.py:404`).
- The merged call dispatches through `invoke_command` (`writer_lease.py:9629`) as the target command. It passes that command's own authorization, the Cloud read-only guard and the egress filter, as a direct call does. Redeem adds no path around them.

**The merged call never queues.** It runs as a keyed save with queueing switched off. A busy refusal returns the row to `kept` with that refusal, in the busy save's shape (decision 4). So a redeem cannot leave a queued copy behind that later writes a second time.

**An edit is redeemed only onto the version it was kept on.** The rule reads everything it needs from the operation entry's `guard` (decision 1), so no command has its own branch.

1. **Record.** A row of `update` effect records its target's resolved item key and the value of each declared guard when it is kept or fails, as its reading says: the value that the refused call sent or bound, else one read of the target by its target key. An `as_sent` value is the stored one; a `checked` value is the predecessor's content hash. An `accept-relation` row records the bound `ref` and `path` with the fingerprint and the page hash, the values that the redeem writes (decision 1). When the refusal came after the leaf's own binding, those are the bound values. When it came before, as a wire or translate refusal of `decide_review_item` does, the seam binds the review item id once through the review queues (`review_ids.bind`) before the reply. It does not record them after the reply, because a page change in between would become the version the row is held to. The gate measures that bind (gate step 2).
2. **Resolve.** The redeem resolves the merged call's target through the binder, as the leaf would: a versioned id, its JSON text, a leaf call's item key or a page reference. It compares the resolved row with the recorded one, never the field text. Overrides that name the same row in another form, such as the JSON text of its id and recorded version instead of its versioned id, are the same item.
3. **Same item.** The redeem always uses the recorded guard values. Except for a call that named its row by a key alone (below), it writes each into its declared path, and removes that path's replacement set, in the leaf call that it dispatches, after the wire model has validated the merged call and the typed tool has translated it. The leaf's own guard runs inside the commit, with no gap between the check and the write. A different guard value means a different stated version for the same resolved row: a versioned id, an `as_sent` guard or a content hash in the overrides that differs from the recorded value. Such overrides are refused with the reply below and write nothing: a guard says which version the save was meant for, and that is the version it was kept on. Overrides that name the same row another way, by the JSON text or an id of the recorded version, keep the recorded guard. Overrides that name another row are a new edit (step 4). This covers coarse guards too. A kept `bulk_upsert` holds its `expected_container_hash`; when any row of that collection changed since, the redeem refuses, and a new save to that collection supersedes the row.
4. **Another item.** When the resolved row differs, the redeem is a new edit of that row, under the version or guards that the overrides state, as a direct call would run. The kept row stays.

**A key is never turned into a version.** A kept call that named its row by a key alone, with no versioned id and no guard, stated no version. Its row records the version that the keep-time read found, only to check the overrides. The redeem writes no version into that call, so a call with no `record` or `plan_item` override meets the key refusal again, and the row returns to `kept`.

So no reply hands out that call as it stands. In `kept.redeem`, the `unsettled_writes` entry and the queued-write read of such a row, the `record` or `plan_item` override is a slot for the agent to fill with the row's current `id`. The agent takes the `id` from the add or edit reply, where the key refusal of `make-agent-calls-hard-to-misuse` points, or from a `query_records` row. Where the keep recorded the row's version, the redeem then commits only if the row is unchanged since it was kept: an id at the recorded version commits on it. The current id of a row that changed is another version, a different guard value, so the redeem writes nothing and shows the current values (below).

When the target changed after the row was kept, the guard refuses and the redeem writes nothing. Its reply reads "Not saved: <title> changed after this save was kept. Its current values are below; send a new edit with the values you still want." The redeem replaces the leaf's own stale refusal with this reply, so it never carries the leaf's remedy of retrying with the current id: a retry of the redeem with that id would be refused as a different guard value. It shows the current values of the fields that the row sets. Rows are owner-only, but an owner login can still be limited to some fields (`row_binding.py:72-84`), so owner scope does not make the read moot. The values pass the target's read decision, the read that `query_records`, `query_plan_items` or `read_page` runs for this caller, and then the caller's egress filter. A field that either withholds is named as withheld, with no value. The row stays as it was. Where the keep recorded the row's target and no later save superseded the row yet, the reply adds "A new edit that makes the same change replaces it.", and that edit supersedes the row (decision 15). For a page edit that names its place by an old text or a heading, it also says "If you corrected the old text or heading, dismiss this one.", because the corrected edit counts as another edit. Where the Cloud switch is off, that sentence ends with "this one stays listed." instead. No new edit supersedes any other kept row, so its reply leaves the sentence out. So redeeming an old edit whose keep recorded its version cannot revert newer values.

**A refused row id decides the offer.** An edit can state a versioned id and still not say which row it means. Two refusals tell which way can work, and each reply about the row gives only that way:

- `ITEM_NOT_FOUND`: the id names no row of the collection. The refusal says nothing against the values, so the redeem leaves the same slot to fill as for a key alone. The row that the filled id names is the one that the save meant, so its redeem lands and closes the kept row, held to the version that the id states. A new edit of that row does not close it, because the kept call names no row to compare.
- `STALE_ITEM`: the row exists and another save changed it since. The recorded guard refuses every redeem, and an override of the version would hide the other save. So the reply gives no redeem and says to read the row and to send a new edit, which supersedes the kept row when it makes the whole change (decision 15).

The kept row records which way applies, and a repeated edit takes the way of its last refusal. A row that an earlier release kept has no such record and still shows the plain redeem, which writes nothing and says that the row changed.

**A row whose keep read no version.** When the read at keep time failed, a kept collection-row edit (a Records `update` or `retract`, or a Planning `update` or `triage`, as `edit_record`, `edit_plan_item` and their leaf forms send them) has no recorded guard value, and may have no recorded target. Its redeem reads the kept call's target key at redeem time. A key is stable; only a version read after the reply could hold the redeem to a version that the save never meant. Where that read fails too, the redeem cannot tell the kept row from another one, so it writes nothing and gives the unverified reply. Overrides that name another row run as a new edit of it (step 4). Where the kept call named no row, that read finds the collection and no row, so the redeem takes the row that the merged call names, such as the filled id, and the edit lands on it. The redeem then holds the edit to the version that a call states itself: the versioned id or guards of the kept call, else those of the merged call, such as the row id that the agent filled into the slot. A superseded row takes no version from the merged call: a later save is known to have written its target, and no recorded version shows which values came after the keep. Its redeem writes nothing and gives the unverified reply below. The leaf's own guard checks that version inside the commit, so a stale one is refused there with the reply above and writes nothing. A redeem whose kept and merged calls state no version writes nothing: a key alone meets the key refusal, and a call that the leaf would take unguarded gets the reply "Evermatter could not verify the version or target of this kept save." with the current values. So the offered fill lands and the row closes as `applied`, also for a row kept before this rule.

This rule is weaker than a recorded version in one place. A filled id states the version that the agent read when it filled the slot, not the one that the save was kept on. So when another save changed the row between the keep and the redeem, a fill with the current id writes over those newer values, as a new edit with that id would. No recorded version exists to show that change. A save marks a kept row superseded only when it is a covered save that commits to the same target in the same caller scope (decision 15). So the weakness covers every other change between the keep and the redeem: a save from another connector or sign-in, a native file edit, a write that keeps no input, a plan edit of the same login that makes only part of the kept change, and any change to a row kept with no target. How often the keep misses the version is not measured, so how often this applies is unknown. The slot asks for the row's current id, which the agent reads with the row's current values. A superseded row gets the unverified reply instead (Known gaps).

Every other row with no recorded guard value keeps the earlier rule: the redeem reads the target once on the refusal path, and while the target exists it refuses with the same reply and current values, and writes nothing (Known gaps). The gate measures those reads (gate step 8).

**Once only.** One conditional update moves the row from `kept` or `failed` to `redeeming`. It records:

- the redeem key: the reference, a digest of the canonical overrides, and the count of this row's redeems that landed without a reply for their files (below);
- the redeem's owner attempt, whose lock the redeeming process holds;
- the phase `before_claim`.

The merged call runs under an identity derived from the redeem key, so it has its own claim. Once that claim is inserted, the row's phase becomes `claimed`.

| Case | Answer |
|---|---|
| The same redeem sent twice | The first outcome, except after a redeem of files that landed and lost its reply, where the save can answer from an earlier copy: the next one runs under a new key |
| Another redeem of that row while one runs | A retryable busy refusal |
| Success | The row closes as `applied` and clears its arguments, unless the vault lacks a part of its input or cannot say so (decision 15) |
| Refusal | The row returns to `kept` with the new refusal |

The redeem's own exit writes onto its row, never a second row.

**A redeem of files that lost its reply.** Its commit is proven, but an earlier copy may have answered for a file, and then nothing says whether that copy's page holds each text and field. So the row stays, and the count in the key goes up by one. The next redeem, also with the same overrides, runs under the new key, finds the files stored, and names what is missing or closes the row. Under the old key it would read the claim that holds no reply.

- A correction and an owner-only Source without an adoption key or import ID never answer from an earlier copy. The proven commit of a redeem that sent every file closes their row, and the key stays.
- A redeem that did not send every file that the row keeps leaves the row open whatever its save is. The reply says to redeem again with the whole file list. For a save that never answers from an earlier copy that would store the landed files again, so there the reply says to check which files are saved, to redeem with `files` that name only the missing ones, and then to dismiss the kept save, or to leave it where no dismissal is possible yet. Where it sent no file at all, such as a text in place of the file, it left nothing out, so its key stays and the same redeem does not save the text again. After a process death the sweep cannot see that, so the key of a save that can answer from an earlier copy is new, and the same redeem finds the text stored.

**A redeem whose process dies** leaves its row `redeeming`. Once the owner lock is provably free, the sweep reads the redeem's claim:

1. Phase `before_claim` and no claim: the claim was never inserted, and the row returns to `kept`.
2. A terminal claim: the row takes its outcome, as a live redeem would.
3. An `executing` claim: decisions 8 and 9 apply. Commit evidence without a reply counts as a lost reply (above). A row of a correction or of an owner-only Source without an adoption key or import ID then closes only where the redeem had no overrides, because the sweep cannot see which files an override left out.
4. Phase `claimed` and no claim: the claim was pruned after its retention, so its outcome is unknown, and the row waits for the owner. It never returns to `kept`.

Claim pruning (`writer_lease.py:4426-4488`) deletes only terminal claims after `_EXPLICIT_RETRY_TTL_SECONDS`, 24 h (`writer_lease.py:147`), so case 4 needs the sweep to miss a full day.

**Against a closed row.**

- An `applied` row: its own redeem key replays its first outcome. Any other redeem answers that the save is already applied, names the outcome's reference and writes nothing (`mutated: false`).
- A dismissed row no longer exists. Its reference answers "not found", the same answer as a reference that never existed.
- A superseded row stays redeemable, because the later save need not have carried its content. A superseded edit whose keep recorded its version meets the version guard above, so its redeem shows the current values instead of writing. A superseded collection-row edit whose keep recorded no version, and whose kept call states none, gets the unverified reply with the current values.

This interface follows the pick-by-problem row "Tool arguments are malformed or required fields are absent" of the engineering primary-source roster. Its sources are the providers' function-calling guides ([OpenAI function calling](https://platform.openai.com/docs/guides/function-calling), [Anthropic tool use](https://docs.anthropic.com/en/docs/build-with-claude/tool-use)) and [Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents). They ask for strict schemas, an error that names every field to change, and one obvious operation instead of a sequence of steps. Redeem takes the reference and the corrections only, so the agent never re-sends content that it may have lost.

### 12. The owner settles or dismisses a row

An agent cannot redeem an outcome-unknown row. Take an append or update that cannot be safely repeated. Neither the receipt nor the target's state tells "not applied" from "applied, then changed again". A wrong automatic call duplicates a write, and a flag that an agent could set would let an agent cause that duplicate. Dismissal deletes content, so it gets the same confirmation.

1. **The agent prepares.** `decide_review_item` takes the row's reference, the decision `settle` with an outcome (`landed` or `not_landed`) or the decision `dismiss`, and `why`. The call records a prepared decision on the row and changes nothing else. Its reply gives a sentence for the person and a confirmation link. The link is single-use, bound to the row id, the row version and the decision, and expires after 24 hours. A new prepare issues a new link.
2. **The person completes it** on a surface that the agent's credential does not reach. No MCP tool, REST command or bearer credential completes a decision.
   - A personal service serves the confirmation page. The page requires a fresh browser sign-in: the upstream sign-in and consent binding cookie that a new connector grant needs (`session_oauth.py:463-471`). The completing request is a form post bound to that browser transaction. The route refuses MCP tokens and REST keys.
   - A Cloud cell has no browser sign-in of its own. Once the gateway confirmation assertion exists, the person confirms in Cloud Home under the Cloud sign-in. The cell accepts the decision only with a gateway-set confirmation assertion for that row, version and decision. The gateway never forwards a caller's copy. The grant identity `x-exomem-app-id` grants no authority (`cloud_cell.py:45`) and stays that way.
   - A local install also has the CLI: `evermatter intake settle <ref> --landed` or `--not-landed`, and today's `evermatter intake dismiss <ref>` (`write_intake.py:3792-3837`).

**Cloud dependency.** The gateway confirmation assertion does not exist yet, and no owner has taken it on. Until it exists, preparing, settling and dismissing are off on Cloud cells (decision 19).

The page shows the row's title, the command, the stored arguments, the agent's `why` and the target's current state, read when the page renders. For a row written without arguments at a full cap (decision 14), the page says "input not kept" in place of the stored arguments. It escapes every agent-written and stored value as text. A settlement keeps the row's custody mark (decision 14). The outcomes are:

- `landed`: the row closes as applied and clears its arguments;
- `not_landed`: the row becomes `failed` with `committed: false`, which the agent can redeem. For a row written without arguments, there is nothing to redeem. The row carries the target key that was computed before its arguments were dropped (decision 15), so a resend that lands supersedes it. The row says "Input not kept. Send the save again once; this entry closes when it lands." A row with no target key says "Input not kept. Send the save again once; this entry stays until the owner removes it." `review.redeem_save` on such a row writes nothing and says the same, and the unsettled block gives that sentence instead of naming `review.redeem_save`;
- `dismiss`: the row is deleted, and its pinned files are released.

### 13. Files

**Staged bytes are kept.** When a covered save fails after it staged a fetched or held file, the file becomes a pinned hold instead of being unlinked or expiring (`client_artifacts.py:450-470`, `held_uploads.py:51`). Pinned holds live in their own private store, so they are outside:

- the session's hold quota: 16 holds (`held_uploads.py:60`) and the byte bound;
- the session binding;
- the hold sweep.

Each pinned hold is bound to the row's scope and counts against the byte caps of decision 14. The stored arguments replace the file's original reference with a `pinned:<id>` handle. A redeem resolves that handle after the row's scope check, so it needs no session binding. A redeem or a dismissal releases the hold. The upload's status record says that the file is kept with the save's reference and has no hold expiry of its own.

**Links.** A signed download link whose bytes were never staged stays in the row only until the grace ends, then is dropped. Reading each provider's expiry would put a provider list in code. After the drop, a redeem asks for the file again. Open receipts keep their links, because their settlement matches the argument digest.

**A busy capture that stored some files** answers `committed: null`. Its row records each file's state:

- a stored file, with its stored reference;
- an unstored file, with its pinned handle.

A held upload is spent when it is claimed (`held_uploads.py:467`), so a resend of a stored file's handle answers `HELD_UPLOAD_UNAVAILABLE` (`held_uploads.py:136-138`). A redeem therefore sends only the unstored files. The reply leads with "Partly saved: N of M files are saved. The other files are kept: Evermatter holds a copy so the save can be recovered, and does not retry it on its own." The reference is in `kept`. It does not lead with "Not saved:".

### 14. Caps, retention and failing open

**Scopes.** A caller scope is a client binding plus a login family (`recorded_scope`, `write_intake_access.py:149-162`). A replaced connector gets a new client binding, so its saves land in a new scope. The old scope's rows are then stranded: no redeem passes their scope check, no later save supersedes them, and the new scope's notice does not count them. Only the owner's dismissal removes them; on a Cloud cell, that waits for the switch (Retention below).

**Caps.** Two caps bound kept rows. Both are configuration, separate from the open-save caps, so a cap never blocks queueing:

| Cap | Rows | Bytes | Configuration |
|---|---|---|---|
| Per scope | 64 | 64 MiB | `EXOMEM_KEPT_WRITE_MAX_ROWS`, `EXOMEM_KEPT_WRITE_MAX_BYTES` |
| Per cell, all scopes together | 256 | 256 MiB | `EXOMEM_KEPT_WRITE_CELL_MAX_ROWS`, `EXOMEM_KEPT_WRITE_CELL_MAX_BYTES` |

A cell is one serving runtime with its intake store; a personal install is one cell. The cell total reuses the numbers of the intake's admission caps, 256 open saves and 256 MiB of retained envelopes (`EXOMEM_WRITE_INTAKE_MAX_OPEN`, `EXOMEM_WRITE_INTAKE_MAX_BYTES`). The scope cap is a quarter of the cell total, so at least four scopes can fill their caps. 64 MiB holds 16 saves at the 4 MiB argument limit (`write_intake.py:102`).

The byte caps count stored arguments plus pinned file bytes. A superseded row leaves the row caps at once, so a later save can take its place, but its bytes count until the owner dismisses it. At any cap the reply says "input not kept" and names the cap, and the service counts the event.

**What the caps count.** The caps count every row that this change writes with arguments, and each such row carries a kept-custody mark:

- `kept` and `redeeming` rows, and superseded rows by their bytes;
- crash rows that the sweep writes from claim arguments (decision 8);
- outcome-unknown rows written for `MUTATION_OUTCOME_UNKNOWN` (decision 2);
- the `failed` rows that a `not_landed` settlement leaves (decision 12). A settlement keeps the row's custody mark, so such a row counts as its outcome-unknown row did, and one written without arguments stays unmarked and uncounted.

A crash row or an outcome-unknown row that meets a full cap is still written, because it records an outcome that the owner must see. It is written without its arguments, says "input not kept", and the service counts the event. Its target key is computed from the arguments in memory before they are dropped (decision 15). Queued saves that fail in the drainer keep their arguments as today, without the mark and outside the caps (Known gaps).

**The real disk bound.** The admission caps apply only in early receipts mode: `_AdmissionLimits.configured` returns no limits unless `EXOMEM_EARLY_WRITE_RECEIPTS=1` (`write_intake.py:162-174`). Outside that mode the intake's open rows, applied rows and queued saves that failed in the drainer have no row or byte cap; each save is limited to 4 MiB of arguments, and applied rows are pruned after seven days (`write_intake.py:103`). So this change adds a bounded amount to a store that is not otherwise bounded: at most the cell byte cap, 256 MiB by default, over every row that it writes with arguments. Rows with the kept-custody mark charge nothing to the admission totals: the capacity triggers change so (`write_intake_capacity.py:63-65`, `write_intake_capacity.py:83-104`), and a version on the totals row makes an upgrade recount them. The replaced update trigger lists the kept-custody mark, the superseded mark and the pinned file bytes, because SQLite runs an `AFTER UPDATE OF` trigger only when a listed column is set (`write_intake_capacity.py:94`); a mark that changes in place moves the row's charge at once. So in early receipts mode a kept cap and the admission caps never block each other. The kept totals have their own triggers, version and recount, installed at intake open in every mode: the admission enrolment returns at once outside early receipts mode (`write_intake.py:1212-1213`), so the kept caps cannot depend on it. Kept charges apply to every row at once and do not wait on the enrolment cursor. A changed kept formula rewrites the kept totals from one aggregate over the marked rows, which the kept caps bound. Bounding the other rows outside early receipts mode is outside this change (Known gaps).

**A full store is visible.** A cap that fills on a personal install must not stop keeping in silence. While a scope or its cell is at a cap, the owner's notice adds one line, "Kept saves are full; review them to keep new ones." The line also shows when no save is failed or unconfirmed, for example when superseded rows fill the byte cap. The reply that keeps nothing because of a cap names the owner review and `evermatter intake list`. A Cloud cell whose switch is off shows no notice (decision 19); its cap reply names no local command, and its rows stay until a redeem, a supersede or, once the switch is on, the owner's dismissal closes them.

**Retention (operator decision, 2026-11-30).** Kept content stays until it is applied, superseded or dismissed, on personal installs and Cloud cells alike. Nothing is deleted by age.

- A personal install keeps kept content until the owner dismisses it, on the confirmation page or with the CLI.
- A Cloud cell keeps it the same way, within both caps. Until its switch is on, the owner cannot dismiss there (decision 19), so only a redeem or a supersede closes a Cloud row. Today's failed queued saves on a Cloud cell keep their arguments as they do now, outside the caps (Known gaps).

The cost on Cloud: until the switch is on, a stranded scope's rows never close. They hold their share of the cell total for good. Once such rows fill the cell total, the cell keeps nothing new for any scope, and every later refusal there loses its input, with a reply that says "input not kept" and names the cap. Turning the switch on lets the owner dismiss them.

**Failing open.** The kept write fails open within a bound. Today the intake's store wait is up to `_STORE_TIMEOUT_SECONDS`, 5 s (`write_intake.py:138`). The kept write uses its own bound of 200 ms, which fits the write budget. A busy answer is one of the codes `MUTATION_BUSY`, `MUTATION_WARMING` and `COLLECTION_STORE_BUSY` (`save_answer.is_busy_code`). Any other refusal that a caller waits for has a bound of 5 s instead, because a late answer costs less than the input; a busy answer, an abandoned request and a sweep keep the 200 ms. The 5 s cover the wait and the work, and the work copies the refused save's files inside the intake's transaction. A slow copy can thus make another caller's busy answer miss its 200 ms; that caller sends the same save again. On a miss a `held` row in the claim store takes the input, except a partly saved capture's (decision 20). Only when that fails too does the reply say `kept: unavailable`, and the service counts that miss and alerts. A vault's first refused save first creates the intake store before that bound starts (`_create_store`): creating the store commits twice with a full flush, which on a slow disk takes the whole 200 ms. The creation's work may take up to the store timeout, but it waits for another process's lock no longer than the 200 ms, so a peer that holds the new store does not stretch the busy answer. This happens once per vault, once creation succeeds: a failed creation is tried again by the vault's next refused save. Where `keep()` runs on the store's own request thread, at the claim site and in the completion hook, the creation also delays that thread's next request. Every time bound below (W, the ceiling C and the tool-worker hold) excludes this one creation and the 5 s of a refusal, and the measurement gate starts from a vault whose intake store exists.

### 15. Settle by resend, supersede by target

**An identical resend settles its row.** A successful covered save first looks up a `kept` row of its own scope with the same command and argument digest, the key of decision 3, with one point lookup on that index. A match closes as applied and clears its arguments, because the row held exactly the content that this save wrote. It stays where "A kept save closes only with its whole input" keeps it (below, "A kept file, by its bytes"). This covers the agent that resends a busy save as the retry says. The target lookup below covers a save that carries other content to the same target.

**A landing that missed its row closes it later.** The settlement has the bound of a kept write, and it ends with the process. A landing that ran past the bound left its row open for good: each later reply named a failed save that is saved, and a redeem wrote it a second time. So the row records the claim that the same call takes when it is sent again (`resend_claim`: the claim's digest and key). The sweep of decision 9 reads the claims of the open rows and closes each row whose call landed whole after its last refusal. Two claim states prove that: a completed claim with a whole write, and `committed_uncertain`, which is recorded only for a proven whole commit whose reply was lost. Saves of files are the exception: where the claim holds no reply, an earlier copy may have answered without a text or a field, so the row stays. A correction and an owner-only Source without an adoption key or import ID never answer from an earlier copy, so for them both states close a row that holds no file. A sweep that cannot read the claims in time goes on with its other steps.

A redeem reads the same claim in the transaction that takes the row, also of a superseded row, and writes only when nothing speaks against it:

- The claim proves a whole landing: the row closes, and nothing is written. A correction that came with the redeem is not saved, and the reply says so.
- The claim proves a landing of files but holds no reply for them, and an earlier copy can have answered: the redeem sends, finds the files stored, and names what is missing or closes the row.
- The claim is still open, or cannot be read: a busy refusal for a retry.
- The claim cannot rule out a landing, or shows a partial one: a refusal, and the row stays open with its input. The reply says "This redeem wrote nothing." and gives one read of the target. Where that does not show the save, the step is the same call again, unchanged, which lands once and closes an open row. After a partial landing the same call would write its landed parts again, so there the step is a new save of what is missing.
- The row records no claim, or the claim is gone: the redeem sends, and a save that landed unseen may be written a second time.

No column keeps the time of a refusal once a later save superseded the row, so the time of that save stands in for it: a landing before it does not count.

The claim lasts for its retry window, 600 s for an MCP call, and the sweep runs every 30 s, so a missed settlement gets many tries. A row stays open where this proof is missing: a call that takes no claim, or a serving process that is down for the whole window. A row that holds files is left out of this check, in the sweep and in the redeem. The claim names a file by its link and the row names it by its bytes, and one link can serve other bytes later, so closing the row could remove the only copy. Such a row closes by its own settlement, a redeem or a dismissal, and a redeem after a missed settlement sends its files again. Where the duplicate index finds the same bytes, it writes no second copy and closes the row. Where another file holds the name, or the index cannot answer, an Evidence redeem stores nothing and answers an unknown outcome. The row then becomes `failed`, keeps its files and waits for the owner's settlement (decision 12). A resend with a newly signed link has another claim digest, so a missed settlement of it stays open too. A supersession by target that ran past the bound is not repeated either: its row stays open with the wording below.

A successful covered save computes its target key:

- for Records, from the result's `collection_id` and `item_key` (`records.py:847-849`);
- for other operations, from the declared target fields.

It then runs one point lookup on the intake's target index (target collection, target item key, state, scope). It writes to the intake only on a match. A short-lived process first stats the intake store and makes no lookup when it does not exist. A kept or queued row's target key is computed from its arguments when the row is written: the item key, or the natural key that the collection's schema derives. A crash or outcome-unknown row written without its arguments at a full cap gets its key the same way, from the arguments in memory before they are dropped. The lookup also matches a row without arguments that a `not_landed` settlement left (decision 12), so a resend that lands closes it. When neither can be derived, the row keeps only its target collection. No save supersedes it, so only a redeem or a dismissal closes it.

**The change, not only the target.** For most rows a shared target proves nothing about the refused content, because the target takes many saves: a page, a row of a collection, a plan item, an observation, a collection as a whole. Such a row is superseded only when the later save also makes its whole change. In doubt it stays open, because a row that leaves the notice wrongly is a lost save, and one that stays needs only a redeem or a dismissal.

The target alone decides only where the custody of the operation declares that a later save stands for the earlier one (`replaces_earlier`): the target takes one such save, or each save replaces the one before it. These are a new page, Source, collection or entity under its title or path, a correction of a Source, a page that replaces another one, an accepted relation, and an episode, whose later revision retires the earlier one. Both saves must be of such a kind and name the same target arguments, so an edit of a page does not close a refused page of the same title. An operation that declares nothing needs the whole change. The rule reads the operation, so a public tool and its grouped command behave alike.

An add with `new_collection` that was refused before its collection existed has as its target the title and the values of the natural key that it declares, because no collection id exists yet. An add with another natural-key value does not supersede it. With no such key it has no target.

The comparison is between two saves of one command, because the same text saved as a page and as a Source are two things. It reads the two calls and no page:

- A row save, which is an add or an edit of a collection row or a plan item, makes the kept change when it sets every field that the kept save sets, removes every field that the kept save removes, and gives what else the kept save gives: a body, `effective_at`, `corrects`, and each field in `references`. A corrected value counts: a field that the later save sets to another value is set, because a refused value is the usual reason of a second save. A field that it removes is not set. A kept call whose changes are no object of fields proves nothing.
- A measured value also counts as set when its number lands in a new field whose name continues the old one, and the added part of that name, or the landed value's own unit, names the refused unit. So `price: {value: 900, unit: GBP}` becomes `price_gbp: 900`: this is how an agent answers a refused unit. `price_usd: 900` and `price_limit: 900` are other facts and keep the row open. So does a unit that no field name can spell, such as a sign.
- An add of an observation makes the kept change when it has the same text and the same values beside it, such as its tags, dates, context and links. Another date is another event, so a value may differ only where the refusal was about that field. The row records the code of its refusal and no field, but some codes name one, as `INVALID_SEMANTIC_AS_OF` names `as_of`. The list stands beside these codes (`observe_memory.refused_arguments`). A field that was refused must still be set: a fact that was refused for a link and lands without it stays open. For a code that names no field, such as a busy vault or an argument that the tool could not read, only the same values count.
- The category and the kind of an observation are its label. Where the refusal was about either of them, the add may land with another label or without the kind. Otherwise the same text in another category is a second statement.
- A `supersede` of the same statement with the same text makes the kept change with another `kind` or `category`, or with none: a statement has one text, and the refused label is what the second call corrects. Its other values follow the rule of an add. A text that was corrected, or that landed as a part of an `edit_note`, keeps the row open: nobody can tell from the two calls that it is the same fact.
- An edit, a removal, a move, an embed or an assessment of an observation makes the kept change when it is the same operation with the same values, with the same exception for a refused field.
- A retraction, a batch of rows, a revised manifest and a rebaseline make the kept change only as the same operation with the same content. A corrected batch or manifest therefore keeps its refused one listed until a dismissal: the two calls do not show which rows or lines were corrected and which were lost.
- A page edit makes the kept change when it has the same old text or heading, new text, position and reach (one place or every place), alone or as the last of its parts. An earlier part does not count, because a later part of the same save can take the text out again. A named field of the page counts as a field of a row does, so only the value of a set field may differ. An edit whose old text or heading was corrected is another edit, because only the page can tell a correction from an edit of another place. While the page is unchanged, a redeem with that override closes the row. Once the corrected edit has landed as a save of its own, the page has changed and that redeem is refused, so only a dismissal closes the row, and on a Cloud cell that waits for the switch (Known gaps).
- A saved file makes the kept change only with the same bytes and the same arguments beside those that account for the save, such as `why`.

**A kept file, by its bytes.** The row holds the only copy of a file that was not saved. So a row that holds files is superseded only by a save of the same bytes, which stored them or wrote nothing because the vault held every file it sent already. This holds for every tool: another file under the same title says nothing about the first. A save that also carries the row's other arguments is the same save in a new upload, in any order of its files: the row closes as applied and its files go. That holds only while its reply reports nothing as not recorded. An earlier page keeps its own text and fields, so a save of a file or a text that is there already can leave out a transcription, a caption, a reason or a title, and the row holds the only copy of it. Such a row stays with its input and its files, after a redeem and after the same save sent again, and the reply names what was not saved and says to put it in a note that cites that page. Where the same save also stored another file, its redeem ends as `SAVE_INCOMPLETE`, which keeps the input too. A page that holds the same text or value already has recorded it, so the row closes. The name of a file does not count: the bytes identify it. For a save that can answer from an earlier copy, an answer that cannot name what was left out keeps the row too: a lost reply, the shortened outcome of a queued save, or an answer that gives only its receipt. A correction and an owner-only Source without an adoption key or import ID never do, so their proven commit closes the row after a redeem that sent every file, or after a resend where the row holds no file. A file counts as the same only by its bytes, never by its link, its id or its name, because one link can serve other bytes and a new upload of the same file has another id. A row whose file was never fetched holds no bytes and keeps the rule of its tool.

A page answers to its title, its path and an id of each of its versions, so a page edit and an add to a page are also found by the page's path. The keep resolves the page within its own bound and records it in `resolved_target`. Where it could not, because the bound ran out or the login may not read the whole page, only a save that names the page in the same words finds the row, and the row stays open after any other. A redeem of an add does not read that column.

A match supersedes the row; it does not apply it. Where the target alone decides, a later save need not carry the refused content: a refused page under a title can be followed by a page of that title with another text. The superseded row keeps its arguments, leaves `unsettled_writes` and the notice, and stays in owner review as "a later save wrote the same target". A lookup that misses a row, for example because the row commits during the lookup, leaves the row open. Its entry then reads: "Not saved earlier: <title>. A later save may already hold it; check before you redeem."

### 16. Exact scalar coercion

Coercion runs inside the shared collector `_collect_schema_issues` (`records.py:4812`), behind a flag that only append and update set, Planning triage included. It applies only to the fields that the call writes. `supplied_value_refusal` (`records.py:4777-4790`) passes the same flag. Revalidation of stored values passes no flag (`records.py:2995`, `records.py:3190`, and `collection_store/writer.py:2482` under revise).

A value is coerced only when three conditions hold:

1. The declared field type names the target type.
2. The supplied JSON type differs from it.
3. Converting the result back gives exactly the supplied value.

The allowed conversions are:

- an integer that is not a boolean, to a string;
- canonical integer text, to an integer;
- an integral float up to 2^53, to an integer;
- JSON-number text, to a number;
- a scalar, to a one-item array.

Enum values are never case-folded, and every other mismatch stays refused. The reply reports `coerced: [{field, supplied, stored}]`. This follows the roster row of decision 11: the providers' guides expect that a model sometimes sends a mistyped argument, and an exact repair costs the agent no round trip.

### 17. The reply and the notice

Each reply leads with a sentence that the agent can repeat to the person as it stands. Codes, request ids and the row's internal state go in the diagnostics part. This follows AGENTS.md, "Make correct agent behaviour the default".

| Case | Lead |
|---|---|
| Kept | "Not saved: <reason>. Your input is kept: Evermatter holds a copy so the save can be recovered, and does not retry it on its own." The reply carries `kept: {ref, redeem}`, where `redeem` is the complete call, except that an edit kept by a key alone leaves its `record` or `plan_item` override as a slot to fill (decision 11) |
| Partly saved | "Partly saved: N of M files are saved. The other files are kept: Evermatter holds a copy so the save can be recovered, and does not retry it on its own." The reply carries `kept` as for Kept |
| Not kept at a cap | "Not saved: <reason>. Your input was not kept, because <the cap>. Send the save again with the correction." On a personal install it adds "Kept saves are full: the owner can review them, or run `evermatter intake list` on the vault's host." |
| Held | "Not saved: <reason>. Evermatter received your input and holds it, but has not placed it." The reply carries `kept` with the reference. With files it adds "The files are not held; send them again." (decision 20) |
| Keeping failed | "Not saved: <reason>. Evermatter could not keep your input this time. Send the save again with the correction." The reply carries `kept: unavailable` |
| Busy | `error.message` "Not saved: Evermatter is busy. Your input is kept." The refusal seam appends "Try again in about N seconds." and sets `error.retry` to the same tool with `after_s` and no arguments. The kept reference is in diagnostics (decision 4) |
| Busy, not kept at a cap | "Not saved: Evermatter is busy. Your input was not kept, because <the cap>." with the same retry, which the agent sends again with the same arguments |
| Busy, keeping failed | "Not saved: Evermatter is busy. Your input was not kept." with the same retry, and `kept: unavailable` in diagnostics. The agent sends the save again with the same arguments |
| Uncertain past the ceiling | "Not confirmed yet: Evermatter is still finishing <title> and will tell you the outcome on your next call." |
| Outcome unknown | "Not confirmed: Evermatter cannot tell whether <title> was saved. Check whether it is there, then ask the person to settle it with the link below." |
| Outcome unknown, on a Cloud cell whose switch is off | "Not confirmed: Evermatter cannot tell whether <title> was saved. Check once whether it is there and tell the person. Nothing more is needed from you; it stays listed as not confirmed." |

None of these replies says saved or queued.

**The notice.** Every owner reply from the serving process, reads included, carries `save_notice` while the caller has unresolved saves or a full kept cap. It counts two groups:

- failed saves: failed rows whose outcome is known, and `kept` rows past their grace;
- saves not confirmed: outcome-unknown rows.

Applied, superseded and dismissed rows are not counted. The line names a group only when its count is not zero:

- "1 save failed; see review."
- "N saves failed; see review."
- "1 save not confirmed; see review." or "N saves not confirmed; see review."
- Both groups: "N saves failed, 1 save not confirmed; see review."

While the caller's scope or its cell is at a kept cap (decision 14), the notice adds a second line, "Kept saves are full; review them to keep new ones." It carries that line alone when neither group has a count.

Rows that existed before this change count the same way, so they show until the owner dismisses them.

The notice's count line and the full-cap line carry no title, reference, argument or time. So a read needs no login check and no disclosure check to carry them. The lines that name failed saves are the `name-every-failed-save` change's, and only a login that passes the connector-boundary and stored-detail checks gets them. The notice goes to the same callers and scopes as the full block (`_unsettled_scopes`), and a delegated session gets neither. Titles stay in the full `unsettled_writes` block, which keeps today's login check (`write_intake.py:3111-3123`) and stored-detail disclosure check (`write_intake.py:3143-3158`). That block stays on save replies and recall, under its own 100 ms read bound (`write_intake.py:117`).

**Where the counts come from.** The notice reports current counts on each eligible reply. The intake store's triggers update its count rows in the same transaction as each change, from any process. The count rows provide the totals for the notice.

1. **Count rows.** The receipt counts (`intake_receipt_counts`) give each scope's failed rows. A new table, `intake_unknown_counts`, gives each receipt scope's outcome-unknown rows, kept or not; its triggers fire only for such rows. The kept totals gain `open_kept`, the scope's kept rows not yet superseded; the same triggers that charge the kept caps keep it. A store gains these with the kept schema; a store at an older formula version is counted again once, in the transaction that upgrades it.
2. **The cache.** One read connection serves each caller's cached counts and grace deadlines. The first reply for a scope reads its counts. Reopening the connection invalidates its cached versions.
3. **The change check.** A reply waits at most 10 ms to ask the counter for a refresh that starts after it asked. The refresh checks `PRAGMA data_version` on the read connection; a commit from any other connection changes that value. When a cached version still matches, the reply uses its counts and grace deadlines. A refresh reads again at an unchanged version in two cases: once a cached save reaches its seven-day retirement mark, and 5 s after a read dropped its names.
4. **The read.** One background thread runs each refresh under a bound of its own, covering opening the connection, checking its version and reading count rows and grace deadlines in one transaction; a reply waits until 50 ms after it asked, lock wait included, for a refresh that starts after it asked, and uses the last counts when it has not finished. A reply answers at once from the last counts when it cannot take the lock within 10 ms, when the read is in its failure back-off, or when no refresh thread can start. The last counts are unknown unless a recent notice named failed, unconfirmed or full saves. A refresh waits out a lock only until its deadline. Point reads and the kept caps bound the work. The counter checks receipt-projection and kept-formula readiness before using their totals.
5. **A failed read** is retried after 1 s, then at doubling intervals of at most 30 s. After contention or read failure, a reply may reuse a nonempty notice until 60 s have passed since the first read failure. When no such notice is available, the reply reports unknown counts. A missing intake file counts as empty only before this process has observed the store.
6. **Grace end.** A `kept` row enters the count when its grace deadline passes. The counter counts it from the cached deadlines on the next reply, with no store read. Grace end is the only time-driven change the reply handles itself; retirement is read again by the refresh (item 3).

Unknown counts read "Evermatter could not check for failed saves; see review." until a read succeeds. Delegated sessions, stdio and the CLI get no notice, and a Cloud cell gets none until its switch is on (decision 19). The serving process is the one that runs the intake drainer.

Against `records-query` (p95 under 100 ms): a reply asks for a refresh in at most 10 ms and waits until 50 ms after it asked for one that starts after it asked; the pragma on the open connection runs on the refresh thread, and the reply checks the cached deadline list itself, with no store read. After an intake commit, the next refresh of each caller adds a few point reads under its own bound. A reply that names no failure adds no login check, no disclosure check and no read of a row's content. A reply that names failures, per `name-every-failed-save`, adds one stored-details disclosure check and, for a signed login, one final login check on the notice's own pool of four issuer checks, two for each client, so an exact receipt lookup cannot starve it. A check that cannot confirm the login drops the names, keeps the count line and logs `save_notice_names_withheld`. No reply reads a row's content beyond the names of at most five saves, and the gate measures a reply that names failures against one that names none. The gate measures this under concurrent intake writes from this process and from another (gate step 3).

### 18. Tool surface

Redeem adds one value to `manage_memory`'s listed operation enum. `settle` adds one value to the decision literal of `decide_review_item` (`public_tools.py:1154`), and the tool gains an optional `outcome` field. `edit_record.record` stays a strict string; a wider wire type would be a tool-surface change outside the approved list. The listed tool surface has almost no room left in its byte budget (`src/exomem/tool_surface_contract.json`). The change trims other listed text by at least the bytes it adds, and the contract check proves it.

### 19. Cloud cells (ruling, open to challenge)

This is a ruling, and it can be contested. Cloud cells keep inputs from the start, while the parts that need the person wait for the gateway confirmation assertion of decision 12. Kept content on Cloud lasts until dismissal, as on a personal install (the Cloud retention decision), at the cost in decision 14.

A Cloud cell runs the write intake: the serving runtime starts the drainer whether or not Cloud mode is on (`server_runtime.py:239-250`, `server_runtime.py:673-683`). So kept rows can live there. On a Cloud cell, these parts are on from the start:

- kept rows at every exit, with claim arguments, the sweep and pinned files;
- redeem through the reference that the reply gives;
- supersede, which closes a kept row when a corrected save writes the same target;
- the answer budget of decision 4: a busy save gets the busy refusal with its content kept, where it used to get a receipt to poll;
- the scope and cell caps; at a cap the reply says "input not kept", as on any cell;
- the JSON-text reading (decision 10) and exact coercion (decision 16).

One Cloud switch holds the rest. The switch stays off until the gateway sets the confirmation assertion. It covers:

- the notice;
- the snapshot checks before the save runs; the leaf runs them;
- preparing, settling and dismissing through the person.

While the switch is off, no Cloud reply promises settlement in Cloud Home and none names a local command. The `unsettled_writes` block on Cloud names the redeem call for kept rows, for failed rows with `committed: false` and for rows that a redeem left incomplete. For an outcome-unknown row it tells the agent to check once whether the save landed and to tell the person what it found. After that check nothing more is needed from the agent, and the reply says so: "Nothing more is needed from you; it stays listed as not confirmed." The row stays listed as not confirmed until the person settles or dismisses it once the switch is on. Open receipts stay off on Cloud, as in `unify-durable-write-receipts`: a Cloud save that meets `MUTATION_ACKNOWLEDGEMENT_PENDING`, a started request that outlives the ceiling included, gets the bare refusal, and the claim site keeps a later uncommitted refusal (decision 6).

The cost: until the switch is on, only a redeem or a supersede closes a Cloud row. Outcome-unknown rows wait for the person. A scope that reaches its cap keeps nothing new until rows close, and stranded scopes can fill the cell total for good (decision 14).

### 20. A missed kept write holds the input

A keyed covered save has its input on disk while its command runs: the claim holds the arguments, up to 4 MiB, and the sweep covers a death there (decision 8). A refusal ends the claim, and the seam then writes the `kept` row, in another database. Two faults in a living process still lose the input: that write misses its bound, and an error without a public code keeps nothing. Both rules below also hold where a refusal comes after the caller left and `keep_abandoned` writes the row (decision 6); no reply names that row, so it counts in the notice at once.

**A miss.** When the `kept` write misses its bound, the seam inserts one row with the state `held` in the claim store, a separate file with its own writer. It holds the arguments, the released refusal's code, the state and outcome of the row that was missed, the caller scope, the time of the refusal, the claim key of the call for `resend_claim`, the `origin` that the queue gives the call, the attempt id that both writers of a late refusal share (`write_attempt`), and the id that the later row will have. A hold or a move that finds that attempt in either store takes it as done, so one attempt never has two rows. Its key is its own, so it never meets a call. A save without a claim, such as a wire refusal or a call on stdio, is held in the same way. The insert has the 200 ms of a busy answer. The reply then says that the input is held, and names the id; for an unknown outcome it keeps its lead "Not confirmed". A partly saved capture is not held: its miss says `kept: unavailable`, because a held row has no place for the state of each file.

**The sweep turns a `held` row into its intake row**, in a batch of its own. One intake transaction first looks for the same call since the refusal: a claim under `resend_claim` that ended applied, or an intake row with the call's `origin` that is queued, applying or applied. When it finds one, it writes nothing. Else it writes the row under the promised id, dated at the refusal, with the recorded state: `kept`, `failed` with an unknown outcome, which offers no redeem, or `applied` where the target check inferred it. After that commit the `held` row is deleted. A mover that finds the promised id takes the move as done, so a repeat after a crash and two movers at once give one row. The row never joins an identical open row, because its id is already in a reply. It is written with its arguments also at a full kept cap and counts there, because its reply said that the input is held. At most 64 rows are held; past that a miss is a miss. A read, a redeem or a dismissal of the id, from its own caller scope, moves the row first, and a dismissal completes only after the `held` row is gone.

**An error without a public code.** A bug, a disk error or a conflict that a leaf raises as a plain exception keeps nothing today. The commit gate decides what it means. Both gates already call `mark_replay_reached_commit` just before they commit (`writer_lease.py:11034`, `collection_store/connection.py:526`), which notes it for a replay only; it now notes it for an ordinary call too.

- Before the gate nothing was written. The error is a refusal as any other: `kept`, redeemable, with its own message. A page that changed before the commit is such a case.
- After the gate, with no commit proven, nobody can tell. The seam raises `MUTATION_OUTCOME_UNKNOWN` from the error, so the reply leads with "Not confirmed" and the row carries that code: the target check of decision 9, else a `failed` row with its arguments that no redeem runs. The first error's code and targets go in the diagnostics.
- With a commit proven, today's answer stays.

`BATCH_ROLLBACK_INCOMPLETE` goes the second way, although it states `committed: false`, because files of the batch may remain. `commit_answer` reads this code as unknown, so the seam, a redeem and a late error on an open receipt agree, and none of them runs the save again. The link acquirer asks again under the same key while the outcome is unknown, because the claim replays a stored result (`link_acquisition.py:1338-1352`). After an unknown outcome that left no claim it does not ask again, for this code and for an error after the gate.

**Files.** A `held` row has arguments only. The files that a call staged stay under their upload's own retention. When the call had files, the reply names them as not held.

**Cost.** A committed save and a kept refusal write nothing more. A miss waits at most 200 ms more and writes the arguments once more.

**What still loses the input.** In the first two cases the process died, so the caller gets no reply and still has its copy. The others are answered with "not kept":

- the process dies before the claim is written. The claim comes after the warm-up and the wait for the capture line, so this can be seconds. A busy save has no claim between its tries;
- the process dies after the refusal ended the claim and before the `kept` or `held` row, at most the two bounds;
- the arguments are over 4 MiB;
- a kept cap is full, or 64 rows are held already;
- both stores miss their bounds, or the disk is full;
- a tool with two routes gets arguments that select neither.

After the caller left, no reply can say "not kept". A miss of both stores there is counted, and the alert is its only sign.

The claim store is rebuildable state: an export or a move of the vault does not carry it. A `held` row lives there until the next sweep, normally 30 s. An earlier release does not read `held` rows, so after a rollback their ids read as not found until a later release moves them.

### Vocabulary

`custody`, `effect`, `target` and `guard` live on operation entries, as data. The JSON-text reading takes its id key from the collection profile's `item_id_property`. Row states, effect kinds, guard readings (`item_ref`, `content_hash`, `as_sent`, `checked`), refusal codes, argument forms and redeem phases are closed protocol values that the intake schema fixes. Coercion reads the declared field type from the collection schema. The change adds no word list, regex or keyed dict of vocabulary to code.

### 21. A kept row leaves the notice when its content stands

Decision 15 compares a refused save with a later one at the moment when the later one lands. A row whose correction landed before that rule existed stays open for good, and so does one whose settlement was missed. Each answer about saves then names it as failed, although the vault holds every word of it.

A background pass reads the open `kept` rows that hold their input and a definite refusal, and asks the vault instead of the later call. It runs once after each start, when the service is warm, and then once a day. A row is superseded only when the vault holds exactly what the row would save:

- **A row save** (`add_record`, `edit_record`). The row of its key exists. For an add, the pass finds the row at read time from the collection's title and the values of its natural key, also when the call carried `new_collection` and the collection exists by now. The `new_collection` part itself does not count, because the row proves that the collection exists. Every field that the kept save sets has the same value there, as the collection's schema reads both. A measured value also stands under a longer name when the added part of that name, or the value's own unit, names the unit, as in decision 15. A field that the save removes counts as removed only when the login may read that field and the row lacks it.
- **A new fact** (`add_observation`). A current statement of that page has the same text, and each part that the save sent beside it has the same value there: category, kind, tags, dates, context, verdict, anchor and links. A part that the save did not send does not count, because the vault may have generated it. A label counts as the same when it is what was refused, because then the vault never took it.
- **A fact rewritten in place** (the `edit_observation` action of `edit_note`). The named statement itself now holds the text and each part that the save sent.
- **A replaced fact** (the `supersede_observation` action). As a new fact, and the statement that it replaces is no longer current.

**Everything else stays open:** a text of the row's body, a save with any other content argument, such as `effective_at`, `corrects` or `references`, an edit of a page's text, a save of a file, a save with an unknown outcome, and a row whose target cannot be read. So does an add from which no natural key can be derived.

Another value proves nothing here, because it can be older than the refused save. This is stricter than decision 15, where the later call shows that somebody corrected the value.

If the same content stood there before the refused save, the save would have changed nothing, so closing the row loses nothing.

The pass reads as the login that sent the save, so it finds only what that login may read. It writes nothing to the vault. The update that closes a row requires that the row is still open and unchanged since it was read. The row ends as any superseded row: it keeps its input, stays redeemable, and leaves `unsettled_writes` and the notice. The kept caps bound the number of rows. No request waits for the pass, so a read may take 5 s; a row that could not be read in that time is asked again by the next pass. No new column and no mark is needed.

## Load target, latency budgets and measurement gate

The product's load target is 20,000 pages (`make-vault-store-canonical`, restated in `adopt-root-vault-layout/design.md:285`). The budgets come from `src/exomem/request_latency_contract.json`:

- `ordinary-write-warm` (line 20): p95 under 1000 ms over all terminal outcomes of ordinary warm writes. Its owning requirement keeps cold start, contended requests and explicit heavy work as separate populations (`bound-request-latency-across-surfaces`, "Ordinary warm public writes meet the subsecond target"). This change adds work to that population, so it must hold the bar.
- `durable-write-reference` (line 54): p95 under 4000 ms over all terminal outcomes of durable writes. `accelerate-durable-write-acknowledgement` also requires warm public-write p95 below 4.0 s at its 2,000-page and 8,000-page gates.
- `post-canonical-bound` (line 57): at most 2000 ms from the proven canonical commit to the acknowledgement, at p100.
- `records-query`: p95 under 100 ms, which the notice must keep (decision 17).

A contended request is a separate population of `ordinary-write-warm`, and `durable-write-reference` allows 4000 ms at p95, so these bars still allow a contended covered save to take seconds. This change's budget for covered saves is tighter: W plus 200 ms at p95 under steady load, and C for every call under a hold, except a vault's first refused save and a refusal whose input waits for the intake (Failing open, decision 14). No contract bar is added for it. The measurement gate below is its proof.

Contended saves are their own population, and this change gives it its own bounds. Under steady load, a covered save answers within W plus 200 ms of kept-write and scheduling margin at p95, and at most 1% of covered saves answer busy. Under a hold, every call answers within the ceiling C, except a vault's first refused save, which also creates the intake store, and a refusal whose input waits up to 5 s for a held intake (decision 14). Explicit heavy work is a third population and keeps its progress receipts (Goals and non-goals).

Added work per uncontended request:

- A successful keyed save writes its arguments into a claim insert that already happens, and clears them in a terminal update that already happens. It makes three indexed point lookups and one bounded indexed seek when an intake store exists. The lookups find the same call, another live save of the target, and a failure the target answers. The seek finds up to 64 matching failed calls of the registration, after one `sqlite_schema` index check. When another sign-in's failure matches, one stored-details admission check runs.
- A refused covered save makes one intake upsert, bounded at 200 ms for a busy answer and at 5 s for any other refusal that a caller waits for. On a vault with no intake store, the first one first creates the store, once per vault: its lock wait is bounded at 200 ms and its work by the store timeout. Its triggers update the count rows in the same transaction. A refused `update` save whose call bound no version adds one read of its target; a refused `decide_review_item` accept refused before the leaf's binding binds through the review queues (decision 11).
- A contended interactive save adds no queued row. Its busy answer adds one intake upsert and one claim delete, under the same 200 ms bound; a miss adds one insert with a bound of its own of 200 ms (decision 20). The wait itself is the absorb, bounded by W, and holds a tool worker for at most W plus the kept-write bound, plus the store's creation on the vault's first refused save.
- A reply reads the notice from memory, after one pragma; after an intake commit, a few point reads of count rows. The same read gives the cap state, so the full-cap line adds no read.
- A redeem refused by its version guard reads the target's current values once, through the read decision and the egress filter. A row with no recorded guard value adds one target read first. A collection-row edit whose keep recorded no target adds one read of the kept call's target key, on every path.
- The sweep runs off the request path, in bounded batches.

The intake gains indexes on (scope, command, argument digest), on (target collection, target item key, state, scope) and on the claim key. A reply never scans rows.

The gate is a measurement. Every step runs on a generated vault of 20,000 pages with the drainer active. The switch of decision 4 turns on by default only when steps 4, 5 and 6 pass.

1. Before values: on the baseline build, measure `ordinary-write-warm` p95 over all terminal outcomes and `records-query` p95 on the generated vault. Later steps compare the matching route and cases on the same instrument (task 9.1).
2. Measure uncontended covered saves, with and without early receipts mode, in argument-size buckets up to 4 MiB. Include refused saves in the mix, among them `decide_review_item` accepts refused before the leaf's binding, whose keep-time bind reads the review queues (decision 11). Report `ordinary-write-warm` over all terminal outcomes (p95 under 1000 ms, the unchanged bar) and `records-query` with the notice present, each against the step 1 value.
3. Measure `records-query` p95 with the notice on while intake writes commit at a steady rate, from the serving process and from another process, the CLI's dismissals included. Each commit moves `data_version`, so this run shows the cost of the pragma and the count reads.
4. Steady load: run 8 concurrent clients, each its own login, which is the tool worker pool size (`command_surface.py:178`). They save at a rate that keeps the writer about half busy, and the rate comes from the measured uncontended commit time. Report p95 time to answer for all covered saves (budget: W + 200 ms) and the busy share (budget: at most 1%).
5. Held-store profile: replay a profile of store holds whose durations follow a distribution recorded privately from a real install. The spec and its tasks name no number from it. On that profile, the busy share of covered saves is at most 1%, "Not confirmed yet" is at most 0.1%, and late applies are zero. Every call answers within C, except a refusal whose input waits for a held intake (decision 14). The vault starts with its intake store created (decision 14).
6. Fairness: let one client save at ten times the rate of the others. The busy share of every other client stays at or under 1%.
7. Under the same load, count kept-write misses. The ceiling is 0.1% of refused covered saves, busy answers included. Above it, fix the bound or the store before release.
8. Measure the redeem's refusal path for `update` rows with no recorded guard value, on the same vault, against `ordinary-write-warm`. It covers the one target read and the current-values read through the target's read decision and the egress filter (decision 11), for Records, Planning and page edits.
9. Keep the chosen shape (exit-time custody plus claim arguments plus the target lookup plus the synchronous answer) when its p95 stays inside the budgets above.
10. Switch to synced write-ahead (an intake row before every covered call) if that stays within the same p95 margin, because it also covers unkeyed saves.
11. Drop the claim arguments, the target lookup or the identical-resend lookup if any of them moves p95 beyond the run's noise, and name the coverage that this loses.
12. If crash rows turn out common, measure a durable commit-gate marker for inline keyed saves. The gate already marks replays (`writer_lease.py:8937-8939`). The marker would give crash rows `committed: false`, at the cost of one synced write per save.

## Known gaps

- The exit-time write fails open only when the `held` row of decision 20 fails too. That miss says `kept: unavailable` and is counted.
- A corrected save that lands before the sweep moves a `held` row does not supersede it, and an identical save without a key that lands then leaves no trace to find. The `kept` row then lists the earlier attempt until the owner dismisses it.
- An error without a public code after the commit gate leaves no claim, so an identical resend runs at once, as today. An append can then land twice; its reply said "Not confirmed" and asked to check first.
- A covered save between 4 MiB and the 64 MiB MCP request limit (`governance/authorization_transport.py:64`, `write_intake.py:102`) is refused with nothing kept. Its reply says the input was not kept because it is too large to keep.
- An unkeyed save that crashes mid-call has no claim to carry its arguments.
- An unkeyed save's refusal is written by the seam on exit. A process death in between loses it, but the caller's connection dies too, so the caller keeps its copy.
- Crash rows of appends and updates wait for the owner.
- Outside early receipts mode the intake's open rows, applied rows and queued saves that failed in the drainer have no row or byte cap (`write_intake.py:162-174`). This change bounds every row that it writes with arguments, kept or failed, by the kept caps (decision 14).
- `replace_memory` takes no version guard: `old_path` resolves by page head (`page_names.py:254-259`), and its predecessor check stays inside one call (`commands.py:5361-5371`). Its redeem compares the predecessor's content hash with the recorded one just before dispatch, so an edit inside that short window is superseded and stays readable in the old page. Closing the window needs a guard argument on the tool, which is a tool-surface change for the operator.
- A replaced connector strands the old scope's kept rows. Only the owner's dismissal removes them, and on a Cloud cell that waits for the switch (decision 14).
- A file whose link was never fetched before a kept row's grace ends cannot be redeemed; the row asks for the file again.
- On a local install, an agent with shell access as the owner's OS user can run the settlement and dismissal commands.
- On a Cloud cell, the notice, the snapshot checks and the person's settlement and dismissal wait for the gateway's confirmation assertion (decision 19). Until then only a redeem or a supersede closes a Cloud row, so a scope can reach its cap, and stranded scopes can fill the cell total; later refusals there keep nothing and say "input not kept".
- The trade of the synchronous answer: under a store hold longer than W, a save answers busy with its input kept, where `unify-durable-write-receipts` queues it and it lands later. The direction prefers a busy answer to accepting a save and failing it later. It meets "subsecond" for a hold only if holds shrink, so `shorten-mutation-critical-section` and the boundary-hold fixes are a prerequisite for turning it on by default (Prerequisites). Until then it ships off. Each busy answer keeps its input, so one hold can fill a scope's kept caps with distinct saves; later busy answers there say the input was not kept.
- A redeem of a row whose keep recorded no version reads the target at redeem time only for collection-row edits (decision 11). These rows keep the earlier refusal while the target exists: rows that `_hold_bound` holds (`edit_memory` without `expected_hash`, `replace_memory`, observation edits, `bulk_upsert`, `revise`, `rebaseline` and source corrections) and relation acceptances that `_hold_relation` holds. Such a row closes only through a new save to its recorded target that supersedes it (decision 15) or a dismissal; with no recorded target, only through a dismissal.
- These replies still offer a redeem that will be refused, and a later change offers none there or makes it land: a `not_landed` entry's redeem call for an edit named by a key alone, which meets the key refusal again; the read of a superseded edit, whose summary says the call below redeems it, though that redeem gets the unverified or the changed reply; and the full redeem of a row that `_hold_bound` or `_hold_relation` holds with no recorded guard. A superseded collection-row edit whose keep recorded no version, and whose kept call states none, gets the unverified reply: no redeem puts that version back, but a new edit with the values still wanted writes them. Its input stays until a dismissal.
- A collection-row edit whose keep recorded no target is never superseded (decision 15): the redeem reads the target key but does not write it back to the row. Writing it back would let a later save supersede the row; that is a follow-up. When its redeem is refused because another save made the stated version stale, the reply's "send a new edit" does not close the row, so the reply leaves out "A new edit that makes the same change replaces it." A redeem with the current id closes it where the kept call named the row by a key alone; where the kept call stated a version, only a dismissal closes it, and on a Cloud cell that waits for the switch (decision 19).
- A page edit whose corrected old text or heading was saved on its own leaves its kept row listed: no redeem lands after that, and only a dismissal closes it. On a Cloud cell that waits for the switch (decision 19), and the row counts in the caps until then.
- A resend whose process died after its commit closes as a row of its own when the sweep reads its claim. The first row stays listed, and its redeem answers that the save may have landed, so nothing is written twice.
- A redeem of a Source file whose own bytes landed, where the settlement was missed, has no landing check (decision 15). It finds the stored copy in the duplicate index, writes nothing and closes the row as applied, or keeps the row where that copy lacks a text or field of the save. Where that index cannot answer, or the capture is owner-only and carries no adoption key or import ID, it writes a second page and a second copy of the file. An import ID that sits only in the upload's hold counts as no key, because the kept file does not carry it, so a kept upload that is redeemed can give a second copy. For a file that was never fetched, or a save sent again, the hold still gives that ID and an earlier page can answer, so a lost reply can close the row and drop a transcription that the page lacks. A redeem of a correction that landed writes nothing: it is refused with `SOURCE_ALREADY_CORRECTED`, and the row stays.
- A queued save writes no kept row of its own. When it lands on a file that was there already, its receipt ends applied although its reply names a text or field as not recorded, and its input goes. A late commit of a "Not confirmed yet" receipt drops its input in the same way (`_settle_applied`). The person learns what was left out only from the receipt, and the outcome of a Source batch over 16 KB drops the names there too.
- A setting of a capture that no page keeps, such as speaker labels, is not compared with the earlier page; the reply only warns that it does not apply.
- A hand-over that its adoption key finds is compared only with a page that the caller may read in full. Where that page is owner-only or withheld, the reply names nothing and the row stays, also where the page holds everything.
- A save whose reply reports something as not recorded settles no other kept row, also not one that holds only a file that this save stored. That row stays listed. Its redeem finds the file, writes nothing and closes by the same rule.
- A redeem whose only file is refused answers that nobody can tell whether it was saved, although it wrote nothing. The row keeps its input and its file, and the owner settles it.
- A redeem that sends another file in place of a kept one stores that file and leaves the row listed, because the row still holds the first file. Only a dismissal ends it, or a redeem that stores the first file too. The reply says that it can also stay as it is.
- A hand-over sent again with a new upload of the file that it did not select leaves its row listed, because Evermatter never read that file's bytes. Its redeem closes it.
- A redeem of files that can answer from an earlier copy leaves its row listed until the next redeem when its reply was lost. That one runs under a key of its own, finds the files stored, and names what is missing or closes the row. The same holds for a save sent again that lost its reply, where its files were not fetched when it was kept. If the index of stored files cannot answer, that redeem writes a second page and a second copy. If the kept link has expired or its upload is spent, it asks for the file again.
- An owner-only Source without an adoption key or import ID finds no earlier copy. Where its row stays because a redeem left out a file, or died with overrides, a later redeem of the whole list stores the files that landed a second time. The reply names the way without a second copy: a redeem with `files` that name only the missing ones, then a dismissal.
- The `unsettled_writes` entry of a row that a redeem left incomplete names no redeem call yet on a personal install, and on Cloud it names the call but says `committed: false` although a part was saved. The read of the row by its reference names the call (task 8.40).
- A row that stays because the vault lacks part of its input ends with a dismissal, or with a redeem that sets the missing text or field to null, which gives that input up. Saving the missing words in a note does not close it. On a Cloud cell that waits for the switch (decision 19), it stays and counts in the caps until then.
- A request that the store took cannot be recalled. Past the ceiling its call answers "Not confirmed yet", or the bare refusal where receipts are off, and the save may still apply.
- Arrival order holds among queued rows only. An interactive save queues no row, so it is not ordered behind a queued row of heavy work or early receipts mode. It waits in the store's own request line, bounded by W.

## Alternatives rejected

- Synced write-ahead before measurement: the gate decides it on evidence.
- Early receipts for everything: every refusal would turn asynchronous, and the caller would lose the synchronous reason.
- Held candidates for every command: one store per command family.
- A separate journal: two owners for each attempt.
- An intake row before every covered call, for decision 20: it adds a synced write to every committed save, and the claim already holds the same bytes.
- Keep a refused claim until its `kept` row exists: it covers only a process death in that moment, when the caller has no reply and still has its copy. A rerun, a queued copy, a caller that left and an unknown terminal would each need a rule of their own for who ends the claim, and a missed one blocks or doubles a save.
- Accept a busy save and answer later, with a queued receipt to poll: the caller learns of a failure on a later call, and an agent that sees saves fail late uses them less.
- Queue an interactive save and wait on its row until W: it needs a waiter registry, a pending marker, a full-result handoff, a withdrawal and a wake on release, and a drainer replay that has claimed the row can still land after the call answered. The inline absorb under one deadline needs none of them, and no row exists to apply late.
- The inline shape for early receipts mode: it would remove the mode's one purpose, an accepted reference before dispatch.
- An agent-settable "effect checked" flag on MCP: it would let an agent duplicate a non-repeatable write.
- A per-caller delivery mark for the notice: a notice given once is lost with a reply that never arrives.
- An in-memory target index: it is one more cache to keep correct, where a point lookup on an index already meets the budget.

## Prerequisites

1. Archive `unify-durable-write-receipts` before this change. Eight of this change's MODIFIED blocks rest on that change's versions:
   - "An accepted save has a durable receipt before dispatch";
   - "The same receipt resolves to one terminal outcome" (a busy refusal holds no retained outcome, decision 4);
   - "The intake stays off the uncontended path";
   - "Queued saves land once, in arrival order" (narrowed to queued rows);
   - "An acknowledgement-pending covered save names its receipt";
   - "Unsettled saves stay on every reply until their state settles";
   - "The unsettled block names how to clear a failed save";
   - "Callers can read a queued save's outcome".
2. Land the pending-batch outcome work first. It adds these scenarios to the `unify-durable-write-receipts` delta:
   - "A save that applies only part of its content settles failed" (`unapplied`, `SAVE_INCOMPLETE`);
   - "A save whose prepared basis moved is retried" (`COLLECTION_STORE_BASIS_MOVED`);
   - "A save whose pinned guard moved keeps its stale refusal";
   - "A change to the collection's own pages does not refuse a save";
   - "A link value that names no page yet comes first".

   This change's MODIFIED blocks carry those scenarios unchanged.
3. Merge `make-agent-calls-hard-to-misuse` before this change's Records and Planning parts are built. Its `semantic-write-contract` delta holds "A Record Key Is Refused Before Queueing" and "A Row Write Returns The Id The Next Edit Takes". This change builds on both and does not specify them: its key-only redeem (decision 11) and tasks 4.2, 6.1, 8.25 and 8.26 assume the refusal before queueing and the versioned row id in the reply.
4. Land `shorten-mutation-critical-section` and the boundary-hold fixes (`yield-boundary-to-interactive-writes`) before the synchronous answer turns on by default. The switch ships off, so these changes do not block the merge. They block the default flip (decision 4, Load target).
