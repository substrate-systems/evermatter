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

## Goals and non-goals

Goals:

1. **Nothing lost.** Every knowledge save that Evermatter refuses, or whose outcome it cannot confirm, keeps its full arguments until it is applied, superseded or dismissed.
2. **Commit or fail before the tool returns.** In the serving process, a covered save answers with its own outcome within 8 s of entry. A save that cannot settle in time says so plainly, and the outcome reaches the caller on its next call, reads included. Normal use needs no queue positions, replay identities, row versions or polling.
3. **Trivial mistakes repair themselves.** An exact scalar mismatch is converted. An edit can name a row by its stable id or its natural key.

Non-goals:

- The cause of long store holds is a separate change. Under a hold longer than 8 s, a save still answers "Not saved yet".
- Reads that fail on a busy store are a separate change.
- The pending-batch outcome work specifies two pieces in the `unify-durable-write-receipts` delta (Prerequisites): the `unapplied` key with `SAVE_INCOMPLETE`, and the retryable `COLLECTION_STORE_BASIS_MOVED`. This change uses both and does not respecify them.
- Authority refusals keep nothing.

## Operator decisions (2026-11-30)

- **Retention.** A refused save's content is kept until the owner dismisses it in review. Identical attempts collapse into one entry. A per-login cap stops new entries, and the reply says "input not kept".
- **Commit or fail.** The serving process waits up to 8 s from entry for the save's own outcome, holding no tool worker.
- **Edit identity.** Field-level last-writer-wins. `edit_record` and `edit_plan_item` accept a versioned row id, a record id or a single-field natural key value. For the last two, the server binds the current version. Two edits of one field land in commit order and the later wins. A list or body field sent whole replaces the stored one.
- **Tool surface.** Add and edit replies carry the stable id (`record_id`, or `plan_id` for a plan item) and `id`. Every owner reply carries a one-line failure notice. Redeem is an operation on `manage_memory`, and settling is a decision on `decide_review_item`. No listed tool is added.
- **Real-model check.** Approved: about US$5-10, run on the built change before release (task 9.1).

## Decisions

### 1. Scope: knowledge saves, after authorization

Custody covers the knowledge-save commands that the intake already serves, and `save_evidence` with files. Each covered operation carries data on its operation entry, next to `queues_when_busy` (`operation_entries.py:645-646`):

- `custody`: the save keeps its input;
- `effect`: `create`, `append` or `update`;
- `target`: the fields that name what the save writes.

No second command list exists in code. `_BUSY_INTAKE_COMMANDS` (`commands.py:16317`) is an existing hand-kept list that `custody` can replace. Other writes keep today's refusals.

Custody starts after authorization. Today a typed write tool's wire refusal returns before authorization (`server.py:166-178`). The wire refusal will carry its grouped command, so it reaches `RenderedRefusalMiddleware`, which runs inside authorization (`server.py:194-200`, middleware order `server.py:1300-1314`). That middleware hands the refusal to the seam. A tool with two routes names the route that its raw arguments select, or keeps nothing. A translate refusal (`public_surface.py:232-236`) raises before the grouped command exists, so it keeps nothing. That is a named gap.

Authority refusals keep nothing: an invalid credential, the owner check, a session grant, egress and Cloud read-only (`writer_lease.py:9220-9238`). Stored arguments drop `authorization_session_credential` (`governance/authorization_transport.py:62`). Rows stay owner-only (`write_intake.py:467-474`). A delegated session's refusal keeps nothing, because `recorded_scope` gives a non-owner no scope (`write_intake_access.py:149-162`).

### 2. One writer for each exit

The seam `_busy_write_intake` (`writer_lease.py:9244`) writes every synchronous outcome. It is the one place that knows whether the save queued, whether authority refused it, whether it runs as an intake replay (`_REPLAY`, `write_intake.py:613`) and whether the caller still waits. A covered call that leaves with a proven full apply writes no row.

