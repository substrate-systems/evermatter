## ADDED Requirements

### Requirement: An MCP recall answers at its deadline

An MCP recall SHALL answer at the latest five seconds after its request deadline, also when a stage neither ends nor looks at the clock. The late reply SHALL be an abstained recall that says that memory was not checked in time, gives a next step other than the same recall, and returns the caller's continuity token. It SHALL NOT say or suggest that memory holds nothing. A recall that ends before the deadline, and every other tool, SHALL answer as without this rule.

#### Scenario: A stage waits for a lock that stays held

- **WHEN** a stage of a recall waits for a lock past the deadline
- **THEN** the caller receives a recall reply that says that memory was not checked in time
- **AND** its next step is a search and not the same recall

#### Scenario: The stages stop by themselves

- **WHEN** the deadline cuts optional stages and the recall ends within the grace after it
- **THEN** the caller receives that recall, with what it found and what it skipped

#### Scenario: A save runs past the deadline

- **WHEN** a tool that writes is still committing at the deadline
- **THEN** its caller waits for the outcome as before

### Requirement: A recall that its caller left gives out nothing that is given once

When the caller was answered before the recall ended, the remaining work SHALL stop at its next check and SHALL NOT deliver a once-only notice or record its packet as served. When the recall has begun to deliver them, the caller SHALL receive that recall if it ends within the five seconds. A failure of the remaining work SHALL reach no other request.

#### Scenario: A notice was due

- **WHEN** an upkeep notice is due and the recall that would carry it is answered late
- **THEN** the next recall carries the notice

#### Scenario: The remaining work fails

- **WHEN** the work goes on after the answer and raises an error
- **THEN** the error is logged once and other requests go on

### Requirement: An overrun recall leaves a local record of its threads

In a managed service, a recall on any door that still runs five seconds after its deadline SHALL leave a dump of the process's threads in the local log directory, and one more when it runs ten seconds longer. The dumps SHALL hold no argument, stored text or vault path, and SHALL be bounded in number and in how often they are written. A failure to write one SHALL NOT change the recall.

#### Scenario: A recall is stuck

- **WHEN** a recall waits inside one function long after its deadline
- **THEN** the dump names that function for the recall's thread

#### Scenario: Many recalls are late together

- **WHEN** ten recalls overrun within one minute
- **THEN** one pair of dumps is written
