## ADDED Requirements

### Requirement: A profile carries its domain's register

Each served profile entry SHALL carry `register`: up to eight keys of the registry entries tied to its domain or the domain's ancestors, most used first, each with its registry name.
The register SHALL count against the profile's own budget, and `omitted` SHALL report keys left out.
A domain with no profile page SHALL serve no register in the maps response.

#### Scenario: A profile names its specialised vocabulary

- **WHEN** a turn touches `dentistry`, its profile fits the budget, and three relations and one entity type are tied to `health`
- **THEN** the dentistry profile entry carries those four keys in `register`, each with its registry name
