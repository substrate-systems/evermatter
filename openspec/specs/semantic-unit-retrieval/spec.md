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

#### Scenario: The counted pool has no matches in the scope
- **WHEN** the vault has categories beyond the pool and none of its most used categories is used in the requested scope
- **THEN** the first line says that none of the most used categories in the vault is used in this scope
- **AND** it says how many categories lie beyond the pool and to name them in `categories` to count them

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

### Requirement: Category Search Is Exact Unless Widened
A category search SHALL stay exact, as "Exact Category And Kind Filtering" states, unless the request sets `widen_categories`. A request without `widen_categories`, or with `widen_categories: false`, SHALL get the reply it got before category ties existed, and `false` SHALL NOT enter the request digest.

#### Scenario: A tie does not change an exact search
- **WHEN** `aim` is tied as related to `goal` and a search asks `categories=["goal"]` without `widen_categories`, finding five `goal` units
- **THEN** no `aim` unit is returned and the reply is byte for byte the reply without the tie

#### Scenario: Widen set to false is an exact search
- **WHEN** an exact category search is sent with `widen_categories: false`
- **THEN** its reply and its continuation are byte for byte those of the same search without the option

### Requirement: A Widened Category Search Runs Once Over The Expanded Categories
`search_memory` SHALL accept `widen_categories: true` in `options`. With it, the categories of `options.categories` SHALL be expanded through the accepted category ties before the search plan is built, and the search SHALL run once over the expanded set. `widen_categories` without `options.categories` SHALL be refused with `INVALID_ARGUMENT`, naming both fixes. A `unit.category` clause in `filters` SHALL NOT be expanded.

#### Scenario: One search covers the expanded set
- **WHEN** `menu_direction` is a kind of `direction` and a search asks `categories=["direction"]` with `widen_categories`
- **THEN** units in `direction` and `menu_direction` are eligible, and the plan runs one candidate read

#### Scenario: Widening needs the categories option
- **WHEN** a search sets `widen_categories` and gives categories only as `{"unit.category":{"$eq":"goal"}}` in `filters`
- **THEN** it is refused with `INVALID_ARGUMENT` naming `options.categories`, and no search runs

### Requirement: A Tie Adds Categories By Its Direction And Reach
A `directed` and `transitive` tie SHALL add every category that reaches an asked category by following such ties from narrower to broader, to any depth, and SHALL NOT add a broader category. A `symmetric` and `one_step` tie SHALL add each category that one such tie joins to an asked category. A category added through a tie SHALL NOT bring further categories through a tie of another tie kind.

#### Scenario: A narrower kind is added to any depth
- **WHEN** `menu_direction` is a kind of `direction`, `seasonal_menu` is a kind of `menu_direction`, and a widened search asks for `direction`
- **THEN** units in `direction`, `menu_direction` and `seasonal_menu` are eligible

#### Scenario: A broader kind is not added
- **WHEN** the same ties hold and a widened search asks for `menu_direction`
- **THEN** `seasonal_menu` units are eligible and `direction` units are not

#### Scenario: Related is one step
- **WHEN** `goal` is related to `vision`, `vision` is related to `mission`, and `bakery_vision` is a kind of `vision`
- **THEN** a widened search for `goal` adds `vision` and neither `mission` nor `bakery_vision`

### Requirement: The Widened Set Is Bounded And Safe Against Cycles
Tie endpoints SHALL resolve through the category aliases. The walk over ties SHALL end on a cycle. The expanded set SHALL keep every asked category, however many are asked, and SHALL add tied categories by depth and key only while it holds fewer than 64 categories. Only added categories SHALL be cut, and a cut SHALL be said in the reply.

#### Scenario: A cycle ends the walk
- **WHEN** `a` is a kind of `b` and `b` is a kind of `a`
- **THEN** a widened search for `a` adds `b` once and terminates

#### Scenario: A large expansion is cut and said
- **WHEN** 80 categories are kinds of `goal` and a widened search asks for `goal`
- **THEN** the search runs over 64 categories and its first line says that some tied categories were left out

#### Scenario: Asked categories are never cut
- **WHEN** a widened search asks for 70 categories that have ties
- **THEN** it runs over the 70 asked categories, adds none, and its first line says that the tied categories were left out

### Requirement: Widened Results Rank Exact Hits Before Related Hits
In a widened search, a unit SHALL be in the exact tier when any of its categories is an asked category, and in the related tier otherwise. The final order SHALL be the exact tier, then the related tier, each in the order the request would have without widening. A related hit SHALL NOT take a page slot while an exact hit remains.

