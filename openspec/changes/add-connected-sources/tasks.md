# Tasks

## 1. Registry and time basis

- [x] 1.1 Add `vocabulary/packs/core/connected-sources.yaml` with the `listenbrainz` source row and the `soundiiz` destination row, and `connected_sources.py`, which loads and validates the pack without a vault overlay.
- [x] 1.2 Refuse a source row with `credential: none` that is `on` in the `hosted` or `business` column.
- [x] 1.3 Add the `unix` option to an import time basis.
- [x] 1.4 Add the optional `connection: {provider, account}` key to a saved import.

## 2. Requests

- [x] 2.1 Add `provider_request.py`: one GET or JSON POST through the shared URL validation and pinned connection, with no redirect, the Evermatter `User-Agent`, a byte cap, an in-memory body, the status and the rate-limit headers.

## 3. Actions

- [x] 3.1 Add `refresh_source` and `deliver_list` to `RECORDS`, the `connection` argument to `record_memory`, and the write classification in `commands.py`.
- [x] 3.2 Build `source_refresh.py`: resolve, connect or adopt, read the cursor, page forward, check stored keys, preserve, import, and answer.
- [x] 3.3 Build `list_delivery.py`: validate, send, and answer.
- [x] 3.4 Publish the contract text, including what the actions never do, and add one generic line to the skill scaffold.
- [x] 3.5 Raise the door schema budgets deliberately and regenerate the tool schema fixtures.

## 4. Proof

- [x] 4.1 Test the registry, the time basis, paging, connection, outcomes and delivery against a local origin with invented data.
- [x] 4.2 Run a real-model probe of both actions against the real tool schemas and refusals, with pattern-breaking inputs.
- [ ] 4.3 After release, refresh the owner's plays collection and deliver one list through a hosted chat app on a personal server. Record the counts in a private run record.

## 5. Cloud (later change)

- [ ] 5.1 Add an ownership proof for a source account that verifies once and keeps nothing.
- [ ] 5.2 Choose and build the Cloud egress route for both roles, then turn the rows on for `hosted`.
