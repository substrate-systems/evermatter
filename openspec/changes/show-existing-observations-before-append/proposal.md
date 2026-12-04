# Show existing observations before an append

## Why

An assistant can append a finding that an existing note already contains. A new write identity allows both a verbatim repeat and a paraphrase to save without showing the earlier finding.

## What changes

- **BREAKING** A caller who can read the note's units must read the current category and pass back its proof before adding to it.
- Use the existing tool for a bounded category read and offer further pages. Return an actionable refusal when the proof is missing or stale. A deliberate addition can save after the caller reviews the prior observations.
- Preserve existing receipts and replay for writes that already committed.

## Capabilities

### Modified capabilities

- `semantic-write-contract` gains a read requirement for adding to a populated observation category.

## Impact

The governed observation writer and unit read share the reviewed note version. The change needs no search service, model, or new stored data.
