## MODIFIED Requirements

### Requirement: The Restoring Answer Carries An Estimate

`MEDIA_RESTORING` SHALL carry an estimate from the bytes not yet restored and a throughput: this restore's own once it has moved bytes for a second, else that of recent restores, kept in a state file across restarts. The answer SHALL say which one it used. The estimate SHALL read `unknown`, never 0, when neither exists or while the restore waits for its slot. A repeated read SHALL get `MEDIA_RESTORING`, never `STORE_BUSY`, and start no second restore.

#### Scenario: A second read during the restore

- **WHEN** a client repeats the call while the restore runs
- **THEN** the call answers `MEDIA_RESTORING` with a fresh estimate, and no second restore starts

#### Scenario: The first restore after a restart

- **WHEN** a restore has finished before the service restarted, and the first restore since the start has moved bytes for less than a second
- **THEN** the estimate comes from the recent restores kept in the state file, and the answer says so

#### Scenario: The first restore in this process

- **WHEN** no restore has finished on this vault and the current restore has moved bytes for less than a second
- **THEN** the answer's estimate reads `unknown`

#### Scenario: A restore that waits for its slot

- **WHEN** the restore waits for the hydration slot
- **THEN** the estimate reads `unknown`, and the answer carries `waited_seconds` and `queue_position`, each `unknown` when not known

#### Scenario: A restore that has run for a while

- **WHEN** a restore has moved bytes for more than a second
- **THEN** the estimate comes from that restore's own rate, and the answer says so
