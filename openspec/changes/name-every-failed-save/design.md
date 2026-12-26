# Design

## Context

See proposal.md for the five defects. The owner's goal is that a write lands, or the person is told in plain words, in the same reply, that it failed and why.

`keep-every-write-attempt` and `unify-durable-write-receipts` are active. Their deltas hold the two rules that this change reverses within a bound, so this change amends those deltas where the rule lives and adds new requirements elsewhere.

## Goals / Non-Goals

**Goals:** Label a definite refusal as failed. Finish a receipt lookup in the same call. Save documented observation syntax. Name each failed save, with its reason, to the client that sent it, until the person dismisses it or its own call sent again clears it. Stop a stale lifecycle slot from refusing every edit.

**Non-Goals:** A new intake state or table, and any index other than the partial one that the first recorded key creates. A new disclosure basis. A change to the count rows or their triggers. Early refusal of episode limits. A retry of an unproven commit.

## Decisions

### Read the retained refusal before answering unknown

`writer_lease._keep_refusal` already stores a refusal for the receipt and generation. The replay reads that payload and ends the save `failed` with its code, message and remediation. It answers unknown only when nothing proves either side. The store writer's held-candidate branch returns the definite type that the file backend returns, so the replay's existing type check also holds.

Each of the two fixes alone turns the red test green. Both stay: the type fixes a replay that has no retained payload, and the payload read fixes a refusal of any other type.

### Repeat the lookup, not the allowance

One round holds three issuer checks, each given `_ISSUER_ADMISSION_SECONDS` (longer than the `_ISSUER_RELEASE_SECONDS` of a read of the counts alone or a notice), and a short allowance for the rest of the lookup. A round that ends unverified starts the whole lookup again, with the same cutoff for every kind of reference, until `min(20 s, request budget - delivery reserve)` from entry. With the default 50 s request budget and 5 s reserve, the total is 20 s.

A late allowance for a lookup that had read its row let the foreign and the missing reference differ in the work after the cutoff. Equal rounds remove that difference, so the answer and the timing stay alike. The cost is that a lookup which always takes longer than one round never verifies. It answers `QUEUED_WRITE_STATUS_UNAVAILABLE` at the total, which is retryable and true.

An error that is not a typed refusal is not verified. Reading it as missing told a sender that its own receipt did not exist. The log names only the error's class, because the message can carry a reference or a path.

A login check that cannot read its custody, its session record or its store (a SQLite or OS error) raises `AuthorizationContextUnverified`, a subtype of `AuthorizationContextUnavailable`. The round loop repeats it like any other unverified round. Only a refusal of the login itself and the receipt's own ownership refusal (`QUEUED_WRITE_NOT_FOUND`) answer missing. Any other `OpError` from the lookup is unverified too, so it answers `QUEUED_WRITE_STATUS_UNAVAILABLE` at the repeat total, not missing.

One part of the goal stays open. A store or custody that stays unreadable for the whole repeat total still answers `QUEUED_WRITE_STATUS_UNAVAILABLE` for a receipt less than 24 h old. That answer is retryable and true. The goal that such a receipt never answers missing holds.

### Accept the parser's reading only when it re-renders to the written line

`observe_memory` renders the line from its arguments, parses it, and compares. For trailing tags or context the parse differs from the arguments only because the parser read text that the caller wrote. The call accepts the parse when kind, category, anchor and relations match, the parse's tags end with the explicit tags, the context matches when explicit, and re-rendering the parse equals re-rendering the arguments. A line that saved before still renders the same bytes. The reply carries `suffix_read` and one sentence, so the agent knows the text became tags.

The call never moves text that the caller did not write, which an alternative of splitting the suffix off before rendering would do. It also keeps one parser, not a second one for suffixes.

### Name from the registration's scopes, gated by the stored-details basis

A client registration is the audience, the issuer family, the client's issuer and its client id. A later sign-in has a scope of its own under it. The counts are range aggregates over the registration, however many scopes it holds. The names come from the caller's own scopes and at most 64 further holding scopes in sort order. A candidate is ranked by its newest save with up to two indexed seeks. The eight newest candidates give their newest rows through the existing indexes.

A named line is stored display text. `write_intake._stored_details_admitted` decides whether the caller may read it, and it includes `connector_boundary.unrestricted`. A caller that fails it, and any other client registration, gets the count line alone. That keeps the earlier count-only rule where it protects something.

A named line opens with the sentence the agent tells the person. What follows addresses the agent and may name a tool. No error code or raw refusal text appears in the line. When a later save wrote the same target, the line carries the read-and-check step instead of "correct it and send it again". The `Diagnostics:` line after the names holds each save's reference, code, tool and the refusal's own words (`AGENTS.md`, make correct agent behaviour the default).

The notice records no delivery, because a reply that never arrives would otherwise lose the name.

