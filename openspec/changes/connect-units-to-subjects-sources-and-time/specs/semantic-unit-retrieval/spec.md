## ADDED Requirements

### Requirement: A link inside a compact unit is recorded at unit grain without a type

The graph SHALL record a wikilink in a compact unit as a subject of that unit, whether the unit is anchored or anonymous. The subject SHALL carry no relation type and no inferred meaning. Compact observations SHALL still acquire no inferred typed relations. The page-level `links_to` edge SHALL keep its meaning.

#### Scenario: A compact unit records which unit holds the link

- **WHEN** one note holds two compact units, and only the second links `[[Quill Harbour Trading]]`
- **THEN** the graph holds a subject row for that link against the second unit
- **AND** the first unit holds no subject row for it

#### Scenario: An anonymous unit is recorded too

- **WHEN** a hand-written compact unit has no anchor and links `[[Pell Ardent]]`
- **THEN** the graph holds a subject row against that unit's own key

#### Scenario: The link stays untyped

- **WHEN** a compact unit links `[[Quill Harbour Trading]]` and carries no authored typed relation
- **THEN** the graph holds no typed relation for the unit
- **AND** the page-level `links_to` edge is the same as before this requirement
