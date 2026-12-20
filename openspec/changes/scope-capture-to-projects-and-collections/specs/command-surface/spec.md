## MODIFIED Requirements

### Requirement: Settings name each domain's saving value
`memory_settings` SHALL list every domain that carries its own saving-without-asking value and say why a value is not in force: above the vault-wide value, decided by a lower value on a parent (naming it), a key the registry no longer resolves (saying how to reset it), or a value that could not be read (saying that it counts as advisory, and how to repair or reset it). A deprecated domain's value SHALL show as in force, with its replacement named.

#### Scenario: A domain is set to ask first
- **WHEN** the owner changes saving without asking to advisory for the domain `health`
- **THEN** the domain entry carries advisory, the registry keeps the change in its history, the reply says "Saving without asking in health is now advisory" and what it replaced, and the show lists `health` with the value `advisory` and its meaning

#### Scenario: A domain value that could not be read
- **WHEN** the domain overlay holds `proactive_capture: off` without quotes for `health`
- **THEN** the show lists `health` with the value "could not be read", says that it counts as advisory, and names the repair and the reset

## ADDED Requirements

### Requirement: Settings show each project's and collection's saving value
`memory_settings` SHALL list every project and collection that carries its own saving-without-asking value, with the value that applies and the scope that holds it. It SHALL say why a value is not in force: above the vault-wide value, decided by a lower value on its chain (naming it), a project key the registry no longer holds, a collection that no longer exists, or a value that could not be read. It SHALL show a collection by its title and reference.

#### Scenario: A collection is listed by its title
- **WHEN** the collection titled "Reading list" carries off
- **THEN** the show lists it by title and reference with off, its meaning, what applies and who holds it

### Requirement: Settings change a project's or collection's saving value
`change` SHALL take `{"saving_without_asking": {"value": ..., "project": ...}}` or the same object with `collection`, one scope per call. `reset` SHALL take a `project` or a `collection` argument, as it takes `domain`. Every reply about a project or a collection SHALL state the value that applies, from the resolver, and the scope that holds it.

#### Scenario: A project is set to ask first
- **WHEN** the owner sets advisory for the project `client-x`
- **THEN** the reply says that saving without asking in `client-x` is now advisory and what it replaced, and the registry keeps the change in its history

#### Scenario: A reset under a quieter domain
- **WHEN** the owner resets `client-x`, which declares the domain `work`, and `work` carries off
- **THEN** the reply says that `work`'s off still applies

### Requirement: Settings name a project or collection without disclosing it
`change` and `reset` with a `project` or a `collection` SHALL check that the caller's view admits the `capture-scopes` overlay before they resolve the name. `change` SHALL refuse a project key that the project registry does not hold, naming the closest keys. A collection that the caller cannot see SHALL be refused as one that does not exist, and an ambiguous title SHALL be refused with its candidates.

#### Scenario: An unknown project is refused
- **WHEN** the owner names a project key that the registry does not hold
- **THEN** nothing changes and the reply names the closest registered keys

#### Scenario: A restricted caller learns nothing about a collection
- **WHEN** a caller without full release sets a value for a collection by title
- **THEN** nothing changes, and the reply says that this caller may not change project or collection settings and does not say whether the collection exists

### Requirement: Settings change a project's or collection's value only where it can take effect
`change` SHALL refuse a value above the vault-wide value, naming that value, and a value above the lowest value that the scope's own chain gives, naming its holder. A project's chain is its declared and carried domains. A collection's chain is the topics and projects that its manifest declares. `reset` SHALL remove a value, including a stranded value and a value that could not be read.

#### Scenario: A value above the collection's chain is refused
- **WHEN** the manifest of the collection "Medications" declares the topic `health`, `health` carries advisory, and the owner sets silent for that collection
- **THEN** nothing changes and the reply says that `health` holds advisory for that collection

#### Scenario: A stranded collection value can be reset
- **WHEN** the overlay holds a value for a collection id that no collection holds, and the owner resets it with that id
- **THEN** the value is removed and the show no longer lists it
