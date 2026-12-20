## ADDED Requirements

### Requirement: A decision about an existing collection uses its row capture value
Where a decision about an existing collection depends on the effective `proactive_capture`, the server SHALL use that collection's row value from the `capture-scopes` resolver. An automatic field addition SHALL be decided under that value. An import draft for an existing collection SHALL report that value in its advisory `proactive_capture` field, and nothing else in the draft SHALL change. A decision to create a collection SHALL use the vault-wide value.

#### Scenario: A field addition into an advisory collection
- **WHEN** the vault-wide value is silent, a collection carries advisory, and an agent adds a row with `new_fields`
- **THEN** the server refuses the automatic addition as it does under a vault-wide advisory, and writes nothing

#### Scenario: An import draft for a lowered collection
- **WHEN** the vault-wide value is silent, a collection's manifest declares the topic `health`, `health` carries off, and the owner previews an import into that collection
- **THEN** the draft's `proactive_capture` field reads off, and its calls are the same as under a silent value

#### Scenario: An automatic create about a lowered subject
- **WHEN** the vault-wide value is silent, the domain `health` carries off, and an agent creates a collection about health automatically
- **THEN** the create is decided under silent, and the collection's rows stay under silent until the owner sets its value or a revise declares its topics

### Requirement: The field-addition refusal names the holder only for an unrestricted caller
When an automatic field addition is refused because the collection's row value is below `silent`, the refusal SHALL state that value. For an unrestricted caller, it SHALL also name the scope that holds the value and the `memory_settings` call that changes it. For a restricted caller, it SHALL name no collection and no domain.

#### Scenario: An unrestricted caller adds a field to a lowered collection
- **WHEN** the vault-wide value is silent, a collection carries advisory, and an unrestricted caller's agent adds a row with `new_fields`
- **THEN** the refusal names the collection by its memory reference and the `memory_settings` call that changes its value

#### Scenario: A restricted caller adds a field to a lowered collection
- **WHEN** the vault-wide value is silent, a collection carries advisory, and a restricted caller's agent adds a row with `new_fields`
- **THEN** the refusal says that adding a field automatically is decided under advisory, and names no collection or domain
