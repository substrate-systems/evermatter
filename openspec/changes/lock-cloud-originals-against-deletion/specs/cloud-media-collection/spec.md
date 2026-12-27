## MODIFIED Requirements

### Requirement: The media bucket deletes only hidden or superseded versions

The media bucket SHALL carry one bucket-wide lifecycle rule. The rule SHALL delete a version a configured number of days after a hide or a newer upload made it non-current. The number of days SHALL come from a variable that has no default for a stack with the media bucket. The bucket SHALL NOT hide a version by age. A non-current version SHALL stay until its lock ends. A current version SHALL survive the rule. No process in the cluster SHALL hold a key that deletes versions.

#### Scenario: The number of days is unset

- **WHEN** the durability stack with the media bucket is planned without a value for the condemned days
- **THEN** the plan fails and no rule changes

#### Scenario: A current version outlives the grace

- **WHEN** a version is current, and more than the configured days pass
- **THEN** the bucket keeps the version

#### Scenario: A hide marker is removed within the grace

- **WHEN** the operator deletes the hide marker of a name before the configured days pass
- **THEN** the version is current again and keeps its content

#### Scenario: The grace ends before the lock

- **WHEN** a version was hidden, its grace has passed, and its lock still holds
- **THEN** the bucket keeps the version until the lock ends, and then deletes it without an operator step
