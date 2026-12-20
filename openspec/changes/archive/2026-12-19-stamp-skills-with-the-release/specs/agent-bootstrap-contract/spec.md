## MODIFIED Requirements

### Requirement: Skill-aware session bootstrap

The system SHALL accept the opt-in bootstrap profile `session` for clients that have already loaded the installed Exomem operating rules and present its metadata `skill_contract`. A presented value SHALL match only when it is the server's own release. The server SHALL resolve the handshake before constructing compact state: an absent or mismatched contract SHALL return the actual `compact` profile in the same call with a closed unavailable reason. A valid session request SHALL return live policy and capability state without repeating the generic static authoring contract. It SHALL preserve the compact contract's filtered server identity, the `store` it reaches, active capabilities, engagement and delegation envelope, governance, workflow contracts, relation vocabulary currency, active entity registry, source taxonomy, selected knowledge-pack guidance and selection rule, and due state when present. It SHALL retain the compact due-state and family-disposition post-write guidance cluster. The response SHALL identify its prerequisite and generic fallback. Existing `compact`, `full`, and `diagnostics` behavior SHALL remain available.

#### Scenario: Skill-aware client requests current state
- **WHEN** a client calls bootstrap with profile `session`
- **THEN** current policy and active capability state match the compact projection for that caller
- **AND** static semantic authoring recipes and unselected pack instructions are omitted
- **AND** the result says that installed operating rules are required and compact supplies the portable contract

#### Scenario: Session profile names the store
- **WHEN** a client calls bootstrap with profile `session` and a current `skill_contract`
- **THEN** `store.kind` is `personal` on a personal deployment and `cloud` on an Exomem Cloud cell, each with its `name`

#### Scenario: Stale skill receives portable compact contract
- **WHEN** a client omits `skill_contract` or presents a value that differs from the server's release
- **THEN** the same call returns `profile="compact"` and a closed unavailable reason
- **AND** compact resolution and due-state delivery execute once

#### Scenario: Reduced adapter and overridden policy
- **WHEN** the active adapter omits a tool or the user lowers a delegation ceiling
- **THEN** the session profile preserves the lowered ceiling and active adapter fingerprint
- **AND** it does not advertise an unavailable operation

#### Scenario: Live workflow and due state
- **WHEN** scoped workflow configuration, vocabulary extensions, selected packs or audience-filtered due state exist
- **THEN** session bootstrap preserves the corresponding compact state and resolution routes
- **AND** it does not substitute static skill defaults or silently treat missing state as empty

## ADDED Requirements

### Requirement: Packaging stamps each skill with its release

`metadata.skill_contract` in every packaged skill SHALL be the release that packaged it. Every source `SKILL.md` SHALL hold the release placeholder there. The placeholder, and any value while the server cannot name its own release, SHALL count as a mismatch. Between two releases, no committed file SHALL carry a digest of all skill text, so that changes to different skills do not conflict.

#### Scenario: A change to one skill leaves the others alone
- **WHEN** a change edits one skill between two releases and every generator runs
- **THEN** only that skill's source and its own generated copies change

#### Scenario: An unpackaged source skill is presented
- **WHEN** a client presents the raw release placeholder as `skill_contract`
- **THEN** the server answers with the compact profile and names a contract mismatch
