## ADDED Requirements

### Requirement: Bootstrap summarises installed packs for the owner

Bootstrap's pack section SHALL list selected guidance packs. For an unrestricted owner, it SHALL add a bounded summary of installed domain packs with their kind, id, version, and state. It SHALL label an incomplete summary and direct the owner to the pack list in setup. Pack preview provides the capability details. Reading bootstrap SHALL leave the pack and its record unchanged.

#### Scenario: Bootstrap lists both kinds
- **WHEN** the owner reads bootstrap's pack section in a vault with one selected guidance pack and one disabled domain pack
- **THEN** bootstrap's pack section lists both, each with its kind and state

#### Scenario: No pack is changed by reading
- **WHEN** an agent reads bootstrap in a vault that holds a disabled domain pack
- **THEN** the pack stays disabled and the record is unchanged

#### Scenario: An external audience reads bootstrap
- **WHEN** a caller without unrestricted owner access reads bootstrap in a vault with installed domain packs
- **THEN** bootstrap leaves out the installed domain packs and their details
