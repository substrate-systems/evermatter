## ADDED Requirements

### Requirement: One resolver gives a capture value for domains
The system SHALL resolve a capture value for a set of domains, and for a page through its domains, as the lowest of the vault-wide value and those domains' values, reading at owner level. At involvement `off` no domain value SHALL apply. A row or plan item SHALL take the vault-wide value.

#### Scenario: A page's domains combine to the lowest
- **WHEN** the domain `health` carries advisory, the domain `finance` carries off, and a page has the topic `health` in a project that declares `finance`
- **THEN** the page's value is off

#### Scenario: A row keeps the vault-wide value
- **WHEN** the vault-wide value is silent and the domain `health` carries advisory
- **THEN** a row added to a Records collection resolves to silent

### Requirement: Page domains resolve as the registries do
A page's domains SHALL be those of the existing page-domain rule (topics, and each project's declared and carried domains). For each, the resolver SHALL resolve a deprecated key to its replacement, then take the nearest ancestor's value.

#### Scenario: A child domain inherits its ancestor's value
- **WHEN** the domain `health` carries advisory and a page's topic is a child of `health`
- **THEN** the page's value is advisory

#### Scenario: A deprecated domain resolves through its replacement
- **WHEN** a page's topic is a deprecated domain whose replacement carries off
- **THEN** the page's value is off

#### Scenario: A value on a deprecated entry is not in force
- **WHEN** `health` carries off and is then deprecated in favour of `wellbeing`, which carries no value
- **THEN** a page with the topic `health` takes the vault-wide value, and settings show health's value as not in force with `wellbeing` named

### Requirement: Every capture decision with domains uses the resolver
Every server path that decides capture authority for a page or a context domain SHALL take its value from the resolver. A Records disposition SHALL hold under `off` and ask at most under `advisory`.

#### Scenario: A note's recurring items under an off domain
- **WHEN** the involvement level would file a note's recurring items into Records and the note's domain carries off
- **THEN** the disposition holds them

#### Scenario: A workflow contract under a lowered domain
- **WHEN** a contract declares proactive capture for the domain `health` and `health` carries off or advisory
- **THEN** the contract's effective capture for that domain reports proactive capture not permitted

### Requirement: A save into a lowered domain says so in diagnostics
A committed save whose page's value is below the vault-wide value SHALL name the domain and its value in its reply's diagnostics part, naming the domain only as far as the caller's view admits it. Its outcome SHALL be unchanged.

#### Scenario: A note in an off domain
- **WHEN** an agent creates a note with the topic `health` and `health` carries off
- **THEN** the note commits, the outcome reads as an ordinary save, and the diagnostics name health's value
