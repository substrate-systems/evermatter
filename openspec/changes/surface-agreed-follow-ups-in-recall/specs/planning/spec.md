## ADDED Requirements

### Requirement: Recall reads agreed work from the registry
Recall SHALL find agreed work by the registry's `agreed` attribute on the item's `commitment` value, and SHALL NOT
decide it from the value's name. A commitment value that the registry does not hold SHALL NOT count as agreed. When
the registry cannot be read, recall SHALL count no item as agreed and SHALL name the affected plans as unchecked.

#### Scenario: Recall reads a vault value
- **WHEN** the vault adds a status `in-flight` of class `open`, the owner saves `commitment.promised` with
  `agreed: true`, and an open item for the owner holds both and no date
- **THEN** the next recall counts the item under `agreed_undated`

#### Scenario: A value the registry does not hold
- **WHEN** an open item for the owner holds a commitment value that no registry entry names
- **THEN** recall does not count it as agreed and names it as unchecked

#### Scenario: The registry cannot be read
- **WHEN** the Planning values registry is unavailable
- **THEN** recall counts no item as agreed and names the affected plans as unchecked
