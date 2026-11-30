## ADDED Requirements

### Requirement: Owner Relations Supply Graph Evidence
When the owner's page is identified, a current typed edge between it and a candidate SHALL count as graph evidence when the cue noun is one of that relation's registry cue nouns. An edge past its `until` date SHALL NOT count. The exact-name-or-two-evidence-kinds rule SHALL stay unchanged.

#### Scenario: Unidentified owner
- **WHEN** the owner's page is `unidentified` or `ambiguous`
- **THEN** resolution behaves as it did before this requirement

### Requirement: The Owner Check Is Bounded And Word-List Free
The owner-relation check SHALL need no possessive word and SHALL read the owner page's edges with one bounded indexed lookup per cue.

#### Scenario: A cue without a possessive
- **WHEN** a turn says "the wife" instead of "my wife"
- **THEN** the same owner-relation check runs

#### Scenario: A current spouse resolves through the owner's edge
- **WHEN** the owner's page has a current `spouse_of` edge to a person page and a turn asks about "my wife"
- **THEN** that person page gains graph evidence from the edge

#### Scenario: A former spouse does not answer the present question
- **WHEN** the only `spouse_of` edge from the owner's page comes from a unit whose `until` date has passed
- **THEN** that edge supplies no evidence for "my wife"

#### Scenario: One owner edge alone does not resolve another person's relation
- **WHEN** a turn asks about "Robin's wife" and the owner's page has a `spouse_of` edge
- **THEN** that edge is at most one evidence kind and cannot resolve a candidate alone
