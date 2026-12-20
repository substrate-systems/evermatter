## ADDED Requirements

### Requirement: A collection's capture value only lowers
A collection MAY carry its own `proactive_capture` value, stored in the vault's `capture-scopes` registry overlay, not in the shared engagement configuration. A row or plan item SHALL take at most its collection's value. A collection value SHALL NOT raise the vault-wide value or a domain's value. The resolved value SHALL bound the Records disposition.

#### Scenario: A collection value never raises capture
- **WHEN** the vault-wide value is advisory and a collection carries silent
- **THEN** a row added to that collection resolves to advisory

#### Scenario: A Records disposition into a lowered collection
- **WHEN** the involvement level is maximal, and a note's recurring items would be filed into a collection that carries advisory
- **THEN** the disposition asks and does not file them
