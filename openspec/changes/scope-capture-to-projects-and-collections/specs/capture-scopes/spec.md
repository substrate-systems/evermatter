## MODIFIED Requirements

### Requirement: One resolver gives a capture value for domains
The system SHALL resolve a capture value for a set of domains, and for a page through its domains, as the lowest of the vault-wide value and the values along each domain's chain, reading at owner level. A row or plan item SHALL resolve through its collection. The involvement level SHALL NOT change a domain's, a project's or a collection's value.

#### Scenario: A page's domains combine to the lowest
- **WHEN** the domain `health` carries advisory, the domain `finance` carries off, and a page has the topic `health` in a project that declares `finance`
- **THEN** the page's value is off

#### Scenario: A row keeps the vault-wide value
- **WHEN** the vault-wide value is silent, the domain `health` carries advisory, and a Records collection carries no value and its manifest declares no topic or project
- **THEN** a row added to that collection resolves to silent

### Requirement: Every capture decision with domains uses the resolver
Every server path that decides capture authority for a page, a context domain or project, a row or an automatic create SHALL take its value from the resolver. A Records disposition SHALL hold under `off` and ask at most under `advisory`. A workflow contract SHALL permit proactive capture only when the resolved value is `silent`. A naming advisory SHALL NOT be offered for a page whose value is `off`.

#### Scenario: A note's recurring items under an off domain
- **WHEN** the involvement level would file a note's recurring items into Records and the note's domain carries off
- **THEN** the disposition holds them

#### Scenario: A workflow contract under a lowered domain
- **WHEN** a contract declares proactive capture for the domain `health` and `health` carries off or advisory
- **THEN** the contract's effective capture for that domain reports proactive capture not permitted

#### Scenario: A workflow contract under a lowered project
- **WHEN** a contract's context names the project `client-x`, which carries advisory, and no domain is lowered
- **THEN** the contract's effective capture reports proactive capture not permitted

#### Scenario: A workflow contract under a lowered vault-wide value
- **WHEN** the vault-wide value is advisory with the level at maximal, and no domain is lowered
- **THEN** a contract's effective capture reports proactive capture not permitted

### Requirement: An unreadable registry asks first
A domain overlay that cannot be read, or whose `domains` section is not a mapping, SHALL count as unreadable. The resolver SHALL then take the lower of advisory and the vault-wide value for every page, row, plan item and automatic create, including a page with no domains. For a caller whose view admits the domain registry, activation SHALL serve a short block that says the owner's subject settings could not be read and names the repair. It SHALL NOT serve the cleared marker.

#### Scenario: An overlay that fails to parse
- **WHEN** the domain overlay holds invalid YAML and the vault-wide value is silent
- **THEN** a page resolves to advisory, the next activation carries the block that says the settings could not be read, and a caller that held a list is not told the list is cleared

#### Scenario: A row while the domain overlay fails to parse
- **WHEN** the domain overlay holds invalid YAML, the vault-wide value is silent, and a Records collection declares no topic or project
- **THEN** a row added to that collection resolves to advisory

#### Scenario: Automatic writes while the domain overlay fails to parse
- **WHEN** the domain overlay holds invalid YAML and the vault-wide value is silent
- **THEN** the server refuses an automatic create and an automatic field addition as it does under a vault-wide advisory, until the overlay is repaired

## ADDED Requirements

### Requirement: A page follows each project it names
A page's value SHALL be at or below the value of each project that the page names. A workflow contract's value SHALL be at or below the value of its context project.

#### Scenario: A page in a lowered project
- **WHEN** the vault-wide value is silent, the project `client-x` carries advisory, and a page names `client-x` and no lowered domain
- **THEN** the page's value is advisory

### Requirement: A row follows its collection and the subject its manifest declares
A row or plan item SHALL take the lowest of the vault-wide value, its collection's value, and the value that its collection's manifest takes as a page from the `topics`, `project` and `projects` it declares. The resolver SHALL NOT read a row's own fields. It SHALL resolve once per call and collection, not once per row.

#### Scenario: A row follows the subject its collection declares
- **WHEN** the domain `health` carries advisory, and a Records collection that carries no value has a manifest that declares the topic `health`
- **THEN** a row added to that collection resolves to advisory

