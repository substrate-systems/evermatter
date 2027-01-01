## ADDED Requirements

### Requirement: A Search Waits For A Warming Catalogue

While event indexes are enabled and the catalogue backend is not `python`, a search with a request budget and a result level other than `passage` that meets a retrieval catalogue still warming SHALL wait within its warm-up allowance, until the start no longer holds the search back, and read once more before it returns the warming outcome. A warming outcome after such a wait SHALL say how long the search waited.

#### Scenario: Search just after a start

- **WHEN** a timed search arrives before the catalogue is admitted and the catalogue is admitted within the allowance
- **THEN** the search returns its results

#### Scenario: A start that ends without announcing the catalogue

- **WHEN** the required part of the warm-up ends while a timed search waits, and nothing marks the catalogue ready
- **THEN** the search stops waiting and reads once more

#### Scenario: A catalogue that takes longer

- **WHEN** the catalogue is not admitted within the allowance
- **THEN** the search returns the retryable warming outcome, which says that nothing was read

### Requirement: Reads That Wait For A Start Leave Workers Free

Recalls that wait for the first build of a derived file, and searches that wait for a warming catalogue, SHALL together hold at most half as many of the process's request workers as waiting saves may hold, and SHALL NOT take a place that a waiting save could use. A read over that bound, and one whose thread holds a mutation boundary, SHALL answer at once, as a read without a request budget does.

#### Scenario: Many searches just after a start

- **WHEN** as many timed searches as there are request workers arrive while the catalogue is warming
- **THEN** at most a quarter of the workers wait, the other searches return the retryable warming outcome at once, and a call that needs no warm-up is served

#### Scenario: A process with two request workers

- **WHEN** a timed search meets a warming catalogue in a process with two request workers
- **THEN** the search returns the warming outcome at once