#### Scenario: Related hits never push exact hits off a page
- **WHEN** a widened search for `goal` has 3 exact and 200 related matches and `limit` is 2
- **THEN** the first page holds two exact hits, and the second page holds the third exact hit before any related hit

#### Scenario: Each tier keeps the order of its own exact search
- **WHEN** a widened search in keyword mode has the text `oven` and matches in both tiers
- **THEN** exact hits appear in the order of the exact search for the asked categories, then related hits in the order of the exact search for the added categories

### Requirement: A Related Hit Says Why It Was Added
Each related hit SHALL carry `related_reason`: the label of the tie kind that added its category, followed by the asked category it was added for. An exact hit SHALL carry no `related_reason`.

#### Scenario: A kind-of hit names the asked category
- **WHEN** a widened search for `direction` returns a `menu_direction` unit
- **THEN** that hit carries `related_reason` "a kind of direction"

#### Scenario: A related hit names the asked category
- **WHEN** a widened search for `goal` returns a `vision` unit through a `related` tie
- **THEN** that hit carries `related_reason` "related to goal"

### Requirement: A Widened Search Keeps The Complete List
Where the complete list of a unit filter search runs, a widened search SHALL keep it: `total` SHALL count both tiers, pages SHALL continue past 100 through `more`, and a changed list SHALL be said as for an exact search. The tier SHALL be part of the widened order, so a unit that moves between tiers changes the list.

#### Scenario: A widened list pages past 100
- **WHEN** a widened search finds 40 exact and 130 related matches with `limit` 100
- **THEN** the first page carries `total` 170 and a continuation, and the next page shows matches 101 to 170

#### Scenario: A tie saved between pages is said
- **WHEN** a tie is saved between the first and second page of a widened search and adds matches
- **THEN** the second page carries `list_changed` and says that matches may repeat or be missing

### Requirement: A Widened List Is Read Within A Bound
A widened search SHALL count and seek its two tiers in the store where the stored rows decide them. Where they do not, as when a matching page holds a statement written as a heading, it SHALL first count its candidates, after the page filters that the store can apply, and SHALL stop that count at 1,001. With 1,000 candidates or fewer it SHALL read the list whole and keep the complete list.

#### Scenario: A short list with a heading statement stays widened
- **WHEN** a widened search has 26 candidates and one of their pages holds a statement written as a heading
- **THEN** both tiers are served with their counts

#### Scenario: A page filter narrows the list before the bound
- **WHEN** a widened search names a project, the vault has more than 1,000 candidates and the project has 20
- **THEN** both tiers of the project's statements are served

### Requirement: A Widened List Past The Bound Is Served Exactly
A widened search whose candidates pass the bound SHALL run once as an exact search. Its first line SHALL say that related categories were not added, name the bound and say what narrows the search. Its `more` value SHALL continue that exact list, and each later page SHALL say the same.

#### Scenario: A long list that the store cannot seek
- **WHEN** a widened search has more than 1,000 candidates and one of their pages holds a statement written as a heading
- **THEN** it returns the exact hits, and its first line says that the search would have to check more than 1,000 matches and how to narrow it
- **AND** its `more` value with the same arguments returns the next exact hits

### Requirement: A Widened Reply Counts Each Tier
A widened reply SHALL add `tiers` with the `exact` and `related` counts, whose sum is `total`, and its first line SHALL state both counts.

#### Scenario: The first line counts both tiers
- **WHEN** a widened search with `limit` 15 finds 12 exact and 5 related matches
- **THEN** the reply carries `total` 17, `tiers` `{"exact": 12, "related": 5}` and a continuation, and its first line says "Found 15 of 17 matches: 12 exact, 5 related."

### Requirement: A More Value Continues Only Its Own Kind Of Search
A widened `more` value SHALL carry the tier of the last unit shown, and an exact `more` value SHALL keep its bytes. The request digest SHALL include `widen_categories` only when it is true, so a `more` value SHALL NOT continue a search that differs in it.

#### Scenario: An exact more value does not continue a widened search
- **WHEN** a widened search is sent with the `more` value of the same search without `widen_categories`
- **THEN** it is refused with `INVALID_CONTINUATION`, naming the arguments to keep the same

