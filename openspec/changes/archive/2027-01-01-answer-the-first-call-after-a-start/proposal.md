## Why

Soon after a server starts, the first recall answers that it searched nothing, the first search refuses several times, and a reply whose note links are not loaded yet says that part of memory could not be read. Nothing is broken in any of these: the process is still starting. A person hears that memory has nothing, or that it failed.

## What Changes

- A recall with a time budget waits inside it for the first build of the activation index and of the context catalogue.
- A search with a time budget waits inside it for a retrieval catalogue that is still warming, then reads once more. Passage-level searches, the `python` backend and a server with event indexes switched off answer at once, as before.
- Only some of the request workers may wait this way, so calls that need no warm-up are still served.
- Links that the graph's start-up proof holds back are reported as loading, not as a failed read.

## Capabilities

### Modified Capabilities

- `context-activation`: the first recall after a start waits before it abstains; links still loading are their own reason.
- `recall-read-path`: a search waits for a warming catalogue before it refuses.

## Impact

A first call after a start can take longer, never longer than the wait its own budget allows, and answers where it returned nothing if the start ends within that wait. Calls without a budget, and a warm process, behave as before.
