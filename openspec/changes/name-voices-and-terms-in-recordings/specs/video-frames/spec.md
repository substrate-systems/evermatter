## MODIFIED Requirements

### Requirement: The Restoring Answer Carries An Estimate

`MEDIA_RESTORING` SHALL estimate from the bytes not yet restored at a throughput: the restore's own after a second of transfer, else recent restores', kept across restarts. While it waits for a slot, the bytes of every holder of the hydration budget SHALL count as ahead, and the answer SHALL add `waited_seconds`. It SHALL name its basis. Without a throughput the estimate SHALL read `unknown`, never 0. A repeated read SHALL get `MEDIA_RESTORING`, never `STORE_BUSY`, and start no second restore.

#### Scenario: A second read during the restore

- **WHEN** a client repeats the call while the restore runs
- **THEN** the call answers `MEDIA_RESTORING` with a fresh estimate, and no second restore starts

#### Scenario: The first restore after a restart

- **WHEN** a restore finished before the service restarted, and the first restore since the start has moved bytes for less than a second
- **THEN** the estimate comes from the recent restores kept in the state file, and the answer says so

#### Scenario: The first restore in this process

- **WHEN** no restore has finished on this vault and the current restore has moved bytes for less than a second
- **THEN** the answer's estimate reads `unknown`

#### Scenario: A restore that waits for its slot

- **WHEN** the restore waits for the hydration slot and recent restores have a throughput
- **THEN** the estimate covers the bytes that every holder of the hydration budget holds plus this restore's bytes, and its basis reads `bytes ahead and recent restores`
- **AND** the answer carries `waited_seconds` and says that another waiting restore may take the slot first

#### Scenario: A restore that has run for a while

- **WHEN** a restore has moved bytes for more than a second
- **THEN** the estimate comes from that restore's own rate, and the answer says so
