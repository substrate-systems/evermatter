## Context

The intake keeps a save's content only after the save reaches it: a queued save, a failed replay or a save that gave up at the head of the queue. A Records candidate refused for its content is held as a candidate file (`records.py:104-106`, `records.py:5589-5627`). Every refusal before the intake keeps nothing, and the content lives only in the agent's context:

- a typed tool's wire refusal (`public_surface.py:228-240`);
- an inline refusal while the vault is idle (`write_intake.py:2042-2046`);
- a busy save that the intake does not admit: no drainer, `queues_when_busy=False`, no idempotency origin, arguments over 4 MiB or a delegated session (`write_intake.py:2726-2798`);
- an intake that cannot write, and a full queue;
- a busy refusal raised before queueing (`certain_refusal`, `write_intake.py:1978`), which for Records also bypasses the held candidate (`record_memory.py:998-1040`);
- every Planning and note refusal, which never holds (`records.py:5573-5586`).

An inline save that times out keeps its idempotency key, digest and result for 600 s (`writer_lease.py:94`), never its arguments. A process that dies before the commit keeps nothing for an inline save. A failed file batch deletes its fetched bytes (`client_artifacts.py:450-470`), and a held upload expires after an hour (`held_uploads.py:51`).

## Goals and non-goals

Goals: every knowledge save that Evermatter refuses, or whose outcome it cannot confirm, keeps its full arguments durably until it is applied, superseded or dismissed. The caller learns the outcome in the reply whenever that reply still reaches it. A later failure shows in `unsettled_writes` and in owner review. An exact scalar mismatch is repaired.

Non-goals: authority refusals keep nothing. Two pieces of the same programme come from the pending-batch outcome work (`fix/keep-pending-batch-outcomes`), and this change does not specify them again:

- the result key `unapplied`, which ends a partly applied save as `failed` with its arguments;
- the retryable code `COLLECTION_STORE_BASIS_MOVED` at the real race sites.

## Decisions

### 1. Scope: knowledge saves, after authorization

Custody covers the knowledge-save commands that the intake already serves, and `save_evidence` with files. Each covered operation carries one attribute, `custody`, on its operation entry, next to `queues_when_busy` (`operation_entries.py:645-646`). No second command list exists in code. Other writes keep today's refusals.

Custody starts only after authorization. Today a typed write tool's wire refusal returns before authorization (`server.py:166-178`). The wire refusal will carry its grouped command, so it reaches `RenderedRefusalMiddleware`, which runs inside authorization (`server.py:194-200`, middleware order `server.py:1300-1314`). That middleware writes the row. A tool with two routes names the route its raw arguments select, or keeps nothing.

Authority refusals keep nothing: an invalid credential, the owner check, a session grant, egress and Cloud read-only (`writer_lease.py:9220-9238`). A Cloud read-only cell must not write, and the caller gets the refusal in the reply. Stored arguments drop `authorization_session_credential` (`authorization_transport.py:62`, `authorization_transport.py:613-616`). Rows stay owner-only (`write_intake.py:467-474`). A delegated session's refusal keeps nothing, because `recorded_scope` gives a non-owner no scope (`write_intake_access.py:149-162`). This last point is a decision that a reader may contest.

An `upload_files` hold that no save redeems is an input to a later save, not a save. It expires after one hour as today, and its reply states `expires_at` (`held_uploads.py:310-315`).

### 2. Endings

The seam is `_busy_write_intake` (`writer_lease.py:9244`). A covered call that leaves with a proven full apply writes no intake row. Every other exit writes one:

