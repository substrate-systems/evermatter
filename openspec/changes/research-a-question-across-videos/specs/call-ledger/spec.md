## ADDED Requirements

### Requirement: A Video Question Is Recorded By Length Only

As an exception to the hashes of "Arguments Are Recorded As Shape And Hash, Never Values", the ledger SHALL record the `topic`, `maker`, `link` and `at` arguments of `search_public_transcripts` by name and byte length only, never a sha256, because a short question can be confirmed by guessing. The exception SHALL hold for that tool alone.

#### Scenario: A video question

- **WHEN** a `search_public_transcripts` call carries a topic and a maker
- **THEN** the ledger row records the names and byte lengths of both, and no sha256 of either

#### Scenario: A topic of another tool

- **WHEN** another tool's call carries a `topic` argument
- **THEN** its row records the name, the byte length and the sha256 as before
