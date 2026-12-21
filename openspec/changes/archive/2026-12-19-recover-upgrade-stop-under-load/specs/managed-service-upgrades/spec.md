## MODIFIED Requirements

### Requirement: A stopped worker's replacement is awaited under the cold-start budget

Once the previous worker has been stopped, the system SHALL bound the wait for its replacement to report ready by the cold-start budget rather than by the cutover budget, on every path that reaches it: a promoted standby, a cold one-worker start, and the roll-forward of a recorded transition. The cold-start budget SHALL be one window, shared with the supervisor's own start, with a floor below which an operator cannot configure it.

#### Scenario: A write during the standby warm leaves the promoted worker repairing

- **WHEN** a client write lands while the candidate is warming, promotion reports the proved snapshot as `advanced`, and the promoted worker delegates its retrieval catalog to a background repair that outlasts the cutover budget
- **THEN** the supervisor keeps waiting for that worker's readiness inside the cold-start budget
- **AND** the upgrade completes and admission resumes to it
- **AND** the worker that already holds state is never stopped for being slow

#### Scenario: Resume waits out the same replacement

- **WHEN** a recorded failed transition is rolled forward and its replacement reports ready only after the cutover budget but inside the cold-start budget
- **THEN** the roll-forward completes, the transition record is accepted and the replacement serves
- **AND** the recovery does not stop a replacement whose warm was still progressing

#### Scenario: The replacement exits before readiness

- **WHEN** the replacement process exits before it reports ready
- **THEN** the upgrade fails immediately rather than waiting out the cold-start budget
- **AND** the failure identifies that the candidate exited before readiness

#### Scenario: The replacement never reports ready

- **WHEN** the replacement stays alive on the expected release but never reports ready
- **THEN** the upgrade fails at the end of the cold-start budget, not at the cutover budget
- **AND** the transition record is retained as failed, ingress is unavailable, the owned process is stopped and an accepted promotion is preserved in the handoff record
- **AND** the handoff record reports the window the replacement burned and what it last reported waiting on

#### Scenario: A request arrives while the replacement is still warming

- **WHEN** a request reaches the public endpoint while the supervisor is waiting for the replacement to report ready
- **THEN** it is held only within the admission wait budget and is then answered explicitly as not dispatched
- **AND** it is never queued for the length of the replacement's warm

## ADDED Requirements

### Requirement: The cutover budget ends at the stop's first signal

The cutover budget SHALL bound the upgrade up to the stop's first signal, because until then the upgrade can still be abandoned and admission returned to a worker that is serving. The stop SHALL be bounded by its own budget. The held-upload cleanup and the offline migrator SHALL each be bounded by their own budget, which starts when that step starts, after the stop has proven exit.

#### Scenario: A long drain leaves the migrator its whole budget

- **WHEN** the drain uses its whole attempt and the target declares a state migration
- **THEN** the migrator runs with its full budget from the stop's proven exit

### Requirement: A cheap failure ends the replacement wait at once

A longer wait SHALL NOT weaken the failures that are cheap to detect. A replacement that exits before reporting readiness SHALL fail immediately and identify that it exited, and a replacement answering as a different release SHALL fail immediately. Only a replacement that is alive and serving the expected release SHALL be waited out.

#### Scenario: A replacement on another release is not waited out

- **WHEN** the replacement is alive but answers as a different release than the target
- **THEN** the handoff fails at once and does not wait for the cold-start budget

### Requirement: A replacement that never reports ready fails as before

A replacement that never reports ready inside the cold-start budget SHALL produce the same terminal outcome as before: the transition record is retained as failed, the supervisor enters recovery, public ingress is unavailable, owned processes are stopped with their exit proven, and a promotion that was accepted before the failure is preserved in the handoff record.

#### Scenario: A silent replacement leaves a transition to resume

- **WHEN** a replacement stays alive and silent past the cold-start budget
- **THEN** the supervisor reports that it needs recovery, with the owned processes' exit proven
- **AND** the retained failed transition record is what a later resume rolls forward

