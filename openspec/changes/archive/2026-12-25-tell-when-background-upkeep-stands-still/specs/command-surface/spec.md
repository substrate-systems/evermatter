## MODIFIED Requirements

### Requirement: The upkeep review states why it is unavailable

When `review_memory(mode="upkeep")` answers `status: "unavailable"`, the response SHALL carry a `reason` drawn from exactly `worker_not_running`, `no_tick_yet`, `schema_mismatch`, `locked` and `unreadable`. The sidecar states SHALL carry the same names as the effect block's `dreamer_sidecar`. A sidecar that no tick has written SHALL report `no_tick_yet`, not `available`.

#### Scenario: A worker held by its gate says why to another process

- **WHEN** the worker is running and its gate holds it before any tick, and a process without the worker reviews upkeep
- **THEN** the response is `unavailable` with `reason: "no_tick_yet"`
- **AND** `waiting` names the gate's reason, when it began, `source: "sidecar"`, and when the worker recorded it

#### Scenario: No worker has run against this state root

- **WHEN** no sidecar exists and no worker runs in the reviewing process
- **THEN** the response is `unavailable` with `reason: "worker_not_running"`

#### Scenario: A sidecar the reviewer cannot read names itself

- **WHEN** the sidecar exists with an older schema, is held by another writer's lock, or cannot be read
- **THEN** the reason is `schema_mismatch`, `locked` or `unreadable` respectively

## ADDED Requirements

### Requirement: An upkeep wait names its reason, start and source

A `no_tick_yet` response SHALL carry a `waiting` object with the gate's reason code, the UTC time it began, and a `source` of `worker` (the serving process's live state) or `sidecar` (the state the worker last recorded). A `sidecar` wait SHALL also carry `recorded_at`, the UTC time the worker wrote it, so a stopped worker's last record never reads as a live wait.

#### Scenario: The process that hosts the worker answers from its live state

- **WHEN** the gate holds the worker before any tick and the hosting process reviews upkeep
- **THEN** `waiting` names the gate's reason and when it began, with `source: "worker"` and no `recorded_at`

### Requirement: An upkeep reason comes from the worker or its own record

The reason SHALL come from the worker's live state in the process that hosts the worker, and otherwise from what the worker recorded in its own sidecar, never from the empty state of a process that runs no worker.

#### Scenario: A process without the worker reviews upkeep

- **WHEN** a process that runs no worker reviews upkeep and the worker has recorded a wait
- **THEN** the answer carries the recorded wait, not the state of the reviewing process

### Requirement: The upkeep worker records its health for other processes

The worker SHALL record its health at the end of a tick and, within one poll, whenever its gate holds it for a reason other than the one on record, writing at most once per poll, so a process without the worker can read why no tick has run. Off, paused and standby workers SHALL create no sidecar for this record.

#### Scenario: The gate's reason changes

- **WHEN** the gate holds the worker for a reason other than the one on record
- **THEN** the worker records the new reason within one poll

### Requirement: An upkeep review says when the worker stands still

A worker that may run and for two hours neither processed a page nor found that nothing was left stands still. In the process that hosts it, the upkeep review SHALL then carry `waiting` in an `available` answer too: a plain `message`, `since` and `source`. The message SHALL say since when, and that saving and recall are not affected. The reason code SHALL stand under `diagnostics`. A worker that is off, paused or on standby SHALL NOT count as standing still.

#### Scenario: A worker is held for two hours beside listed items

- **WHEN** the worker is switched on, every tick is held for two hours, and the reasons for the wait change meanwhile
- **THEN** an `available` answer carries `waiting.message`, "Background upkeep has made no progress since <time>. Saving and recall are not affected."
- **AND** `diagnostics.waiting_reason` holds the reason code

#### Scenario: The worker finds that nothing is left

- **WHEN** a run ends because no changed page is left
- **THEN** the answer carries no standstill notice

#### Scenario: The worker may not run

- **WHEN** the setting is off or paused, or the service is on standby, for more than two hours
- **THEN** no answer reports a standstill
