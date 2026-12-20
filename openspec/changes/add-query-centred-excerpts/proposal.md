# Show matching passages in search and recall

## Why

A page can repeat its subject many times before it gives the relevant detail.
The first mention or the start of a matching chunk can leave an agent unsure which page to read.
A recall lead gives a route to the page but little of its text.

A search can also fail before it retrieves any page.
A caller can group date bounds with other filters, where the compiler rejects those parameter names.

## What Changes

- Choose a short passage that covers distinct query words. Give more weight to words that occur less often in the text.
- Give a recall lead an optional `excerpt` from the text its caller can read. Keep it in compact replies.
- Reserve the leads, links, methods and recurrence pointers first. Skip excerpts for the retrieval hook.
- Accept date bounds alongside other filters in page, unit and passage search. Reject conflicting bounds before retrieval.

## Impact

The change affects `find-recall-efficiency`, `context-activation` and `structured-retrieval-filters`.
Search keeps the same result fields, ranking and release checks. Recall adds `task_context.candidates[].excerpt`.
The selector reads text already available to the request. It makes no additional lookup.

The tests can show where excerpts come from and which routes remain available.
Answer accuracy and the frequency with which an agent opens a relevant page require a separate evaluation.
