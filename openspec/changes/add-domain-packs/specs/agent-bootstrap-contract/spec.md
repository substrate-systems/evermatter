## ADDED Requirements

### Requirement: Bootstrap lists every pack with its kind and state

Bootstrap's pack section SHALL read the guidance-pack selection file and the record of installed packs. It SHALL list each selected guidance pack, and each domain pack with its version and state. It SHALL list a domain pack's capabilities with what happens without them. It SHALL NOT imply that reading the section installs, enables or changes a pack.

#### Scenario: Bootstrap lists both kinds
- **WHEN** a vault has one selected guidance pack and one disabled domain pack
- **THEN** bootstrap's pack section lists both, each with its kind and state

#### Scenario: No pack is changed by reading
- **WHEN** an agent reads bootstrap in a vault that holds a disabled domain pack
- **THEN** the pack stays disabled and the record is unchanged
