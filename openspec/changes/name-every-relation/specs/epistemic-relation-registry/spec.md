## MODIFIED Requirements

### Requirement: A fallback relation is the last option

A relation with the `fallback` behaviour SHALL rank after every other admissible relation, whatever its tier or the vault's usage of it.
The core relations `knows` and `mentions` SHALL carry the `fallback` behaviour. A vault extension SHALL NOT inherit `fallback` from its parent, because it names a more specific meaning.

#### Scenario: Knows stays off the menu for two people
- **WHEN** the vault already holds more `knows` edges between people than any other person relation
- **THEN** the eight-option menu for two person entities does not list `knows`, and the full list ends with it

#### Scenario: Mentions ranks last for two notes
- **WHEN** a menu for two notes lists `mentions`
- **THEN** it is the last option

#### Scenario: An extension of knows ranks with the specific relations
- **WHEN** a vault extends `knows` with a more specific person relation
- **THEN** the menu ranks the extension by the ordinary keys, not last
