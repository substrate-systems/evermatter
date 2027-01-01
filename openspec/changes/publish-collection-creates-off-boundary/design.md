## Context

This design moves the replica copy of a routine collection create off the vault boundary. It reuses the coalesced publisher (A9) that already publishes ordinary writes. See `proposal.md` for the problem.

The current code path, verified against `main`:

- `admission.create_new` and `admission.resume_local` hold `manager.consistency_guard`, the vault boundary, across `_resume_locked`.
- `_resume_locked` calls `_publish_current_epoch`. That function sets `deadline = time.monotonic() + 30` and runs the orderly `replica.publish_replica` under the boundary, which `_alone` serialises against any concurrent copy.
- A durable create intent withdraws admission in two places: the `finally` of `create_new` and the start of `_resume_locked` set `runtime._admitted_token = None`. `reporting_ready` then fails, so every store request, a resent create included, refuses at its checkout. `_routed_store` refuses with "a collection create is still publishing".
- A resent create reaches `_replay_create`, which walks the chain from genesis. With a pending intent it then calls `_recover_create`, which walks it again, and `_resume_locked`. All of this runs under the boundary.
- `StoreServer._create_tick` runs on the store thread and calls `resume_local` again one idle interval after each `pending` result.
- The coalesced publisher, `runtime._Publisher.tick`, calls `manager._publish_collection_store(token, deadline=now + 30, ...)`. That call reaches `replica.publish_replica_concurrently`. It copies a pinned snapshot outside the boundary and holds the boundary only for brief witnessed steps. The deadline still stops the outside copy after 30 s. `tick` runs only while `reporting_ready(token)` holds.
- When a concurrent publication resolves its ready phase, `replica._Publisher.resolve` renames the installed replica aside and hashes it outside the boundary. For that time, the installed replica name is absent. `settle_installed` records divergence when it finds the name absent.
- The cutover (`_install_marker`, then `_upgrade_marker`, view publication and the intent cleanup) runs `chain.verify_store_chain`, which recomputes every head from genesis. It also runs `_require_create_file_ownership`, which discovers every declared manifest, and a coordinator fence read. `_upgrade_marker` can scan the projection rows through `authority.require_projection_ownership`.
- `ownership._canonical` refuses as unavailable for any pending create when the caller passes a `check`. Title lookup (`title_lookup`) and the governed SQL title refresh pass one. Without a `check`, the proof only removes the intent's participants from the admitted set.
- `_settle`, for a same-instance re-admission (action `admit`), admits when publication is `held` and the replica lacks no import original. It refuses `retry_pending` as `COLLECTION_STORE_FLUSH_PENDING`. `replica._outcome` maps a deadline, a cancellation, a file system error, unknown workspace contents and an identity change all to `retry_pending`.
- `takeover.replica_adoptability` refuses `COLLECTION_STORE_SYNC_PENDING` for a replica that carries a create intent whose target is not the current marker. Takeover and offline archive validation share it.
- `takeover._restamp` runs on every adoption and continuation in place. It gives the store a new instance and lease epoch, and it deletes the pending create intent with the published head, epoch, pending publication and held keys.
- A truncating checkpoint closes the reader gate for up to one read lifetime. While an older snapshot holds frames, the truncation cannot finish, and the store thread retries it after one read lifetime and a back-off.
- `connection.oldest_pin` sees only the snapshots that `connection.pinned_read` registers, and only the page store's reads register one. The publisher's copy (`snapshot._collection_fill`) registers none.

The urgent stopgap on a separate fix makes four changes:

- It retires a workspace whose only entry is its own empty stage.
- It refuses a create before it writes while kept entries hold publication, and names the owner's step while such a hold stands.
- It backs off a pending create's resume with a wait that doubles up to a cap.
- It grows the deadline of each later resume under the boundary up to a cap of minutes.

This change keeps the first two and removes the last two from the routine create path.

## Goals and non-goals

Goals:

- While a routine create is pending, only its own collection waits. Other writes commit and reads go on.
- The outside copy finishes on a loaded host, however long the copy takes below a runaway ceiling.
- The marker never names a collection that the installed replica lacks.
- The cutover holds the vault boundary only for checks that copy nothing and walk no chain, and a resent create holds it for indexed reads unless it cuts over.
- A same-instance re-admission never waits on a copy that only ran out of time.
- A call that creates a collection from its first row never loses that row and never reports it as saved when it is not.

Non-goals:

- A first enrolment, a supersede, or a create in a new store instance or lineage. Each still publishes under the boundary before admission. None of them has an admitted tenure whose writes it would hold.
- The release, stop and export flushes, and the served import's finish (see Deferred).
- A smaller or incremental replica.

## Placement of the delta

The requirement that this change narrows is "Collection store snapshots are consistent and portable". Its bootstrap sentence reads: "Before admission, a token-bound bootstrap state SHALL ... prevent ordinary checkout ... until that evidence is reconciled with the validated local chain and initial publication is durable." That requirement is not in `openspec/specs`: the active change `move-structured-collections-to-sqlite` adds it. Three placements were possible:

