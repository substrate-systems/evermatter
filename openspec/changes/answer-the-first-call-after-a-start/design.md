## Context

A managed server builds its derived files away from the request thread. Until the first build lands, recall abstains and search refuses, both at once, although the build often takes a few seconds.

## Decisions

- The wait is the one the turn already has for its warm-up: at most ten seconds, at most a quarter of the request budget and half of what remains, all waits of one call together. A request without a budget waits for nothing.
- The build a waiting request needs is dispatched at once, although the request otherwise holds its index refreshes back: an empty file gives it nothing to read.
- Search waits only for a retrieval catalogue that is warming, then reads once more. Every other refusal stays immediate.
- Note links are not waited for. The reply already answers from pages and lines; it says that links are still loading, keeps its positions whole and does not call the search incomplete. The store-mode engine derives its link rows with each commit, so it has no such state.

## Risks

A vault whose first build takes longer than the wait answers as before, after the wait. The reply still says that nothing was searched and that the same call can be repeated.
