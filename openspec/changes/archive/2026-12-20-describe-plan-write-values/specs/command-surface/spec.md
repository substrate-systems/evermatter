## ADDED Requirements

### Requirement: Planning argument help describes the active declaration

The shared Planning write schemas SHALL direct agents to their on-demand argument schemas. The on-demand schemas SHALL name currently admitted Planning values and parent rules from the registry.

#### Scenario: An agent needs values for a Planning save

- **WHEN** the caller requests the argument schema for a Planning write
- **THEN** the descriptions name the values and parent rules the caller may see
- **AND** if the overlay is unavailable the descriptions identify the shipped values as the available subset

### Requirement: The recap schema names shipped sensitivity classes

The recap write schema SHALL name the shipped sensitivity classes from the registry.

#### Scenario: A client lists the recap tool

- **WHEN** a client reads the recap input schema
- **THEN** it sees the names of the shipped classes
- **AND** a vault-specific class remains subject to the live registry when the client saves
