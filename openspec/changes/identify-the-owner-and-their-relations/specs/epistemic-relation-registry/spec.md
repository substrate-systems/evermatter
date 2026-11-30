## ADDED Requirements

### Requirement: Core Kin Relations
The core pack SHALL declare `parent_of` and `child_of` as directed inverses and `sibling_of` as symmetric, each in the `kinship` family with person endpoints. `kin_of` SHALL remain for other relatives.

#### Scenario: A parent found from the child's side
- **WHEN** a page records `parent_of` to another person page
- **THEN** a relation query from the other page for `parent_of` inbound returns the first page
