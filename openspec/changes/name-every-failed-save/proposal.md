## Why

A write should either land, or the person should hear in plain words that it failed and why. Five paths break that today.

- A queued save that the store refuses for its value ends as `MUTATION_OUTCOME_UNKNOWN`. The store marks its commit point before it validates, and the store writer's held-candidate refusal is a plain `CollectionError`, not the definite type the file backend raises. The refusal was already retained for that receipt and generation, but the replay reads only a boolean. A person sees "not confirmed" for a refusal that was definite.
- A receipt lookup that cannot verify its login or store inside one short round answers retryably, after a 2 s late allowance. The sender's own fresh receipt can read as missing or as unavailable on a loaded service. Any other error inside the lookup is dropped unlogged and reads as `QUEUED_WRITE_NOT_FOUND`, a store or custody read error included.
- A compact observation whose content ends in `#word` tokens, or in a parenthesised phrase, parses back with tags or a context. `observe_memory` then refuses it with `AMBIGUOUS_SEMANTIC_UNIT_CONTENT`, although the documented syntax is the line it would have written.
- The `save_notice` says that a save failed, never which one or why. The sender must open review to learn it. A client that signs in again has a new login scope, so it never hears of a failure under the earlier one. A failure that the agent has since sent again unchanged and landed would stay counted until the person dismissed it.
- A live page whose prepared lifecycle slot matches neither its bytes nor the slot's own sides refuses every later edit with `LIFECYCLE_TRANSITION_STALE`, though nothing in the slot can carry forward.

## What Changes

- End a replayed save `failed` with the retained public refusal when one exists for its receipt and generation. Make the store writer's held-candidate rejection the same definite type as the file backend. `MUTATION_OUTCOME_UNKNOWN` stays for a commit that can be neither proven nor ruled out.
- Repeat a receipt lookup, round by round, inside the same call, for `min(20 s, request budget - delivery reserve)` from entry (20 s by default). This replaces the 2 s late allowance. Count any error that is not a typed refusal as not verified and log its class at warning, and repeat a login check that could not read its store or custody. Keep foreign and missing references alike. Only a refused login and the receipt's own ownership refusal answer missing.
- Part of the goal stays open: a store or custody that stays unreadable for the whole repeat total answers `QUEUED_WRITE_STATUS_UNAVAILABLE` for a receipt less than 24 h old. It is retryable and true, and it never answers missing.
- Accept the parser's content, tags and context for a compact observation whose only difference from the arguments is trailing tags or context read out of the content, and name the fields read in the reply. Lines that save today stay byte-identical.
- Name each failed save on the sender's next owner reply, up to five: what it was, which note and what to do. Its first sentence is what the agent tells the person; the reason's own words go to diagnostics. The error codes and references go in one diagnostics line. The sender is the receipt's scope or a later sign-in of the same client registration, when that sign-in has no connector restriction.
- Clear a named queued failure when the same call is sent again and lands, from any sign-in of the same registration once the resend window has passed, if the caller of that save may read stored details. A not-confirmed save never clears that way: its line tells the agent to read the target and check whether it landed. A corrected save that differs from the failed one clears nothing, because it may change only part of what the failed one did: its line says that the agent can prepare the dismissal for the person to confirm once the corrected save has landed. The person's dismissal also clears it; a kept save also clears when it is redeemed or settles as committed.
- Some limits stay, as the design's gap lists them. Inside the sender's idempotency origin, which every sign-in of the same user on the same client shares, an identical resend replays the failed receipt for 600 s under an implicit key and 24 h under an explicit one, and clears nothing; a save that gave up keeps that origin until it is dismissed. Busy bookkeeping can leave the failure named after its call lands.
- Let the review read and dismiss every save that the notice names to the caller: a failed queued save of the caller's own sign-in, and a failed or kept save of another sign-in of the same registration for a caller that may read stored details.
- Replace a stale lifecycle slot on a live page with the next transition instead of refusing it, and log the page and the slot. Refuse a trash proof that does not bind the slot as a mismatch, and keep the stale refusal for a page in the trash.
- Add a one-line user note.

## Disclosure

Two parts of this change give a receipt reference to a login that the issuer could not confirm at that moment. The final-login-check requirement lets a refusal of an accepted save carry that save's own receipt reference. The edited `unify-durable-write-receipts` scenario allows the same. The reason is the goal: the save was accepted and its outcome is unknown, so its sender needs the reference to read the outcome later, and only its own login reads it. A foreign login still gets `QUEUED_WRITE_NOT_FOUND` for a foreign and a missing reference alike.

## Reversal

Two earlier rules said that the notice names nothing. This change replaces them within a bound.

- `keep-every-write-attempt`, "Every owner reply carries a save notice", said that the notice "SHALL omit titles and references". It now says that the notice names a failed save only as this change says. The count line stays first, so every earlier count scenario holds. A scenario that pins the count-only form now holds for a login with a connector restriction.
- `unify-durable-write-receipts`, "Other owner logins see only a count of failed saves", stays true for `unsettled_writes` and for other client registrations. It no longer forbids the save notice from naming a save to a later sign-in of the same client registration.

The disclosure basis does not widen. A name is stored display text. The notice shows it only to a caller for whom `write_intake._stored_details_admitted` is true, which includes `connector_boundary.unrestricted`.

## Capabilities

### Modified Capabilities

- `busy-write-intake` owns the definite-refusal outcome, the receipt lookup repeat, and the named failed saves with their bound.
- `semantic-write-contract` owns the trailing-tags acceptance and the stale lifecycle slot replacement.

## Impact

- `write_intake.py`, `writer_lease.py` and `collection_store/writer.py` change the replay's outcome label and the stored title fallback.
- `write_intake_access.py` and `governance/authorization_transport.py` change the lookup's rounds and its error handling. `server_rest.py` consumes the credential once, before the rounds.
- `write_intake_notice.py` reads and renders the names. The count rows and their triggers do not change.
- A successful keyed save adds three indexed point lookups, one bounded digest seek, and one schema check. A matching failure from another sign-in adds one admission check.
- `observe_memory.py` and `mutation_terminal.py` accept and report the suffix read. `relation_review.py` replaces the stale slot.
- `write_intake_kept.py` records a queued failure's own call and clears it registration-wide when that call lands again. `write_intake_settle.py` and `write_intake.py` let the review read and prepare the dismissal of every save that the notice names. `write_intake_access.py` gives the notice's final login check a pool of its own.
- Load target: the counts over the registration are one range aggregate for each count table. The names add up to two ranking seeks for each of up to 64 candidate scopes, then for each of up to eight scopes a failed seek of five rows and a kept seek of five rows plus the rows in grace. The refresh adds no per-save query and runs inside its own bound, going without names when only the names run past it; a reply waits at most 50 ms for a refresh that starts after it asked, then uses the cached counts. A signed login's reply that names failures adds one final login check on the notice's own pool, and a check that does not confirm the login logs and falls back to the count line.
- The 20 s lookup repeat holds a request thread's lookup for at most that long, only for a receipt that cannot verify, and every reply stays inside the request budget.
