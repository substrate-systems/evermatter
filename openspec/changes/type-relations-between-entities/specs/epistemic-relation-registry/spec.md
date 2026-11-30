## ADDED Requirements

### Requirement: Core relations say how two people relate

The core pack SHALL define `spouse_of`, `partner_of`, `friend_of`, `colleague_of`, `manages`, its inverse `reports_to`, and `knows`, with person endpoints on both sides.
`partner_of` SHALL NOT assert marriage; `kin_of` stays the relation for relatives.
`knows` SHALL carry the new `fallback` behaviour.
A saved vault alias equal to one of these keys SHALL keep its binding with a warning.

#### Scenario: Two people get person relations first
- **WHEN** a write is refused for an untyped relation between two person entities in a vault with no usage of the person relations
- **THEN** the menu lists the person relations before relations that declare no endpoints

#### Scenario: A saved alias keeps its binding
- **WHEN** a vault saved an extension with the alias `partner_of` before the core relation existed
- **THEN** the registry loads, `partner_of` still resolves to that extension, and the load reports a `core_shadowed` warning
- **AND** a refusal menu that offers the core relation gives `core.partner_of` as the spelling to write

### Requirement: Core relations say how people, organizations and things relate

The core pack SHALL define, with declared endpoints, `works_at` / `employs`, `founded` / `founded_by`, `subsidiary_of` / `has_subsidiary`, `uses` / `used_by`, `lives_in` / `home_of`, the symmetric `compatible_with`, `owned_by` as the inverse of `owns`, and `made_by` as the inverse of `produces`.
Each new family SHALL belong to a dimension.

#### Scenario: A person and an organization get employment and founding first
- **WHEN** a write is refused for an untyped relation from a person entity to an organization entity
- **THEN** the menu lists `works_at` and `founded` among the relations whose endpoints name both pages

#### Scenario: Two things can be related without a person
- **WHEN** a write is refused for an untyped relation between two entities of a vault-defined equipment type
- **THEN** the menu offers `compatible_with` first, ahead of every epistemic relation, and the full list offers `part_of` and `contains`

### Requirement: A fallback relation is the last option

A relation with the `fallback` behaviour SHALL rank after every other admissible relation, whatever its tier or the vault's usage of it.

#### Scenario: Knows stays off the menu for two people
- **WHEN** the vault already holds more `knows` edges between people than any other person relation
- **THEN** the eight-option menu for two person entities does not list `knows`, and the full list ends with it
