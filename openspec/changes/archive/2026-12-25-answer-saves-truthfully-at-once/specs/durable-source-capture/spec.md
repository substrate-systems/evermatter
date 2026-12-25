## ADDED Requirements

### Requirement: The look-up of a correction's Source holds up no other save

`capture_source` SHALL look up the Source of a correction without files before the save takes its turn, so that other saves go on meanwhile. Where the save commits, it SHALL check that Source again by its path, hash and correction receipt, and SHALL refuse a Source that changed or was corrected in between as for a call that starts then.

#### Scenario: Another save during the look-up

- **WHEN** a correction still looks its Source up and another save arrives
- **THEN** the other save commits before the look-up ends

#### Scenario: The Source is corrected during the look-up

- **WHEN** another correction of the Source commits before the first one takes its turn
- **THEN** the first returns `SOURCE_ALREADY_CORRECTED` and writes no second successor
