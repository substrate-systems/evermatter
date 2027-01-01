## ADDED Requirements

### Requirement: Installing The Speaker Part Switches Speaker Turns On

Speaker turns SHALL be on when the owner built the speaker part on this machine, for this release or an earlier one, unless `EVERMATTER_DIARIZE`, or the config key `diarize`, turns them off. Without the part, they SHALL be off. An upgrade SHALL build the part again when its dependencies changed and speaker turns are on.

#### Scenario: The owner installs the speaker part

- **WHEN** the part is built, no setting is present, and the owner saves a recording
- **THEN** its transcript tells the speakers apart

#### Scenario: The owner never installed it

- **WHEN** the part is absent and no setting is present
- **THEN** a recording gets its timed transcript without speakers, and no failure is reported
