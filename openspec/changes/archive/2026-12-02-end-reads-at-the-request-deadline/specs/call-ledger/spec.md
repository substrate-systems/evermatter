## ADDED Requirements

### Requirement: A Budgeted Row Names The Stages The Deadline Cut

A row's `budget` block SHALL also carry `truncated`, the stages that started and that the request's deadline stopped part-way, bounded and clipped as `skipped` is. It SHALL carry stage names only, never query text, a path or an excerpt.

#### Scenario: A refused search's row names the read the deadline stopped

- **WHEN** the request's deadline stops a search inside its lexical ranking and the call is refused
- **THEN** the row's `budget` names that ranking stage in `truncated`
