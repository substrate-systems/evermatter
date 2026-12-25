# semantic-unit-retrieval Specification

## Purpose
Expose a semantic unit's governed `verdict` and `check_by` metadata on retrieval hits. A verdict is state only: it does not change ranking, mark supersession or exempt a unit from page-status inheritance.

## Requirements

### Requirement: Unit Hits Carry Governed Metadata
A semantic-unit hit SHALL expose the unit's governed `verdict` and `check_by` metadata when present and SHALL omit those keys when absent, so a caller can tell a judged unit from an unjudged one without re-reading the parent page. The governed egress projector SHALL register both fields, and the compact unit projection SHALL carry `verdict` when present so the default result shape distinguishes a refuted unit at a glance.

#### Scenario: A judged unit hit exposes its verdict
- **WHEN** a semantic-unit hit is serialized for a unit carrying `- verdict: refuted` and `- check_by: 2026-11-01`
- **THEN** the serialized hit contains that verdict and that check-by date

#### Scenario: An unjudged unit hit omits the keys
- **WHEN** a semantic-unit hit is serialized for a unit carrying neither governed metadata row
- **THEN** the serialized hit contains neither key

#### Scenario: The compact projection keeps the verdict
- **WHEN** the compact projection of a unit hit carrying `- verdict: refuted` is serialized
- **THEN** the compact payload contains that verdict

#### Scenario: Governed egress recognizes the fields
- **WHEN** the registered semantic-unit projector field set is inspected
- **THEN** it contains both governed metadata field names

### Requirement: Verdict Is State, Not Supersession Or Rank
A `verdict` SHALL NOT change retrieval ranking, SHALL NOT mark a unit or its parent superseded, and SHALL NOT exempt a unit from page-status inheritance. A refuted unit on an active page SHALL remain retrievable at the same standing as any other active unit, and SHALL remain distinguishable from both an unjudged active unit and a unit whose parent page is superseded.

#### Scenario: A refuted unit ranks identically to an unjudged one
- **WHEN** two otherwise identical units differ only in that one carries `- verdict: refuted`
- **THEN** the serialized ranking signals of their hits are equal

#### Scenario: A refuted unit does not become superseded
- **WHEN** a unit on an active page carries `- verdict: refuted`
- **THEN** its hit reports the parent status as active and reports no superseding page

#### Scenario: Page status still governs a judged unit
- **WHEN** a unit carrying `- verdict: confirmed` sits on a superseded page
- **THEN** its hit reports the parent status as superseded exactly as an unjudged unit would

### Requirement: Page, Unit, Mixed, And Auto Recall Levels
`find` and `ask_memory` SHALL accept `result_level` values `auto`, `page`, `unit`, and `mixed`. `auto` SHALL be the default, SHALL resolve to `page` when no semantic-unit filter is present, and SHALL resolve to `unit` when `categories`, `kinds`, or a `unit.*` structured filter is supplied. Existing calls with no new parameters MUST preserve page-hit fields and ordering.

#### Scenario: Existing recall remains page-level
- **WHEN** recall is called without `result_level`, `categories`, `kinds`, or `filters`
- **THEN** `auto` returns the existing page-level result contract with unchanged ordering

#### Scenario: Category filter selects unit results automatically
- **WHEN** recall is called with `categories=["config"]` and `result_level` is omitted
- **THEN** the response contains independently ranked matching semantic-unit hits

#### Scenario: Structured unit filter selects unit results automatically
- **WHEN** recall is called with `filters={"unit.kind":{"$eq":"decision"}}` and `result_level` is omitted
- **THEN** the response contains independently ranked decision-unit hits

#### Scenario: Page mode annotates matching units
- **WHEN** recall is called with `result_level="page"` and a unit filter
- **THEN** matching parent pages are returned with a bounded `matched_units` annotation

#### Scenario: Mixed mode bounds repetition by parent
- **WHEN** mixed recall matches a page and many of its units
- **THEN** page and unit candidates participate in ranking, repeated units per parent are capped, and any truncation is reported

### Requirement: Exact Category And Kind Filtering
Recall SHALL accept OR-within-list `categories` and `kinds` shortcuts and the shared structured filter contract and SHALL apply exact registry-resolved category/governed-kind metadata filtering before ranking. Text, category, kind, and structured-filter axes SHALL combine with AND when supplied together. The resolved category defaults to the immutable authored category key when no alias applies. Category-only, kind-only, and structured-filter-only recall SHALL work with an empty text query. Mentioning a category word in content MUST NOT satisfy an exact category filter.

