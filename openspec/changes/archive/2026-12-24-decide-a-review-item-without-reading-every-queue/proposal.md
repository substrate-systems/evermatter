# Proposal

## Why

A write reply can name a new review item before the background due-state index holds its page. A decision on that item missed the index. It then read every review queue whole on the store thread, where every other save waited behind it, and ended with "not found", because the queues it read leave out the families that only an explicit list shows. A read that the request budget cut short gave the same wrong answer. Some lists gave an id that no decision could bind.

## What Changes

- A decision also knows the entries of the pages committed after the point that the index covers. It checks a limited number of such pages itself. Past the limit, and while the index covers no point, it answers with a refusal that can be sent again.
- A read of the review queues for a decision runs on the request thread, under the request's budget. The write is attempted again with its result. A read that did not finish gives a refusal that can be sent again.
- The look-up reads the families that can be decided. A list gives no id to an item that no decision takes, and a plain review reference is accepted where an id is.
- The acceptance of a relation suggestion by id, and the answer to a vocabulary question by id, follow the same rule for the relation queue.

## Capabilities

### Modified Capabilities

- `epistemic-inbox`: how the item that a decision names is found, and which refusal says what.

## Impact

- `review_ids` binds, `due_state` answers for the newest pages, and `request_side` runs a long read on the request thread between two attempts of one write. No new table, no version constant and no new tool argument.
- The replay of a repeated call stays before the binding.
- The change `bound-request-latency-across-surfaces` holds the earlier wording for stored due entries. Its delta now points to this requirement for every other id.
