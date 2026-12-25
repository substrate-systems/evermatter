## ADDED Requirements

### Requirement: Only the server derives a merge step

The merge step and its inverse SHALL run in the curation lane as private step kinds. `curation.merge` SHALL derive and seal their plan, and `curation.revert` SHALL derive its undo. A plan that an agent proposes SHALL NOT contain either kind. The sealed plan SHALL hold both pages' changes in both directions and SHALL commit both pages, the claims and the archive move as one step.

#### Scenario: An agent writes a merge step

- **WHEN** an agent proposes a plan with a `merge-notes` step
- **THEN** proposal refuses it as a step kind outside the vocabulary and stores no plan

### Requirement: A merge call is approval of its own plan

`curation.merge` SHALL seal and apply its plan in the same call when the caller's fingerprint equals the one of the current question. A different fingerprint SHALL refuse, change nothing and return the current question. Each step SHALL check the exact bytes of its pages when it commits.

#### Scenario: The pair is now recorded as two people

- **WHEN** a typed relation "knows" was added between the two pages after the offer, and the offered call is sent
- **THEN** the call refuses, changes nothing and returns a question that names the relation