1. Edit the active change. Rejected: its requirement and design would describe behaviour that has not shipped, so it could no longer close on its shipped evidence.
2. Put a MODIFIED block of that requirement in this change. Rejected: the block must copy the whole requirement, about a hundred lines of text and scenarios that the active change still edits. This change could also archive only after that change archives, so a task-complete change would wait as archive debt.
3. Put ADDED requirements in this change, each naming the text that it narrows. Chosen.

Four ADDED requirements narrow existing text, and each one names the requirement and the sentence or scenario that it narrows:

- "A routine collection create keeps the admitted tenure" narrows the bootstrap sentence for a routine create.
- "A pending create recovers from each crash point" narrows it for a same-host restart. A restart is before admission for its new token.
- "A same-instance re-admission does not wait for a copy that runs out of time" narrows it for a re-admission whose copy only ran out of time.
- "An empty stage does not hold publication" narrows the scenario "Interrupted replica publication is recoverable". That scenario keeps every stage that no proof covers.

When both changes are archived, the canonical spec holds the general rule and its named exceptions side by side. The other ADDED requirements state new behaviour that no existing sentence covers.

The design of the active change records the earlier dark create tranche as a numbered sequence (§16 A5). For a routine create, this design replaces three of its steps:

- Step 2: the token-bound bootstrap state no longer gates a routine create, because its tenure stays admitted (D1).
- Step 4: "publish through the current validated head" becomes one short orderly attempt, then the coalesced publisher outside the boundary (D2, D3).
- Step 5: "recheck ... current head" becomes the covering-head check (D4, D5).

The record stays as written, because it describes the earlier checkpoint.

Found while placing the delta: the active change `add-collection-query-engine` carries a MODIFIED block of the same requirement that predates the A5 revision. It lacks the bootstrap and marker installation text. That is existing debt in that change, which this change does not touch.

## Decisions

### D1. A routine create keeps the tenure admitted

A create is routine when its intent kind is `create`, the coordinator fence is enrolled, the intent has an `expected_marker`, it has no `supersedes`, and it runs in the store instance that the tenure admitted. A create that starts a new store instance or lineage is not routine. An adoption that keeps a routine create's intent (D9) hands the create to the adopted tenure, because the intent names no instance.

For a routine create, `create_new` and `_resume_locked` no longer clear `_admitted_token`. Under the boundary, the request commits the collection and its intent as before. It then runs the existing preparation checks: `_recover_create`, `_verify_acquisition`, the compatibility descriptor, the SQLite-only floor and `_require_create_file_ownership`. The tenure's head reporting and renewal go on.

A non-routine create keeps today's path. It clears admission and publishes before its marker.

### D2. The request makes one short attempt, and a replay makes none

After its preparation, the request makes one call to `_publish_current_epoch` under the boundary. The attempt's deadline is what remains of the vault's mutation timeout since the request took the boundary. When nothing remains, the request skips the attempt. A write that waits for the boundary then waits no longer for the attempt than for the request's other steps. If that attempt publishes a head that covers the create, the request cuts over (D5). Otherwise it answers `pending` and marks the coalesced publisher due now.

The attempt keeps a create on a small store finishing in its own request. On a large store, it costs at most the rest of the mutation timeout, once for each create. Waiting on the store thread for the outside copy instead would stall every queued store request.

The request's other steps under the boundary are not bounded by that deadline: the chain walks of the preparation, the manifest discovery of the ownership check, and the cutover's hash. They are existing debt that the drill measures (see Debt).

A replay of a pending routine create makes no publication attempt, walks no chain and never waits on the coordinator: it checks the acknowledged head (D11). Agents resend a create after a `pending` answer, and with the tenure admitted each resend reaches `create_new`. Before `_replay_create`, `create_new` checks with indexed reads whether a pending create intent carries the request's id. If one does, the replay reads coverage as D4 does. It cuts over when the replica covers the create, and otherwise answers `pending` at once.

The `pending` answer says that the create is committed and that the caller need not send it again. It names what the new collection waits for (D6). The request gives it only once the coordinator has acknowledged a head that covers the create (D11).

### D3. The outside copy has a runaway ceiling, not a 30 s deadline

`_Publisher.tick` passes a named ceiling, `PUBLISH_CEILING_SECONDS = 30 * 60`, in place of `now + 30`. A comment gives its basis: the ceiling ends a stuck copy, not a slow one, so it sits far above the copy time of a production-sized store under load. The drill checks that margin. The ceiling also bounds how long one copy's snapshot holds write-ahead log frames.

The copy already stops on these events:

- a lost lease, at its next check once lease renewal clears the token (`validate_fencing_token`);
- a service stop or a token change (`cancelled`);
- an orderly publication in the same process that needs the vault alone (`_Serial.waiters`).

The private verification copy (`_private_copy_metadata`) passes only a deadline to `held_fs.copy` today. It also takes the cancellation check, so a stop or an orderly waiter ends it without waiting for the ceiling.

