## ADDED Requirements

### Requirement: A Statement Without A Vector Takes The Rank Of Its Words
A filter is exact when the index names every statement that it admits, as for a category or a kind. In a statement search with an exact filter, a matched statement without a current vector SHALL take its word rank for the vector lane too. Hybrid mode SHALL add that rank's contribution to the fused score. Vector mode SHALL merge the two orders by place, the better word match first on the same place. The other statements SHALL keep their vector ranks.

#### Scenario: One missing vector leaves the search by meaning on
- **WHEN** a category holds two statements with vectors and one without, and the query shares a word only with the last one
- **THEN** hybrid and vector mode return the one without a vector first, then the other two in the order of their vectors
- **AND** no lane is reported as failed

#### Scenario: Statements with both ranks do not push out the answer
- **WHEN** many statements with vectors share at most everyday words with the query, and the one that holds its other words has no vector yet
- **THEN** that statement comes first, the best statement with a vector follows, and the result fills the limit

### Requirement: Everyday Words Lend No Rank
A query word is everyday when more than half of the statements that the exact filter admits hold it. A word match SHALL lend its rank to the vector lane only when the statement holds a query word that is not everyday, or when every query word is everyday. A match on everyday words alone SHALL keep its contribution from the word lane in hybrid mode, and SHALL follow every statement with a vector in vector mode. The rule SHALL use no word list.

#### Scenario: An everyday word does not put a statement before the answer
- **WHEN** a statement without a vector shares only "the" with the query, most statements hold "the", and another statement answers in other words
- **THEN** hybrid and vector mode return the statement that answers first

#### Scenario: A query of everyday words alone still ranks its matches
- **WHEN** every statement holds the only word of a hybrid query, and one of them has no vector
- **THEN** that statement keeps the place that its words give it

### Requirement: An Unchanged Statement Keeps Its Vector
In a search with an exact filter, a vector from an older image of a page SHALL still rank its statement while the authored state of that statement and the parser version are the same. An edited or added statement SHALL count as without a vector. A reader that cannot compare the two states SHALL count every statement of that page so. When no usable vector remains, the vector lane SHALL be reported as failed. A search without an exact filter SHALL refuse every vector from an older image.

#### Scenario: A page is saved again before its new vectors exist
- **WHEN** a page with three statements that have vectors is saved again with one statement edited and one added, and a category search uses other words than the page
- **THEN** hybrid and vector mode return the two unchanged statements in the order of their vectors
- **AND** no lane is reported as failed, and the result says that some statements had no vector

### Requirement: A Search Says When Words Alone Could Match
When the vector lane ranked a search with an exact filter while an admitted statement had no vector, the result SHALL carry the partial-coverage marker `statements_without_vector`. The marker SHALL NOT count as a failed lane or a degradation, and a cached result SHALL keep it. `search_memory` SHALL then say that some statements could only be matched by their words. It says one notice for a reply, and each notice on another gap SHALL go before this one.

#### Scenario: The notice comes and goes with the missing vector
- **WHEN** a category search at unit or mixed level runs while one statement has no vector, and then runs again from the cache
- **THEN** both results carry the marker, and both `search_memory` replies say the notice
- **AND** a search after the vector was made says no notice

## MODIFIED Requirements

### Requirement: Parent-Owned Unit Replacement And Cleanup
Index updates SHALL replace all unit records of a parent in one transaction per sidecar. Every record SHALL carry one shared parent generation/source hash/parser version, and query-time consumers MUST reject records that do not match the current on-disk parent or joined generation, except an unchanged statement's vector. Edits MUST remove stale unit/category/text rows, moves MUST preserve parent-aware identity only by a stable parent identity, and deletes/trash MUST remove every unit record.

#### Scenario: Category edit removes old filter hit
- **WHEN** a unit category changes from `config` to `rule`
- **THEN** post-update recall no longer returns it for `config` and returns it for `rule`

#### Scenario: Delete removes every derived unit row
- **WHEN** a parent page is deleted or trashed through a writer or watcher event
- **THEN** none of its units remain in lexical, vector, graph, category-only, or context results

#### Scenario: Sidecar generations cannot be mixed
- **WHEN** one sidecar update fails after another commits the new parent generation
- **THEN** recall excludes old-generation records, reports degradation/index drift, and never combines stale and current unit state
- **AND** in a search with an exact filter, the older vector of an unchanged statement still ranks that statement