| Exit | Row |
|---|---|
| An uncommitted refusal (`committed: false`) | `kept`, with its arguments |
| A Records refusal that wrote a held candidate (hold on by default, `record_memory.py:501`) | None. The held candidate's resume is the one way back |
| A busy refusal that the absorb loop retries (`writer_lease.py:7912-7934`) | None: the retry is the same call |
| A busy refusal while `queues_busy_refusal()` is true (`write_intake.py:619-624`, `write_intake.py:2040-2051`) | The save queues; the queued row is its entry |
| A busy save that the intake cannot queue: unkeyed, signed-link files, `queues_when_busy=False`, no drainer | `kept` |
| The busy Records declared-value refusal (`record_memory.py:998-1040`) | `kept`; it writes no held candidate |
| A busy file capture that stored some files, `committed: null` (`client_artifacts.py:733-743`) | `kept` with each file's state; decision 13 |
| `MUTATION_ACKNOWLEDGEMENT_PENDING` or `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` in the serving process | An open receipt, written before the reply; decision 5 |
| The same two codes on stdio and the CLI | Today's refusal. A later uncommitted refusal writes `kept` (decision 6); a later commit writes nothing |
| `MUTATION_OUTCOME_UNKNOWN` | The target check (decision 9), else `failed`, outcome unknown, with its arguments |
| A partly applied save | `failed` with `unapplied` and its arguments, as the pending-batch work specifies |
| Any exit inside an intake replay | None: the replay's own row is the only entry |
| An authority refusal, a delegated session, a translate refusal | None |

No delivery signal decides an ending. `release_receipt` passes even for calls that the edge abandoned (`governance/authorization_transport.py:766-790`), and the CLI has no release point.

### 3. One row per attempt, and the grace

Every row write is one upsert keyed on the caller scope, the command and the digest of the stored arguments. A second identical refusal increments the row's attempt count and records the latest refusal, so identical attempts collapse into one entry. An open receipt and a `kept` row for the same idempotency identity never coexist: the second writer finds the first by that identity.

A row that the caller learned of in a reply waits out a grace of 600 s, the implicit retry window (`writer_lease.py:94`), before it counts in `unsettled_writes` and the notice. This covers a synchronous refusal and a queued save refused inside the wait (decision 4), which the reply marks as told. A row written after the caller stopped waiting has no grace, because no reply carried its reference. This covers a late refusal (decision 6), a sweep row (decision 8) and a queued save that failed after the wait.

### 4. Commit or fail within the wait

The serving process gives a covered save up to 8 s from entry to settle:

1. The tool body keeps today's inline absorb of 2 s (`write_intake.py:2040-2043`).
2. Then the save queues, behind a backlog or not, and the tool body returns a pending marker to the async layer. This frees the worker from the shared pool, which has 8 workers by default (`command_surface.py:178`, `runtime_resources.py:88`).
3. The async layer awaits the row's settlement for the rest of the 8 s.

The intake registers a waiter for the row under the drainer's condition, before the row's insert commits, so a settlement cannot pass unseen. `note_finished` resolves each waiter of the row through its event loop's thread-safe call. A waiter that times out is removed.

Each client login holds at most 2 waits, and the process at most 64. A save past either cap queues and answers "Not saved yet" at once.

| Outcome inside the wait | Reply |
|---|---|
| Applied | The save's own success reply, with no reference to poll |
| Refused | "Not saved: <reason>. Your input is kept as <ref>." with the redeem call. The row is marked told |
| None yet | "Not saved yet. Evermatter will try again and tell you the outcome on your next call." One reference, no queue position |

Stdio and the CLI run no drainer, so they get no wait and no notice. A busy save there gets the synchronous busy refusal, now with its content kept. Early receipts mode (`EXOMEM_EARLY_WRITE_RECEIPTS`, off by default) queues every covered save before dispatch, so every such save takes the wait. The measurement covers that mode.

### 5. Uncertain outcomes in the serving process

`MUTATION_ACKNOWLEDGEMENT_PENDING` and `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` become an open receipt bound to the idempotency origin, as `unify-durable-write-receipts` defines. The same wait of decision 4 resolves the receipt.