### A failure clears by its own call sent again, or by the person

A named queued failure clears in two ways only: its own call sent again and applied, and the person's dismissal. A named kept save also clears by a redeem or a settlement as committed, because only the intake's kept saves take those. A later save to the same target does not clear it. An edit or a Records update changes only part of its target, so a later one cannot be told from a correction, and a failure that clears on a guess leaves the person unaware that a change was lost. Ruling: the intake never decides that a different save stands in for a failed one. The agent offers a dismissal once a corrected save has landed, and the person confirms it.

- A queued save that ended `failed` with a known refusal records the digest of its own call in a `resend_digest` column, and every kept row records it too. Every kept write transaction adds the column when a store from an older release lacks it; no format version changes. The column is not `argument_digest`, which marks a row that holds its input for a redeem. A partial index over it is created with the first digest written, so a store with none carries none and the settle read skips it. The same call that runs again and applies, from any sign-in of the registration whose caller passes the stored-details check, supersedes the row. A caller that fails the check clears only its own sign-in's rows, so a restricted login cannot hide a failure that it may not read. One pass supersedes at most 64 rows.
- A `kept` row keeps its earlier rules unchanged: its own call sent again closes it, and a later save to its target in the same scope supersedes it with its input kept and redeemable. This change adds no clearing for it.
- A not-confirmed row (outcome unknown) is never cleared this way: a later save to the target does not prove that the earlier one landed or did not. A not-confirmed kept save's line tells the agent to read the target to check whether the save landed before it sends anything, then to tell the person, who settles it in review (`keep-every-write-attempt`, decision 12). A not-confirmed queued save holds no input and takes no settlement, so its line offers none: the agent reads the target, prepares the dismissal if the save landed, and sends the save again if it did not. The prepared dismissal says the outcome is not known; only a definite refusal says the save did not save. `DISMISSAL_OFFER` and `UNCONFIRMED_NEXT_STEP` in `write_intake_settle` hold that wording.
- Any other named failure ends by its own call sent again or by the person's dismissal. Its line says to correct it and send it again, and that once the corrected save has landed the agent can prepare the dismissal of the failed one for the person to confirm. One sentence says this, addressed to the agent, in the notice line and in the reply's `user_summary`.
- A refused Records save whose candidate the collection kept names the held candidate and the `held` argument that releases it with the corrected value.

Gap: inside the sender's idempotency origin, an identical resend of a definitely refused save receives the failed receipt and does not run: for 600 s under an implicit key, for 24 h under an explicit one. That origin is the client registration and the user, not one sign-in, so a later sign-in of the same user on the same client shares it: inside the window its identical resend is answered that the save was already sent, runs nothing and clears nothing. A save that gave up with no effect keeps its origin with no end, so its own sign-in's resend queues the same row again and clears it when it lands, and no other sign-in can resend it until the person dismisses it. A resend that queues and that a replay applies clears the failure like an inline one. A resend after the window clears it, from any sign-in whose caller passes the stored-details check. The failure stays named until then. `record_failed_call` and `_settle_resend` each run under `WRITE_BOUND_SECONDS` and give up on a busy store. Such a failure can stay named after its call landed. The count stays honest in the meantime. A save that lands between a failure's publication and the recording of its call leaves the row to the person.

### The review reads and dismisses what the notice names

Every save that the notice names to a caller is readable and its dismissal preparable by that caller. The set is the caller's own saves, including a failed queued save with no kept input, and every failed or kept save of the same client registration for a caller that passes the stored-details check and is not a delegated session. This is the disclosure decision above, stated once for the notice, `review_memory` and the review's dismissal. `write_intake._registration_reach` computes the key range, and the read, the prepare and the redeem use it, through the `Access` that `write_intake_redeem.access` builds once per call. A later sign-in redeems another sign-in's kept save under its own principal and constraints: it may already write the same content itself, so the reach adds no capability, and a kept save from an earlier sign-in stays completable. Another client registration, and a caller that fails the check, get `QUEUED_WRITE_NOT_FOUND` as before. A failed queued save takes a dismissal only: settling an outcome and redeeming stay with the saves that the intake keeps.

### A reply says only what the caller can act on

A failed save of another login, or of an older sign-in that no login owns yet, is a count for the operator's local list. The save reply's `user_summary` names only the caller's own saves. The counts and the local `evermatter intake list` step sit in the `unsettled_writes` block's `diagnostics`. For the caller's own failed save the summary carries the same dismissal sentence as the notice, and the local `evermatter intake dismiss <ref>` command sits in the `diagnostics`, because a person in a chat cannot run it.

### The notice read stays under its bound