#### Scenario: An exact more value is unchanged
- **WHEN** an exact category search returns a continuation
- **THEN** the continuation is byte for byte the one the same search returned before this change

### Requirement: A Widened Request Is Served Exactly Where Widening Cannot Run
For a restricted caller, the projected path, a query in any mode but keyword or its next page, a page search, a relation, person or dimension check, or a grouping, a widened request SHALL run once as an exact search, decided before it runs. Its first line SHALL say in one clause that related categories were not added and why. A restricted caller SHALL NOT be served a tie.

#### Scenario: A relation check keeps the search exact
- **WHEN** a widened search for `goal` also checks the relation `supports`
- **THEN** it returns exact `goal` hits with no `related_reason`, and its first line says related categories were not added because of the relation check

#### Scenario: A search ranked by its text stays exact
- **WHEN** a widened search for `goal` has the text `oven` in hybrid mode
- **THEN** it runs one exact search, returns exact `goal` hits with no `related_reason`, and its first line says related categories were not added because a search ranked by its text has no complete list, and to set mode to keyword to add them

### Requirement: A Tie Comes First Among Near Categories
Where near categories are served, which is only on an exact search, a category that an accepted tie would add to an asked category SHALL be a near category before any spelling or use entry, and a proposed tie SHALL add none, with `why` the tie kind's label and the asked category, and the first line SHALL then say to search again with `widen_categories`.

#### Scenario: A related word is named first
- **WHEN** `aim` is related to `goal`, a vault has 12 `aim` and 3 `shop_goal` statements and no `goal` statement, and an exact search asks for `goal`
- **THEN** `near_categories` holds `aim`, why "related to goal", before `shop_goal`, and the first line says to search again with `widen_categories`

### Requirement: A Widened Search Names No Near Categories
A widened search SHALL return no `near_categories`, whatever its total, because its ties already add the tied categories; near categories SHALL be served only on an exact search.

#### Scenario: A short widened search names none
- **WHEN** a widened search for `goal` returns 1 match
- **THEN** the reply carries no `near_categories` and its first line names no nearby category

### Requirement: A Category List Is Never Widened
A request that names `options.categories` and sets both `widen_categories` and `list_categories` SHALL be refused with INVALID_ARGUMENT before any search runs (without `options.categories`, the refusal that `widen_categories` needs categories comes first), and the refusal SHALL name both fixes: leave out `widen_categories`, or leave out `list_categories` to search the tied categories too.

#### Scenario: Both options are refused
- **WHEN** a request names `goal` in `options.categories` and sets `widen_categories` true and `list_categories` true
- **THEN** it is refused with INVALID_ARGUMENT naming both fixes, and no search runs

### Requirement: An Exact Unit Filter Search Lists Every Match

An owner's `search_memory` search whose hits are units through a complete exact category, kind or unit filter plan, with an empty query or in keyword mode, SHALL give a complete list: the reply SHALL carry `total` and `total_exact`, and, while more matches follow, `continuation` and `next_action`. A page SHALL hold at most 100 hits. While the list stays unchanged, every match SHALL appear on exactly one page of the walk, including matches past 100.

#### Scenario: A cut first page says how many match in all

- **WHEN** 172 units match an exact category filter with an empty query and `limit=25`
- **THEN** the reply holds the 25 newest units, the same as the search without a complete list
- **AND** `total` is 172, `continuation` is present, and `next_action` names `more`

#### Scenario: Every match is fetched past 100

- **WHEN** 230 units match and the agent follows each reply's `continuation` with `limit=100` while the list stays unchanged
- **THEN** it receives 100, 100 and 30 units, each once, in the search's order
- **AND** each continued page carries `offset`, the number of matches before it
- **AND** the last page has no `continuation` and `total_exact` true

#### Scenario: An unchecked count says so

- **WHEN** the first page's read stopped before the end of the list
- **THEN** `total` is the catalogue's count of candidates, never fewer than the matches, and `total_exact` is false
- **AND** `total_exact` is true once a page has checked every remaining candidate and the memory did not change during the walk

### Requirement: A Unit List's First Line Is An Outcome

The `user_summary` of a complete list SHALL be a sentence the agent can repeat to the user: "Found N matches." when the page holds them all, "Found S of T matches." on a cut first page, and "Showing matches A to B of T." on a continued page, where T reads "up to T" while `total_exact` is false. The call for the next page SHALL be in `next_action`, not in `user_summary`: a move with state `more_results` and tool `search_memory`, shaped like every other move.