A copy that stops must retire its own stage while the coordinator confirms the lease. After a lost lease, the stage stays for the next owner, whose recovery proves and retires it. A copy that stops before it writes can leave an empty stage. The stopgap's empty-stage retirement removes it, and this change states that rule as a requirement. With the ceiling in place, a stopped copy becomes the common case on a loaded host, so T3 proves that repeated stops leave no kept workspace. The limit does not grow after a failure. The publisher's existing pause between failed attempts stays.

The reader gate serialises the decision to truncate with the start of a copy. A copy registers before it pins the snapshot. A checkpoint that sees an active copy runs passively. A copy that arrives after truncation has started waits for the gate to reopen and checks its deadline and cancellation while waiting.

The publisher's copy registers its read snapshot with `connection.pinned_read`, under one fixed holder label. While a pin with that label is open on the store, whatever its age, the store thread does not attempt a truncating checkpoint. Such an attempt cannot finish while the snapshot holds, and each retry closes the reader gate to new reads for up to one read lifetime. Passive checkpoints go on. The checkpoint record then names the copy as the oldest reader when it is.

This change builds on the stopgap's empty-stage retirement and its refusal before a create writes. If either has not merged when implementation starts, the implementation carries it.

### D4. The store thread checks coverage before it takes the boundary

For a routine create, `_create_tick` reads these facts from `store_meta` and `txns` through the head reader, without the boundary:

- the published head, its lease epoch and its intent digest;
- the pending publication record, if any, and its phase;
- the commit sequence of the create's transaction.

It calls the cutover only when all of these hold:

- the published head's sequence is at or after the create's;
- the published epoch and intent digest match the live store;
- no publication is recorded, or the recorded one is still in its staging phase.

Otherwise it returns after the idle interval. A copy that is still running is not a failure, so nothing backs off. A publication in its ready phase can rename the installed replica aside outside the boundary, so the cutover never runs then.

After a restart, the installed replica can cover the create at the previous lease epoch. D4 then waits for the publisher's next copy, which publishes again because the epoch changed. It never takes the boundary to find the mismatch.

A failed cutover logs its cause and checks again after the retry interval. Examples are a marker conflict, lost custody or a fence change. The new collection's requests refuse with the failure's own code until then (D6). A non-routine create keeps its orderly resume and the stopgap's capped back-off, because each of its resumes still holds the vault boundary.

### D5. The cutover checks a covering head, not the live head

Under the boundary, the routine cutover checks these conditions:

1. The token, the fence binding and the marker preimage are as `_install_marker` checks them today.
2. The facts of D4 still hold. The publisher records its ready phase only inside a witnessed boundary step, so no publication can enter that phase while the cutover holds the boundary.
3. The published head is in the live chain. `admission.holds_head` checks it with one indexed read of `txns`.
4. The installed replica's bytes hash to the recorded digest. The cutover hashes the installed name directly. It does not call `settle_installed`, which records divergence for an absent name.
5. The cutover records the compatibility floor before it can route SQLite storage. A restart can skip the original request's preparation.
6. Before replacing the old marker, `_require_create_file_ownership` still proves that the new collection's namespace is separate from every declared manifest.

When a check fails, the cutover leaves everything unchanged and D4 checks again later. It never stops or waits for a copy, and it never records divergence. A foreign replica is still found by the publisher's next check-then-swap, which records the divergence as it does today.

The cutover then replaces the marker file and flushes its directory. A retry that finds the target already visible checks the installed bytes and token again. It flushes the file and directory because a rename can survive a failed flush. Only then does the writer clear the intent in one store transaction. It replaces each `verify_store_chain` walk with lookups of the two heads that it relies on: the published head and the create's transaction. This tenure verified the chain at admission, and only its own writer has appended to the chain since then.

The cutover no longer publishes the new collection's views. `authority.projection_eligible` admits them once the marker names the collection, and the store thread's view pass publishes them.

The hold copies nothing and walks no chain. It still includes one coordinator fence read, one hash of the installed replica, the manifest discovery of the ownership check, the marker replacement, and the projection ownership scan of `_upgrade_marker` when the marker's ownership changed. The hash grows with the store, and the discovery and scan grow with the declared collections and their rows. Nothing bounds those parts, so this design makes no promise about their length. The drill measures each part against the mutation timeout (see Debt).

### D6. Only the new collection waits

While a routine create is pending, a request for the new collection refuses with the code of what it waits for:

- `COLLECTION_STORE_BUSY` while a copy can still finish. The text says that the collection's publication is finishing.
- `COLLECTION_STORE_PUBLICATION_HELD` while kept entries hold publication (`replica.standing_hold`). The text names the entries that the owner must delete, as the stopgap's text does. No retry finishes the create before that.
- The failed cutover's own code, such as `COLLECTION_STORE_MARKER_CONFLICT`, after a cutover failed. The text says what changed.

One function, `admission.create_wait`, reads that code and cause. The create's own warning and a resend's warning embed the refusal built from it, so each names the code and cause that its collection refuses with. A warning says that the call need not be sent again and never asks for a retry. It names the code first and the cause last, because a compact or replayed answer cuts each warning to a bound. The store thread records a cutover failure only while the intent it failed is still pending, and clears it when a new intent commits or no intent is left. So a failure never reaches a later create.

