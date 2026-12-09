## MODIFIED Requirements

### Requirement: Sensitivity classes are registry data

The `sensitivity-classes` vocabulary registry SHALL hold every sensitivity class: a shipped pack and a vault overlay.
- The shipped pack SHALL declare `identity`, `health` and `financial`. The shipped entries SHALL be fixed; the overlay SHALL add entries, and a revert MAY deprecate a vault-added entry. Nothing SHALL remove or deprecate a shipped class.
- Promotion SHALL be `propose-save`.
- Code SHALL NOT hold a list of class keys or branch on one.

#### Scenario: An overlay adds a class

- **WHEN** the owner saves a `sensitivity-classes` entry `legal` through `schema_memory`
- **THEN** a capture may declare `sensitivity: [legal]`, and its result reports the class

#### Scenario: An overlay names a shipped class

- **WHEN** an overlay row names `financial`
- **THEN** the registry reports a finding, and the shipped `identity`, `health` and `financial` stay in force

#### Scenario: A revert deprecates only a vault-added class

- **WHEN** the user reverts the promotion of the vault class `legal`
- **THEN** `legal` is deprecated and stays on the pages that carry it, and no revert can deprecate `health`
