## ADDED Requirements

### Requirement: Restricted queries over very large collections may exceed the load target
Until the native read core serves it, a filtered query over 100,000 rows by a caller from whom an access rule withholds part of the vault SHALL be exempt from the one-second bound of "Records records its load target". It SHALL end within its read deadline, with its rows or with a refusal that says how to narrow it, and SHALL never present a cut-off result as complete.

#### Scenario: Deciding what to release outlasts the deadline
- **WHEN** such a caller's filtered query over 100,000 rows reaches its read deadline
- **THEN** it is refused `QUERY_TIMEOUT` with a remedy that narrows it, and returns no rows
- **AND** the owner's same query stays within its bound
