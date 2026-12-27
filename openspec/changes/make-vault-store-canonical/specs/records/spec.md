## ADDED Requirements

### Requirement: Restricted queries over very large collections may exceed the load target
Until the native read core serves it, a filtered query over 100,000 rows by a caller from whom an access rule withholds part of the vault SHALL be exempt from the one-second bound of "Records records its load target". It SHALL end within its read deadline, with its rows or with a refusal, and SHALL never present a cut-off result as complete.

#### Scenario: Deciding what to release outlasts the deadline
- **WHEN** such a caller's filtered query over 100,000 rows reaches its read deadline
- **THEN** it is refused `QUERY_TIMEOUT` and returns no rows
- **AND** the owner's same query stays within its bound

## MODIFIED Requirements

### Requirement: Retraction is limited to collections whose current state is the store
Retraction SHALL be refused `RETRACT_UNAVAILABLE` on a file-canonical collection and on a collection that renders one view per row, after the collection resolves under the caller's authority. A file-canonical Records collection SHALL refuse before checking other arguments, and SHALL name the call that removes the row or say that none removes one row. It SHALL NOT name an act that removes every row. Derived collections SHALL keep their existing refusal.

#### Scenario: A file-canonical collection
- **WHEN** an owner asks to retract a row of a file-canonical Records collection
- **THEN** the request is refused `RETRACT_UNAVAILABLE` and nothing is written

#### Scenario: The refusal comes first and names the way
- **WHEN** a retract without a row or a reason names a file-canonical Records collection that keeps one page per row
- **THEN** it is refused `RETRACT_UNAVAILABLE` rather than for the missing arguments
- **AND** the refusal names `files.delete` of the row's page, and following it removes exactly that row

#### Scenario: All rows are in one file
- **WHEN** a retract names a file-canonical collection that keeps its rows in one log or data file
- **THEN** the refusal does not name deleting that file

#### Scenario: A withheld collection
- **WHEN** a caller from whom an access rule withholds a collection retracts from it with missing arguments
- **THEN** the answer is the one an absent collection gets for the same arguments
