## ADDED Requirements

### Requirement: A Search Ends Its Reads At The Request Deadline

The request budget SHALL bound a search's reads as well as waiting and optional work. At the deadline a search SHALL stop the read it is in. A stopped read that the answer needs SHALL end the call with a retryable refusal, and the call's budget SHALL name its stage as truncated. An optional lane that has not started SHALL be skipped and named. Before the deadline every read SHALL answer as it does without a budget.

#### Scenario: A read the answer needs stops at the deadline

- **WHEN** the deadline arrives while a search reads the ranking that its answer needs
- **THEN** the call ends with a refusal that tells the caller to retry or narrow the search
- **AND** the call's budget names the stopped stage as truncated

#### Scenario: An optional lane is skipped at the deadline

- **WHEN** the deadline has passed before an optional lane starts
- **AND** the search can still answer
- **THEN** the response leaves out that lane's candidates and names the lane as skipped

#### Scenario: The reference check on a reply is cut at the deadline

- **WHEN** the deadline stops the reference check on a search reply
- **THEN** the check withholds the text it could not check
- **AND** the reply says that time ran out, in a `budget` block that names the check as truncated or in its notice

### Requirement: A Cut Search Result Is Never Cached

A search result whose budget names a skipped or truncated stage SHALL NOT be stored in the result cache. A later search with time for every stage SHALL run every stage.

#### Scenario: A later search does not receive the cut result

- **WHEN** a search returns a result whose budget names a skipped or truncated stage
- **AND** the same search runs again with time for every stage
- **THEN** the second search runs every stage and returns the full result
- **AND** its response carries no `budget` block
