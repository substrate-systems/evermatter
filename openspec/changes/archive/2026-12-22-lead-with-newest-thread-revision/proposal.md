## Why

A thread of saved session revisions keeps every earlier revision as a page that a later one replaces. Recall's task leads ranked each revision as an equal page, so a turn that named a piece of work could fill its leads with replaced revisions and serve none of the current ones. The map already serves only a thread's newest revision; the leads did not. A lead from a replaced page also looked like any other lead, so an agent could repeat an outdated state as the current one.

A search limited to a project drops every page that declares no project. Saved session revisions and evidence often declare none, so such a search can miss the work it asks about and never say so.

## What Changes

- Each task-discovery lane counts a hit on a thread revision as a hit on that thread's newest revision that the caller may be served, once, at the best rank any revision reached, before the lanes are fused. Older revisions stay searchable, so their words still reach the thread.
- A task lead whose page is no longer current carries `current: false` and a reason that says so. For a caller with full source access it also names `successor_ref`, the current page that replaced it, when the caller may be served every page on the way. A current lead is unchanged. The compact reply keeps both fields.
- A search with a query and a project filter adds a sentence to its `notice` that counts the matches among pages that declare no project, and says to search without the filter to see them. A restricted caller is told only that more may exist.

## Capabilities

### Modified Capabilities

- `context-activation`: task leads are one per thread, its newest revision, and a lead from a page that is no longer current says so.
- `structured-retrieval-filters`: a project-filtered search names the matches its filter left out.