**Receipt-first ordering.** The seam writes the open receipt before it marks the store request abandoned. Then it checks, under the store's condition, whether the request finished. If it finished, the caller settles the receipt with that outcome. If not, the request records the receipt's id, and the late outcome settles that receipt. A late writer therefore always finds the receipt, and one attempt never gets two rows.

Past the wait, the reply reads "Not confirmed yet: Evermatter is still finishing <title> and will tell you the outcome on your next call." It carries the one reference. It does not say "will try again", because an uncertain save is never replayed. One call resolves it: `inspect_memory(operation="review.queued_write", arguments={"ref": ...})`.

### 6. A refusal after the caller stopped waiting

A keyed store-routed write runs its whole idempotent invocation inside the store request's work (`writer_lease.py:8238-8262`). A late uncommitted refusal therefore still reaches the claim's delete site (`writer_lease.py:4141-4156`).

The claim site writes a `kept` row only when the running store request is marked abandoned, which happens after `MUTATION_ACKNOWLEDGEMENT_PENDING` without a receipt (stdio and the CLI). It writes no row in these cases:

- an absorbed busy retry, which deletes the claim and runs the same call again;
- a queued busy save;
- an authority refusal;
- an intake replay;
- any refusal that the caller still waits for, which the seam writes.

An abandonment can race the delete site. The store request then runs a completion hook after it sets `done` (`collection_store/runtime.py:2575`, and `collection_store/runtime.py:2302` for acquisition requests). The hook writes the `kept` row from the arguments that the caller captured, through the same upsert, so a second write is a no-op. Covered unkeyed saves use only the hook, because they have no claim.

### 7. Checks before queueing

Before a save queues, the service checks what it can from the `read_served` snapshot (`collection_store/runtime.py:1152`). Today's declared-value checks stay. The snapshot also checks:

- unknown fields;
- required fields;
- the binding of the named row (decision 10).

A check refuses only when a snapshot is available and no open save could change the answer. Open saves that could change it include a declaration change and an add that creates the named row. Otherwise the save queues and the replay runs the check, with the content kept in the queued row. A row that a queued `add_record` will create is never refused. Every refusal here keeps its content (decision 2), and implementation adds no new check before kept rows exist.

### 8. Crash cover and the sweep

A keyed save already inserts its idempotency claim before it runs. The same transaction moves the claim from `reserved` to `executing` (`writer_lease.py:4245-4256`). The insert also stores:

- the arguments, up to 4 MiB, in the form of decision 11;
- the receipt vault root of the invocation, when it is an explicit receipt root (`writer_lease.py:6583`).

The terminal update clears both.

**When the sweep runs.** The serving process runs a sweep on its own 30 s timer, because the idle drainer waits up to 300 s. It also runs once at start. With no serving process, the next writer process runs one bounded sweep at start. The sweep reads before it writes and works in bounded batches. It reads only `executing` claims whose owner lock is provably free. Liveness stays fail-closed, as in `_abandon_if_dead` (`writer_lease.py:4267-4420`).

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

`edit_record.record` and `edit_plan_item.plan_item` accept three forms. A string that matches several is read in this order:

1. A versioned row id keeps today's strict guard. A changed row refuses with `STALE_ITEM` and its current id (`collection_refs.py:152-160`).
2. A record id, or a plan item's `plan_id`. A plan item's `plan_id` plays the role of a record id.
3. A single-field natural key value. Natural-key twins are refused, and the refusal names both ids.

For a record id or a natural key, the server binds the current version through the stale-ok path of `bound_row` (`collection_refs.py:144-161`), instead of raising `ITEM_ID_IS_KEY`. Plan items do the same through `_bound_item` (`plan_memory.py:251`). If the row moves between the bind and the commit, the writer binds once more and applies the sent fields over the newer row. A list or body field sent whole replaces the stored one.

The replies of `add_record` and `edit_record` carry `record_id` and `id`. The replies of `add_plan_item` and `edit_plan_item` carry `plan_id` and `id`.

