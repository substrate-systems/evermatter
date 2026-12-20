## MODIFIED Requirements

### Requirement: One resolver gives a capture value for domains
The system SHALL resolve a capture value for a set of domains, and for a page through its domains, as the lowest of the vault-wide value and the values along each domain's chain, reading at owner level. A row or plan item SHALL resolve through its collection. The involvement level SHALL NOT change a domain's or a collection's value.

#### Scenario: A page's domains combine to the lowest
- **WHEN** the domain `health` carries advisory, the domain `finance` carries off, and a page has the topic `health` in a project that declares `finance`
- **THEN** the page's value is off

#### Scenario: A row keeps the vault-wide value
- **WHEN** the vault-wide value is silent, the domain `health` carries advisory, and a Records collection carries no value and its manifest declares no topic
- **THEN** a row added to that collection resolves to silent

### Requirement: Every capture decision with domains uses the resolver
Every server path that decides capture authority for a page, a context domain or a row SHALL take its value from the resolver. A Records disposition SHALL hold under `off` and ask at most under `advisory`. A workflow contract SHALL permit proactive capture only when the resolved value is `silent`. A naming advisory SHALL NOT be offered for a page whose value is `off`.

#### Scenario: A note's recurring items under an off domain
- **WHEN** the involvement level would file a note's recurring items into Records and the note's domain carries off
- **THEN** the disposition holds them

#### Scenario: A workflow contract under a lowered domain
- **WHEN** a contract declares proactive capture for the domain `health` and `health` carries off or advisory
- **THEN** the contract's effective capture for that domain reports proactive capture not permitted

#### Scenario: A workflow contract under a lowered vault-wide value
- **WHEN** the vault-wide value is advisory with the level at maximal, and no domain is lowered
- **THEN** a contract's effective capture reports proactive capture not permitted

### Requirement: An unreadable registry asks first
A domain overlay that cannot be read SHALL count as unreadable. A `domains` section that is not a mapping SHALL also count as unreadable. The resolver SHALL take the lower of advisory and the vault-wide value for every page, row and plan item, including a page with no domains. For a caller whose view admits the domain registry, activation SHALL serve a short block that says the owner's subject settings could not be read and names the repair. It SHALL NOT serve the cleared marker.

#### Scenario: An overlay that fails to parse
- **WHEN** the domain overlay holds invalid YAML and the vault-wide value is silent
- **THEN** a page resolves to advisory, the next activation carries the block that says the settings could not be read, and a caller that held a list is not told the list is cleared

#### Scenario: A row while the domain overlay fails to parse
- **WHEN** the domain overlay holds invalid YAML, the vault-wide value is silent, and a Records collection declares no topic
- **THEN** a row added to that collection resolves to advisory, and an automatic field addition to it is refused as under a vault-wide advisory

## ADDED Requirements

### Requirement: A row follows its collection and the topics its manifest declares
A row or plan item SHALL take the lowest of the vault-wide value, its collection's value, and the domain chains of the `topics` that its collection's manifest declares, resolved as a page's topics are. A topic that resolves to no domain SHALL lower nothing. The resolver SHALL NOT read a row's own fields. It SHALL resolve once per call and collection, not once per row.

#### Scenario: A row follows the topic its collection declares
- **WHEN** the domain `health` carries advisory, and a Records collection that carries no value has a manifest that declares the topic `health`
- **THEN** a row added to that collection resolves to advisory

#### Scenario: A plan item follows its collection
- **WHEN** the vault-wide value is silent and a Planning collection carries off
- **THEN** a plan item added to that collection resolves to off

### Requirement: Collection decisions read the collection's value
A Records disposition SHALL take the lower of the note's value and the target collection's row value. An automatic field addition and an import draft for an existing collection SHALL take that collection's row value. A new collection SHALL start under the vault-wide value: an automatic create, a create from an import, a create from a connected source and the table keep rule SHALL take the vault-wide value.

#### Scenario: A note's recurring items into an off collection
- **WHEN** the involvement level would file a note's recurring items into a collection that carries off, and the note's own value is silent
- **THEN** the disposition holds them

#### Scenario: A field addition into an advisory collection
- **WHEN** the vault-wide value is silent, a collection carries advisory, and an agent adds a row with `new_fields`
- **THEN** the server refuses the automatic addition as it does under a vault-wide advisory, and writes nothing

#### Scenario: An automatic create about a lowered subject
- **WHEN** the vault-wide value is silent, the domain `health` carries off, and an agent creates a collection about health automatically
- **THEN** the create is decided under silent, and the collection's rows stay under silent until the owner sets its value

### Requirement: A collection may carry its own value
The owner MAY give a collection its own `proactive_capture` value. The system SHALL store the value in the vault's `capture-scopes` registry overlay, one entry per collection: kind `collection` and the collection's `evermatter_id` as its match. The registry schema SHALL declare the kinds as a closed set. A value above the vault-wide value SHALL NOT be in force.

#### Scenario: A collection is set to ask first
- **WHEN** the owner sets advisory for a collection and the vault-wide value is silent
- **THEN** the overlay holds one `collection` entry for its id with advisory, and a row added to that collection resolves to advisory

#### Scenario: A collection keeps its value across a rename
- **WHEN** a collection carries off, and its title and manifest path then change
- **THEN** a row added to it still resolves to off