| Exit | Intake row |
|---|---|
| An uncommitted refusal (`committed: false`) | `kept`, with its arguments |
| A busy refusal (`ACCEPTED_REFUSALS`) while `queues_busy_refusal()` is true (`write_intake.py:622`) | The save is queued as today; no `kept` row |
| A busy save the intake cannot queue: unkeyed, signed-link files, `queues_when_busy=False`, no drainer | `kept` |
| The busy Records declared-value refusal (`record_memory.py:998-1040`) | `kept`; no queueing. A held candidate needs the boundary (`records.py:5265-5277`) |
| A busy file capture, `committed: null` (`client_artifacts.py:733-743`) | `kept`, marked `committed: null`; redeemable (below) |
| `MUTATION_ACKNOWLEDGEMENT_PENDING` or `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` in the serving process | An open receipt bound to the idempotency origin, marked possibly committed; the drainer settles it through that identity, as `unify-durable-write-receipts` does for covered saves |
| The same two codes on stdio and the CLI | Today's refusal. The claim carries the arguments: a late refusal writes its row (decision 4); a late commit needs no row; a process exit leaves an `executing` claim for the sweep (decision 5) |
| `MUTATION_OUTCOME_UNKNOWN` | `failed`, outcome unknown, with its arguments; the owner settles it (decision 7) |
| A result that names an unapplied part | `failed`, with its arguments, through the `unapplied` key of the pending-batch outcome work |
| Any exit inside an intake replay (`intake:<id>`) | None: the replay's own failed row is the only entry |
| An authority refusal | None |

A busy file capture now answers `committed: null`, because earlier files of the batch may have stored. Its row is kept and redeemable, not settled by the owner: a resend of the same files returns each stored file as `already_stored`, so a redeem cannot store a file twice.

No delivery signal decides an ending. `release_receipt` passes even for calls that the edge abandoned (`authorization_transport.py:775-790`, `authorization_transport.py:905-925`), and the CLI has no release point.

### 3. One row per attempt

For a keyed save, the idempotency store writes the `kept` row from the claim's arguments at the site where it deletes the claim of an uncommitted refusal (`writer_lease.py:4141-4152`), before the delete. A refusal raised before the claim exists (pre-queue refusals, admission) is written by the seam on exit, as for unkeyed saves.

Every write goes through one upsert keyed on the caller scope, the command and the digest of the stored arguments. A second identical refusal increments the row's count and records the latest refusal. So the seam's exit write is a no-op when the claim site already wrote the row, and identical attempts collapse into one entry. An open receipt and a `kept` row for the same idempotency identity never coexist: the second writer finds the first by that identity. A kept row found this way is the answer, because its refusal proved that nothing committed.

The reply carries the ref whenever the caller is still waiting. A `kept` row stays out of `unsettled_writes` for a grace equal to the implicit retry window, 600 s from its latest refusal (`writer_lease.py:94`). After the grace it counts until it is redeemed, superseded or dismissed.

### 4. A refusal after the caller's wait has ended

The recommendation assumed that work which the store thread finishes after `MUTATION_ACKNOWLEDGEMENT_PENDING` (`collection_store/runtime.py:1779-1786`) never passes the claim's delete site again. The code shows otherwise. A store-routed write runs the whole idempotent invocation inside the store request's work: `run` calls the dispatcher, and `server.call` runs `run` (`writer_lease.py:8238-8262`). A late uncommitted refusal of a keyed save therefore reaches the claim's delete site (`writer_lease.py:4141-4152`) on the store thread. The claim-site write of decision 3 is the completion hook for keyed saves. A late commit writes its terminal as usual and leaves no row.

An unkeyed save has no claim. For a covered unkeyed save, the caller registers a late-outcome callback on the store request before it raises the pending refusal. The registration happens under the queue's condition, after a check of `request.done`. The store thread calls the callback after it sets `done` (`collection_store/runtime.py:2566-2573`, and `collection_store/runtime.py:2287-2300` for acquisition requests). The callback writes the `kept` row from the arguments it captured, only for an uncommitted refusal. A record that missed the registration window is written by the caller itself, because `done` was already set. The callback runs off the request path and is bounded by decision 10.

### 5. Crash cover

A keyed save already inserts its idempotency claim before it runs, and the same transaction moves the claim from `reserved` to `executing` (`writer_lease.py:4245-4256`). The insert also stores:

- the arguments, up to 4 MiB, in the form of decision 6;
- the receipt vault root that the invocation was bound to, when it is an explicit receipt root (`writer_lease.py:6583`).

The terminal update clears both.

