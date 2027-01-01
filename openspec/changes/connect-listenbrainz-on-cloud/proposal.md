## Why

A person on a personal server keeps a listening history: Evermatter fetches their plays from ListenBrainz every hour. A person on Evermatter Cloud gets a refusal. A Cloud cell has no way out to the internet, and nothing shows that a ListenBrainz account belongs to the caller.

## What Changes

- In Home, a signed-in person connects ListenBrainz with the token from their ListenBrainz settings. Home checks the token with ListenBrainz, keeps the account name and forgets the token.
- The newest plays then arrive within minutes, and new ones by schedule, without a word in a chat. `refresh_source` works on Cloud for that account. The platform's broker makes the requests, on the route that `serve-connected-sources-on-cloud` adds.
- Home shows the connection and ends it. An ended connection stays ended, also when the vault is restored from a backup.
- One queue for all cells keeps to the provider's limit. Cells take turns.
- The requirements also state the rule that Home's switch for a list destination follows: nothing is sent until the person turns the service on. The platform enforces it, so this repository has no task for it.

## Out of scope

- A stored provider token, and the higher request limit that it may give.
- A direct connection to Last.fm.
- The `business` column. The row stays off there.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `connected-sources`: the connection of an account on Cloud, the fetch through the broker, and the schedule on Cloud.

## Impact

- Evermatter: the broker's provider route gains the source role; `source_refresh.py`, `source_runs.py`, `source_schedule.py`, `connected_sources.py` and the pack change. A personal server behaves as before.
- Substrate: one table, a form and a disconnect button in Home, the connection's identifier in a header of the gateway, one address where the broker asks whether a connection is live, and a sentence on the privacy page.
- Rollback: turn the provider off on the broker. The rows that were saved stay.
