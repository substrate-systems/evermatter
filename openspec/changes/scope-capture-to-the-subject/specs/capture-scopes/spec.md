## ADDED Requirements

### Requirement: One resolver gives a subject's capture value
The system SHALL resolve a subject's capture value as the lowest of the vault-wide value and the values found on the subject's domains and collection. At involvement `off` no subject value SHALL apply.

#### Scenario: Domain and collection combine to the lowest
- **WHEN** the domain `health` carries advisory, a collection carries off, and a row about health goes into that collection
- **THEN** the row's value is off

#### Scenario: A domain value holds inside a project-bound page
- **WHEN** the domain `health` carries advisory and a page in a project has the topic `health`
- **THEN** the page's value is advisory

### Requirement: Subject keys resolve as the registries do
For each domain the resolver SHALL first resolve a deprecated key to its replacement, then take the value of the nearest ancestor that carries one. A page's project SHALL add the project's declared domains. A collection SHALL be found by its collection id.

#### Scenario: A child domain inherits its ancestor's value
- **WHEN** the domain `health` carries advisory and a page's topic is a child of `health`
- **THEN** the page's value is advisory

#### Scenario: A renamed collection keeps its value
- **WHEN** a collection that carries off is renamed
- **THEN** its rows still resolve to off

### Requirement: Every capture decision uses the resolver
Every server path that decides capture authority for a known target SHALL take its value from the resolver, and SHALL take the vault-wide value when it holds no target.

#### Scenario: An automatic field addition under a lowered collection
- **WHEN** the vault-wide value is silent, a collection carries off, and an agent adds a row with `new_fields` to it
- **THEN** the field addition is refused as it is under a vault-wide off

#### Scenario: A workflow contract under a lowered domain
- **WHEN** a contract declares proactive capture for the domain `health` and `health` carries off
- **THEN** the contract's effective capture for that domain reports capture not permitted

### Requirement: A save into a lowered subject says so in diagnostics
A committed save whose target's value is below the vault-wide value SHALL name the subject and its value in its reply's diagnostics part. Its outcome SHALL be unchanged.

#### Scenario: A row into an off collection
- **WHEN** an agent adds a row to a collection that carries off
- **THEN** the row commits, the outcome reads as an ordinary save, and the diagnostics name the collection's value
