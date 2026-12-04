## Context

The published v0.211.2 wheel and main at `2546ea1e1` both save a verbatim repeat and a paraphrase as fresh appends. Retrying with the original key returns the original observation and content hash. Reusing that key for different content fails.

The append also accepts a stale page ID. The existing preview token refuses a changed note. On a standalone note, that token requires a relation review hash that the public append cannot carry.

## Decisions

### Read the requested category through the existing unit tool

Use `read_page(part="units")` with a category and the proposed text in its options. Return a bounded page from that category and no note body. Show an exact text match first when available. Reuse the existing in-process unit ranking for other matches if it can operate on the parsed category. Use note order if reuse needs a second scan or an index. The rank orders what the caller sees. It never decides that two observations mean the same thing. If there is no match, show units in note order.

Issue proof on the first page and label any omitted content. Offer further pages through the existing continuation. A caller can make a deliberate addition after one category read. The guard requires a fresh read even when a paraphrase might sit outside the first page. This bounds required calls for a large note. [Writing effective tools for AI agents](https://www.anthropic.com/research/writing-tools-for-agents) recommends bounded, relevant responses through existing tools.

### Bind each page and the proof to one admitted view

Read the note and select its units from the same admitted snapshot. Resolve category aliases through the same selected registry on both paths. Reuse the existing signed view continuation. Bind it to the vault, note, canonical category, proposed text, admitted scope, selected vocabulary, and exact source version. If one changes, restart the read. Use the ordered unit and text position as the page boundary.

Limit a category response to 8 KiB of serialised tool payload, including proof and continuation. Split a long observation into ordered text pieces and include its unit ID with each piece. Use the parsed view cache where it matches the snapshot and vocabulary. Keep one target read per request, with no corpus search or per-unit lookups.

Use a domain-labelled digest for the proof. It includes the admitted note bytes and the view binding. A prior write's hash or a short page ID cannot supply it. The unkeyed digest prevents accidental reuse. A caller with the admitted bytes can derive it. Keep the proof out of ordinary write replies, retry arguments, and diagnostics.

Accept the proof through a separate append argument. Validate it when supplied even if the category is now empty. At the commit fence, recheck the note snapshot and selected vocabulary through the existing semantic dependencies. Apply the check to the governed append leaf and its previews. If read policy or vocabulary makes the category view unavailable, apply the existing write policy. A bounded response can still issue proof. Withheld units cannot affect the guard.

### Keep receipt semantics

Raise a typed precommit refusal. A normal return from the queue's background call would mark the append applied. Let the existing queue settlement classify the refusal on the original receipt.

Preview has no mutation identity. A confirmed append adds the read proof and uses a new explicit key, or the normal implicit identity for its new payload. Start it only after a definite no-save outcome. A queued or uncertain receipt must settle first. The exact committed request replays within its existing retention window before the append leaf runs.

## Risk and delivery

The extra read is a cost for a caller that used to append blindly. A first observation or an append after a current category read avoids that round trip. The acceptance check requires the repeat to leave one observation and the legitimate refinement to add one. Prove a legitimate append to the 1,000-unit synthetic note can save with one bounded category read and one confirmation. Compare subscription-backed agents against the current guide on those cases. Treat one draw per case and arm as a workflow check.

Use the load target from `make-vault-store-canonical`: 20,000 pages and about 100,000 units. Exercise the real public append and category read against the same synthetic store before and after. Record note bytes, units, response bytes, writer boundary hold, and combined review and confirmation time. Check the existing warm write p95 target below four seconds on its 2,000-page and 8,000-page fixtures. Optional post-commit observation keeps its two-second budget. The added work stays within one already-read or already-parsed target.

Ship through the ordinary release after the sequenced prerequisite repairs and verification. Verify the built artifact in a disposable vault. Revert the change to restore one-call blind appends. The change needs no data migration.
