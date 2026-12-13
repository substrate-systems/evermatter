## ADDED Requirements

### Requirement: A budgeted search admits a rerank it can pay for

Ordinary and projected searches SHALL admit a budgeted rerank only when the remaining time covers the rerank and delivery reserves.
A budgeted search SHALL NOT load the reranker inside the request.

#### Scenario: The reranker is not resident

- **WHEN** a budgeted search would rerank and the reranker is not loaded
- **THEN** the search starts one background load, keeps the fused order, reports the rerank as deferred for model loading and does not cache the result

#### Scenario: The background load failed

- **WHEN** the last background load failed less than 60 seconds ago
- **THEN** a budgeted search marks the response degraded for rerank, names the failure's reason in a timing-enabled response and starts no new load

### Requirement: A budgeted search bounds the wait for reranking

A budgeted search SHALL bound its scoring wait by the remaining time less the delivery reserve, and apply only complete, timely results.
It SHALL stop scoring for a caller that stopped waiting. A budgeted projected search SHALL score the ordinary search's capped prefix.

#### Scenario: Scoring outlasts the wait

- **WHEN** an admitted scorer has not returned complete scores before the wait ends, in either search path
- **THEN** the search keeps the fused order and reports rerank as truncated
- **AND** scoring stops within one batch, and no later score changes the result or enters the result cache

#### Scenario: The scoring slot is busy

- **WHEN** a budgeted search cannot obtain the scoring slot within its remaining time less the reserves
- **THEN** the search keeps the fused order, marks the response degraded for rerank and does not cache the result
- **AND** neither the budget nor the warming state reports the rerank
- **AND** a timing-enabled response names the reason as busy, with the seconds the slot has been held

#### Scenario: A rerank finishes on time

- **WHEN** the scorer returns valid scores before the wait ends
- **THEN** the scored candidates take the order an unbudgeted rerank gives them

### Requirement: A rerank that was due but did not run marks the response degraded

A search, ordinary or projected, SHALL mark its response degraded for rerank when a due rerank did not run because the scorer was busy, failed or could not load. It SHALL NOT cache that result.

#### Scenario: The scorer fails in a projected search

- **WHEN** the projected reranker raises an error that is not a budget outcome
- **THEN** the response is marked degraded for rerank, not warming

### Requirement: Budget reports name the stage that stopped

A deadline stop at a catalogue gate SHALL note the lane whose gate stopped as the truncated stage. The refusal's shape SHALL stay unchanged.
A bootstrap due list lost to an error other than a budget stop SHALL be reported as unavailable, distinct from an empty due list.

#### Scenario: A lane's gate reaches the deadline

- **WHEN** a budgeted search stops at a catalogue gate whose call site reports `search` today, because its deadline passed
- **THEN** the budget's truncated stages name that gate's lane, not search

#### Scenario: The due list fails

- **WHEN** reading the due list raises an error that is not a budget stop, before or after the deadline
- **THEN** the bootstrap answer reports the due list as unavailable

### Requirement: A writer waits only briefly on the resolver cache lock

A writer's resolver snapshot SHALL wait at most 100 ms for the shared resolver lock to peek the cache. When the lock stays held, it SHALL take its next route.

#### Scenario: A whole-vault build holds the resolver lock

- **WHEN** a write needs a resolver snapshot while another thread holds the resolver lock
- **THEN** the write resolves through the store or corpus route after at most 100 ms, and its span records that the lock was busy