### 11. Redeem

Redeem is an operation of the review write command, so it renders as `manage_memory(operation="review.redeem_save", arguments={"ref": ..., "overrides": {...}})`. It adds no listed tool.

- It applies the scope check of a receipt read (`row_matches`, `write_intake_access.py:376`).
- Each row stores one argument form and records which. A row stores the wire form wherever a typed tool spells the call (`WireTool.spell`, `public_tools.py:96`). The typed tool layer puts the spelled wire arguments in the request context, where the claim insert and the seam read them. A row stores the leaf form only for calls that no typed tool spells: the CLI, REST and door operations. `retry_with` and the overrides use the row's names, so wire and leaf names never mix.
- The server merges the overrides, and a null removes a field (`records.py:5652`). It validates the merged call with the tool's own wire model and argument rules.
- A refusal names every failing field, not only the first. Today `_wire_refusal` reports only `errors()[0]` (`public_surface.py:404`).

**The merged call never queues.** It runs as a keyed save with queueing switched off. A busy refusal returns the row to `kept` with that refusal. So a redeem cannot leave a queued copy behind that later writes a second time.

**Once only.** One conditional update moves the row from `kept` or `failed` to `redeeming`. It records:

- the redeem key: the reference plus a digest of the canonical overrides;
- the redeem's owner attempt, whose lock the redeeming process holds;
- the phase `before_claim`.

The merged call runs under an identity derived from the redeem key, so it has its own claim. Once that claim is inserted, the row's phase becomes `claimed`.

| Case | Answer |
|---|---|
| The same redeem sent twice | The first outcome |
| Another redeem while one runs | A retryable busy refusal |
| Success | The row closes as `applied` and clears its arguments |
| Refusal | The row returns to `kept` with the new refusal |

The redeem's own exit writes onto its row, never a second row.

**A redeem whose process dies** leaves its row `redeeming`. Once the owner lock is provably free, the sweep reads the redeem's claim:

1. Phase `before_claim` and no claim: the claim was never inserted, and the row returns to `kept`.
2. A terminal claim: the row takes its outcome, as a live redeem would.
3. An `executing` claim: decisions 8 and 9 apply.
4. Phase `claimed` and no claim: the claim was pruned after its retention, so its outcome is unknown, and the row waits for the owner. It never returns to `kept`.

Claim pruning (`writer_lease.py:4426-4488`) deletes only terminal claims after `_EXPLICIT_RETRY_TTL_SECONDS`, 24 h (`writer_lease.py:147`), so case 4 needs the sweep to miss a full day.

**Against a closed row.**

- An `applied` row: its own redeem key replays its first outcome. Any other redeem answers that the save is already applied, names the outcome's reference and writes nothing (`mutated: false`).
- A dismissed row no longer exists. Its reference answers "not found", the same answer as a reference that never existed.
- A superseded row stays redeemable, because the later save need not have carried its content.

This interface follows the pick-by-problem row "Tool arguments are malformed or required fields are absent" of the engineering primary-source roster. Its sources are the providers' function-calling guides ([OpenAI function calling](https://platform.openai.com/docs/guides/function-calling), [Anthropic tool use](https://docs.anthropic.com/en/docs/build-with-claude/tool-use)) and [Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents). They ask for strict schemas, an error that names every field to change, and one obvious operation instead of a sequence of steps. Redeem takes the reference and the corrections only, so the agent never re-sends content that it may have lost.

### 12. The owner settles or dismisses a row

An agent cannot redeem an outcome-unknown row. Take an append or update that cannot be safely repeated. Neither the receipt nor the target's state tells "not applied" from "applied, then changed again". A wrong automatic call duplicates a write, and a flag that an agent could set would let an agent cause that duplicate. Dismissal deletes content, so it gets the same confirmation.

