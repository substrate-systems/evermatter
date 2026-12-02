## MODIFIED Requirements

### Requirement: Private extension classification requires admitted definitions

The system SHALL admit extension definitions before reading their entries, aliases or identity.
A caller who cannot admit the overlay SHALL classify against the shipped pack; an unfamiliar label SHALL stay opaquely unclassified, never an unregistered claim.
Denied absent and denied present overlays SHALL be indistinguishable.
Only behavior that requires that classification SHALL become unavailable; independently admitted page reads SHALL remain usable.

#### Scenario: A private alias is indistinguishable from denied absent configuration
- **WHEN** a restricted caller sees identical pages and a denied registry path with either no overlay, a private key or a private alias
- **THEN** extension-dependent classification reports equivalent unavailability
- **AND** no key-specific debt, private digest or existence-dependent result appears
- **AND** an independently admitted read still returns the page

#### Scenario: An admitted absent overlay is a real pack-only registry
- **WHEN** the registry path is admitted and the overlay is absent
- **THEN** canonical labels use the pack and an unfamiliar label remains live with visible unregistered debt

#### Scenario: A denied caller still classifies shipped labels
- **WHEN** a restricted caller, or a library call with no bound caller, reads a page with status `archived` while the status overlay is denied
- **THEN** the page classifies as `retired`
