## Context

The published v0.211.2 wheel and main at `2546ea1e1` both save a verbatim repeat and a paraphrase as fresh appends. Retrying with the original key returns the original observation and content hash. Reusing that key for different content fails.

The append also accepts a stale page ID. The existing preview token refuses a changed note. On a standalone note, that token requires a relation review hash that the public append cannot carry.

## Decisions

### Reuse the unit read

Require a current unit read before appending to a populated category. The existing unit read already returns observation text, categories, and IDs. Adding a read proof makes that response usable for the append without adding a separate tool. An assistant that already read the current units can append in one call. [Writing effective tools for AI agents](https://www.anthropic.com/research/writing-tools-for-agents) grounds the choice to put the decision context on the existing tool.

Showing a bounded selection in the append refusal would cost one response and could hide the matching paraphrase. Showing every observation there would duplicate the unit read or require another paging contract. The unit read lets the assistant compare the full category before deciding. Both approaches add at least one call for a blind append to a populated category.

### Bind the proof to the served snapshot

Issue the proof only with a successful complete unit read. Use a separate, domain-labelled digest of the authorised note snapshot. Its input includes the note bytes, so the existing write response's `after_hash` or a short page ID cannot supply the proof. Bind it to the vault and target note. Version the digest and recheck it against the snapshot the writer already uses. Keep the writer's compare-before-commit check for changes after validation.

Generate the unit view and proof from the same admitted snapshot. Keep the proof out of partial views, ordinary write replies, retry arguments, and diagnostics. The unkeyed digest prevents accidental reuse of write replies. A caller that already has the admitted note bytes can derive it. Every read and write still checks current permissions. An assistant can still confirm a redundant observation. The product test verifies whether the assistant uses the unit read to decide.

Reuse the parsed target note and canonical category to decide whether the requirement applies. Use the unit read's visibility rules. When the unit read has no complete admitted view, apply the existing write policy. This includes a restricted view or unavailable vocabulary definitions. Hidden units cannot affect the guard. Check any supplied proof on an available full view, including when a concurrent change emptied its category. Apply the check to the governed observation append leaf, including its preview and public wrappers. Existing edit, removal, and supersession paths keep their current contracts.

### Keep receipt semantics

Raise a typed precommit refusal. A normal return from the queue's background call would mark the append applied. Let the existing queue settlement classify the refusal on the original receipt.

Preview has no mutation identity. A confirmed append adds the read proof and uses a new explicit key, or the normal implicit identity for its new payload. Start it only after a definite no-save outcome. A queued or uncertain receipt must settle first. The exact committed request replays within its existing retention window before the append leaf runs.

## Risk and delivery

The extra read is a cost for a caller that used to append blindly. A first observation or an append after a current unit read avoids that round trip. The acceptance check requires the repeat to leave one observation and the legitimate refinement to add one. Compare subscription-backed agents against the current guide on those cases. Treat one draw per case and arm as a workflow check.

Use the load target from `make-vault-store-canonical`: 20,000 pages and about 100,000 units. Exercise the real public append and unit read against the same synthetic store before and after. Record note bytes, units, response bytes, writer boundary hold, and combined review and confirmation time. Check the existing warm write p95 target below four seconds on its 2,000-page and 8,000-page fixtures. Optional post-commit observation keeps its two-second budget. The added work stays within one already-read or already-parsed target.

Ship through the ordinary release after the sequenced prerequisite repairs and verification. Verify the built artifact in a disposable vault. Revert the change to restore one-call blind appends. The change needs no data migration.
