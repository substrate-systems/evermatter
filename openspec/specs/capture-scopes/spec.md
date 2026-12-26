# capture-scopes Specification

## Purpose

Let the owner lower how readily Evermatter saves material without asking when that material belongs to a domain.

## Requirements

### Requirement: One resolver gives a capture value for domains
The system SHALL resolve a capture value for a set of domains, and for a page through its domains, as the lowest of the vault-wide value and the values along each domain's chain, reading at owner level. A row or plan item SHALL take the vault-wide value. The involvement level SHALL NOT change a domain's value.

#### Scenario: A page's domains combine to the lowest
- **WHEN** the domain `health` carries advisory, the domain `finance` carries off, and a page has the topic `health` in a project that declares `finance`
- **THEN** the page's value is off

#### Scenario: A row keeps the vault-wide value
- **WHEN** the vault-wide value is silent and the domain `health` carries advisory
- **THEN** a row added to a Records collection resolves to silent

### Requirement: A subject takes the lowest value along its chain
A domain's chain SHALL be the domain, its replacement when it is deprecated, and every ancestor of either. The resolver SHALL take the lowest value on the chain and the vault-wide value. A child domain SHALL NOT override a quieter ancestor.

#### Scenario: A child domain inherits its ancestor's value
- **WHEN** the domain `health` carries advisory and a page's topic is a child of `health`
- **THEN** the page's value is advisory

#### Scenario: A child never raises its parent's value
- **WHEN** `health` carries advisory and its child `fitness` carries silent
- **THEN** a page with the topic `fitness` resolves to advisory, and settings mark fitness's value as not in force, naming `health`

### Requirement: A deprecated domain keeps the owner's value
A deprecated entry's value SHALL stay in force for pages still tagged with it and SHALL pass to the entry that replaced it. The resolver SHALL take the lowest of a key's own value, deprecated or not, and of every deprecated predecessor whose replacement it is. Deprecating a domain SHALL NOT write a value. The deprecate and remove receipt SHALL name the domain that now carries the value.

#### Scenario: A deprecated domain's value reaches its replacement
- **WHEN** `health` carries off and is then deprecated in favour of `wellbeing`, which carries no value
- **THEN** a page with the topic `health` and a page with the topic `wellbeing` both resolve to off, the receipt says the value now applies to `wellbeing`, and the registry holds no new value

#### Scenario: A removed domain's value goes with it
- **WHEN** an unused domain that carries a value is removed
- **THEN** the receipt says the value went with it and that no domain carries it now

### Requirement: An unreadable registry asks first
A domain overlay that cannot be read SHALL count as unreadable. A `domains` section that is not a mapping SHALL also count as unreadable. The resolver SHALL take the lower of advisory and the vault-wide value for every page, including a page with no domains. For a caller whose view admits the domain registry, activation SHALL serve a short block that says the owner's subject settings could not be read and names the repair. It SHALL NOT serve the cleared marker.

#### Scenario: An overlay that fails to parse
- **WHEN** the domain overlay holds invalid YAML and the vault-wide value is silent
- **THEN** a page resolves to advisory, the next activation carries the block that says the settings could not be read, and a caller that held a list is not told the list is cleared

### Requirement: A value that cannot be read asks first
A domain row of the wrong shape or a saving value outside off, advisory and silent SHALL contribute advisory to the resolver. This includes an unquoted `off`, which YAML reads as false. The resolver SHALL still apply any stricter value from the vault, an ancestor, or a deprecated predecessor. When the activation block or save line reports an unreadable value, it SHALL name the repair. The settings view SHALL report the unreadable value and say how to repair or reset it.

#### Scenario: An unquoted off
- **WHEN** the owner types `proactive_capture: off` without quotes for `health` and the vault-wide value is silent
- **THEN** a page with the topic `health` resolves to advisory, and the block says that `health`'s setting could not be read

### Requirement: A restore says what it did to the owner's domain values
A restore of the domain registry SHALL name each domain whose saving value it sets, changes or drops, within the receipt line's bound, and SHALL say only that some values changed when the names do not fit.

#### Scenario: A restore drops a value
- **WHEN** the owner restores a kept version in which `finance` has no saving value and the registry now gives it off
- **THEN** the receipt says `finance unset (was off)`

### Requirement: Every capture decision with domains uses the resolver
Every server path that decides capture authority for a page or a context domain SHALL take its value from the resolver. A Records disposition SHALL hold under `off` and ask at most under `advisory`. A workflow contract SHALL permit proactive capture only when the resolved value is `silent`. A naming advisory SHALL NOT be offered for a page whose value is `off`.

#### Scenario: A note's recurring items under an off domain
- **WHEN** the involvement level would file a note's recurring items into Records and the note's domain carries off
- **THEN** the disposition holds them

#### Scenario: A workflow contract under a lowered domain
- **WHEN** a contract declares proactive capture for the domain `health` and `health` carries off or advisory
- **THEN** the contract's effective capture for that domain reports proactive capture not permitted

#### Scenario: A workflow contract under a lowered vault-wide value
- **WHEN** the vault-wide value is advisory with the level at maximal, and no domain is lowered
- **THEN** a contract's effective capture reports proactive capture not permitted

### Requirement: A save into a lowered domain says so in its compact reply
A committed save whose page's value is below the vault-wide value SHALL carry one line in its compact reply, as a field that does not depend on the detail level, and the same line in the diagnostics part. The line SHALL name the domain that holds the value, only as far as the caller's view admits it, and SHALL end with the next step: tell the person about a save they did not ask for and offer to undo it. The producer SHALL bound the line. The save's outcome SHALL be unchanged.

#### Scenario: A note in an off domain
- **WHEN** an agent creates a note with the topic `therapy`, a child of `health`, and `health` carries off
- **THEN** the note commits, the outcome reads as an ordinary save, and the compact reply's line names `health`, not `therapy`, and says to tell the person and offer to undo

#### Scenario: A caller without the registry
- **WHEN** the caller's view does not admit the domain registry
- **THEN** the line says only that a lowered setting applies and names no domain
