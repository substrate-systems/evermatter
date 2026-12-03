## ADDED Requirements

### Requirement: A page names the collection that holds its entries

The core pack SHALL hold the directed relation `recorded_in`, with no inverse, no behaviour and no dimension.
Its subject SHALL be a page with the `compiled` or `entity` role, and its object a page with the `collection` role.
For an edge to a collection's manifest page, the menu SHALL list it first; for any other target it SHALL NOT be admissible.

#### Scenario: A page links the collection that holds its entries
- **WHEN** a note adds `- recorded_in [[Records/Car Service/_collection]]` and that path is a collection's manifest page
- **THEN** the write commits with no endpoint finding, and the graph holds a qualified `recorded_in` edge to the manifest

#### Scenario: The menu for an edge to a collection leads with recorded_in
- **WHEN** a write adds a generic relation from a note or an entity to a collection's manifest page
- **THEN** the refusal lists `recorded_in` first

#### Scenario: recorded_in stays off other menus
- **WHEN** a write adds a generic relation between two notes
- **THEN** the refusal does not list `recorded_in`

#### Scenario: An edge to a page that is not a collection gets a finding
- **WHEN** a note adds `- recorded_in [[Some Person]]` and the target is a person entity
- **THEN** the write commits with a non-blocking endpoint finding
