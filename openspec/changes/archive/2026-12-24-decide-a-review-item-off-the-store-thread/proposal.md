# Proposal

## Why

The first version of the look-up for a review decision had faults. While the background index waited for its rebuild, it refused every id, also one that the item's own page proves. The checks of recently saved pages still ran on the store thread. A look-up that its budget ended answered "busy" in place of its own refusal. A decision on the item of one family could also put down a signal that the caller had not seen. The acceptance of a relation suggestion could end busy at every attempt, because its queue read ran in the time that the save has to be taken.

## What Changes

- An entry that its page still yields decides at once, also while the index is behind. The pages committed after the covered point are checked on the request thread, each version once.
- A look-up refuses on the request thread, with its own reason, and says what helps.
- The small queues are read before the whole-vault passes. One look-up per vault runs such a pass at a time.
- An older held pass, a list that is cut, and rows that are still derived count as not read.
- A decision on the item of one family leaves the other families of the page open.
- Before the commit, the write also checks that the caller may still see the pages of the item.
- The acceptance of a relation suggestion reads its queue on the thread that sends the write, before the write.

## Capabilities

### Modified Capabilities

- `epistemic-inbox`: how the item that a decision names is found, and which refusal says what.

## Impact

- `review_ids`, `request_side`, `due_state` and `attention`. No new table, no version constant and no new tool argument.
