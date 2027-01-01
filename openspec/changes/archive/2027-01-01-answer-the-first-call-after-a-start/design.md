## Context

A managed server builds its derived files away from the request thread. Until the first build lands, recall abstains and search refuses, both at once, although the build often takes a few seconds.

## Decisions

- The wait is the one the turn already has for its warm-up: at most ten seconds, at most a quarter of the request budget and half of what remains. All waits of one recall share it, and a search waits once. A request without a budget waits for nothing.
- A waiting request holds a request worker. Saves that wait already hold up to half of the workers, so reads get a count of their own, at half of that: both together leave a quarter free, and a read never takes a save's place. A read over its bound answers at once. One shared count was refused, because waiting reads would then turn away saves that wait today.
- The build a waiting request needs is dispatched at once, although the request otherwise holds its index refreshes back: an empty file gives it nothing to read.
- Search waits only for a retrieval catalogue that is warming, then reads once more. It polls the gate that holds it back, because that gate also opens when the required warm-up ends without marking the catalogue ready. Passage-level searches, the `python` backend and a server with event indexes switched off leave before that gate, so they do not wait. Every other refusal stays immediate.
- Note links are not waited for. The reply already answers from pages and lines; it says that links are still loading and does not call the search incomplete. Its positions are `partial`, because a page that only a link names was not read. The store-mode engine derives its link rows with each commit, so it has no such state.
- Only the graph's own start-up proof makes unread links "loading". The warm-up as a whole lasts until the optional models are in, and a graph that fails in that time has failed.

## Risks

A vault whose first build takes longer than the wait answers as before, after the wait. So does a call over the bound on waiting reads, at once. The reply still says that nothing was searched and that the same call can be repeated.
