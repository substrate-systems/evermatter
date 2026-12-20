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

### Requirement: Settings show each collection's saving value
For an unrestricted caller, `memory_settings` SHALL list every collection that carries its own saving-without-asking value, with the value that applies and the scope that holds it. It SHALL say why a value is not in force: above the vault-wide value, decided by a lower value on its chain (naming it), a stranded collection, a collection it could not check, or a value that could not be read.

#### Scenario: A collection is listed by its memory reference
- **WHEN** a collection carries off and an unrestricted caller asks for the settings
- **THEN** the show lists the collection by its memory reference with off, its meaning, what applies and who holds it

### Requirement: Settings never name a collection's title or path
No `memory_settings` reply SHALL name a collection's title or manifest path. A reply SHALL name a collection by its memory reference. A restricted caller's show SHALL carry no collection value and no count of them. Its change or reset with a `collection` SHALL be refused with one fixed sentence that names no collection.

#### Scenario: A restricted caller learns nothing about a collection
- **WHEN** a restricted caller sets a value for a collection by title
- **THEN** nothing changes, and the reply says only that this caller may not change collection settings

### Requirement: Settings change a collection's saving value
`change` SHALL take `{"saving_without_asking": {"value": ..., "collection": ...}}`, one scope per call. `reset` SHALL take a `collection` argument, as it takes `domain`. Every reply about a collection SHALL state the value that applies, from the resolver, and the scope that holds it.

#### Scenario: A collection is set to ask first
- **WHEN** the owner sets advisory for a collection by its memory reference
- **THEN** the reply names the collection by its memory reference, says that saving without asking in it is now advisory and what it replaced, and the registry keeps the change in its history

#### Scenario: A reset under a quieter domain
- **WHEN** the owner resets a collection whose manifest declares the topic `work`, and `work` carries off
- **THEN** the reply says that `work`'s off still applies

### Requirement: Settings resolve a collection themselves
`change` SHALL resolve a collection by memory reference, `evermatter_id` or exact title. It SHALL refuse a name that matches no collection, and a title that matches several, naming the candidates by memory reference. `reset` SHALL take any collection id or memory reference that the overlay holds, whatever the context catalogue says or whether it can answer.

#### Scenario: Two collections share a title
- **WHEN** the owner sets a value for a title that two collections carry
- **THEN** nothing changes, and the reply names both candidates by memory reference and no title or path

#### Scenario: A reset while the catalogue cannot answer
- **WHEN** a collection carries advisory, the context catalogue is still building, and the owner resets the collection by its memory reference
- **THEN** the value is removed, and the reply says what now applies

### Requirement: Settings change a collection's value only where it can take effect
`change` SHALL refuse a value above the vault-wide value, naming that value, and a value above the lowest value that the collection's chain gives, naming its holder. A collection's chain is the domains of the topics that its manifest declares. `reset` SHALL remove a value, including a stranded value, a value that could not be read, and an entry that names no collection.

#### Scenario: A value above the collection's chain is refused
- **WHEN** a collection's manifest declares the topic `health`, `health` carries advisory, and the owner sets silent for that collection
- **THEN** nothing changes and the reply says that `health` holds advisory for that collection

#### Scenario: A stranded collection value can be reset
- **WHEN** the overlay holds a value for a collection id that no collection holds, and the owner resets it by its memory reference
- **THEN** the value is removed and the show no longer lists it
