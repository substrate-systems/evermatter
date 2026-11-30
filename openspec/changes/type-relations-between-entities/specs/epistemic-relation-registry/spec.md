## ADDED Requirements

### Requirement: Core relations say how two people relate

The core pack SHALL define `spouse_of`, `partner_of`, `friend_of`, `colleague_of`, `manages`, its inverse `reports_to`, and `knows`, each with person endpoints on both sides.
`partner_of` SHALL NOT assert marriage, and `kin_of` SHALL remain the relation for relatives.
`knows` SHALL mean only that two people know each other and SHALL come after the other person relations in registry order.
A saved vault alias equal to one of these keys SHALL keep its binding with a warning.

#### Scenario: Two people get person relations first
- **WHEN** a write is refused for an untyped relation between two person entities in a vault with no usage of the person relations
- **THEN** the menu lists the person relations before relations that declare no endpoints, with `knows` after the other person relations

#### Scenario: A saved alias keeps its binding
- **WHEN** a vault saved an extension with the alias `partner_of` before the core relation existed
- **THEN** the registry loads, `partner_of` still resolves to that extension, and the load reports a `core_shadowed` warning
- **AND** a refusal menu that offers the core relation gives `core.partner_of` as the spelling to write