With the tenure admitted, `preview.selected_writer` would otherwise refuse that request as `COLLECTION_STORE_UNAVAILABLE`, which hides the reason. It refuses as it does for a served import's finish, with the create's code and text. Before it refuses, a request whose identity and request hash name a committed transaction of the new collection replays as `pending`, so a resent first row answers as D11 says.

The other operations behave as follows:

- Another create, with a different idempotency key, refuses before it writes with the code that a request for the new collection gets. The store holds one intent at a time. Its own text says that another collection is still being set up and that this call saved nothing; while the code is `COLLECTION_STORE_BUSY`, it asks for a retry shortly. The caller's own collection does not exist, so the new collection's text would mislead it. With the tenure admitted, `_CreateAdmission.check` would otherwise answer the non-retryable `COLLECTION_STORE_CREATE_CONFLICT`. Today the withdrawn admission refuses it at its checkout with `COLLECTION_STORE_BUSY`.
- A served import apply, an export and a migration refuse before they write, through their existing pending-intent checks.
- The owner's narrowing rollback keeps its existing pending-create path. It rechecks the create's fence and marker binding, then disables the slice. The create tick does not resume while the slice is disabled, so the create waits until the owner enables the slice again.
- A title lookup and the governed SQL title refresh go on. `ownership._canonical` with a `check` removes the intent's participants from the admitted set, as the path without a `check` does. It still refuses for a migration or an export intent.
- No view of the new collection appears before the marker names it. This already holds: `authority.projection_eligible` admits a view only for an admitted collection, and the proof removes a pending create's participants. T1 asserts it, and no new code is needed.

### D7. A restart with a routine create pending re-admits the tenure

`_routed_store` runs before `takeover.decide`, so it cannot know the takeover's action. For a served routine create whose intent status is `pending` or `marker_admitted`, it no longer refuses. A pending intent blocks any other takeover unless D9 proves that the same adoption already installed its copy. A same-instance re-admission admits every collection except the new one, and the store thread finishes the create (D4, D5). A pending non-routine create keeps today's refusal.

### D8. A same-instance re-admission admits when its copy only ran out of time

`PublicationResult` records whether an attempt stopped at its time limit or was cancelled. These places set it, and `_settle` never matches the reason text:

- the publisher's own deadline and cancellation checks (`_progress` and the staging checks);
- a cancelled snapshot (`COLLECTION_SNAPSHOT_CANCELLED`);
- a held file copy that reaches its deadline, which each `held_fs` backend raises as `OSError` with `errno.ETIMEDOUT`;
- the cancellation check that D3 adds to the private verification copy.

The coordinator must already hold a head for this very instance. An interrupted restore can install the new identity before recording its first head. That identity still waits for publication even if takeover returns `admit`. A missing head cannot prove earlier admission. The same check now also applies to a held publication, which earlier admitted without it: without a head, it refuses with `COLLECTION_STORE_PUBLICATION_HELD` until the owner deletes the kept entries and a copy publishes.

The flag comes from the `ETIMEDOUT` error number, a closed protocol value, not from the message. In `_settle`, for action `admit` only, such a `retry_pending` result admits as `held` does. Under the report lock it calls `session.require(token)` and `record_admission`. It keeps the existing guard: a replica that lacks an import original refuses. It then marks the publisher due now. The live store runs ahead of the replica, as it does between coalesced publications.

These outcomes keep their refusals:

- any other `retry_pending` cause, such as a file system error, unknown workspace contents or an identity change, because it can point at a fault that a later copy will not fix;
- `adopt` and `continue`, because the replica must carry a new tenure's lineage;
- `diverged` and `custody_unverified`;
- a lost lease, through `session.require(token)`.

### D9. An adopter or a restore finishes a routine create

Under D1, every coalesced publication made while a create is pending carries the create's intent. Today `takeover.replica_adoptability` refuses such a replica unless the marker is the intent's target, and the owner has no step that clears it. So a restore from such a replica would refuse until the original host finished the create.

An adopter or a restore therefore also accepts a replica that carries a routine create's intent when the current marker is the intent's expected marker. The replica carries the create's transaction, because the intent and the collection commit together. A replica whose intent names neither the current marker as expected nor as target still refuses with `COLLECTION_STORE_SYNC_PENDING`.

Accepting the replica is not enough, because `takeover._restamp` deletes the intent on every adoption and continuation in place. Without the intent, ownership would admit the collection with no cutover, so `_require_create_file_ownership` would never run. The marker would also never gain the collection's entry, and `replica.file_writer_marker` would never relax the file fence again. The restamp keeps the routine create intent at either marker and drops the old publication keys. A visible target can still lack a durable directory entry. The adopter republishes under its own epoch, verifies coverage, flushes the target and only then clears the intent.

A restart can find the newly installed instance before the coordinator has received its first head. The ordinary takeover checks still apply. The current epoch can match only for the same installed instance with proof of its own swap. A later epoch always refuses. Under the boundary, recovery checks the store, head, exact routine intent and its expected or target marker. The canonical replica supplies one of two proofs.

1. Before publication, the live lineage extends the staged lineage by exactly the installed instance at that head. Its predecessor digest matches the staged bytes.
2. After replacement, the staged and live instances and lineages agree. The last adoption is at this head. The published digest or the ready record binds the installed bytes.