A dead-owner sweep runs in the serving process on its own 30 s timer, because the idle drainer waits up to 300 s. It also runs once at start. It reads before it writes and works in bounded batches. With no serving process, the next writer process runs one bounded sweep at start. That sweep reads only `executing` claims whose owner lock is provably free. Liveness stays fail-closed, as in the existing sweep (`writer_lease.py:3537-3560`).

The sweep never rewrites a claim. The existing sweep skips `executing` claims for the same reason. The claim waits for its own retry path, and its arguments stay with it. The intake row that the sweep writes names the claim key under a unique index, so a later pass skips the claim.

**Commit evidence.** `exact_commit_evidence` is a closure inside `LeaseManager.invoke`, bound to that request's receipt vault root and receipt key digest (`writer_lease.py:7176-7198`). Its body moves into one manager method that takes the root, the key digest, the expected command digest, the attempt id, the commit token and the commit secret. The invocation's closure calls that method with its bound values. The sweep calls it with values that it rebuilds from the claim:

- the root, from the claim's stored receipt vault root;
- the key digest, as SHA-256 of the claim key, the derivation of `writer_lease.py:6612`;
- the expected digest, attempt id and commit token, from the claim's columns;
- the secret, from `_unprotected_commit_secret` over the stored ciphertext (`writer_lease.py:3829`).

The method reads the receipt with `graph_sync.read_graph_commit_receipt`. A claim with no stored root has no evidence.

**Rule per claim.**

1. Evidence found: the intake records `applied`, and the row keeps no arguments.
2. No evidence: absence is not proof that nothing committed, because the reader treats absence as fail-closed. The sweep then reads the declared target (decision 8).
3. The target holds exactly the intended values: `applied`.
4. A create whose target is missing, read within the sweep window: `failed` with `committed: false`, redeemable.
5. Anything else: `failed`, outcome unknown, with the arguments kept, for the owner (decision 7).

**The sweep window bounds the create rule.** A create that applied and was then deleted or renamed also leaves its target missing. Step 4 applies only when the sweep reads the target within the window W after the claim became `executing`. W is two sweep intervals plus the mutation timeout (`EXOMEM_MUTATION_TIMEOUT`, 5 s by default, `writer_lease.py:2249`). A delete or rename would then have to happen within W of the create, by a writer that never saw the create's reply. A claim older than W, such as one found at start after a long stop, stays outcome unknown for the owner. A negative age, from a clock step, counts as outside W.

### 6. Redeem

`redeem_save` is one write operation on every generated surface. It takes `ref` and `overrides`.

- It applies the scope check of a receipt read (`row_matches`, `write_intake_access.py:376`).
- Each row stores one argument form and records which. A row stores the wire form wherever a typed tool spells the call (`WireTool.spell`, `public_tools.py:96`): every middleware row, and every claim or seam row whose call a typed tool spells. The typed tool layer puts the spelled wire arguments in the request context, where the claim insert and the seam read them. A row stores the leaf form only for calls that no typed tool spells: the CLI, REST and door operations. `retry_with` and the overrides use that row's names, so wire and leaf names never mix.
- The server merges the overrides, and a null removes a field (`records.py:5652`). It validates the merged call with the tool's own wire model and argument rules, and runs it under a new identity.
- A refusal names every failing field, not only the first. Today `_wire_refusal` reports only `errors()[0]` (`public_surface.py:404`). One redeem can then fix all of them.

**Once only.** The redeem moves the row from `kept` or `failed` to `redeeming` in one conditional update. That update records the redeem key and the redeem's owner attempt, whose owner lock the redeeming process holds. The redeem key is the ref plus a digest of the canonical overrides. The merged call runs as a keyed save under an identity derived from that key, so it has its own claim and its own crash cover. The same redeem sent twice returns the first outcome. A different redeem while one runs gets a retryable busy refusal. A success closes the row as `applied` and clears its arguments. A refusal returns the row to `kept` with the new refusal. The redeem's own exit writes onto that row, never a second row.

**A redeem whose process dies** leaves its row `redeeming`. The sweep handles such a row once the redeem's owner lock is provably free:

