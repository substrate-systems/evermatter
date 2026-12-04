# Surface failures that keep recurring

## Why

Evermatter records each failure one at a time, and nothing counts how often the same failure comes back. An agent that starts work on a subject is not told that earlier attempts at the same work failed.

The gap was observed on 29 November 2026. An invented example shows the mechanism. A product's incident collection names the failing part of each incident in free text, and no field names the failure mechanism. The same sync failure is filed four times over two months, each time after a different fix, and each row links the same diagnosis page. Nothing counts those rows, so nothing reports that the failure keeps coming back.

Attempts at a fix are invisible in the same way. A pull request can go through many review rounds without merging while memory holds no trace of those rounds. Each new session therefore starts the same work again without being told that the earlier attempts failed.

## What Changes

- A Records manifest can declare a `recurrence` binding. The binding names a link field and the type of page that a link must reach to form a group, such as a diagnosis page. It also names the date and outcome fields, the outcome values that settle, and one of two settle modes:
  - `row`: each row settles itself. This mode fits incidents, whose status is edited in place.
  - `streak`: a settled row settles every earlier row in its group. This mode fits attempts, where a success ends a run of failures.
- A new deterministic advisory family, `recurring_outcomes`, reports each group with at least three open rows (the count is authored). It joins the maintained due-state projection, so it reaches agents through the existing `due_state` block on recall and write responses, and through the attention view.
- A write to a bound collection says when the new row joins a recurring group. When the row links no group page, the write says so and names the collection's largest open groups.
- `recall_context` serves at most two prior-attempt pointers. It serves one when the packet already serves a group's page, or when a served page or resolved anchor has a project that the bound collection's `claims.match.project` declares. A pointer gives the counts and the references. It never carries unit text.
- The audit counts the rows that link no group page, so the share of rows without a group is measured.
- Nothing in this change classifies rows, calls a model, or writes on its own. The active agent links rows to diagnosis or goal pages through the existing writers, as `context-miss-learning` requires.

## Capabilities

### New Capabilities

- `recurring-outcomes`: the manifest binding, the `recurring_outcomes` family, the write advisory and the count of rows without a group.

### Modified Capabilities

- `context-activation`: recall serves bounded prior-attempt pointers.
- `attention-queue`: the new family is registered in the default union and the due-state projection.

## Impact

- Code: manifest validation for the binding (`structured_collections.py`), a family beside `unreflected_outcomes` (`due_state.py`, `audit.py`, `attention.py`), the record-write delta and advisory, and one packet block in the recall assembly (`context_views.py`). Tool input schemas do not change.
- Data: nothing changes until a vault owner adds a binding. A binding over diagnosis links that rows already carry reports groups without any new curation. Groups cover only the rows that link a diagnosis page. The write advisory and the row count are the levers that raise that share. Linking older rows is governed curation of the owner's vault and is not part of this change.
- Cost: the audit reads bound collections and the frontmatter of the pages their rows link. A write reads the groups that its row leaves and joins, and adjusts the row count by one. Recall reads the projection, not the store.
- Not covered: recall quality itself, the review-round rule in the coding harness, and the retention of a failed write's bytes. Other work owns each of these. A harness can keep one row for each review round or run in a collection with a `streak` binding and get the same alarm. That collection is the harness's change.