The canonical name can also be absent between the two renames. Only a ready publication of that exact installed instance, head and epoch can recover this gap. The local chain and adoption lineage must include the recorded predecessor. Recovery checks the creation receipt and runs the existing publisher only for that intent. It verifies the workspace identity, displaced predecessor and staged bytes before completing the swap. If the stage has gone, it can restore the verified predecessor. Neither outcome admits the store. A new takeover decision stages the resulting replica and requires one of the two proofs above.

Recovery keeps the installed instance and uses normal publication recovery. A different intent, lineage or replica cannot use this route. The adoption's admission publication must be durable before admission, as for every adoption. It records the published head, epoch and intent digest that `_restamp` deleted. The intent names no store instance, so after admission the create is routine for the adopted tenure. The store thread then finishes it by D4 and D5.

`_restamp` rewrites stored metadata, so this part of the change is a stored-data surface for review.

### D10. The empty-stage rule becomes a requirement

The stopgap lets a lease-holding publication remove a workspace whose only entry is the stage that its own token names: a regular file with one link, no SQLite companion and a blank or missing first page. SQLite's rollback of a stage leaves a file of zero bytes, and a kill before the copy's commit leaves one with a blank first page, and its content can never prove whose copy it was. No spec text covers this rule, and the scenario "Interrupted replica publication is recoverable" keeps every stage that no proof covers. This change adds the rule as the requirement "An empty stage does not hold publication", which names the scenario that it narrows.

### D11. A new collection's first row commits with its create

`record_memory._append_creating` serves `add_record` with `new_collection`. It runs the automatic create, then a separate append in the same request.

The defect is live on `main` today. A served create already answers `pending` when its 30 s attempt misses, and `_append_creating` then appends anyway. The withdrawn admission refuses that append after the create committed. The writer lease reports the call as committed, and on the queued intake route `write_intake_kept.commit_answer` settles the save as applied. The row is lost, and the caller is told that it was saved. Under D2 and D6 more creates answer `pending`, so the defect would grow.

The work is split. The stopgap ships the honest answer now: when the append fails after the create committed, the call answers committed with `unapplied` naming the row. The queued route then fails the save as incomplete and keeps its input. This change makes the store route atomic, so the stopgap's answer remains only for the Markdown route.

So the create carries the row:

- `_append_creating` passes the row (item, body and `effective_at`) to the create of a store collection.
- The writer's create appends the row in the create's own SQLite transaction, through the append's checks. That one commit holds two chained transactions: the create under its derived identity (`<request id>:create`) with the create's own request hash, and the row under the call's own identity. This is a stored-data surface for review.
- The row's transaction records the request hash that the writer's plain append computes for the same call once the title resolves: the new collection's manifest path as the selector, and the call's why, hold and the append's defaulted arguments. A resend after the cutover is a plain append, so it then replays instead of refusing.
- On `pending`, `_append_creating` appends nothing.

The call answers one outcome for the collection and the row:

- Only a refusal before the create's commit refuses, and it refuses with neither.
- Every outcome after that commit answers for both. A created collection answers with the row's receipt. `pending` says that both are committed and need not be sent again, and it carries the row's receipt: its item key and version. `_prepare_create` answers `unavailable` when its recovery check fails after the commit; the call answers that as `pending`, because the store thread finishes the create from its durable intent. An error that `_resume_locked` or a D1 preparation check raises after the commit reaches the caller as the writer lease's committed answer, which then covers the row too. A resend gets the row's receipt.

A resend cannot draft the create again. `automatic_collection.minimal_manifest` draws a fresh collection id unless vocabulary v2 supplies a stable one, and the create's request hash covers the manifest text. A second draft under the same identity would therefore refuse with `IDEMPOTENCY_KEY_REUSED`. So a resend is found by its identity:

- Before it drafts, `_append_creating` looks for the call's create under `<request id>:create` with indexed reads. When the store holds it, the call drafts nothing and checks no automatic bound.
- It compares the row's request hash and checks the requested title and natural key against the creation manifest. Later revisions cannot change that identity. When they match, it answers the first call's outcome: `pending` while the create is pending, and the row's receipt after the cutover. When either differs, it refuses with `IDEMPOTENCY_KEY_REUSED`.
- A create recorded without its row, which only a call before this change can leave, gets its row as a plain append.
- When the title already resolves to the pending collection, the call is a plain append. Before D6 refuses it, a request whose identity names a committed transaction of that collection with the same request hash replays as `pending`.

A routine create confirms its save only once the coordinator holds a head at or after the create's transaction. The lease's renewer reports the store's head on every renewal. The lease manager records each head that the coordinator's record echoes back: the acknowledged head. A routine create's reply checks the acknowledged head with indexed reads. No request, retry or sweep renews the lease, and no check waits on the coordinator. The one exception is a create in a process that runs no renewer thread, such as an owner's session: no other thread would report its head, so once the vault boundary ends, the create renews once itself and then checks. Without a renewer, no store thread exists to stall. The create, its resend and the first-row replay run on the serial store thread, and on the wide route (`EVERMATTER_WIDE_MUTATION_BOUNDARY`) under the vault boundary. A wait there during an outage would stall every store request, and on the wide route every write of the vault.

