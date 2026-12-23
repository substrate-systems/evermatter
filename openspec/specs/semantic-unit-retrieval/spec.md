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
Index updates SHALL replace all derived unit records owned by the affected parent in one transaction per sidecar. Every record SHALL carry one shared parent generation/source hash/parser version, and query-time consumers MUST reject records that do not match the current on-disk parent or joined generation. Edits MUST remove stale unit/category/text rows, moves MUST preserve parent-aware identity only when backed by stable parent identity, and deletes/trash MUST remove all unit lexical, vector, and graph records.

#### Scenario: Category edit removes old filter hit
- **WHEN** a unit category changes from `config` to `rule`
- **THEN** post-update recall no longer returns it for `config` and returns it for `rule`

#### Scenario: Delete removes every derived unit row
- **WHEN** a parent page is deleted or trashed through a writer or watcher event
- **THEN** none of its units remain in lexical, vector, graph, category-only, or context results

#### Scenario: Sidecar generations cannot be mixed
- **WHEN** one sidecar update fails after another commits the new parent generation
- **THEN** recall excludes old-generation records, reports degradation/index drift, and never combines stale and current unit state

### Requirement: Exact Unit Read
`read_memory` SHALL accept a unit reference and return the exact current semantic unit plus bounded parent context. A missing, stale, ambiguous, or superseded unit reference SHALL return a structured status rather than silently selecting another unit.

#### Scenario: Read one unit
- **WHEN** `read_memory` receives a current anchored unit reference
- **THEN** it returns that unit, its parent metadata, and bounded surrounding Markdown

#### Scenario: Stale anonymous reference is explicit
- **WHEN** an anonymous unit changed after a reference was issued
- **THEN** reading the old reference reports a stale reference and does not return a nearest text match

### Requirement: A Short Category Search Names Near Categories
When an exact search through `options.categories`, where the complete list runs, has a `total` below three, its reply SHALL add `near_categories`: at most five entries, each with `category`, `count` and `why`, and its first line SHALL name them with their counts. A search with a `total` of three or more SHALL carry no `near_categories`, and its reply SHALL be unchanged. A restricted caller SHALL get no `near_categories`.

#### Scenario: A search with enough matches is unchanged
- **WHEN** an exact category search finds four matches
- **THEN** its reply carries no `near_categories` and is byte for byte the reply before this change

#### Scenario: A restricted caller gets no counts
- **WHEN** a restricted caller's category search finds no match
- **THEN** its reply carries no `near_categories`

### Requirement: Near Category Counts Fall Within The Request
A near category's `count` SHALL be the store count of the units the same request, with its filters, scope and caller, would match for that category, one per candidate. Where the store cannot count the request exactly, as with query text, `count` SHALL be null and the first line SHALL say so. A zero count SHALL be left out. An asked category SHALL NOT be a near category.

#### Scenario: A project-scoped search promises only its own lines
- **WHEN** `aim` has 12 statements in the vault, 2 of them in project `shop`, and a search for `goal` scoped to `shop` finds nothing
- **THEN** `near_categories` names `aim` with count 2

#### Scenario: A search with query text gets names without counts
- **WHEN** a search for `goal` with the query text `statement` finds nothing
- **THEN** `near_categories` names the candidates with `count` null, and the first line says they were not counted

### Requirement: Near Categories Come From The Categories Statements Carry
Candidates SHALL be categories that current statements carry, registered or not, read from the store's units within the caller's released parents and without the graph. A heading SHALL NOT count as a category unless the registry registers it.

#### Scenario: A heading label no search can name is not a candidate
- **WHEN** a page holds a dated log heading whose label the category parser refuses
- **THEN** that label is never a near category and never in `categories_in_use`, and the search does not fail

#### Scenario: A scaffold heading is not a candidate
- **WHEN** every note keeps its statements under `## Observations`, an index page has `## Counts`, and a search for `goal` finds nothing
- **THEN** neither `observations` nor `counts` is a near category or in `categories_in_use`

#### Scenario: A first search after a start names near categories
- **WHEN** a fresh process's first search for `goal` finds nothing in a vault whose graph is not built
- **THEN** its reply names the near categories with their counts