1. **The agent prepares.** `decide_review_item` takes the row's reference, the decision `settle` with an outcome (`landed` or `not_landed`) or the decision `dismiss`, and `why`. The call records a prepared decision on the row and changes nothing else. Its reply gives a sentence for the person and a confirmation link. The link is single-use, bound to the row id, the row version and the decision, and expires after 24 hours. A new prepare issues a new link.
2. **The person completes it** on a surface that the agent's credential does not reach. No MCP tool, REST command or bearer credential completes a decision.
   - A personal service serves the confirmation page. The page requires a fresh browser sign-in: the upstream sign-in and consent binding cookie that a new connector grant needs (`session_oauth.py:463-471`). The completing request is a form post bound to that browser transaction. The route refuses MCP tokens and REST keys.
   - A Cloud cell has no browser sign-in of its own. The person confirms in Cloud Home under the Cloud sign-in. The cell accepts the decision only with a gateway-set confirmation assertion for that row, version and decision. The gateway never forwards a caller's copy. The grant identity `x-exomem-app-id` grants no authority (`cloud_cell.py:45`) and stays that way.
   - A local install also has the CLI: `evermatter intake settle <ref> --landed` or `--not-landed`, and today's `evermatter intake dismiss <ref>` (`write_intake.py:3792-3837`).

**Cloud dependency.** The gateway confirmation assertion does not exist yet, and no owner has taken it on. The Cloud part ships switched off until the gateway sets the assertion. Until then, a Cloud reply says that the save is kept and that review in Cloud Home will settle it. A Cloud reply never tells the person to run a local command.

The page shows the row's title, the command, the stored arguments, the agent's `why` and the target's current state, read when the page renders. It escapes every agent-written and stored value as text. The outcomes are:

- `landed`: the row closes as applied and clears its arguments;
- `not_landed`: the row becomes `failed` with `committed: false`, which the agent can redeem;
- `dismiss`: the row is deleted, and its pinned files are released.

### 13. Files

**Staged bytes are kept.** When a covered save fails after it staged a fetched or held file, the file becomes a pinned hold instead of being unlinked or expiring (`client_artifacts.py:450-470`, `held_uploads.py:51`). Pinned holds live in their own private store, so they are outside:

- the session's hold quota: 16 holds (`held_uploads.py:60`) and the byte bound;
- the session binding;
- the hold sweep.

Each pinned hold is bound to the row's scope and counts against the byte cap of decision 14. The stored arguments replace the file's original reference with a `pinned:<id>` handle. A redeem resolves that handle after the row's scope check, so it needs no session binding. A redeem or a dismissal releases the hold. The upload's status record says that the file is kept with the save's reference and has no hold expiry.

**Links.** A signed download link whose bytes were never staged stays in the row only until the grace ends, then is dropped. Reading each provider's expiry would put a provider list in code. After the drop, a redeem asks for the file again. Open receipts keep their links, because their settlement matches the argument digest.

**A busy capture that stored some files** answers `committed: null`. Its row records each file's state:

- a stored file, with its stored reference;
- an unstored file, with its pinned handle.

A held upload is spent when it is claimed (`held_uploads.py:467`), so a resend of a stored file's handle answers `HELD_UPLOAD_UNAVAILABLE` (`held_uploads.py:136-138`). A redeem therefore sends only the unstored files. The reply leads with "Partly saved: N of M files are saved. The other files are kept as <ref>." It does not lead with "Not saved:".

### 14. Caps and failing open

Each caller scope has a row cap and a byte cap. The byte cap counts stored arguments plus pinned file bytes. Both are configuration (`EXOMEM_KEPT_WRITE_MAX_ROWS`, `EXOMEM_KEPT_WRITE_MAX_BYTES`), separate from the open-save caps, so a refusal never blocks queueing. At either cap the reply says "input not kept", and the service counts the event.

The kept write fails open within a bound. Today the intake's store wait is up to `_STORE_TIMEOUT_SECONDS`, 5 s (`write_intake.py:115`). The kept write uses its own bound of 200 ms, which fits the write budget. On a miss the reply says `kept: unavailable`, and the service counts the miss and alerts.

### 15. Supersede by target

A successful covered save computes its target key:

