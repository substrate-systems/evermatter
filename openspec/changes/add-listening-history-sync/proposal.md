## Why

A connected source refreshes only when a person or an agent asks. A listening history then goes stale between conversations, and an agent that answers "what have I played lately" reads old data without knowing it. A refresh also keeps the whole overlap window every time, so frequent refreshes grow the vault much faster than the person's listening does.

The person needs four things:

- The history stays current without anyone asking.
- Every answer says how current and how complete the history is.
- Older history arrives once, from the provider's own export.
- The same listen, reported by two scrobblers, counts once.

## What Changes

- A person turns on a schedule for a connected source with `records.refresh_source` and `schedule: {every}`. The personal service's HTTP process then refreshes that source in the background while the person stays the vault's owner; a stdio server runs no schedule and says so. `schedule: off` turns it off.
- A refresh keeps and imports only the items that are not stored yet, or whose mapped fields changed. A quiet hour writes nothing to the vault unless a duplicate sweep still has plays to mark, and an hour with one new listen writes one row.
- The service keeps each connection's run state itself. Every refresh reply that is not a refusal, and the first page of `query_records` on a connected collection, return a `coverage` block: last success and its age, the newest and oldest stored listens, the provider's count, a lower bound on missing listens, missing older history, the schedule and the rows used, with a one-sentence note on a read when the history is stale or has a gap. An unknown value stays visibly unknown.
- A ListenBrainz export ZIP that the person uploads imports into the same collection through a shipped preset. The service stores no token and never pages backwards through the API.
- A listen that two submission clients reported gets `play_counted: false` and `duplicate_of` on one of the two rows. No row is deleted.
- A listen keeps the provider's MusicBrainz mapping, and a refresh saves a mapping that the provider filled late.
- The connected collection declares indexes on `recording_mbid`, `artist` and `release`, and day and week rollups by artist, album and track, grouped by `play_counted`.

## Out of scope

- **Last.fm without ListenBrainz.** A Last.fm-only user connects through ListenBrainz's own Last.fm importer. A direct Last.fm connection is deferred.
- **Exports from other services**, such as Spotify. A preset for one adds its own collection later.
- **Links from a listen to the person's library collections.** Listening history, opinions and the library stay separate signals that an agent joins at query time.
- **A summary shape for items-mode histories over 100,000 rows.** A connected collection lives in the vault's SQLite store, which has no row limit.
- **Cloud.** An ownership proof for a source account and the Cloud egress route stay a later change, carried from `add-connected-sources`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `connected-sources`: a refresh keeps only new or changed items; a source row may name a count URL, a duplicate window, indexes, rollups and an export preset; and new requirements for the schedule, run state, coverage, export backfill, duplicate marking, identifiers, query shape and the row limit.

## Impact

- Code: `source_refresh.py`, `connected_sources.py`, a new `source_schedule.py` worker started by `server_runtime.py`, a one-item mapping entry point in the importer, and the shipped `connected-sources` pack.
- Personal servers only. The schedule never runs on a hosted or business deployment, where the `listenbrainz` row is off.
- Rollback: an older release has no scheduler and ignores the host-local schedule. The added fields, indexes and rollups are additive.
- Outside this repository: the music-discovery skill gains a rediscovery mode that reads `coverage` before it says "lately" or "never".