#### Scenario: A plan item follows its collection
- **WHEN** the vault-wide value is silent and a Planning collection carries off
- **THEN** a plan item added to that collection resolves to off

### Requirement: Collection decisions read the collection's value
A Records disposition SHALL take the lower of the note's value and the target collection's row value. An automatic field addition and an import draft for an existing collection SHALL take that collection's row value. An automatic create, including the create that an import preview drafts, SHALL take the value that its declared topics and projects give by the page rule. That is the vault-wide value when it declares none. The table keep rule SHALL take the vault-wide value.

#### Scenario: A note's recurring items into an off collection
- **WHEN** the involvement level would file a note's recurring items into a collection that carries off, and the note's own value is silent
- **THEN** the disposition holds them

#### Scenario: A field addition into an advisory collection
- **WHEN** the vault-wide value is silent, a collection carries advisory, and an agent adds a row with `new_fields`
- **THEN** the server refuses the automatic addition as it does under a vault-wide advisory, and writes nothing

#### Scenario: An automatic create that declares a lowered topic
- **WHEN** the vault-wide value is silent, the domain `health` carries advisory, and an agent creates a collection automatically that declares the topic `health`
- **THEN** the server refuses the automatic create as it does under a vault-wide advisory, and creates nothing

#### Scenario: An automatic create that declares nothing
- **WHEN** the vault-wide value is silent, the domain `health` carries off, and an agent creates a collection automatically that declares no topic or project
- **THEN** the create is decided under silent

### Requirement: A project or a collection may carry its own value
The owner MAY give a project or a collection its own `proactive_capture` value. The system SHALL store the value in the vault's `capture-scopes` registry overlay, one entry per kind and match: kind `project` with the project key, or kind `collection` with the collection's `evermatter_id`. The registry schema SHALL declare the kinds as a closed set. A value above the vault-wide value SHALL NOT be in force.

#### Scenario: A project is set to ask first
- **WHEN** the owner sets advisory for the project `client-x` and the vault-wide value is silent
- **THEN** the overlay holds one `project` entry for `client-x` with advisory, and a page that names `client-x` resolves to advisory

#### Scenario: A collection keeps its value across a rename
- **WHEN** a collection carries off, and its title and manifest path then change
- **THEN** a row added to it still resolves to off

### Requirement: Only the owner's settings write a project or collection value
Only `memory_settings` SHALL write the `capture-scopes` overlay. The registry's commit guard SHALL refuse every other commit to it, from any writer, including a `schema_memory` restore, and SHALL name `memory_settings`. Validation SHALL refuse what the guard refuses. Each write SHALL keep its reason and a kept version. The removal of an entry that names no scope SHALL stay available to `memory_settings`.

#### Scenario: An agent's registry save is refused
- **WHEN** an agent's own registry save adds, changes or removes an entry of `capture-scopes`
- **THEN** the save is refused, nothing changes, and the refusal names `memory_settings`

#### Scenario: A restore is refused
- **WHEN** a caller restores the `capture-scopes` registry to an earlier kept version
- **THEN** the restore is refused, nothing changes, and the refusal names `memory_settings`

#### Scenario: A direct commit outside the settings tool is refused
- **WHEN** server code other than `memory_settings` commits a new `capture-scopes` overlay text
- **THEN** the commit guard refuses it before anything is written, and names `memory_settings`

### Requirement: Only an unrestricted caller reads project and collection values
The system SHALL admit a read of the `capture-scopes` overlay only for an unrestricted owner, whatever the release level of the overlay's path. A restricted caller SHALL still be bound by every project and collection value.

#### Scenario: A restricted caller at full release
- **WHEN** a restricted caller's release covers the overlay's path in full and it reads the `capture-scopes` registry
- **THEN** the read is refused as restricted and names no entry

### Requirement: An unreadable scope overlay asks first
An overlay whose YAML fails to parse, whose `entries` section is not a mapping, or whose read raises SHALL count as unreadable, never as empty. Every row, plan item and automatic create, and every page or context that names a project, SHALL then take the lower of advisory and the vault-wide value. Each reply that reports it SHALL name the repair.

#### Scenario: An overlay that fails to parse
- **WHEN** the `capture-scopes` overlay holds invalid YAML and the vault-wide value is silent
- **THEN** a row resolves to advisory, a page that names a project resolves to advisory, and a page that names no project and no lowered domain resolves to silent

