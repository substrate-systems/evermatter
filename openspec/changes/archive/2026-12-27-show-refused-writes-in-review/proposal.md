## Why

A Records collection keeps each write that its rules refuse, so no fact is lost. The copy is visible only to a caller who inspects that one collection. The daily review never names it, so a refused fact can stay out of the collection without anyone knowing. The inspection list also stops at 20 copies without saying so, and it does not name the page that shows what was refused. Sources saved without a kind have no count either.

## What changes

- The default review lists each refused write until it is finished or discarded, and names its saved copy.
- Inspection of a collection names the saved copy of each listed write and counts the writes that its list leaves out.
- The audit counts saved Sources that have no chosen kind and says how many arrived in the last week, so a backlog that grows differs from one that only waits.

## Capabilities

### Modified Capabilities

- `attention-queue` adds the `held_record_writes` category to the default review.
- `action-first-audit` adds the `source_kind_missing` count.
- `records` adds the saved copy's path and the omitted count to inspection coverage.

## Impact

The default review can show new items after an update, for writes that were refused earlier. No stored data changes. Nothing is finished or discarded automatically.
