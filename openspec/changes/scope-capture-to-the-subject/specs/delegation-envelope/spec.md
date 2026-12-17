## ADDED Requirements

### Requirement: A domain's capture value only lowers
A domain MAY carry its own `proactive_capture` value, stored on its registry entry in the vault, not in the shared engagement configuration. The value in force for a page SHALL be the lowest of the vault-wide value and its domains' values.

#### Scenario: A subject value never raises capture
- **WHEN** the vault-wide value is advisory and a domain carries silent
- **THEN** the value in force for that domain is advisory
