## ADDED Requirements

### Requirement: Activation selects task entries through an admitted-set handle

When the read model holds the request's generation, activation SHALL take its task entries as an admitted-set handle over the released task-entry bitmap of the caller's key. It SHALL build no entry list, path map or allowed set. Its lanes SHALL test membership in the handle. It SHALL build an entry only for a path that a lane offers. Its text and method lanes SHALL pass the key, not a path set.

#### Scenario: An activation at a held generation

- **WHEN** a caller activates a turn while the read model holds the request's generation
- **THEN** activation makes no Python verdict call for an unchanged page
- **AND** it builds entries only for the paths its lanes offer
- **AND** its text lane sorts and hashes no allowed set

### Requirement: Activation serves the same packet whichever path serves it

For one turn, caller and generation, every switch value SHALL give the same `activate_context` result. Leads, their order, missing reasons and link lists SHALL match. The release check, projection, the guard, egress, the terminal filter and rendering SHALL stay in Python.

#### Scenario: A turn set shows no lead difference

- **WHEN** a parity run activates each turn of a turn set with the switch off and on
- **THEN** every turn returns identical leads, missing reasons and link lists

#### Scenario: A restricted caller keeps its verdicts

- **WHEN** a restricted caller activates a turn while the read model serves
- **THEN** every page that the caller's release withholds stays out of the leads and the links
