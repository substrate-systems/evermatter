## ADDED Requirements

### Requirement: Resume reviewed episode work with existing writers

MCP, CLI and REST SHALL offer resume to every caller with the same curation authority over the sealed steps.
Resume SHALL check the audience, journal digest and input revision before reconciling attempts or running routed steps.
Preparation SHALL validate each step against its route, writer and current vault.
Candidate reads SHALL omit step payloads.

#### Scenario: An untyped effect is proposed

- **WHEN** a proposal carries an unknown leaf kind, unknown argument fields or extra execution fields
- **THEN** preparation fails with a typed refusal and the episode journal is unchanged

#### Scenario: A route carries a leaf kind it does not own

- **WHEN** a relation-only proposal carries a delete step
- **THEN** preparation fails with a typed refusal and the episode journal is unchanged

#### Scenario: A proposal changes after its disposition

- **WHEN** a routed candidate is re-prepared with a different effect, or a caller resumes with a journal digest older than the episode's current state
- **THEN** resume refuses before any reconcile, attestation or write
- **AND** the revised candidate runs only after a fresh disposition

#### Scenario: A sealed leaf goes stale before execution

- **WHEN** the vault changes so that a routed leaf's sealed plan no longer applies
- **THEN** resume reports the leaf stale and records no attempt
- **AND** the candidate can be re-prepared or re-dispositioned and the episode resumed

#### Scenario: An authorised caller returns to unfinished work

- **WHEN** the caller reviews the current candidates and resumes a routed change
- **THEN** the existing writer runs the outstanding step without operator setup
- **AND** resume reports what ran and leaves coverage for a separate review

#### Scenario: A different audience knows the episode key

- **WHEN** a caller from another audience asks to resume the episode
- **THEN** the result is the same as for an unknown episode and no step runs

#### Scenario: A resume is interrupted after a committed leaf

- **WHEN** a writer commits a leaf and the episode ledger has not yet recorded that outcome
- **THEN** the next resume reconciles the leaf from its original receipt before running any other leaf
- **AND** a reordered remainder runs without re-executing the committed leaf
