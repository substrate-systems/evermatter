## ADDED Requirements

### Requirement: A lead's collection links rank above its generic links

When a served lead links a Records collection manifest, recall SHALL rank that link above the lead's generic links, so that generic links cannot push it past the per-lead link cap.

#### Scenario: A collection link is kept ahead of generic links

- **WHEN** a served lead links six pages through generic links, and one of them is a collection manifest ranked last by graph order
- **THEN** the lead's served links include the collection manifest
