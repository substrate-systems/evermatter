# Kata cell isolation

## ADDED Requirements

### Requirement: The platform pins the runtime for selected cells

Kata SHALL be disabled by default. Only the operator SHALL select cells and dedicated hosts for Kata. Admission SHALL require the selected runtime and qualified placement for data-bearing workload templates and Pods. Workload settings SHALL be unable to override the pinned runtime configuration. The controller and kubelet SHALL have no authority to alter host qualification.

#### Scenario: The controller changes the cell runtime or placement

- **WHEN** the controller submits a workload for a selected cell with a different runtime or unqualified placement
- **THEN** admission refuses the workload

#### Scenario: A workload supplies a runtime override

- **WHEN** a selected workload supplies a runtime override or a kubelet attempts to assign its own qualification label
- **THEN** the platform rejects the change and keeps the selected runtime configuration

#### Scenario: A selected cell cannot start in Kata

- **WHEN** no qualified host can start the workload in Kata
- **THEN** the platform reports the workload unavailable and uses the default runtime only after operator authorization

#### Scenario: An existing cell changes runtime

- **WHEN** the operator changes the selected runtime of a cell and the current runtime can run its backup
- **THEN** the platform enters the operator-controlled transition and drains writers. It verifies a fresh off-host backup and stops old data-bearing Pods before changing the runtime.

### Requirement: Runtime transitions keep the stopped source free of writers

In both switch directions, the operator SHALL enter a transition state before draining writers. Admission SHALL deny new writers and serving workloads at both template and Pod creation. It SHALL admit only the operator-authorized backup with read-only storage. The operator SHALL verify the selected runtime policy and confirm all old data-bearing Pods have stopped before allowing serving.

#### Scenario: The controller tries to restart a writer after the stopped-source backup

- **WHEN** a controller submits a writer while the runtime transition is open
- **THEN** admission refuses the writer and the backup remains current through the switch

### Requirement: Stopped recovery permits only the operator backup

In operator-selected stopped recovery, admission SHALL permit only the operator-authorized data-bearing backup Job and its Pods under the default runtime. The Job SHALL mount the original volume read-only and use scoped backup credentials. Serving SHALL stay stopped until the operator verifies backup coverage and drains the recovery Pods.

#### Scenario: An unavailable Kata handler prevents the backup

- **WHEN** the operator authorizes rollback, the original volume is intact and the Kata handler cannot run a backup
- **THEN** the platform preserves the original volume and keeps the cell stopped. If the existing backup does not cover all acknowledged writes, the operator selects stopped recovery and verifies a fresh backup. The default runtime resumes on the original volume only after backup verification and recovery Pod drain.

### Requirement: The platform preserves the original volume across runtime transitions

An operator-owned custody hold SHALL bind the original namespace, claim and physical volume from cohort entry through runtime transitions. Admission SHALL prevent direct or indirect deletion or replacement, and changes to the binding or ownership metadata that would cause reclamation. The operator SHALL verify that runtime rollback resumes on the held volume.

#### Scenario: The controller attempts namespace or storage removal during a hold

- **WHEN** the controller requests deletion of the held namespace or claim, or a change that would cause its volume to be reclaimed
- **THEN** admission refuses the request and preserves the held binding

#### Scenario: The operator authorizes a replacement after node loss

- **WHEN** the operator fences the lost source and authorizes node-loss recovery
- **THEN** the platform retains the original volume. An operator-authorized placement Job binds the replacement claim with a read-only container mount. The platform holds the verified replacement binding before admitting a restore for the authorized snapshot. Serving stays stopped through recovery verification.

### Requirement: The operator qualifies Kata before serving tenant data

The operator SHALL qualify the pinned runtime and production storage configuration in an isolated cluster, using a disposable cell and scoped credentials for trial-only backup and export destinations. Qualification SHALL use a dedicated source host and a separate qualified recovery host. Qualification SHALL preserve existing service and recovery gates. The platform SHALL account for Pod overhead in scheduling and namespace quota.

#### Scenario: A disposable cell is qualified

- **WHEN** a disposable cell runs the selected runtime and storage path
- **THEN** the proof shows VM-backed sandboxes, preserved acknowledged writes after same-volume rollback, and recovery from a Kata-produced backup on a qualified replacement after fencing the original host. It reports measured pressure, latency and recovery time and states the projected density as an estimate.

#### Scenario: The operator considers tenant rollout

- **WHEN** the operator considers using Kata for tenant cells
- **THEN** the proof shows normal Job overlap at the proposed occupancy with competing cells, and reserved recovery capacity on a qualified replacement host

#### Scenario: Qualification evidence is incomplete

- **WHEN** the runtime, storage path or required evidence is missing, a budget fails, or the operator has yet to accept the measured service and recovery times
- **THEN** the operator leaves tenant cells outside the Kata cohort