When the create's intent commits, the request asks the renewer for an early renewal. The renewer makes it on its own thread while the request finishes. No later step of the request waits for that renewal. The renewal holds the report lock across its coordinator call, so the request's due check skips a running renewal before it takes that lock. Its later steps take the lock only to change admission or to close a cached writer, and a routine create does neither. The reply confirms when the coordinator has acknowledged that renewal by then. A failure after the commit checks too, because it can still produce a committed receipt. A restore using the same coordinator must then wait for a replica that includes the acknowledged head.

A request for an early renewal never waits. When it arrives while a renewal runs, the renewer keeps it and starts one follow-up renewal right after that renewal. Requests coalesce, so at most one follow-up is pending. The renewer ignores a request while a renewal is due, and after the last store renewal failed. It also drops a kept follow-up when the renewal before it failed. Through an outage, only the renewer's own schedule retries, so requests add no attempt that holds the report lock. A sweep pass therefore causes at most one early renewal for each store.

When the acknowledged head is before the create's transaction, the transaction stays local for now. The caller gets a committed but uncertain acknowledgement with `unapplied: null`, and must keep the original store available. A local commit cannot settle a queued save or a redemption as applied. The idempotency claim keeps a record in the `outcome_unknown` state. Its JSON names the code, `committed: true`, `unapplied: null`, the request identity and the create's binding: the store id, commit sequence and head hash. A release since v0.217.0 reads that state as an unknown outcome, never as saved. The record does not expire.

Releases v0.235.0 to v0.240.0 read the record differently for a keyed inline covered save, such as `add_record`. Their `IdempotencyStore.run` meets the `outcome_unknown` claim with `unknown_hold`, finds no hold and sets `replace_unknown`. `_claim_or_inspect` then deletes the row and runs the call again. The old intake can keep that save as one that wrote nothing. Unverified: the store's request receipt then replays the row, so no row is lost. That holds only if those releases' plain append computes the request hash that the row records, and no test runs those releases. Such a release does not show the uncertainty either way.

A retry with the same identity checks the acknowledged head for that binding. Before it settles, indexed reads show that the live store's chain holds the transaction, and that the acknowledged head is at or after it. While the head is still owed, the retry gets the same uncertain acknowledgement and asks for an early renewal. Once the head is acknowledged, the retry answers that the save is stored and its reply was lost, with the request's receipt when the live store holds it. The settled claim keeps the record in its `reported_head` column, outside `result`, which an older release requires to be empty in that state. So every later retry also returns the receipt, after a retry or a sweep settled the claim. When the live store no longer holds the transaction, the retry answers an unknown outcome that says so, never saved. This covers a store that a restore or an adoption replaced with a copy from before the create. A resend under another key with the same request identity replays the create and makes its own check.

A resend after the cutover answers saved without that check. It replays through the plain append, or through `_replay_create` for a create without a row. The cutover ran only once the installed vault replica covered the create (D5). So the vault replica holds the create and its row beside the live store, on the same hosting node. Until a renewal reports the head, losing that node, or restoring a copy from before the create under the same coordinator, still loses both.

The queued intake keeps the save queued while the head is owed, but only until `head_wait_seconds()`. It then fails the save as `UNKNOWN_EFFECT` and keeps its input. The redeem sweep and the queued-save sweep check such a record again on later passes. Each sweep walks its rows with a cursor, so rows that stay owed never keep a pass from older rows. A sweep checks the head without the request's identity, so it skips the receipt read and its collection authorization; a retry reads the receipt. While the head is owed, the claim reads as owed: a redemption stays unknown for the owner, and a queued save stays for a later pass, with its identical call answered as not confirmed yet. Once the coordinator has acknowledged the head, both end applied. If the claim cannot record the outcome, the call answers an unknown outcome, as the released claim then reads. No other store can recover an unpublished transaction if both its store and the coordinator evidence are lost.

Only a routine create carries the row. A create that the store admits but that is not routine, such as one on a tenure that has not admitted its store, answers from its own publication. That publication can end before the coordinator has the head, and an error after its commit would answer the row as saved. So the writer refuses such a call with `COLLECTION_STORE_BUSY` before anything commits, and a resend creates both once the create is routine. A store with no marker admits no create and reports no head, so its create keeps the row.

Rejected: keep the record as a pickled marker under `canonically_committed`, or as a `committed_failure` row. An older release refuses both as `IDEMPOTENCY_IN_PROGRESS` without `committed`, and its intake then keeps the save as one that wrote nothing. Rejected too: renew the lease in the request, its retry or a sweep row. Each such renewal held the report lock while it waited on the coordinator, on the store thread or once for every owed row.

One SQLite commit holds the create and the row, so the row shares the collection's fate. Every replica that covers the create carries the row, and the crash table holds for the row with no new intent field. A restore from a replica that predates the create loses both.

A Markdown collection's create never answers `pending`, so it keeps create then append, with the stopgap's answer when the append fails after the create (see Debt).

