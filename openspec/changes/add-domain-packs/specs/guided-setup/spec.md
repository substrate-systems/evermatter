## ADDED Requirements

### Requirement: Setup lists guidance packs and installed domain packs together

Setup and the TUI SHALL show one pack list read from the guidance-pack selection file, the shipped catalogue and the record of installed packs: each guidance pack with whether it is selected, and each installed domain pack with its version and state. Setup SHALL NOT change a domain pack or the record of installed packs.

#### Scenario: Installed domain packs appear in the same list
- **WHEN** setup runs against a vault that holds one installed and one disabled domain pack
- **THEN** the pack list shows both with their version and state beside the guidance packs
- **AND** setup changes neither domain pack, and the record of installed packs is unchanged