1. No claim exists under the redeem key: the claim was never inserted, or an uncommitted refusal deleted it. The row returns to `kept`.
2. The claim is terminal: the sweep applies its outcome to the row, as a live redeem would.
3. The claim is `executing`: the rule of decision 5 applies to it.

**A redeem against a closed row.** For an `applied` row, the row's own redeem key replays its first outcome. Any other redeem answers that the save is already applied, names the outcome's ref and writes nothing (`mutated: false`). A dismissed row no longer exists. Its ref answers "not found", the same answer as a ref that never existed. A superseded row stays redeemable, because the later save need not have carried its content.

This interface follows the pick-by-problem row "Tool arguments are malformed or required fields are absent" of the engineering primary-source roster. Its sources are the providers' function-calling guides ([OpenAI function calling](https://platform.openai.com/docs/guides/function-calling), [Anthropic tool use](https://docs.anthropic.com/en/docs/build-with-claude/tool-use)) and [Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents). They ask for strict schemas, an error that names every field to change, and one obvious operation instead of a sequence of steps. `redeem_save` takes the ref and the corrections only, so the agent never re-sends content that it may have lost.

### 7. The owner settles rows whose outcome is unknown

Agents cannot redeem outcome-unknown rows: crash rows that the target rule could not settle, and `MUTATION_OUTCOME_UNKNOWN`. Take an append or update that cannot be safely repeated. Neither the receipt nor the target's current state tells "not applied" from "applied, then changed again". A wrong automatic call duplicates a write. A flag that an agent could set would let an agent cause that duplicate.

The settlement is an owner review decision in two steps.

1. **The agent prepares.** `decide_review_item` takes the row's ref, the decision `settle` and an outcome, `landed` or `not_landed`, with `why`. The call records a prepared settlement on the row and changes nothing else. Its reply gives a sentence for the person and a confirmation link. The link is single-use, bound to the row id, the row version and the outcome, and expires after 24 hours. A new prepare issues a new link.
2. **The person completes.** No MCP tool, REST command or bearer credential completes a settlement. The person completes it on a surface that the agent's credential does not reach:
   - A personal service with interactive sign-in, local or remote, serves the confirmation page. The page requires a fresh browser sign-in, the same upstream sign-in and consent binding cookie that a new connector grant needs (`session_oauth.py:463-471`). The completing request is a form post bound to that browser transaction. The route refuses MCP tokens and REST keys.
   - A Cloud cell has no browser sign-in of its own. The person confirms in Cloud Home under the Cloud sign-in. The cell accepts the completion only with a gateway-set confirmation assertion for that row, version and outcome. The gateway sets it only after the Home confirmation, and never forwards a caller's copy, as with the other gateway headers. The grant identity `x-exomem-app-id` grants no authority (`cloud_cell.py:45`) and stays that way. Covered Cloud settlement waits for that gateway assertion.
   - A local install also has the CLI: `evermatter intake settle <ref> --landed` or `--not-landed`, beside today's `evermatter intake dismiss <ref> --effect-checked` (`write_intake.py:3814-3819`). An agent that runs shell commands as the same OS user can run these commands too. That limit already applies to `--effect-checked`, and it is named under known gaps.

The confirmation page shows the row's title, the command, the stored arguments, the agent's `why` and the target's current state, read when the page renders. `landed` closes the row as applied and clears its arguments. `not_landed` turns the row into a `failed` row with `committed: false`, which the agent can redeem. The row's `unsettled_writes` entry tells the agent to check whether the save landed and to give the person the link or the command.

### 8. A later save to the same target supersedes a kept row

Each covered operation declares its target fields on its operation entry, as data, next to `custody`:

- a note: its title or page;
- a row: its collection with its natural key or item id;
- a plan item: its collection and key;
- a Source: its title or source identity;
- an Evidence item: its scope, category and name;
- an episode: its id.

For Records, a successful save's target key is the resolved natural key from its result: `collection_id` with `item_key` (`records.py:847-849`). A `kept` row's target key comes from its arguments when the row is written: the item key, or the natural key that the collection's schema derives from the values. When neither can be derived, the row has no target key and only redeem or dismissal closes it.