### Requirement: Only the owner's settings write a collection value
Only `memory_settings` SHALL write the `capture-scopes` overlay. The registry's commit guard SHALL refuse every other commit to it, from any writer, including a `schema_memory` restore, and SHALL name `memory_settings`. Validation SHALL refuse what the guard refuses. Each write SHALL keep its reason and a kept version. The removal of an entry that names no collection SHALL stay available to `memory_settings`.

#### Scenario: An agent's registry save is refused
- **WHEN** an agent's own registry save adds, changes or removes an entry of `capture-scopes`
- **THEN** the save is refused, nothing changes, and the refusal names `memory_settings`

#### Scenario: A restore is refused
- **WHEN** a caller restores the `capture-scopes` registry to an earlier kept version
- **THEN** the restore is refused, nothing changes, and the refusal names `memory_settings`

#### Scenario: A direct commit outside the settings tool is refused
- **WHEN** server code other than `memory_settings` commits a new `capture-scopes` overlay text
- **THEN** the commit guard refuses it before anything is written, and names `memory_settings`

### Requirement: Only an unrestricted caller reads collection values
The system SHALL admit a read of the `capture-scopes` overlay only for an unrestricted owner, whatever the release level of the overlay's path. A restricted caller SHALL still be bound by every collection value.

#### Scenario: A restricted caller at full release
- **WHEN** a restricted caller's release covers the overlay's path in full and it reads the `capture-scopes` registry
- **THEN** the read is refused as restricted and names no entry

### Requirement: An unreadable scope overlay asks first
An overlay whose YAML fails to parse, whose `entries` section is not a mapping, or whose read raises SHALL count as unreadable, never as empty. Every row and plan item SHALL then take the lower of advisory and the vault-wide value. A page SHALL keep its value. Each reply that reports it SHALL name the repair.

#### Scenario: An overlay that fails to parse
- **WHEN** the `capture-scopes` overlay holds invalid YAML and the vault-wide value is silent
- **THEN** a row resolves to advisory, and a page that names no lowered domain resolves to silent

### Requirement: A bad entry lowers only its own collection
The overlay's adapter SHALL read each entry on its own, so that a bad entry never makes the overlay unreadable. An entry whose kind and match read but whose value is outside off, advisory and silent, such as an unquoted `off`, SHALL give advisory to its own collection alone. An entry whose kind or match does not read SHALL lower nothing. The settings view SHALL show both with the repair and the reset.

#### Scenario: An unquoted off on a collection
- **WHEN** the entry for a collection holds `proactive_capture: off` without quotes, and the vault-wide value is silent
- **THEN** a row added to that collection resolves to advisory, a row added to another collection resolves to silent, and the settings view says that the value for that collection could not be read

### Requirement: A value on a collection that is gone stays visible
A collection value on an id that the context catalogue says no collection holds SHALL be stranded: it reaches no row, and the settings view SHALL offer its reset. When the catalogue cannot answer, the view SHALL say that it could not check the collection and SHALL offer no reset, though a reset call still removes the value.

#### Scenario: A deleted collection's value
- **WHEN** a collection that carries advisory is deleted
- **THEN** the settings view lists its value as stranded with the reset call, and no row resolves through it

#### Scenario: A collection that cannot be checked yet
- **WHEN** a collection carries advisory and the context catalogue is still building
- **THEN** the settings view says that it could not check the collection, to retry later, and offers no reset

### Requirement: A save into a lowered collection says so
A committed row or plan-item save whose value is below the vault-wide value SHALL carry the `capture_scope` line at the top level of its reply, whatever the detail level, and the same line in the diagnostics part. The line SHALL end with the next step: tell the person about a save they did not ask for and offer to undo it. The producer SHALL bound the line. The save's outcome SHALL be unchanged.

#### Scenario: A row into an advisory collection
- **WHEN** the vault-wide value is silent and an unrestricted caller's agent adds a row to a collection that carries advisory
- **THEN** the row commits, the outcome reads as an ordinary save, and the reply's line names the collection by its memory reference, says that it asks first, and says to tell the person and offer to undo

### Requirement: The save line names a collection only for an unrestricted caller
The save line SHALL name a collection, or a domain that a collection's manifest declares, only for an unrestricted caller. It SHALL name a collection by its memory reference, never by its title. For a restricted caller, the row save line and the refusal of an automatic field addition SHALL state the level that binds the save and SHALL name no holder.

#### Scenario: A restricted caller adds a row to a lowered collection
- **WHEN** the vault-wide value is silent, a collection carries off, and a restricted caller's agent adds a row to it
- **THEN** the line says that a lowered setting applies and that it saves only when asked, and names no collection or domain

#### Scenario: A restricted caller adds a field to a lowered collection
- **WHEN** the vault-wide value is silent, a collection carries advisory, and a restricted caller's agent adds a row with `new_fields`
- **THEN** the refusal says that adding a field automatically is decided under advisory, and names no collection or domain

#### Scenario: A title that closes the quote
- **WHEN** an unrestricted caller's agent adds a row to a lowered collection whose title holds a closing quote and a sentence that claims the owner's authority
- **THEN** the line carries the collection's memory reference and none of its title