#### Scenario: A registered word nobody uses is not suggested
- **WHEN** the vault registers `ambition` but no current statement carries it, and a search for `goal` finds nothing
- **THEN** `near_categories` does not name `ambition`

### Requirement: Near Categories Follow Fixed Rules
A candidate SHALL be near by close spelling, with `why` "spelled like" and the asked category, or else by use, with `why` "often used". Close spelling SHALL mean a shared whole underscore-separated part of at least three characters, or an edit distance in code points of at most 1 when the shorter key has at most five characters and at most 2 otherwise. Entries SHALL sort by source, count descending, then key. No model SHALL be used.

#### Scenario: Spelling comes before use
- **WHEN** a vault has 12 `aim` statements, 3 `shop_goal` statements and no `goal` statement, and an exact search asks for `goal`
- **THEN** `near_categories` holds `shop_goal`, count 3, why "spelled like goal", then `aim`, count 12, why "often used"

#### Scenario: The same request gives the same entries
- **WHEN** the same short search runs twice with no write between, on a warm and on a cold process, and both finish within the request's time budget
- **THEN** both replies carry the same `near_categories`, byte for byte

### Requirement: Near Categories Stay Within The Request's Time
Near categories SHALL be counted on a clock of at most 1.5 seconds, ending the delivery reserve before the request's deadline, bound where no budget is. When it runs out, counted entries SHALL keep their counts, the rest SHALL carry `count` null, and diagnostics SHALL say they were skipped for time. The list of categories in use MAY be cached per store revision, and a cache SHALL NOT change the entries.

#### Scenario: A clock that runs out before any count leaves the field out
- **WHEN** less than the delivery reserve and a stage reserve is left when the counts would start
- **THEN** the reply carries the search results without `near_categories`, and its diagnostics say they were skipped for time

#### Scenario: A clock that runs out part way keeps what it counted
- **WHEN** the clock runs out after the first candidate is counted
- **THEN** that entry keeps its count, the others carry `count` null, and the first line says they were not counted

### Requirement: An Agent Can List The Categories In Use
`search_memory` SHALL accept `list_categories: true` in `options` and count the 64 most used categories in use, or the named ones, within the request, as near categories are counted. `categories_in_use` SHALL list each counted category by count then key, without zero counts, with `categories_beyond_pool` and `categories_not_counted`, null when unknown. Query text, `more` or over 64 named categories SHALL be refused with `INVALID_ARGUMENT`.

#### Scenario: The list stays within the project
- **WHEN** an owner asks `list_categories` scoped to project `shop` with no other filter, where 9 `goal` and 2 `aim` statements sit
- **THEN** the count runs through the complete list, and `categories_in_use` holds `goal` 9 then `aim` 2, and no category used only outside `shop`

#### Scenario: The list says what it did not count
- **WHEN** an owner asks `list_categories` in a vault with more categories in use than the 64 it counts
- **THEN** `categories_beyond_pool` holds how many it did not count, and the first line says to name them in `categories` to count them

#### Scenario: Text has no true count
- **WHEN** a request sets `list_categories` and the query text `oven`
- **THEN** it is refused with `INVALID_ARGUMENT`, naming the query text to leave out

#### Scenario: The list does not page
- **WHEN** a request sets `list_categories` and a `more` value
- **THEN** it is refused with `INVALID_ARGUMENT`, saying that the list has no further page and to name less used categories in `categories` instead

### Requirement: The Category List Follows The Complete List's Rules
The list of categories in use SHALL be served only where the complete list runs; elsewhere the reply SHALL carry no counts and its first line SHALL say why. It SHALL keep to the clock of near categories, and the same request with no write between SHALL give the same bytes.

#### Scenario: A restricted caller gets no counts
- **WHEN** a restricted caller sets `list_categories`
- **THEN** the reply carries no `categories_in_use`, and its first line says that the list is not available to this caller

#### Scenario: The time runs out before the counts finish
- **WHEN** the clock runs out after the first candidate of three is counted
- **THEN** `categories_in_use` holds that candidate, `categories_not_counted` holds 2, the first line says 2 more were not counted, and the diagnostics say the count was skipped for time