#### Scenario: Text mention cannot spoof category
- **WHEN** a `decision` unit mentions the word `requirement` and recall filters `categories=["requirement"]`
- **THEN** that decision unit is excluded unless its canonical category is actually `requirement`

#### Scenario: Multiple category filter is a union
- **WHEN** recall filters `categories=["config", "rule"]`
- **THEN** units in either canonical category are eligible and other categories are excluded

#### Scenario: Text category and kind axes intersect
- **WHEN** recall supplies text `SQLite`, `categories=["config", "rule"]`, and `kinds=["decision"]`
- **THEN** a unit is eligible only if it matches the text, has either resolved category, and has governed kind `decision`

#### Scenario: Same content in different categories remains distinct
- **WHEN** two units have identical content but different categories
- **THEN** unit-level recall returns distinct identities and correct category metadata for each

### Requirement: First-Class Semantic Unit Hit Contract
Unit hits SHALL carry `result_type="semantic_unit"`, unit reference, form, `category_raw`, authored `category_key`, registry-resolved `category`, kind, content/excerpt, tags/context, source anchor/span/hash, parent path/reference/title/type/status, and applicable ranking/degradation signals. A unit citation SHALL identify both its parent page and anchor. When `explain=true`, unit hits SHALL use the same metric-labelled ranking explanation as page hits.

#### Scenario: Unit hit is independently citable
- **WHEN** a unit is returned from recall
- **THEN** the caller can cite and subsequently read that exact unit through its parent reference and unit anchor/reference

#### Scenario: Superseded parent state is visible
- **WHEN** a matching unit belongs to a superseded page
- **THEN** the unit hit reports the parent status and successor pointer and obeys the existing active-preference policy

### Requirement: Unit Lexical And Optional Vector Retrieval
The system SHALL index semantic units as parent-owned records in the existing rebuildable lexical sidecar and, when embeddings are available, in the existing embedding sidecar. Lexical/category recall SHALL remain available when embeddings are disabled, unavailable, or warming. Optional unit embeddings are deterministic measurement and MUST NOT invoke a reasoning model.

#### Scenario: Embeddings-off category recall works
- **WHEN** embeddings are disabled and recall filters a category
- **THEN** matching units are returned from deterministic metadata/lexical indexes
- **AND** no embedding model is loaded

#### Scenario: Vector failure soft-falls back
- **WHEN** unit-vector retrieval fails after startup
- **THEN** the response marks vector degradation and still returns lexical/category matches

### Requirement: Semantic Units Participate In The Epistemic Graph
The graph sidecar SHALL index compact and rich semantic units as nodes with `derived_from` edges to their parent file. A normalized rich unit SHALL preserve its existing semantic-block node key and SHALL produce exactly one graph node/edge identity. Authored rich-unit relations SHALL retain raw/canonical relation identity, origin, anchor/hash, registry status, and traversal behavior. Compact observations SHALL NOT acquire inferred typed relations.

#### Scenario: Compact unit appears as a graph node
- **WHEN** the graph is rebuilt for a page containing a compact observation
- **THEN** graph context can return the observation node, its category/kind metadata, and its `derived_from` parent edge

#### Scenario: Compact wikilink does not infer semantics
- **WHEN** a compact observation contains an ordinary wikilink but no authored typed unit relation
- **THEN** the system does not invent a typed epistemic relation for that unit

#### Scenario: Rich block is not doubled in graph results
- **WHEN** one rich semantic block is available through both the new semantic-unit surface and legacy semantic-block compatibility output
- **THEN** graph indexing/traversal returns one preserved block identity rather than parallel legacy and unit nodes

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

### Requirement: Exact Unit Read
`read_memory` SHALL accept a unit reference and return the exact current semantic unit plus bounded parent context. A missing, stale, ambiguous, or superseded unit reference SHALL return a structured status rather than silently selecting another unit.

#### Scenario: Read one unit
- **WHEN** `read_memory` receives a current anchored unit reference
- **THEN** it returns that unit, its parent metadata, and bounded surrounding Markdown

#### Scenario: Stale anonymous reference is explicit
- **WHEN** an anonymous unit changed after a reference was issued
- **THEN** reading the old reference reports a stale reference and does not return a nearest text match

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
