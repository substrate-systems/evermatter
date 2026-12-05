# Design

## Context

See proposal.md for the five defects. The owner's goal is that a write lands, or the person is told in plain words, in the same reply, that it failed and why.

`keep-every-write-attempt` and `unify-durable-write-receipts` are active. Their deltas hold the two rules that this change reverses within a bound, so this change amends those deltas where the rule lives and adds new requirements elsewhere.

## Goals / Non-Goals

**Goals:** Label a definite refusal as failed. Finish a receipt lookup in the same call. Save documented observation syntax. Name each failed save, with its reason, to the client that sent it, until the person acknowledges it. Stop a stale lifecycle slot from refusing every edit.

**Non-Goals:** A new intake state, table or index. A new disclosure basis. A change to the count rows or their triggers. Early refusal of episode limits. A retry of an unproven commit.

## Decisions

### Read the retained refusal before answering unknown

`writer_lease._keep_refusal` already stores a refusal for the receipt and generation. The replay reads that payload and ends the save `failed` with its code, message and remediation. It answers unknown only when nothing proves either side. The store writer's held-candidate branch returns the definite type that the file backend returns, so the replay's existing type check also holds.

Each of the two fixes alone turns the red test green. Both stay: the type fixes a replay that has no retained payload, and the payload read fixes a refusal of any other type.

### Repeat the lookup, not the allowance

One round lasts 6.2 s: its three issuer checks each get the 2 s that a save's own login check gets, plus 0.2 s for the rest of the lookup. A round that ends unverified starts the whole lookup again, with the same cutoff for every kind of reference, until `min(20 s, request budget - delivery reserve)` from entry. With the default 50 s request budget and 5 s reserve, the total is 20 s.

A late allowance for a lookup that had read its row let the foreign and the missing reference differ in the work after the cutoff. Equal rounds remove that difference, so the answer and the timing stay alike. The cost is that a lookup which always takes longer than one round never verifies. It answers `QUEUED_WRITE_STATUS_UNAVAILABLE` at the total, which is retryable and true.

An error that is not a typed refusal is not verified. Reading it as missing told a sender that its own receipt did not exist. The log names only the error's class, because the message can carry a reference or a path.

`AuthorizationContextUnavailable` raised from a SQLite or OS error inside the login check still answers missing. It is typed, so this change leaves it as old debt.

### Accept the parser's reading only when it re-renders to the written line

`observe_memory` renders the line from its arguments, parses it, and compares. For trailing tags or context the parse differs from the arguments only because the parser read text that the caller wrote. The call accepts the parse when kind, category, anchor and relations match, the parse's tags end with the explicit tags, the context matches when explicit, and re-rendering the parse equals re-rendering the arguments. A line that saved before still renders the same bytes. The reply carries `suffix_read` and one sentence, so the agent knows the text became tags.

The call never moves text that the caller did not write, which an alternative of splitting the suffix off before rendering would do. It also keeps one parser, not a second one for suffixes.

### Name from the registration's scopes, gated by the stored-details basis

A client registration is the audience, the issuer family, the client's issuer and its client id. A later sign-in has a scope of its own under it. The read takes the caller's scopes and the registration's other scopes that hold a failed or kept row, from the receipt count rows, then seeks each scope's newest rows through the existing indexes.

A named line is stored display text. `write_intake._stored_details_admitted` decides whether the caller may read it, and it includes `connector_boundary.unrestricted`. A caller that fails it, and any other client registration, gets the count line alone. That keeps the earlier count-only rule where it protects something.

The notice stays on every reply until the save is dismissed, superseded or settled as committed. It records no delivery, because a reply that never arrives would otherwise lose the name.

The cost is bounded: one range query over the registration's scopes, then at most two seeks of five rows for each of up to eight scopes. The cached counts and the 50 ms bound stay.

An untitled save is labelled by its first custody target, read through the operation's own declaration, never by matching its arguments.

### Replace a stale slot only where nothing can reconcile it

A lifecycle slot whose fingerprint matches neither the page's bytes nor its own sides carries nothing forward. On a live page there is no trash proof for the reconcile mode to classify, so refusing only blocks the page. The transition replaces the slot under the prepared guard and logs one line. A page in the trash, or a slot with a trash proof, keeps its refusal, because reconcile reads that proof.

A relocation commit that carries the lifecycle forward replaces a live stale slot the same way.

### An accepted save carries its receipt on every answer about it

`_accept` ran a fresh issuer proof for a save that had already been dispatched. In a request that had spent its budget the proof read UNREADABLE, the open receipt was never written, and the caller left on a bare `MUTATION_ACKNOWLEDGEMENT_PENDING`. A dispatched save now skips that pre-check: its outcome is unknown, so its receipt is written whatever the issuer says now, and the login check at release decides who may read it. When that check refuses the save's own request, the refusal carries the receipt through the same `kept` carrier that every other refusal about a kept save uses. A resend answered from an earlier receipt carries no reference of its own, because that receipt may belong to another login of the client.

A file create or append (`manage_memory_file`) took a path with no intake admission, so it left on the same bare answer. It now takes a receipt-only admission: the service writes the open receipt when the outcome is unconfirmed and still refuses a busy boundary as before, because queueing a file write is the write-reliability work, not this change. A move, delete or reclassify keeps no receipt.

A named failure takes the same final login check as the `unsettled_writes` block: when the check cannot confirm the login, the transport swaps the notice for the count line, so a reference never reaches a login the issuer has not confirmed.

## Risks / Trade-offs

- A name shows a note's title to a login of the sender's own registration. The stored-details basis, which every stored-save disclosure already uses, gates it.
- A lookup that is slower than one round never completes. The rounds are equal on purpose; a longer round would widen the window in which a foreign reference can be told from a missing one. A round now lasts 6.2 s, so a refused or missing reference waits that long, and a lookup that cannot verify repeats up to three rounds inside the 20 s total.
- A wire call that never translated names its tool, and the collection only when its custody parses.
- The notice shows the listed tool name, not the wire tool.
- A full intake or store contention can still leave a bare `MUTATION_ACKNOWLEDGEMENT_PENDING`: no receipt row could be written, so no reference exists to name.
