# Proposal

## Why

A write reply can name a new review item before the background due-state index holds its page. A decision on that item missed the index. It then read every review queue whole on the store thread, where every other save waited behind it, and ended with "not found", because the queues it read leave out the families that only an explicit list shows. A read that the request budget cut short gave the same wrong answer. Some lists gave an id that no decision could bind. The acceptance of a relation suggestion could end busy at every attempt, because its queue read ran in the time that the save has to be taken.

## What Changes

- A stored entry that its page still yields decides at once, also while the index is behind. The pages committed after the last save that the index holds are checked on the request thread, a limited number of them and each version once.
- A read of the review queues for a decision runs on the request thread, under the request's budget. It refuses there, with its own reason, and says what helps.
- A slow whole-vault pass does not keep an item of a small queue from binding. One look-up per vault runs such a pass at a time.
- The result of an older review pass, a list that is cut, and rows that the store has not finished deriving count as not read.
- The look-up reads the families that can be decided. A list gives no id to an item that no decision takes, and a plain review reference is accepted where an id is.
- A decision on the item of one family leaves the other families of the page open, unless a bare reference names the item.
- The write checks before the commit that the caller may see the pages of the item.
- The acceptance of a relation suggestion, alone or as a step of a plan or an episode, reads its list on the thread that sends the write, before the write.
- In a store-mode vault, a page that already states a relation takes a suggestion. Before, each such acceptance was refused.

## Decisions

- An acceptance reads its list before the save is sent. Handing the read back, as a triage decision does, was rejected: a queued save has no request thread left to run it.
- A partial list decides an item that it holds, because the write checks the suggestion on its page. Refusing every cut list was rejected: a retry would stop at the same pages.
- In a store-mode vault the list is never read on the store thread, because every other save would wait.
- A plan step finds its page when the plan is proposed: the thread that sends the proposal reads the list once for all steps, and the sealed step holds the page. The apply reads that page only. Plans that an earlier release sealed hold the page too. A suggestion that the read did not find is refused at its own step, because a proposal that is sent again can hold a step that is already done.
- A queued acceptance waits while the list is being rebuilt, and the saves behind it wait too, for at most the queue's head wait (30 minutes by default, counted again after a restart). A refusal at once would fail it after each restart.

## Capabilities

### Modified Capabilities

- `epistemic-inbox`: how the item that a decision names is found, and which refusal says what.
- `epistemic-graph`: what a decision without a source path answers when the list does not hold its reference.

## Impact

- The look-up: `review_ids`, `request_side`, `review_lookup`, `due_state` and `attention`.
- The list of relation suggestions: `relation_queue`, `epistemic_graph` and `semantic_contract`.
- The write that declares its read: `command_surface`, `commands`, `writer_lease`, `curation` and `vocabulary_application`.
- A save that the intake holds: `write_intake_guard` and `write_intake_relation`.
- No new table, no version constant and no new tool argument.
- The replay of a repeated call stays before the binding.
- The change `bound-request-latency-across-surfaces` holds the earlier wording for stored due entries. Its delta points to this requirement for every other id.
