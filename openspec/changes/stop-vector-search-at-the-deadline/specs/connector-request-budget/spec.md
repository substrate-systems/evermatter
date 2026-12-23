## MODIFIED Requirements

### Requirement: A Search Ends Its Catalogue Reads At The Request Deadline

As the one exception to bounding only waiting and optional work, the request budget SHALL bound these reads of a search: its catalogue queries (the lexical ranking, the keyword match and the recall projection), its catalogue row fills with the waits for another request's fill, the dataset value lane between cards, and the statement vector lane. A lane that has not started at the deadline SHALL be skipped and named. Before the deadline every read SHALL answer as it does without a budget.

#### Scenario: An optional lane is skipped at the deadline

- **WHEN** the deadline has passed before an optional lane starts
- **AND** the search can still answer
- **THEN** the response leaves out that lane's candidates and names the lane as skipped

#### Scenario: A read that began before the deadline runs whole

- **WHEN** the deadline passes while a snapshot is opened or pinned, during the readiness proof, or while the page vector lane scores a matrix that is loaded
- **THEN** that step finishes
- **AND** a lane that starts after the deadline is skipped

### Requirement: An Optional Lane Cut By The Deadline Is Named

Every lane that is not a needed read is optional. When the deadline stops an optional lane that has started, the search SHALL leave out that lane's candidates and keep the other lanes' results. The response SHALL say that it is partial, and the call's budget SHALL name the lane as truncated.

#### Scenario: An optional lane that started is cut at the deadline

- **WHEN** the deadline arrives while an optional lane reads, such as the dataset value lane between cards or the widening outside the knowledge base, for a managed and an unmanaged reader alike
- **THEN** the response keeps the results of the other lanes and says that it is partial
- **AND** the call's budget names the cut lane as truncated

#### Scenario: A cut search tells the agent that time ran out

- **WHEN** an optional lane was cut at the deadline
- **AND** the search also reports a fallback to another method as a failure, or that the service is still starting
- **THEN** the response's notice says first that part of the search was skipped to stay within its time limit
- **AND** it does not say that a search method failed

## ADDED Requirements

### Requirement: The Statement Vector Lane Ends At The Request Deadline

The statement vector lane SHALL ask for the deadline while its matrix loads, while it waits for a load that another search began, and between its release decisions, and SHALL end there when the deadline has passed. A page whose release was not decided SHALL count as withheld.

#### Scenario: The deadline passes inside the statement vector lane

- **WHEN** the statement vector lane has started and the deadline passes during its matrix load, its wait for another load or its release decisions
- **THEN** the lane ends without candidates, and the call's budget names `vector` as truncated
- **AND** the other lanes answer; a search by vectors alone answers as it does when that lane is skipped
- **AND** no page whose release was not decided appears in the reply

#### Scenario: A load outlives the search that asked for it

- **WHEN** a search stops waiting for a matrix load at its deadline
- **THEN** the load goes on, once for all searches that want it
- **AND** a search after its end uses it without a new load

### Requirement: A Search Reads A Bounded Number Of Pages After A Refusal At The Deadline

When the deadline ends the read of statement metadata, a search that still answers from the statements it found SHALL read no more parent pages than its result limit.

#### Scenario: A category with many statements

- **WHEN** a search by category selects more statements than its limit and the deadline ends the read of their metadata
- **THEN** the reply holds at most the limit, read from at most that many pages
- **AND** `budget` names what was cut