#### Scenario: The count is in the first line and the call is not

- **WHEN** a cut first page of 172 unchecked candidates is returned with `limit=25`
- **THEN** `user_summary` is "Found 25 of up to 172 matches."
- **AND** only `next_action` mentions `more`: its `state` is `more_results`, its `tool` is `search_memory` and its `say` names the continuation

### Requirement: Ranked And Restricted Unit Searches Get No Count

A hybrid or vector search, a restricted caller, a governed projected search, the `find` tool, and a search with a relation, person or dimension check or a dimension grouping on its hits SHALL get no `total` or `total_exact` and no unit list `continuation`. An owner's hybrid or vector `search_memory` search with none of those checks SHALL page as a ranked search, as the change `page-through-search-results` specifies; the others keep their reply.

#### Scenario: A ranked search gives no count

- **WHEN** an owner searches an exact category filter with a query in hybrid or vector mode, and the page is full
- **THEN** the reply carries no `total` or `total_exact`
- **AND** it says "more may match" and carries a ranked page's `continuation`, whose next page repeats no hit of the first

#### Scenario: A guest gets no count

- **WHEN** a caller that may be withheld pages runs an exact category search
- **THEN** the reply carries no `total` or `continuation`

### Requirement: A Unit List Continues Only Its Own Search

A `more` value SHALL continue only the search that returned it. A value from a search with other query, filters, categories, kinds, scope, mode or limit SHALL be refused with `INVALID_CONTINUATION`, and its remediation SHALL say to send the same arguments as the first call. A value that `search_memory` did not return, including a malformed, deeply nested or oversized one, SHALL be refused with `INVALID_CONTINUATION` saying so, and SHALL NOT raise any other error.

#### Scenario: A value from another search is refused

- **WHEN** a `continuation` of a `goal` search is sent with a `rule` filter
- **THEN** the search is refused with `INVALID_CONTINUATION`, saying to send the same arguments as the first call

#### Scenario: A crafted value is refused cleanly

- **WHEN** `more` holds a value whose payload is deeply nested JSON or decodes past its bound
- **THEN** the search is refused with `INVALID_CONTINUATION` saying the value is not one `search_memory` returned

### Requirement: A Continued Unit List Says When The Memory Changed

A continued page SHALL start after the saved order key of the last unit shown. When the memory changed since the first page of the walk, the reply SHALL carry `list_changed: true` and `user_summary` SHALL say that matches may repeat or be missing. The `next_action` SHALL say that searching again without `more` gives the whole list. This instruction belongs in the `more_results` move while a `continuation` follows, and otherwise in a move with state `list_changed`.

#### Scenario: A save between pages can move a match past the saved key

- **WHEN** a save moves a match across the saved order key and the agent sends the first page's `continuation`
- **THEN** the next page starts after the saved key
- **AND** the reply carries `list_changed: true` and says that matches may repeat or be missing
- **AND** a last page with no `continuation` carries the move `list_changed`, which says to search again without `more` to get the whole list

### Requirement: A Statement Without A Vector Takes The Rank Of Its Words
A filter is exact when the index names every statement that it admits, as for a category or a kind. In a statement search with an exact filter, each statement without a current vector that matches by any word SHALL take its word rank for the vector lane too. Hybrid mode SHALL add that rank's contribution to the fused score. Vector mode SHALL merge the two orders by place, the better word match first on the same place. The other statements SHALL keep their vector ranks.

#### Scenario: One missing vector leaves the search by meaning on
- **WHEN** a category holds two statements with vectors and one without, and the query shares a word only with the last one
- **THEN** hybrid and vector mode return the one without a vector first, then the other two in the order of their vectors
- **AND** no lane is reported as failed

#### Scenario: Statements with both ranks do not push out the answer
- **WHEN** many statements with vectors share at most a common word with the query, and the one that holds its other words has no vector yet
- **THEN** that statement comes first, the best statement with a vector follows, and the result fills the limit

#### Scenario: A new statement that shares only the topic stays in the results
- **WHEN** a category on one topic holds more statements than the limit, and the query names the topic and one word that no statement holds
- **THEN** hybrid and vector mode return the short new statement on that topic, which has no vector yet

#### Scenario: A common word does not push the answer out
- **WHEN** one statement without a vector shares only "the" with the query, and another statement answers in other words
- **THEN** the one without a vector may come first, and hybrid and vector mode still return the answer in the first two places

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
