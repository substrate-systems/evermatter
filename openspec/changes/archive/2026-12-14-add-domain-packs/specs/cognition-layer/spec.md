## MODIFIED Requirements

### Requirement: Knowledge packs are extensible schema/workflow bundles
The system SHALL support one pack concept. A guidance pack SHALL be a shipped, declarative bundle that defines purpose, audience, beginner and agent descriptions, default note, entity and block types, suggested folders and workflows, routing hints, examples, and structural signals, composing durable primitives without a new storage engine or a fixed top-level folder per domain. A domain pack SHALL be a bundle of vault parts that a confirmed install copies, as `domain-packs` specifies.

#### Scenario: Built-in packs expose product metadata
- **WHEN** the system lists available knowledge packs
- **THEN** it includes built-in packs for legal/warranty, creative, technical,
  health/athletic, business, and personal records
- **AND** each pack declares purpose, audience, beginner description, agent
  instructions, defaults, suggested folders, suggested workflows, primitives,
  actions, examples, and signals

#### Scenario: Built-in packs are listed
- **WHEN** the system lists available knowledge packs
- **THEN** it includes built-in packs for legal/warranty, creative, technical,
  health/athletic, business, and personal records
- **AND** each pack declares its primitives, actions, and examples

#### Scenario: Selected packs persist as governed guidance
- **WHEN** setup or another front-door action selects one or more guidance packs
- **THEN** Exomem records the selection under the governed Knowledge Base layer
- **AND** selection does not create suggested folders, rewrite old notes, or
  compile content by itself

#### Scenario: Custom pack validates
- **WHEN** a user adds a domain pack zip to the vault and asks to install it
- **THEN** `pack.preview` validates the pack and refuses a malformed pack with a
  stable error code and remediation
- **AND** only the product release adds a guidance pack
