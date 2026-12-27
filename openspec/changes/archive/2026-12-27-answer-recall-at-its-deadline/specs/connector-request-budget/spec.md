## ADDED Requirements

### Requirement: An MCP recall answers at its deadline

An MCP recall SHALL answer at most five seconds after its deadline, also when a stage never looks at the clock. The late reply SHALL be an abstained recall that says that memory was not checked in time, returns the caller's continuity token and, when the turn has words, names a next step other than the same recall. It SHALL NOT suggest that memory holds nothing, or that a part of it was checked. Other recalls and tools SHALL answer as without this rule.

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

An MCP recall SHALL give out once-only notices and record its packet as served only after its release is proved and its disclosure receipt is written. When its caller was answered before that, the remaining work SHALL stop and do neither. When it has begun to, the caller SHALL receive that recall if it ends within the five seconds. A failure of the remaining work SHALL reach no other request.

#### Scenario: A notice was due

- **WHEN** an upkeep notice is due and the recall that would carry it is answered late
- **THEN** the next recall carries the notice

#### Scenario: The reply has no room for a notice

- **WHEN** a recall ends in time and its reply leaves a notice out for want of room
- **THEN** the notice is still owed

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

## MODIFIED Requirements

### Requirement: Positions follow task context

On a turn with words or a focus, recall SHALL build positions directly after task context and before topic profiles and the turn's part of the skills catalogue. On an empty turn without a focus no task page is reached, and the profiles SHALL come first.

#### Scenario: Profiles run out of time

- **WHEN** topic profiles exhaust the request budget
- **THEN** positions were already built and are served
