# Proposal

## Why

A recall can reach the page that answers a message and never show the line that gives the answer. A lead carries its page's title and its opening. The blocks that quote lines of a reached page choose them by kind: `positions` by the trait `position`, `standing_rules` by the trait `standing`. A line of any other kind stays unseen until the agent opens the page. The reply tells the agent to open the page before it relies on it; the line then costs a further call.

A `search_memory` call with the same words quotes exactly that line. The recall then serves less than the plain search beside it.

An invented example: a page about a touring bicycle holds three preferences and the line `[fact] The rear wheel was laced with double-butted spokes`. The message "Which spokes did the workshop lace into the rear wheel of the touring bicycle?" reaches the page. The reply quotes the three preferences and not the fact.

## What Changes

- A recall serves a `matching_lines` block: the current lines of the pages it reached that share words with the message, whatever their kind, each whole, with its reference, its page and its date.
- The unit search that the packet's own lanes and `search_memory` use ranks the lines. Nothing new ranks or chooses.
- The pages are those of the task context, of the turn slice and of the domain profiles that the turn touched. The type of a page does not matter.
- A line that the reply already shows in `positions`, `standing_rules`, the stance or `domain_profiles` is not repeated.
- At most three lines of one page and six on the first page of the block, within 8,000 characters. A next page (`page-recall-lists`) reads past all three bounds.
- When a reply must be cut, the block shortens to three lines with the other lists, and goes only after the general lists, the records and the positions.
- The summary names the leads that the message itself names before other leads. The order of the leads does not change.
- The read engine serves the same block, or leaves the recall to Python.

## Capabilities

### New Capabilities

- `matching-lines`: the block, its pages, its ranking, its bounds, its states and its release rules.

### Modified Capabilities

- `context-activation`: the agenda follows the new block, and the summary names a named page first.

## Impact

- New `src/evermatter/matching_lines.py`. It reuses `lexstore.search_semantic_units_result`, `session_units.admit` and `session_units.current`, and `positions.fill`, `positions.pin` and `positions.guard_block`.
- `commands.py` and `context_views.py` compile the block after the domain profiles; `governance/egress.py` decides it again on the way out and places it.
- `recall_summary.py`, `recall_fit.py`, `read_next_action.py`, `served_context.py` and the retrieve hook keep, cut, name, record and show it. `served_context` gains a column, which a release before this one ignores.
- `native/read-engine`: the part `matching_lines`, and the same rule in the summary.
- Out of scope: paging, other size limits, the ranking of leads, and lines that are not semantic units (see the design).