Rejected: carry the row in the intent and append it at the cutover through an `on_admit` hook. The row would commit in a later transaction, after the caller has its answer, so a failure then has no caller to tell. The intent would also gain a field that adoption must keep. Rejected too: derive the collection id from the request identity so that a resend drafts the same bytes. A resend would still pass the automatic bounds again, which can refuse it after a setting changes, and the id would gain a second derivation beside the vocabulary gate's.

## Crash table

The invariant: the marker names the new collection only after the installed replica covers it. Each crash point therefore leaves one of two states. In the first, the marker lacks the collection. In the second, the replica carries it.

| Crash point | Marker | Installed replica | Same-host restart | Adopter or restore |
| --- | --- | --- | --- | --- |
| After the create commits, before any copy that includes it | lacks it | lacks it | re-admits the tenure (D7), the publisher copies, the store thread cuts over | after acknowledgement, refuses `COLLECTION_STORE_SYNC_PENDING` until the replica covers the recorded head. Before the report, only the original store can prove the local commit |
| During the outside copy | lacks it | the previous replica | as above; the partial stage is retired or proved as D3 says | as above |
| After a replica that carries the create is installed, before the marker | lacks it | carries it and the intent | re-admits; the store thread waits for a copy at the new epoch, then cuts over | adopts, keeps the intent because the marker is the intent's expected marker, and finishes the create (D9) |
| During the marker replacement | lacks it or names it, never absent | carries it | goes on from the marker that it finds | adopts and finishes, by either rule |
| After the marker, before the intent cleanup | names it | carries it and the intent | recovery proves coverage and flushes the marker before clearing the intent | adopts, then proves coverage and flushes the installed marker before clearing the intent |

A same-host restart re-admits as D8 allows: when its copy fails for a reason other than time, it refuses until a copy succeeds. The collection store GA uses one hosting node (§0 of `move-structured-collections-to-sqlite`). The adopter column applies to a restore on that node and to a later multi-host scope.

## Alternatives rejected

- **Stage inside admission.** A copy that runs as an admission step under the boundary makes every write wait for the whole copy, and the hold grows with the store.
- **Let writes through without moving the copy.** The boundary itself blocks writes during an orderly copy. Releasing it during that copy is the A9 publisher that this design reuses.
- **Grow the orderly deadline.** A longer or doubling deadline makes each hold longer, so every write waits through it. No fixed value fits a host whose load keeps rising.
- **Skip publication on a single host.** The replica is the vault's restore and adoption copy, so a marker that names a collection that the replica lacks breaks restore.
- **Delta replica.** A replica of changes only needs a new format, recovery protocol and verification path. The replica must stay one consistent SQLite file.
- **Admit a re-admission on every `retry_pending`.** That also admits after a full disk or an I/O error, and acknowledged writes would pile up behind a replica that no retry can fix.

## Deferred

- **Release, stop and export flushes.** These flushes must reach the live head with nothing committed after it, so they need the vault alone by contract. Each runs once for each orderly event, not once a second. When one fails, the lease expires or the export refuses. Writes of the running tenure do not refuse. A follow-up can copy outside the boundary first, then hold the boundary only to swap when the head has not moved. The drill records the stop flush's hold as evidence for that follow-up.
- **The served import's finish.** It shares `_resume_locked`, but its `served` migration intent records late held files in the transaction that ends the intent. Moving its publication needs its own crash analysis. Its contract is D16 of the active change `make-vault-store-canonical`, which another programme still edits. Its finish also retries at the retry interval, not each second. A follow-up can route it through D4 and D5 once those ship.

## Debt reported, not changed

- The Markdown route of `add_record` with `new_collection` keeps two commits: the collection's file, then the row. An append that fails after the file is created answers committed with `unapplied` naming the row, so no caller is told that the row was saved. A crash between them leaves the collection without its row until the call is sent again. The title then resolves, so the resend appends the row as a plain append.
- Code under the vault boundary still meets the coordinator in four ways. The publication's authority check (`_publication_authority`) renews when a renewal is due and none runs, as after a failed renewal. Each authority check (`session.require`) reads the coordinator's lease status. The create and the cutover read the coordinator's fence. Steps that take the report lock, such as a create's preparation and an owner step, wait while a renewal holds it across its coordinator call. This change adds one such wait: an early renewal that a create asked for can hold the lock when a later step takes it, such as the next create's preparation. After its intent commits, a routine create waits on no renewal.
- The first create request still walks the chain from genesis several times under the boundary (`_resume_locked`, `_recover_create`, `_publish_current_epoch`), and it runs the manifest discovery of the ownership check. The cutover still hashes the replica and runs that discovery. This change removes the walks from the cutover and the replay only, and bounds only the request's publication attempt. The drill measures the rest.

## Proof plan

The workflow that this change alters is a served create on a store whose copy cannot finish within the request's attempt. The highest-level check is T1.

