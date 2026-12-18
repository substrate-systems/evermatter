## ADDED Requirements

### Requirement: read_page part about lists the units that concern a page

`read_page` with `part` `about` SHALL return the units that concern the page, from every note, as the subject read lists them. Each entry SHALL carry its reference as `part` `units` shows it, its parent, its categories, and each origin with its line. Each entry SHALL carry `as_of`, `until` and `occurred_at` when the unit has them. Each entry SHALL state its source at the grain that exists. The response SHALL state the vault's mode in its diagnostics.

#### Scenario: A page's units come from every note

- **WHEN** a note about a shed rebuild holds a compact unit that links `[[Quill Harbour Trading]]`, and that Entity page exists
- **THEN** `read_page` of the Entity page with `part` `about` returns that unit, with the note as its parent
- **AND** it also returns any unit on the Entity's own page that concerns the Entity

#### Scenario: An entry's reference is the one that the units part shows

- **WHEN** an entry is returned for a unit
- **THEN** its reference is the form that `read_page` with `part` `units` returns for the same unit

#### Scenario: A source is stated at the grain it exists

- **WHEN** a rich unit cites a saved Source with `derived_from`, and a compact unit sits on a page whose `sources` lists a Source
- **THEN** the rich unit's entry states its own citation with `grain: unit`
- **AND** the compact unit's entry states the page's `sources` with `grain: page`

#### Scenario: A unit's own dates are shown

- **WHEN** a unit carries `as_of` and `until`
- **THEN** its entry shows both
- **AND** the entry of a unit that carries neither shows neither

#### Scenario: The vault's mode is stated

- **WHEN** an agent reads the `about` part in a file-mode vault, and again in a store-mode vault
- **THEN** each response states its vault's mode in its diagnostics

### Requirement: A create_note refusal of an Entity field names the operation that creates an Entity

The `create_note` refusal of a field that `connections.create_entity` declares SHALL name `connections.create_entity`. The refusal SHALL name that operation's required fields, read from its own declaration and never from a list kept in the refusal. A field that both operations accept, such as `aliases` or `summary`, SHALL NOT trigger the refusal. `create_note` SHALL gain no Entity path.

#### Scenario: An Entity field on a note write points to the Entity operation

- **WHEN** an agent calls `create_note` with the field `entity_type`
- **THEN** the refusal names `connections.create_entity` and that operation's required fields
- **AND** no page is created

#### Scenario: A generic field triggers no pointer

- **WHEN** an agent calls `create_note` with the field `aliases`
- **THEN** the note is created without a refusal that names `connections.create_entity`

#### Scenario: A field that neither operation declares keeps its refusal

- **WHEN** an agent calls `create_note` with a field that neither operation declares
- **THEN** the refusal is the same as before this requirement
- **AND** it names no Entity operation

#### Scenario: The required fields follow the declaration

- **WHEN** the declaration of `connections.create_entity` adds a required field
- **THEN** the next refusal names that field with no change to the refusal's own text
