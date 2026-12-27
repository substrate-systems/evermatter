## Why

A person on a personal server hands a tracklist to Soundiiz and keeps a listening history from ListenBrainz. A person on Evermatter Cloud gets a refusal for both. A Cloud cell has no way out to the internet, and nothing proves that a ListenBrainz account belongs to the caller.

## What Changes

- **Soundiiz first.** `deliver_list` works on Cloud. The cell hands the list to the artifact broker, which already runs in the platform and already has a way out. The broker builds the request from its own shipped row, so a cell never names a host, a method or a path.
- **ListenBrainz second.** A signed-in person connects the account once in Home with the provider's token. Substrate checks the token, discards it and signs a grant for that cell, provider and account. `refresh_source` and its schedule then work on Cloud for that account only.
- A provider is switched on in the platform for named cells first, then for all cells. Each step is undone by the same value.
- The pack loader asks for a declared proof of ownership in place of its blanket refusal of a source on Cloud.

## Out of scope

- A direct connection to Last.fm.
- General web access for a cell, or a new network policy for one.
- A stored provider token.
- The `business` column. Both rows stay off there.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `connected-sources`: the Cloud route, its limits and its switch, the proof of ownership, and the schedule on Cloud.

## Impact

- Code: `artifact_broker.py` gains one route, with new modules for the broker side and the cell side; `list_delivery.py`, `connected_sources.py` and the pack change for Soundiiz; `source_refresh.py`, `source_runs.py` and `source_schedule.py` change for ListenBrainz.
- Platform chart: a provider switch on the artifact broker. No cell setting and no cell network policy changes.
- The Substrate repository: the gateway's grant for a list; the Home form, the token check and the grant for ListenBrainz, and one sentence on the privacy page for each provider.
- `docs/cloud-security-model.md` describes the way out and its limits.
- Rollback: turn the provider off on the broker. The cell then answers as it does today.
