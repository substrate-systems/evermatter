## ADDED Requirements

### Requirement: The tool-surface generator keeps an awaiting connector attestation current

When the tool-surface generator writes a fingerprint that differs from the registered digest and the ChatGPT Personal Plugin attestation already awaits a refresh, the generator SHALL set the attestation's pending digest fields to that fingerprint. It SHALL NOT write the registered digest or verification evidence, and it SHALL NOT change an attestation that says registered.

#### Scenario: A stale pending digest is repaired by regeneration

- **GIVEN** the attestation has `refresh_required` true and a pending digest that differs from the current fingerprint
- **WHEN** the tool-surface generator runs
- **THEN** both pending digest fields equal the current fingerprint
- **AND** the registered digest is unchanged

#### Scenario: A registered attestation still needs an acknowledgement

- **GIVEN** the attestation has `refresh_required` false
- **WHEN** the tool-surface generator writes a fingerprint that differs from the registered digest
- **THEN** the attestation file is unchanged
- **AND** the connector guardrail test fails until the rollout is recorded as pending