- **T1.** A service test holds the outside copy's fill on an event while a routine create is pending. An append to an existing collection and a page save commit, and a title lookup of a record in an existing collection answers. A request for the new collection refuses with `COLLECTION_STORE_BUSY`, and no view file of it exists. The test releases the event, and the publisher installs a covering replica. The test then commits another write and holds the next copy's fill, so that copy is in flight when the store thread cuts over. The marker names the new collection, and no divergence is recorded. A spy on the marker replacement checks that the installed replica already contains the create's transaction at that moment.
- **T2.** A restart while the create is pending and the copy is slow. The re-admission's copy reaches its time limit and the tenure is admitted. A write to another collection commits before the copy finishes, and the store thread finishes the create. This test proves D7 and D8.
- **T3.** Repeated stops in the middle of the fill leave no kept workspace. One stop comes from an orderly waiter, one from a service stop, and one during the private verification copy.
- **T4.** Two refusals stay: an adoption whose copy does not finish, and a same-instance re-admission whose copy fails with an injected file system error. Each refuses with `COLLECTION_STORE_FLUSH_PENDING`. This catches an admission rule that widens past the time limit or past `admit`.
- **T5.** A resend of a pending create while its copy is held answers `pending` without a publication attempt, and an append to another collection commits meanwhile. A resend after a covering publication cuts over.
- **T6.** An adoption from a replica that carries a routine create's intent, with the marker at the intent's expected marker, keeps the intent through `_restamp`. After admission, the marker names the new collection and the intent is cleared. With an unrelated marker the adoption refuses with `COLLECTION_STORE_SYNC_PENDING`.
- **T7.** While the publisher's copy holds its registered pin and the write-ahead log passes its limit, new reads take snapshots without a refusal, and no truncating checkpoint runs.
- **T8.** On a vault without vocabulary v2, on the direct route and the queued intake route, `add_record` with `new_collection` answers `pending` with the row committed in the create's transaction. The answer carries the row's item key and version.
  - A restart and an adoption before the cutover each finish the collection with the row once.
  - A resend while pending answers `pending`, and a resend after the cutover replays the row through the plain append. Neither adds a second row. A resend with a different title or row refuses with `IDEMPOTENCY_KEY_REUSED`.
  - A row that fails a check inside the create's transaction leaves no collection.
  - An injected failure after the commit, once in the create's recovery check and once in a later preparation check, answers `pending` or committed for both. The queued route does not settle the save as failed with nothing written, and the store thread finishes the collection with the row once.
  - On the Markdown route, an append that fails after the create answers committed with `unapplied` naming the row, and the queued route fails the save as incomplete with its input kept.

  This catches a create that commits while its row is refused or lost, a resend that cannot replay, and an answer that hides a committed write (D11).
- **Records load target.** Compare the previous package and the candidate on the same generated fixtures under the shipped query profiles. Record every bound in the Records load target before and after the write change. Report any existing miss separately from a regression.
- **Disk budget.** The snapshot pins the whole database. Run page saves at the vault load target in `make-vault-store-canonical` D13 alongside the Records write load. Let the store derive the saved pages during the copy. Before release, measure the highest sustained write-ahead log growth rate per vault under this combined load. Multiply each rate by the maximum snapshot lifetime. Sum the products for vaults that can copy together on each volume. Include the peak space for stages on that volume. Compare the total and the observed peak against free space after the deployment's reserve. Both must fit. If either exceeds that budget, reduce the exposure and repeat the drill before release. A timeout alone cannot bound the bytes written during it.
- **Drill.** Run the candidate before release and verify the shipped package afterwards. On a disposable store of production size, under host load, run a routine create. Measure:
  - the request's whole hold under the vault boundary, with the share of its chain walks and its attempt;
  - how often a routine create's reply finds its head not yet acknowledged, and how long its early renewal takes;
  - the cutover's hold, with the share of its fence read, replica hash, manifest discovery and projection scan;
  - the outside copy's time against the ceiling, the snapshot lifetime and the write-ahead log's growth rate during it;
  - the number of vaults copying concurrently, their combined peak log growth and available disk space;
  - read latency during the copy;
  - the stop flush's hold.

  The numbers stay in private evidence. The public record states only whether the request's hold and the cutover's hold stayed below the mutation timeout, and whether the copy finished well within the ceiling. A hold that did not stay below it opens the follow-up that Risks names.

## Risks

- **A long outside copy holds one snapshot open.** The write-ahead log then grows until the copy ends, and the store thread defers truncation (D3). The ceiling bounds that time, and the copy stops at a lost lease or a stop. The drill measures the growth and the read latency.
- **A host that serves several vaults adds up the growth.** Each vault's copy holds its own snapshot, so their write-ahead logs grow together on one disk. The ceiling bounds the time each snapshot stays open. The disk budget accounts for simultaneous copies before release.
- **The cutover's hold grows with the store and its declarations.** It copies nothing, but it hashes the replica, discovers manifests and can scan projection rows. If the drill shows a hold near the mutation timeout, the next steps are to trust the swap's verified digest while the installed file's identity and version are unchanged, and to move the ownership proofs before the boundary with a recheck of their inputs under it.
- **Kept entries hold publication.** No copy can then cover the create, so the new collection refuses with `COLLECTION_STORE_PUBLICATION_HELD` until the owner deletes the entries. Other writes go on.
