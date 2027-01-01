## ADDED Requirements

### Requirement: A Search Waits For A Warming Catalogue

A search with a request budget that meets a retrieval catalogue still warming SHALL wait for it within its warm-up allowance and read once more before it returns the warming outcome.

#### Scenario: Search just after a start

- **WHEN** a timed search arrives before the catalogue is admitted and the catalogue is admitted within the allowance
- **THEN** the search returns its results

#### Scenario: A catalogue that takes longer

- **WHEN** the catalogue is not admitted within the allowance
- **THEN** the search returns the retryable warming outcome, which says that nothing was read