- for Records, from the result's `collection_id` and `item_key` (`records.py:847-849`);
- for other operations, from the declared target fields.

It then runs one point lookup on the intake index (scope, state, target key). It writes to the intake only on a match. A short-lived process first stats the intake store and makes no lookup when it does not exist. A kept row's target key is computed from its arguments when the row is written: the item key, or the natural key that the collection's schema derives. When neither can be derived, the row has no target key, and only a redeem or a dismissal closes it.

A match supersedes the row; it does not apply it. A later save to the same target need not carry the refused content: a refused edit that adds observation A can be followed by a successful edit that adds B. The superseded row keeps its arguments, leaves `unsettled_writes` and the notice, and stays in owner review as "a later save wrote the same target". A lookup that misses a row, for example because the row commits during the lookup, leaves the row open. Its entry then reads: "Not saved earlier: <title>. A later save may already hold it; check before you redeem."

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
| Kept | "Not saved: <reason>. Your input is kept as <ref>." The reply carries `kept: {ref, redeem}`, where `redeem` is the complete call |
| Partly saved | "Partly saved: N of M files are saved. The other files are kept as <ref>." |
| Not kept at a cap | "Not saved: <reason>. Your input was not kept, because <the cap>. Send the save again with the correction." |
| Keeping failed | "Not saved: <reason>. Evermatter could not keep your input this time. Send the save again with the correction." The reply carries `kept: unavailable` |
| Not settled in the wait | "Not saved yet. Evermatter will try again and tell you the outcome on your next call." |
| Uncertain past the wait | "Not confirmed yet: Evermatter is still finishing <title> and will tell you the outcome on your next call." |
| Outcome unknown | "Not confirmed: Evermatter cannot tell whether <title> was saved. Check whether it is there, then ask the person to settle it with the link below." |

None of these replies says saved or queued.

**The notice.** Every owner reply from the serving process, reads included, carries `save_notice` while the caller has unresolved failed saves. Unresolved failed saves are:

- failed rows;
- `kept` rows past their grace;
- outcome-unknown rows.

Applied, superseded and dismissed rows are not counted.

- With one such save, it reads "1 save failed: <title>. See review."
- With more, it reads "N saves failed and are kept; see review."

Rows that existed before this change count the same way, so they show until the owner dismisses them.

The notice is level-triggered. It comes from per-scope counts and the latest title that the drainer keeps in memory. The drainer loads them once at start with one bounded grouped query, and updates them on each row change. A reply therefore makes no intake read when nothing changed, which keeps reads inside `records-query`. There is no per-caller delivery mark: a notice given once would be lost with a reply that never arrived. If the start load fails, the notice reads "Evermatter could not check for failed saves; see review." The full `unsettled_writes` block stays on save replies and recall. Delegated sessions, stdio and the CLI get no notice.

### 18. Tool surface

Redeem adds one value to `manage_memory`'s listed operation enum. `settle` adds one value to the decision literal of `decide_review_item` (`public_tools.py:1154`), and the tool gains an optional `outcome` field. The `edit_record.record` and `edit_plan_item.plan_item` descriptions name the new identity forms. The listed tool surface has almost no room left in its byte budget (`src/exomem/tool_surface_contract.json`). The change trims other listed text by at least the bytes it adds, and the contract check proves it.

### Vocabulary

`custody`, `effect` and `target` live on operation entries, as data. Row states, effect kinds, refusal codes, argument forms and redeem phases are closed protocol values that the intake schema fixes. Coercion reads the declared field type from the collection schema. The change adds no word list, regex or keyed dict of vocabulary to code.

## Load target, latency budgets and measurement gate

The product's load target is 20,000 pages (`make-vault-store-canonical`, restated in `adopt-root-vault-layout/design.md:285`). The budgets come from `src/exomem/request_latency_contract.json`:

- `ordinary-write-warm`: p95 under 1000 ms over all terminal outcomes, contended and refused saves included (line 20);
- `records-query`: p95 under 100 ms, which the notice must keep.

