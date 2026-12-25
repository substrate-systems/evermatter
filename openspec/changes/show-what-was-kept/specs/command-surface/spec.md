## ADDED Requirements

### Requirement: A search reply says what a miss does not settle

Every reply of the public `search_memory` SHALL carry one sentence in `limits`: when no hit answers the question, the assistant says that it did not find it and that this does not settle whether it was saved, and never says that the person did not tell it. Both search engines SHALL give it. Where the caller may use `saves.on_day`, the sentence SHALL name it.

#### Scenario: Hits that do not answer

- **WHEN** a search returns pages near the question
- **THEN** the reply holds the hits, its unchanged summary and that sentence

#### Scenario: No hit

- **WHEN** a search returns nothing
- **THEN** the reply holds the sentence too

#### Scenario: A caller who cannot list saves

- **WHEN** a login that `saves.on_day` refuses searches
- **THEN** the sentence does not name that operation
