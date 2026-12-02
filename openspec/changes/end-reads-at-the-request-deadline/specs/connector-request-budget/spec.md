## ADDED Requirements

### Requirement: A Search Ends Its Catalogue Reads At The Request Deadline

As the one exception to bounding only waiting and optional work, the request budget SHALL bound these reads of a search: its catalogue queries (the lexical ranking, the keyword match and the recall projection), its catalogue row fills with the waits for another request's fill, and the dataset value lane between cards. A lane that has not started at the deadline SHALL be skipped and named. Before the deadline every read SHALL answer as it does without a budget.

#### Scenario: An optional lane is skipped at the deadline

- **WHEN** the deadline has passed before an optional lane starts
- **AND** the search can still answer
- **THEN** the response leaves out that lane's candidates and names the lane as skipped

#### Scenario: A read that began before the deadline runs whole

- **WHEN** a vector lane has started its read before the deadline and the deadline passes during it
- **THEN** that read finishes, as do the opening and pinning of a snapshot and the readiness proof
- **AND** a lane that starts after the deadline is skipped

### Requirement: A Needed Read Cut By The Deadline Ends The Call With A Retry

A needed read is one whose incomplete answer already refuses a search whose catalogue is not ready: the lexical ranking, the keyword match and the recall projection. A stopped needed read SHALL end the call with the retryable refusal `SEARCH_DEADLINE_REACHED`. Its fixed text SHALL say that time ran out and advise narrowing the search or retrying, with a retry wait that does not invite an immediate repeat. Its `site` SHALL name the gate, and the call's budget SHALL name the stage as truncated.

#### Scenario: A needed read stops at the deadline

- **WHEN** the deadline arrives while a search reads the ranking that its answer needs
- **THEN** the call ends with the refusal `SEARCH_DEADLINE_REACHED`, which tells the caller to narrow the search or retry after the wait
- **AND** the call's budget names the stopped stage, and no other stage, as truncated

#### Scenario: A governed vault returns the refusal whole

- **WHEN** governance is active and a needed read stops at the deadline
- **THEN** the caller receives the refusal with its code and its advice
- **AND** the refusal's text is fixed, so the reply filter does not scan it against a census of the vault's files

### Requirement: An Optional Lane Cut By The Deadline Is Named

Every lane that is not a needed read is optional. When the deadline stops an optional lane that has started, the search SHALL leave out that lane's candidates and keep the other lanes' results. The response SHALL say that it is partial, and the call's budget SHALL name the lane as truncated.

#### Scenario: An optional lane that started is cut at the deadline

- **WHEN** the deadline arrives while an optional lane reads, such as the dataset value lane between cards or the widening outside the knowledge base, for a managed and an unmanaged reader alike
- **THEN** the response keeps the results of the other lanes and says that it is partial
- **AND** the call's budget names the cut lane as truncated

#### Scenario: A cut search tells the agent that time ran out

- **WHEN** an optional lane was cut at the deadline
- **AND** the search also reports a fallback to another method as a failure
- **THEN** the response's notice says that part of the search was skipped to stay within its time limit
- **AND** it does not say that a search method failed

### Requirement: A Cut Search Result Is Never Cached

A search result whose budget names a skipped or truncated stage SHALL NOT be stored in the result cache. A later search with time for every stage SHALL run every stage.

#### Scenario: A later search does not receive the cut result

- **WHEN** a search returns a result whose budget names a skipped or truncated stage
- **AND** the same search runs again with time for every stage
- **THEN** the second search runs every stage and returns the full result
- **AND** its response carries no `budget` block

## MODIFIED Requirements

### Requirement: A Budgeted Response Names What It Skipped
When a budget applied and a stage was skipped or truncated, the recall response SHALL carry a `budget` block with `applied`, `seconds`, `remaining_ms_at_return`, `skipped` and `truncated`, in compact detail as well as full. When nothing was skipped or truncated the block SHALL be omitted. The block SHALL be advisory: the call is a success, and the agent may re-ask with a narrower option set. One exception: a search stopped inside a needed read ends with `SEARCH_DEADLINE_REACHED`.

#### Scenario: The block appears only when something was left out
- **WHEN** a budgeted call skipped `graph_enrich`
- **THEN** the compact response carries `budget.skipped == ["graph_enrich"]` and `budget.applied == true`
- **AND** an otherwise identical call that skipped nothing carries no `budget` key

#### Scenario: A search stopped inside a needed read is a refusal
- **WHEN** the deadline stops a search inside the ranking that its answer needs
- **THEN** the call ends with the refusal `SEARCH_DEADLINE_REACHED` and no response block
- **AND** the refusal's `site` names the gate and the call's budget, which the call ledger records, names the stage as truncated
