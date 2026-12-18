## ADDED Requirements

### Requirement: A recall lead that is history says so

Each `task_context` candidate SHALL carry its page's `status` and the `history` verdict that the lifecycle status ordering gives for it. A superseded candidate SHALL also carry its successor. A successor that the egress guard withholds SHALL read as superseded, with no name. The label SHALL come from that ordering and the page's supersession links only. The label SHALL carry no date. The label SHALL NOT change ranking.

#### Scenario: A candidate on an archived page says it is history

- **WHEN** a recall turn serves a candidate whose page is archived
- **THEN** the candidate carries its `status` and `history: true`
- **AND** the candidate carries no date

#### Scenario: A superseded candidate names its successor

- **WHEN** a recall turn serves a candidate whose page is superseded by a page that the caller may read
- **THEN** the candidate carries `history: true` and the successor's reference and title

#### Scenario: A withheld successor is not named

- **WHEN** a recall turn serves a superseded candidate whose successor the egress guard withholds
- **THEN** the candidate reads superseded and carries no name or reference for the successor

#### Scenario: A live candidate carries a false verdict

- **WHEN** a recall turn serves a candidate whose page is live
- **THEN** the candidate carries its `status` and `history: false`

#### Scenario: The label changes no order

- **WHEN** the same turn runs before and after the label exists
- **THEN** the candidates come in the same order