### Requirement: Admission and polling stay bounded during the replacement wait

Admission during the replacement wait SHALL remain bounded and explicit, with no request held without a bound. The operator tooling's deadline for polling a transition SHALL cover the standby warm, the cutover, the stop, the migrator and the cold-start budgets, read from the supervisor's status, so it does not report failure while the supervisor is still legitimately waiting. A status without those budgets, from an older supervisor, SHALL make the tooling compute them itself, as before.

#### Scenario: The polling client reads the supervisor's budgets

- **WHEN** the stop uses its whole grace and proof window before the replacement reports ready inside the cold-start budget
- **AND** the unit sets a proof window longer than the default, or the supervisor's status predates the budget fields
- **THEN** the operator tooling is still polling when the upgrade completes, and reports success

### Requirement: The handoff record reports the replacement wait

The handoff record SHALL report the time from the previous worker's stop to the replacement's readiness, on a failed handoff as well as a successful one. It SHALL report the replacement's last waiting component as `replacement_waiting`, distinct from a discarded standby's `waiting` component. None of these records SHALL affect any budget, wait or outcome.

#### Scenario: A failed handoff keeps its wait record

- **WHEN** a handoff fails after the stop while its replacement waits on a component
- **THEN** the record reports the time from the stop and the component as `replacement_waiting`
- **AND** no budget, wait or outcome changes because of that record

### Requirement: Wait records outlive their handoff, and a discarded standby starts nothing

Readers SHALL preserve both `waiting` and `replacement_waiting` in historical records. A discarded standby SHALL NOT start a replacement or report a replacement readiness measurement.

#### Scenario: A discarded standby leaves no replacement

- **WHEN** a handoff discards its standby before the stop
- **THEN** no replacement starts, and the record holds no replacement readiness measurement
- **AND** a reader of an older record keeps both `waiting` and `replacement_waiting`

### Requirement: The upgrade's stop escalates within its own budget
The upgrade's stopping step SHALL send SIGTERM to the old worker's process group and owned descendants. After a grace period, it SHALL send SIGKILL to the group and to each owned descendant that is still alive. It SHALL then wait for proof of exit for a proof window, sending SIGKILL to each owned descendant it newly observes and nothing more to a process it has already killed. When the proof window ends without proof, the transition SHALL fail with the exit unproven, as before.

#### Scenario: A slow clean shutdown after a long drain
- **WHEN** the drain uses its whole attempt and the old worker exits after SIGTERM within the grace
- **THEN** the stop proves the exit, and the standby is promoted with no operator step

#### Scenario: A worker that ignores SIGTERM
- **WHEN** a real old worker ignores SIGTERM during an upgrade
- **THEN** the supervisor sends SIGKILL when the grace ends, proves the exit, and promotes the standby
- **AND** the new worker serves a write after the upgrade completes

### Requirement: The stop's grace and proof window are settings
The grace SHALL be what remains of the cutover budget at the stop's first signal, and at least a floor. The floor SHALL default to 10 seconds and be set by `EVERMATTER_UPGRADE_STOP_GRACE_SECONDS`, which accepts 5 to 120 and only raises the grace. The proof window SHALL default to 60 seconds and be set by `EVERMATTER_UPGRADE_STOP_PROOF_SECONDS`, which accepts 10 to 600. Out of range, either SHALL log one warning and use its default.

#### Scenario: An out-of-range setting
- **WHEN** `EVERMATTER_UPGRADE_STOP_GRACE_SECONDS` is set to 1
- **THEN** the supervisor logs one warning that names the setting and its range, and uses a floor of 10 seconds

### Requirement: Other stops of an owned process do not escalate
Only the upgrade's stopping step SHALL send SIGKILL to a worker. The in-place restart, the migrator stops, the standby discard, the stop before a store-default migration, and the supervisor's own shutdown SHALL keep sending SIGTERM only, with their current allowances.

#### Scenario: The unit stops
- **WHEN** the service manager stops the unit while a worker serves
- **THEN** the supervisor sends the worker SIGTERM only, and leaves any later kill to the service manager's stop timeout
