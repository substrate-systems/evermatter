## MODIFIED Requirements

### Requirement: A Search Ends Its Catalogue Reads At The Request Deadline

As the one exception to bounding only waiting and optional work, the request budget SHALL bound these reads of a search: its catalogue queries (the lexical ranking, the keyword match and the recall projection), its catalogue row fills with the waits for another request's fill, the dataset value lane between cards, and the statement vector lane. A lane that has not started at the deadline SHALL be skipped and named. Before the deadline every read SHALL answer as it does without a budget.

#### Scenario: An optional lane is skipped at the deadline

- **WHEN** the deadline has passed before an optional lane starts
- **AND** the search can still answer
- **THEN** the response leaves out that lane's candidates and names the lane as skipped

#### Scenario: A read that began before the deadline runs whole

- **WHEN** the deadline passes while the page vector lane reads, while a snapshot is opened or pinned, or during the readiness proof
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
- **AND** the search also reports a fallback to another method as a failure, or that a component is still warming
- **THEN** the response's notice says that part of the search was skipped to stay within its time limit
- **AND** it does not say that a search method failed
- **AND** a notice that saved pages cannot be read, or that recent saves may be missing, still comes before it

## ADDED Requirements

### Requirement: The Statement Vector Lane Ends At The Request Deadline

The statement vector lane SHALL ask for the deadline while it waits for its matrix, between its release decisions, after scoring and while it reads the metadata of its hits or the members that serve only this lane. A cell that keeps no matrix SHALL ask between the blocks of its scan. At the deadline the lane SHALL give no candidates, those of decided pages included. The budget SHALL name `vector` as truncated, and no other check SHALL replace that reason or report the lane as failed.

#### Scenario: The deadline passes inside a hybrid search

- **WHEN** the deadline passes in the statement vector lane of a hybrid search at statement level whose word matches are ready
- **THEN** the word matches answer, each under its own release decision, for a managed and an unmanaged reader alike
- **AND** the search starts no wider rerun
- **AND** a mixed search ends with `SEARCH_DEADLINE_REACHED` when its page half still needs a needed read

#### Scenario: The deadline passes inside a search by vectors alone

- **WHEN** the deadline passes in the statement vector lane of a search in vector mode
- **THEN** for an unmanaged reader the word matches that the search already ranked answer in its place, read from no more parent pages than the reply can show
- **AND** a managed reader with word matches to read gets `SEARCH_DEADLINE_REACHED`

#### Scenario: A page that the caller may not read

- **WHEN** the deadline passes before the release of a page was decided
- **THEN** no statement of that page reaches the reply through this lane

#### Scenario: A load outlives the search that asked for it

- **WHEN** a search stops waiting for a matrix load at its deadline, in a cell that keeps its matrix
- **THEN** the load goes on, once for all searches that want it, and catches up with the changes that it can before it ends
- **AND** a later search uses it without a new full load, unless more has changed since than a catch-up covers

### Requirement: The Fallback After A Cut Metadata Read Is Bounded

When the deadline ends the read of statement metadata for a reader that then answers from the pages themselves, the search SHALL read, in the order of its ranking, no more parent pages than the caller's result limit, and never for the vector lane's own hits. This holds for a mixed search too, by the limit of the caller. A refusal for another reason SHALL keep its present fallback.

#### Scenario: A category with many statements

- **WHEN** a search by category, or a mixed search, selects more statements than the caller's limit and the deadline ends the read of their metadata
- **THEN** the search reads at most that many pages
- **AND** a search by category answers from them
- **AND** a mixed search answers from them, or ends with `SEARCH_DEADLINE_REACHED` when its page half still needs a needed read
- **AND** `budget` names the stage that was cut