One range aggregate for each count table covers the registration, in at most one range for the caller's own scopes outside it and one for the registration. A refresh that cannot finish its names inside its own bound keeps its counts and goes without names. It logs a warning and tries the names again after 5 s, not at the next commit, so one slow refresh does not hide the names for as long as the store stays quiet. A refresh whose counts cannot finish is unreadable, as before.

A named reply for a signed login also takes the final login check. That check draws on a pool of its own, four checks and two for each client, the release pool's shape, so an exact receipt lookup that holds its slot through a full lookup round cannot starve it and two sign-ins of one client that read together keep their names. One sign-in still has one check at a time, as in the release pool; a client that reads several times at once through one sign-in, with a slow issuer, can lose names on the later reads and gets the count line. A check that does not confirm the login drops the names, keeps the count line and logs `save_notice_names_withheld`, so the fallback is never silent. A status reply whose counts the check withholds loses its named notice in the same function that reports the counts as unknown, so no transport can return one without the other.

The cost is bounded: the aggregates, one read of the caller's open kept rows, then up to two ranking seeks for each of up to 64 candidate scopes, then for each of eight scopes a failed seek of five rows and a kept seek of five rows plus the rows in grace. A registration with up to eight such scopes skips the ranking. The cached counts stay.

An untitled save is labelled by the file name of its first custody target, read through the operation's own declaration, never by matching its arguments. The person knows a note by its file name, and a vault path reads as a folder listing. The stored refusal text stays as written.

### Replace a stale slot only where nothing can reconcile it

A lifecycle slot whose fingerprint matches neither the page's bytes nor its own sides carries nothing forward. On a live page there is no trash proof for the reconcile mode to classify, so refusing only blocks the page. The transition replaces the slot under the prepared guard and logs one line. A trash proof that binds the slot counts it as committed, and one that does not bind it refuses as a mismatch. A page in the trash with no trash proof keeps the stale refusal, because reconcile owns it.

A relocation commit that carries the lifecycle forward replaces a live stale slot the same way.

### An accepted save carries its receipt on every answer about it

`_accept` ran a fresh issuer proof for a save that had already been dispatched. In a request that had spent its budget the proof read UNREADABLE, the open receipt was never written, and the caller left on a bare `MUTATION_ACKNOWLEDGEMENT_PENDING`. A dispatched save now skips that pre-check: its outcome is unknown, so its receipt is written whatever the issuer says now, and the login check at release decides who may read it. When that check refuses the save's own request, the refusal carries the receipt through the same `kept` carrier that every other refusal about a kept save uses. A save that only queued has not run: its refusal says it is queued and not saved yet, applying only if its login is confirmed when it runs, with the queued state and the reference in `kept`, and names no path. A save that may have run says to check its target by the title the sender gave, or "the change" when it gave none. A resend answered from an earlier receipt carries no reference of its own, because that receipt may belong to another login of the client.

A file create or append (`manage_memory_file`) took a path with no intake admission, so it left on the same bare answer. It now takes a receipt-only admission: the service writes the open receipt when the outcome is unconfirmed and still refuses a busy boundary as before, because queueing a file write is the write-reliability work, not this change. A move, delete or reclassify keeps no receipt.

A named failure takes the same final login check as the `unsettled_writes` block: when the check cannot confirm the login, the transport swaps the notice for the count line, so a reference never reaches a login the issuer has not confirmed.

This change widens the final login check in two places and hands a receipt reference to a login that the issuer could not confirm at that moment. The reason is the goal. The save was accepted and its outcome is unknown, so the sender must hold a reference to read it again, and it reads it only with its own login. The requirement that a receipt names itself on the final-login-check refusal, and the edited scenario of `unify-durable-write-receipts` that allows it, accept that exposure for the sender's own receipt. A foreign login gets nothing: the reference is useless without the sending login, and `QUEUED_WRITE_NOT_FOUND` stays alike for a foreign and a missing reference.

## Risks / Trade-offs

- A name shows a note's title to a login of the sender's own registration. The stored-details basis, which every stored-save disclosure already uses, gates it.
- The same call sent again clears a failure for the whole registration. A login of the same client that is not the sender can hide a failure from the sender's other logins by sending its call. The stored-details check bounds that, and the person's review still lists the row until it is dismissed.
- A later sign-in of the registration can read and prepare the dismissal of an earlier sign-in's failure. The person still confirms every dismissal, so no login removes a save alone.
- A lookup that is slower than one round never completes. The rounds are equal on purpose; a longer round would widen the window in which a foreign reference can be told from a missing one. A round is now as long as its three checks, so a refused or missing reference waits that long, and a lookup that cannot verify repeats until the 20 s total.
- A wire call that never translated names its tool, and the collection only when its custody parses.
- The notice shows the listed tool name, not the wire tool.
- A full intake or store contention can still leave a bare `MUTATION_ACKNOWLEDGEMENT_PENDING`: no receipt row could be written, so no reference exists to name.
