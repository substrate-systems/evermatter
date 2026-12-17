## ADDED Requirements

### Requirement: A subject's capture value only lowers
A domain or collection MAY carry its own `proactive_capture` value, stored with that subject in the vault, not in the shared engagement configuration. The value in force for a subject SHALL be the lowest of the vault-wide value and the values its domains and collection carry.

#### Scenario: A subject value never raises capture
- **WHEN** the vault-wide value is advisory and a domain carries silent
- **THEN** the value in force for that domain is advisory
