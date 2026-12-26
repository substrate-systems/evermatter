## ADDED Requirements

### Requirement: Inspection names each saved copy and counts those it leaves out

Targeted inspection of a Records collection SHALL give, for each held reference it lists, the vault path of the saved copy. It SHALL report `held_refs_omitted`, the number of held candidates released to the audience that the list does not name, whether the list reached its limit or a copy could not be read.

#### Scenario: More held candidates than the list shows

- **WHEN** a collection keeps 21 refused writes
- **THEN** inspection lists 20 of them, each with the path of its saved copy
- **AND** it reports `held_refs_omitted` as 1