A process keeps an in-memory index of open `kept` rows by scope, command and target key. The index loads lazily, never at CLI start:

- The serving process loads it on the first lookup and then updates it on each kept write and each close.
- A short-lived writer process checks first whether the intake store exists, with a file stat, and stops there when it does not. Otherwise it runs one indexed point lookup on the intake's target index.

The per-scope row cap (decision 10) bounds the index. A successful save looks up its own target key and writes to the intake only on a match.

A match supersedes the row; it does not apply it. A later save to the same target need not carry the refused content: a refused edit that adds observation A can be followed by a successful edit that adds B. The superseded row keeps its arguments under the retention rule (decision 11). It leaves `unsettled_writes` and stays in owner review as "a later save wrote the same target". Another process's save can miss a match, so the row stays open. Its entry then reads: "Not saved earlier: <title>. A later save may already hold it; check before you redeem."

### 9. Files

A `kept` or `failed` row is redeemed under a new identity, so it needs no argument digest. It keeps a signed download link only until the grace ends, then drops it. Reading each provider's expiry would put a provider list in code. A file not fetched by then cannot be redeemed, and the row says to attach the file again. Open receipts keep their links, because their settlement matches the argument digest. Pending Source receipts store links today, which is existing debt.

When a covered save fails after it staged a fetched or held file, the file becomes a pinned hold instead of being unlinked or expiring (`client_artifacts.py:450-470`, `held_uploads.py:51`). A pinned hold leaves the session quota: the 16-hold count (`held_uploads.py:60`), the byte bound and the session binding. It is bound to the row's scope instead. It counts against the byte cap of decision 10, and redeem or dismissal releases it. The upload's status record says that the file is kept with the save's ref and has no hold expiry. The row names the file, so `unsettled_writes` lists it.

### 10. Caps and failing open

Each caller scope has a row cap and a byte cap. The byte cap counts stored arguments plus pinned file bytes. Both are configuration (`EXOMEM_KEPT_WRITE_MAX_ROWS`, `EXOMEM_KEPT_WRITE_MAX_BYTES`), separate from the open-save caps, so a refusal never blocks queueing. At either cap the reply says "input not kept", and the service counts the event.

The exit-time write is fail-open and bounded. Today its store wait is up to `_STORE_TIMEOUT_SECONDS`, 5 s (`write_intake.py:115`). The kept write uses its own bound of 200 ms, which fits the write budget. On a miss the reply says `kept: unavailable`, and the service counts the miss and alerts.

### 11. Retention (operator decision, 2026-11-30)

A refused save's content is kept until the owner dismisses it in review. Identical attempts collapse into one entry. A per-login cap stops new entries, and its reply says that the input was not kept. Dismissal deletes the row and releases its pinned bytes, as `evermatter intake dismiss` does today (`write_intake.py:3792-3837`).

### 12. Exact scalar coercion

Coercion runs inside the shared collector `_collect_schema_issues`, behind a flag that only append and update set, Planning triage included. It applies only to the fields that the call writes. `supplied_value_refusal` (`records.py:4777-4790`) passes the same flag. Revalidation of stored values passes no flag (`records.py:2995`, `records.py:3190`, and `collection_store/writer.py:2470` under revise).

A value is coerced only when three conditions hold:

1. The declared `FieldSpec.type` names the target type.
2. The supplied JSON type differs from it.
3. Converting the result back gives exactly the supplied value.

The allowed conversions are: an integer (not a boolean) to a string; canonical integer text to an integer; an integral float up to 2^53 to an integer; JSON-number text to a number; and a scalar to a one-item array. Enum values are never case-folded, and every other mismatch stays refused. The reply reports `coerced: [{field, supplied, stored}]`.

This follows the same roster row as decision 6: the providers' guides expect that a model sometimes sends a mistyped argument, and an exact repair costs the agent no round trip. The rule reads only the type that the collection's schema declares, so it adds no vocabulary to code.

### 13. The reply

