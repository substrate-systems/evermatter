# Proposal

## Why

A person keeps their listening history on a service such as ListenBrainz, and builds playlists on a service such as Soundiiz. An agent that helps them with music needs both: recent plays next to their opinions, and a way to hand a tracklist to their music app.

Today an agent with a shell can fetch new listens, convert each timestamp by hand, preserve the answer and import it. That takes several calls, and an agent in a hosted chat app has no shell to make them. The importer also cannot read a unix timestamp, so every row's time is converted outside Evermatter. A tracklist reaches Soundiiz only through a client that can call Soundiiz itself.

## What Changes

- **One registry of connected sources.** A shipped pack, `connected-sources`, holds one row per provider. A row has a closed `role` of `source` (Evermatter pulls from it) or `destination` (Evermatter hands a list to it). It also holds the provider's host, request shape, limits, credential kind and deployment states. A vault overlay changes nothing, because a row names an outbound host. A new provider shaped like these two (no credential, the account in the URL path, a time cursor, a list import link) is a row, not a new tool; a provider that needs a key, another request shape or another answer needs code first.
- **`refresh_source`, a new `record_memory` action.** The first call names the provider and the account and connects a collection. Every later call names only the provider. Each call reads the collection's newest cursor value, steps back a fixed overlap, fetches the newer items page by page, keeps them oldest first as one Evidence file, re-serialised from the provider's answers, and starts one import of that file. The natural key absorbs the overlap.
- **`deliver_list`, a new `record_memory` action.** It sends a title and up to the row's limit of tracks to a destination, and answers with the import link and its expiry.
- **An import time basis reads unix time.** A basis `{instant: <path>, unix: seconds | milliseconds}` reads a number as a UTC instant.
- **First providers:** ListenBrainz (source) and Soundiiz (destination). Both need no credential.
- **Personal servers first.** Each row is on for the `personal` column and off for `hosted` and `business`. A Cloud cell has no outbound network, so it answers that the provider is not available there.

## Capabilities

### New Capabilities

- `connected-sources`: the registry, the two actions, the cursor and overlap rule, outcomes, limits, the unix time basis, and what the actions never do.

### Modified Capabilities

None. The new actions and the saved-import `connection` key are specified in `connected-sources`.

## Impact

- Code: a new `connected_sources.py` (registry), `source_refresh.py` and `list_delivery.py`; `record_memory.py`, `operation_entries.py`, `public_surface.py` and `commands.py` (write classification); `collection_store/importer.py` (unix basis and the saved import `connection` key); a small JSON request helper beside `client_artifacts.py`.
- Pack: `vocabulary/packs/core/connected-sources.yaml`.
- Tool schema: the `manage_memory` door gains two operation names and one sentence that names them. The schema budget rises deliberately.
- Cloud: no change in this batch. A later change adds the Cloud egress route and an ownership proof for a source account.
- No store schema change, no scheduler, no new service.
