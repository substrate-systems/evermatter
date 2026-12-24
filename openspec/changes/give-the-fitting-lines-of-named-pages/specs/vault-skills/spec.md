# Delta for vault-skills

## MODIFIED Requirements

### Requirement: The catalogue's turn points the agent at it

On the turn that lists catalogue items, `next_action` SHALL point to the catalogue with `skill_check` unless a higher priority action applies. When the final reply holds `page_lines`, their state SHALL take the place of `skill_check`. Resets, review-due stances, cut reads of strongly reached Records collections, selected items and budget cuts of task context, positions or topic profiles take priority. Such a budget cut SHALL give `task_refresh` instead, or `search_memory` when the recall found no lead and kept nothing earlier.

#### Scenario: The catalogue's turn points at the catalogue

- **WHEN** a response lists catalogue items and no higher priority action applies
- **THEN** `next_action.state` is `skill_check`, and a later turn that holds the catalogue is not pointed at it again

#### Scenario: A budget cut outranks the catalogue

- **WHEN** a response lists catalogue items and a lead, and the budget skipped task context
- **THEN** `next_action.state` is `task_refresh`

#### Scenario: A budget cut leaves no lead

- **WHEN** a budget cut skips task context, positions or topic profiles and recall found no lead and kept nothing earlier
- **THEN** `next_action.state` is `unfinished` and the tool points to `search_memory`

#### Scenario: A cut Records read outranks the catalogue

- **WHEN** a response lists catalogue items and a strongly reached Records collection's rows were cut, with no higher priority action
- **THEN** `next_action.state` is `records_query`

#### Scenario: The catalogue comes with page lines

- **WHEN** a response lists catalogue items and holds `page_lines`, and no higher priority action applies
- **THEN** `next_action.state` is `page_lines` and its text lets a listed item that covers the turn go first
