## MODIFIED Requirements

### Requirement: The catalogue's turn points the agent at it

On the turn that receives listed items, `next_action` SHALL be `skill_check`, pointing the agent at the catalogue, unless a reset, a review-due stance, a cut Records read of a strongly reached collection, a selected item or a budget cut of task context, positions or topic profiles takes precedence. Such a budget cut SHALL give `task_refresh` instead, or `search_memory` when the recall found no lead and kept nothing earlier. When no higher priority action applies, a cut Records read SHALL give `records_query`.

#### Scenario: The catalogue's turn points at the catalogue

- **WHEN** a response lists catalogue items and no higher priority action applies
- **THEN** `next_action.state` is `skill_check`, and a later turn that holds the catalogue is not pointed at it again

#### Scenario: A budget cut outranks the catalogue

- **WHEN** a response lists catalogue items and a lead, and the budget skipped task context
- **THEN** `next_action.state` is `task_refresh`

#### Scenario: A cut Records read outranks the catalogue

- **WHEN** a response lists catalogue items and a strongly reached Records collection's rows were cut, with no higher priority action
- **THEN** `next_action.state` is `records_query`
