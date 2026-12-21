## ADDED Requirements

### Requirement: An Offload Waits For A Store That Does Not Answer In Time

When an offload to the media store meets the store's deadline, the job SHALL return to the queue with its attempt count unchanged. `status` SHALL report the job as waiting for the media store, with the error's first line. One mark in `media_store` SHALL name the deadline errors. A configuration fault, such as no store configured, SHALL still fail the job.

#### Scenario: A slow store delays a scene frame's offload

- **WHEN** a scene frame's offload reads from the media store and the read passes its deadline
- **THEN** the job returns to the queue with its attempt count unchanged
- **AND** `status` reports the job as waiting for the media store

#### Scenario: The store answers on a later try

- **WHEN** a job that waited for the store runs again and the store answers in time
- **THEN** the offload completes, and the job's attempt count is the one it had before the wait

#### Scenario: A store that is not configured still fails

- **WHEN** an offload runs and no media store is configured
- **THEN** the job fails with that reason, and `status` names it
