## Why

The list of suggested links used up the whole time of its call beside a busy thread and answered `warming`. One query returned a row for each page, and Python gives up the interpreter lock at every row. The reply then said that the graph was being rebuilt, which nobody did.

## What Changes

- The list reads its pages in blocks of 500, one row a block, in the order of the key. The number of queries now grows by one for each block, so the promise of a query count independent of the page count changes to a fixed count beside the block queries.
- A read that ran out of time, or whose access rules changed, names that reason and offers a retry at once.

## Impact

- Affected spec: `epistemic-graph`
- Affected code: `epistemic_graph.py`, `relation_queue.py`
