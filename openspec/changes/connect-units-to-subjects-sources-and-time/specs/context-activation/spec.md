## ADDED Requirements

### Requirement: A recall lead that is history says so

Each page candidate SHALL carry effective `status` and lifecycle `history` in full and compact recall. The hook SHALL keep the label with its lead within the existing budget. A successor pointer SHALL mark the lead superseded even on an active page. Only authorized successor names and references MAY appear. The label SHALL carry no date and SHALL NOT affect ranking.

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

#### Scenario: The pointer overrides a stale page status

- **WHEN** an active page points to its successor
- **THEN** full and compact replies both mark the lead superseded
- **AND** at the budget boundary the hook shows the lead with its label or omits both

#### Scenario: A live candidate carries a false verdict

- **WHEN** a recall turn serves a candidate whose page is live
- **THEN** the candidate carries its `status` and `history: false`

#### Scenario: The label changes no order

- **WHEN** the same turn runs before and after the label exists
- **THEN** the candidates come in the same order