This change trades contended-save latency for an outcome: a contended save may now take up to 8 s to answer. The measurement reports that change in p95; it does not hide it.

Added work per request:

- A successful keyed save writes its arguments into a claim insert that already happens, and clears them in a terminal update that already happens. It makes one indexed point lookup when an intake store exists.
- A refused covered save makes one intake upsert, bounded at 200 ms.
- A reply reads the notice from memory.
- The sweep runs off the request path, in bounded batches.

The intake gains indexes on (scope, command, argument digest), on (scope, state, target key) and on the claim key. A reply never scans rows.

The gate is a measurement:

1. Measure concurrent covered saves, with the drainer active, on a generated vault of 20,000 pages, with and without early receipts mode.
2. Group the saves into argument-size buckets up to 4 MiB. Include refused saves in the mix.
3. Measure before and after on the same instrument: `ordinary-write-warm` over all terminal outcomes, and `records-query` with the notice present.
4. Under the same load, count kept-write misses. The ceiling is 0.1% of refused covered saves. Above it, fix the bound or the store before release.
5. Keep the chosen shape (exit-time custody plus claim arguments plus the target lookup) when its p95 stays inside the budget.
6. Switch to synced write-ahead (an intake row before every covered call) if that stays within the same p95 margin, because it also covers unkeyed saves.
7. Drop the claim arguments or the target lookup if either moves p95 beyond the run's noise, and name the coverage that this loses.
8. If crash rows turn out common, measure a durable commit-gate marker for inline keyed saves. The gate already marks replays (`writer_lease.py:8937-8939`). The marker would give crash rows `committed: false`, at the cost of one synced write per save.

## Known gaps

- The exit-time write fails open. A miss says `kept: unavailable` and is counted.
- A covered save between 4 MiB and the 64 MiB MCP request limit (`governance/authorization_transport.py:64`, `write_intake.py:102`) is refused with nothing kept. Its reply says the input was not kept because it is too large to keep.
- A translate refusal (`public_surface.py:232-236`) raises before authorization and keeps nothing.
- An unkeyed save that crashes mid-call has no claim to carry its arguments.
- An unkeyed save's refusal is written by the seam on exit. A process death in between loses it, but the caller's connection dies too, so the caller keeps its copy.
- Crash rows of appends and updates wait for the owner.
- A file whose link was never fetched before a kept row's grace ends cannot be redeemed; the row asks for the file again.
- On a local install, an agent with shell access as the owner's OS user can run the settlement and dismissal commands.
- Cloud settlement and dismissal wait for the gateway's confirmation assertion.
- Under a store hold longer than 8 s, a save answers "Not saved yet".

## Alternatives rejected

- Synced write-ahead before measurement: the gate decides it on evidence.
- Early receipts for everything: every refusal would turn asynchronous, and the caller would lose the synchronous reason.
- Held candidates for every command: one store per command family.
- A separate journal: two owners for each attempt.
- An agent-settable "effect checked" flag on MCP: it would let an agent duplicate a non-repeatable write.
- A per-caller delivery mark for the notice: a notice given once is lost with a reply that never arrives.
- An in-memory target index: it is one more cache to keep correct, where a point lookup on an index already meets the budget.

## Prerequisites

1. Archive `unify-durable-write-receipts` before this change. Six of this change's MODIFIED blocks rest on that change's versions:
   - "The intake stays off the uncontended path";
   - "Queued saves land once, in arrival order";
   - "An acknowledgement-pending covered save names its receipt";
   - "Unsettled saves stay on every reply until their state settles";
   - "The unsettled block names how to clear a failed save";
   - "Callers can read a queued save's outcome".
2. Land the pending-batch outcome work first. It adds these scenarios to the `unify-durable-write-receipts` delta:
   - "A save that applies only part of its content settles failed" (`unapplied`, `SAVE_INCOMPLETE`);
   - "A save whose prepared basis moved is retried" (`COLLECTION_STORE_BASIS_MOVED`);
   - "A link value that names no page yet comes first".

   This change's MODIFIED blocks carry those scenarios unchanged.
