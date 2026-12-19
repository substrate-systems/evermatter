## MODIFIED Requirements

### Requirement: The catalogue's turn points the agent at it

On the turn that receives listed items, `next_action` SHALL be `skill_check`, pointing the agent at the catalogue, unless a reset, a review-due stance, a cut Records read of a strongly reached collection or a selected item takes precedence. Such a cut Records read SHALL give `records_query` instead.

#### Scenario: The catalogue's turn points at the catalogue

- **WHEN** a response lists catalogue items and no item was selected for the turn
- **THEN** `next_action.state` is `skill_check`, and a later turn that holds the catalogue is not pointed at it again

#### Scenario: A cut Records read outranks the catalogue

- **WHEN** a response lists catalogue items and a strongly reached Records collection's rows were cut
- **THEN** `next_action.state` is `records_query`