### Requirement: A bad entry lowers only its own scope
The overlay's adapter SHALL read each entry on its own, so that a bad entry never makes the overlay unreadable. An entry whose kind and match read but whose value is outside off, advisory and silent, such as an unquoted `off`, SHALL give advisory to its own scope alone. An entry whose kind or match does not read SHALL lower nothing. The settings view SHALL show both with the repair and the reset.

#### Scenario: An unquoted off on a project
- **WHEN** the entry for `client-x` holds `proactive_capture: off` without quotes, and the vault-wide value is silent
- **THEN** a page that names `client-x` resolves to advisory, a page that names another project resolves to silent, and the settings view says that the value for `client-x` could not be read

### Requirement: A value on a project or collection that is gone stays visible
A project value SHALL apply wherever a page or context names the project key, also when the project registry no longer holds the key. A collection value on an id that the context catalogue says no collection holds SHALL be stranded: it reaches no row, and the settings view SHALL offer its reset. When the catalogue cannot answer, the view SHALL say that it could not check the collection and SHALL offer no reset.

#### Scenario: A deleted collection's value
- **WHEN** a collection that carries advisory is deleted
- **THEN** the settings view lists its value as stranded with the reset call, and no row resolves through it

#### Scenario: A collection that cannot be checked yet
- **WHEN** a collection carries advisory and the context catalogue is still building
- **THEN** the settings view says that it could not check the collection, to retry later, and offers no reset

### Requirement: An unreadable project registry leaves project values unchecked
The project registry SHALL report a `project-keys.yaml` that is missing or cannot be read. While it cannot be read, or is missing and the overlay holds a project value, the settings view SHALL say that it could not check each project value. It SHALL NOT mark a key as no longer registered or offer a reset, though a reset call still works. A `change` naming a project SHALL be refused with the repair. Each project value SHALL still apply where a page names its key.

#### Scenario: A project value while the project registry fails to parse
- **WHEN** `client-x` carries advisory and `project-keys.yaml` holds invalid YAML
- **THEN** the settings view says that it could not check `client-x`, offers no reset, and a page that names `client-x` resolves to advisory

#### Scenario: A project value while the project registry is missing
- **WHEN** `client-x` carries advisory and `project-keys.yaml` is missing
- **THEN** the settings view says that it could not check `client-x` and does not judge it by the built-in set

### Requirement: A save into a lowered collection says so
A committed row or plan-item save whose value is below the vault-wide value SHALL carry the `capture_scope` line at the top level of its reply, whatever the detail level, and the same line in the diagnostics part. The line SHALL end with the next step: tell the person about a save they did not ask for and offer to undo it. The producer SHALL bound the line. The save's outcome SHALL be unchanged.

#### Scenario: A row into an advisory collection
- **WHEN** the vault-wide value is silent and an unrestricted caller's agent adds a row to a collection that carries advisory
- **THEN** the row commits, the outcome reads as an ordinary save, and the reply's line names the collection by its memory reference, says that it asks first, and says to tell the person and offer to undo

### Requirement: The save line names a project or collection only for an unrestricted caller
The save line SHALL name a project key, a collection, or a domain or project that a collection's manifest declares, only for an unrestricted caller. It SHALL name a collection by its memory reference, never by its title. For a restricted caller, the save line and the refusal of an automatic create or field addition SHALL state the binding level, never the project or collection that holds it. Its page line SHALL name domain holders by the shipped rule, and its row line no holder.

#### Scenario: A restricted caller saves into a lowered project
- **WHEN** a restricted caller's agent saves a page that names a project that carries off
- **THEN** the line says that a lowered setting applies and that it saves only when asked, and names no project

#### Scenario: A restricted caller adds a field to a lowered collection
- **WHEN** the vault-wide value is silent, a collection carries advisory, and a restricted caller's agent adds a row with `new_fields`
- **THEN** the refusal says that adding a field automatically is decided under advisory, and names no collection, project or domain

#### Scenario: A title that closes the quote
- **WHEN** an unrestricted caller's agent adds a row to a lowered collection whose title holds a closing quote and a sentence that claims the owner's authority
- **THEN** the line carries the collection's memory reference and none of its title
