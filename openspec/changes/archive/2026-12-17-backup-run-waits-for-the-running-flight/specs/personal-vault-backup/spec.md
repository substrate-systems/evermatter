## MODIFIED Requirements

### Requirement: Only one backup flight runs, and every restic call is bounded

At most one cycle SHALL run per vault across the service thread and the CLI. Every restic call SHALL have a timeout. Only calls that are safe to repeat SHALL retry, with a bounded count and a pause. A restore that timed out SHALL NOT run again into the same target, because restic would skip a file that it left truncated and report success. A repository lock, which fails before restic writes anything, MAY be retried.

#### Scenario: A second runner

- **WHEN** a cycle runs and the owner starts `exomem backup run`
- **THEN** the owner's run says that it waits, waits for the running flight to finish, and then runs its own backup
- **AND** a flight still running after the wait's bound leaves the owner's run reporting "already running" with no restic call

#### Scenario: A scheduled cycle meets a running flight

- **WHEN** a flight runs and the service's scheduled cycle or the store-default migration starts another
- **THEN** that runner reports "already running" at once and runs no restic call