Each reply leads with a sentence that the agent can repeat to the person as it stands. Codes, request ids and the row's internal state go in the diagnostics part. This follows AGENTS.md, "Make correct agent behaviour the default".

- Kept: "Not saved: <reason>. Your input is kept as <ref>. Send the correction with the redeem call below." The reply carries `kept: {ref, redeem}`, where `redeem` is the complete `redeem_save` call.
- Not kept at a cap: "Not saved: <reason>. Your input was not kept, because <the cap>. Send the save again with the correction."
- Keeping failed: "Not saved: <reason>. Evermatter could not keep your input this time. Send the save again with the correction." The reply carries `kept: unavailable`.
- Outcome unknown: "Not confirmed: Evermatter cannot tell whether <title> was saved. Check whether it is there, then ask the person to settle it with the link below."

None of these replies says saved or queued. A real-model check must show that agents report such a save as done less often than with today's refusal. That check is paid spend, so it waits for the operator's approval (task 9.1).

### Vocabulary

The `custody` attribute and the target fields live on operation entries, as data. Row states, refusal codes and argument forms are closed protocol values that the intake schema fixes. Coercion reads the declared field type from the collection schema. The change adds no word list, regex or keyed dict of vocabulary to code.

## Load target, latency budget and measurement gate

The product's load target is 20,000 pages (`make-vault-store-canonical`, restated in `adopt-root-vault-layout/design.md:285`). The latency budget is `ordinary-write-warm`: p95 under 1000 ms, refusals included (`src/exomem/request_latency_contract.json:20`).

Added work per request:

- A successful keyed save writes its arguments into a claim insert that already happens, and clears them in a terminal update that already happens. It also makes one in-memory index lookup in the serving process.
- A refused covered save makes one intake upsert, bounded at 200 ms.
- The sweep runs off the request path, in bounded batches.

The intake gains indexes on (scope, command, argument digest), on (scope, state, target key) and on the claim key. A reply never scans rows.

The gate is a measurement, not a question:

1. Measure concurrent covered saves, with the drainer active, on a generated vault of 20,000 pages.
2. Group the saves into argument-size buckets up to 4 MiB.
3. Measure before and after on the same instrument, against `ordinary-write-warm`.
4. Keep the chosen shape (exit-time custody plus claim arguments plus the target lookup) when its p95 stays inside the budget.
5. Switch to synced write-ahead (an intake row before every covered call) if that stays within the same p95 margin, because it also covers unkeyed saves.
6. Drop the claim arguments or the target lookup if either moves p95 beyond the run's noise, and name the coverage that this loses.
7. If crash rows turn out common, measure a durable commit-gate marker for inline keyed saves. The gate already marks replays (`writer_lease.py:8937-8939`). The marker would give crash rows `committed: false`, at the cost of one synced write per save.

## Known gaps

- The exit-time write fails open. A miss says `kept: unavailable` and is counted.
- An unkeyed save that crashes mid-call has no claim to carry its arguments.
- An unkeyed save's refusal is written by the seam on exit. A process death in between loses it, but the caller's connection dies too, so the caller keeps its copy.
- Crash rows of non-repeatable appends and updates wait for the owner (decision 7).
- A file not fetched before a kept row's grace ends cannot be redeemed; the row asks for the file again.
- On a local install, an agent with shell access as the owner's OS user can run the settlement CLI.
- Cloud settlement needs the gateway's confirmation assertion before it is available.

## Alternatives rejected

- Synced write-ahead before measurement: the gate decides it on evidence.
- Early receipts for everything: every refusal would turn asynchronous, and the caller would lose the synchronous reason.
- Held candidates for every command: one store per command family.
- A separate journal: two owners for each attempt.
- An agent-settable "effect checked" flag on MCP: it would let an agent duplicate a non-repeatable write.

## Prerequisites

Archive `unify-durable-write-receipts` before this change. This change's MODIFIED blocks "The intake stays off the uncontended path", "Unsettled saves stay on every reply until their state settles" and "The unsettled block names how to clear a failed save" rest on that change's versions. The `unapplied` result key and `COLLECTION_STORE_BASIS_MOVED` come from the pending-batch outcome work and must land first.
