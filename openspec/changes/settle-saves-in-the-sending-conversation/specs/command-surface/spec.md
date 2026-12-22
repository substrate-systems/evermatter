## ADDED Requirements

### Requirement: A refusal names the argument and the accepted shape

`EPISODE_EMPTY` SHALL name `worked_on`, `decided`, `open` and `said`, the arguments whose emptiness raises it. Each `INVALID_EDIT` refusal SHALL name the field it rejects and the shape that field accepts. A missing `title` on a typed tool SHALL be refused as `MISSING_ARGUMENT` naming `title`, as "An Argument Refusal Names Every Problem At Once" requires. Each refusal SHALL name what to change.

#### Scenario: An empty episode names its arguments

- **WHEN** an agent calls `episode_memory` to record a recap with no `worked_on`, `decided`, `open` or `said`
- **THEN** the call is refused with `EPISODE_EMPTY`
- **AND** the refusal names `worked_on`, `decided`, `open` and `said`

#### Scenario: An invalid edit names its field and shape

- **WHEN** an agent sends an edit that the writer rejects for one field
- **THEN** the refusal is `INVALID_EDIT`
- **AND** it names that field and the shape the field accepts

#### Scenario: A missing title is a missing argument

- **WHEN** an agent calls a typed save tool without `title`
- **THEN** the refusal is `MISSING_ARGUMENT` and names `title`
