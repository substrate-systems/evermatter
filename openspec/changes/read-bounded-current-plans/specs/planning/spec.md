## MODIFIED Requirements

### Requirement: Bounded multi-horizon Planning query

The ordinary Planning query SHALL reuse the structured filter/aggregate grammar and 64 KiB response bound. It SHALL default to 100 rows and cap at 1,000. It SHALL support exact horizon and date-window filters, deterministic sort, bounded pagination, `active`/`archived`/`all` lifecycle selection, saved views, projection, bounded grouping, and optional hierarchy expansion.

#### Scenario: Week and multi-year use one schema
- **WHEN** a collection contains work across week, quarter, year, and multi-year horizons
- **THEN** named views select the authored horizons without copying items into horizon-specific stores

#### Scenario: Hierarchy expansion is bounded
- **WHEN** a query requests hierarchy expansion over more nodes or depth than allowed
- **THEN** it applies deterministic caps and reports truncation instead of returning an unbounded graph

#### Scenario: Aggregates and CSV refuse hierarchy expansion
- **WHEN** an aggregate or CSV query requests hierarchy expansion
- **THEN** the query refuses

#### Scenario: A query names the link fields it left out
- **WHEN** a query returns a link field whose bare titles and memory references it could not check
- **THEN** `unresolved_links` lists that field
- **AND** `unresolved_links` is null when the query could check every link field that it returns

#### Scenario: Source change invalidates continuation
- **WHEN** a direct edit changes an authorized item between paginated Planning requests
- **THEN** a continuation bound to the prior snapshot refuses rather than skipping or duplicating work

#### Scenario: No computed progress rollup appears
- **WHEN** a caller queries an outcome with descendants and Records evidence descriptors
- **THEN** the result may show authored fields and bounded relationships but does not invent completion percentages, capacity, or success judgments

### Requirement: Planning views are provenance-bearing derived output

Ordinary Planning JSON, Markdown, and CSV responses SHALL identify the exact collection, saved-view or query definition, source hashes, generation time, and `derived: true`. Query and inspection SHALL NOT persist a dashboard, summary, export, rollup, or changed horizon, and SHALL NOT promote any derived response to canonical status.

#### Scenario: Roadmap rendering is not another source of truth
- **WHEN** a client renders a quarterly roadmap in Markdown
- **THEN** the response names its canonical snapshot and query and no `_summary.md`, dashboard, or export file is written

#### Scenario: Re-render after direct edit uses current files
- **WHEN** a human changes priority or horizon in an item file
- **THEN** the next fresh rendering reflects the canonical edit and reports a changed source snapshot

## ADDED Requirements

### Requirement: Ordinary Planning horizon views come from the manifest

Newly scaffolded manifests SHALL declare `inbox`, `week`, `month`, `quarter`, `year`, and `multi-year` views over active lifecycle. A compatible hand-authored manifest SHALL expose only views it declares. A missing view SHALL refuse and SHALL NOT be synthesized. Explicit horizon filters SHALL remain available.

#### Scenario: A hand-authored manifest omits a horizon view

- **WHEN** a caller requests a saved view that its manifest does not declare
- **THEN** the view read refuses and an explicit filter for the horizon remains available

### Requirement: Ordinary Planning responses retain their query envelope

An ordinary response SHALL contain exactly `collection_id`, `snapshot`, `rows`, `returned`, `total_matched`, `truncated`, `continuation`, `derived`, `generated_at`, `rendered`, `output_format`, `aggregate`, `query`, `source_versions`, `view`, `hierarchy`, `agent_history`, `unresolved_links`, and `links_without_page`. Absent optional values SHALL be null.

#### Scenario: An ordinary response omits no optional key

- **WHEN** an ordinary query has no continuation or hierarchy
- **THEN** its full envelope contains null in those fields

### Requirement: Ordinary Planning responses retain row and query custody

Rows SHALL contain `collection_id`, `plan_id`, `item_version`, `body`, and projected schema fields. The complete authorised Markdown `body` may be omitted only by explicit column projection. The `query` SHALL contain the normalized effective filter, projection, sort, date, lifecycle and hierarchy definition. Each `source_versions` entry SHALL be exactly `{path, hash}`. The `generated_at` SHALL be an ISO-8601 UTC datetime and `derived` SHALL be true.

#### Scenario: A projected ordinary row keeps its version

- **WHEN** a caller projects only a title from an ordinary Planning query
- **THEN** the row still holds the plan ID and current version

### Requirement: Ordinary Planning view and history metadata keep their shape

The `view` SHALL be null or exactly `{name, definition, identity}`. The `agent_history` SHALL be null or exactly `{status, complete, truncated, events}` and contain at most 50 content-free events.

#### Scenario: An ordinary saved view includes its definition and identity

- **WHEN** a caller queries a saved view
- **THEN** the result returns exactly its name, definition and identity in the view metadata

### Requirement: Planning hierarchy expands an ordinary page within its bounds

The `hierarchy_mode` SHALL be `none`, `ancestors`, or `descendants`. Depth SHALL default to 3 and cap at 8. Nodes SHALL default to 100 and cap at 500. Expansion SHALL start from the normal page and preserve its totals. Aggregates and CSV SHALL refuse hierarchy expansion.

#### Scenario: Hierarchy expansion preserves the base page

- **WHEN** a caller expands a parent or child hierarchy from a paged result
- **THEN** the expansion preserves the page totals

### Requirement: Planning hierarchy keeps its ordinary response shape

Hierarchy SHALL be null for `none` or exactly `{mode, roots, nodes, edges, max_depth, max_nodes, truncated}`. The `roots` SHALL be ordered page plan IDs, `nodes` the deterministic authorised expanded rows, and each edge exactly `{parent, child}`.

#### Scenario: An expanded hierarchy identifies the page roots

- **WHEN** a caller requests descendant expansion
- **THEN** hierarchy identifies the ordered roots and uses parent and child plan IDs in each edge

### Requirement: Planning reads one bounded page within an admitted scope

The Planning query SHALL accept one collection and either an inclusive absolute date window over an admitted date field or a stable `plan_id`. A window SHALL default and cap its page at 100. An identity lookup SHALL admit the named row under current policy and return at most one item. The response SHALL omit collection-wide totals and cursors. A window over a store collection SHALL seek a ready index when one proves the interval and every row has the same release.

#### Scenario: An authorised date window returns the current plan

- **WHEN** a caller supplies a date window for an authorised Planning collection with a ready index that proves the bounded interval
- **THEN** the query reads one bounded page with no collection-wide scan

#### Scenario: A timed item on the window's last day is in the window

- **WHEN** the window's field holds a date and time, and an item falls late on the window's last day in its own offset
- **THEN** the page holds that item, and a field that holds neither a date nor a date and time is refused

### Requirement: A current read that no seek serves uses the ordinary query

When no ready index proves a window, when release varies by row, or when the collection keeps its items in files, the current read SHALL answer the same scope through the ordinary bounded Planning query, with the same page shape and the authorised bodies from the same snapshot. Where that query refuses, the current read SHALL return its refusal, which names what to change.

#### Scenario: A collection without a matching index answers

- **WHEN** a stored Planning collection has no index on lifecycle, then the date field
- **THEN** the current read answers the window through the ordinary query, and archived items do not count against it

#### Scenario: A file collection answers

- **WHEN** a Planning collection keeps its items in Markdown files
- **THEN** the current read answers a window and a `plan_id` with each item's authored body

#### Scenario: A large collection without an index is refused with the remedy

- **WHEN** the ordinary query refuses a window of a stored collection because the window's rows need more visits than one read allows
- **THEN** the refusal names an index on lifecycle, then the date field, and one release for every item

### Requirement: Planning returns the current version and authorised detail

Each returned item SHALL carry its stable identity, current `item_version`, admitted fields and authorised body from the same read snapshot. The canonical version SHALL appear only when the field plan allows it, with the row `id` that an edit takes. A stable identity lookup SHALL include its current lifecycle.

#### Scenario: A moved item keeps its read identity

- **WHEN** a client reuses the collection ref and plan ID it read before the item moved
- **THEN** the query returns that item with its current date, lifecycle and version

### Requirement: Planning reports the outcome of a bounded read

Within 64 KiB, a response SHALL include a `user_summary`, the admitted collection and window or plan ID, current row versions, ISO-8601 UTC generation time and `derived: true`. The summary SHALL state whether the read completed. The state SHALL be `items`, `none` or `partial`. Truncation or omitted authorised detail SHALL be partial. A read that cannot complete SHALL refuse with a code and the change that would let it succeed. Withheld and absent scopes or fields SHALL have the same result.

#### Scenario: Date-window row admission varies across the collection

- **WHEN** release varies across the rows of a date window
- **THEN** the read answers through the ordinary query with only the items the caller may read

#### Scenario: Identity admission can vary from row to row

- **WHEN** a caller queries a known plan ID in a collection with varying row policy
- **THEN** the query checks the named row alone and makes a withheld row indistinguishable from an absent row

#### Scenario: A restricted reader sees a released-field version

- **WHEN** a caller may read the date but may not read the canonical version
- **THEN** a returned version represents only the released item fields

#### Scenario: A bounded response distinguishes no items from an incomplete read

- **WHEN** the scope has no current item, the page is truncated or the read cannot complete
- **THEN** the response reports `none`, `partial` or a refusal, and never treats an incomplete read as absence

#### Scenario: Protected fields cannot be tested through a query

- **WHEN** a caller selects a date field it cannot read
- **THEN** the refusal is the same as for a missing field, and lists only the readable fields

### Requirement: A qualified client reads the current plan before its first answer

A client that claims this behaviour SHALL use one bounded Planning row read before the first substantive answer when the current request depends on a dated plan or a held item. The client SHALL use the current user's local date and timezone from trusted client context or an explicit date. It SHALL retain the result's scope and uncertainty. A date-only item SHALL give no exact time. An unrelated date mention SHALL trigger no Planning row read.

#### Scenario: A fresh reply uses current plan detail

- **WHEN** a new conversation asks about a dated plan and older prose conflicts with the current item
- **THEN** the first substantive reply uses the current authorised item and preserves its order and uncertainty

#### Scenario: A client lacks an input for the request

- **WHEN** a client cannot establish the date or collection needed to answer a Planning request
- **THEN** it discloses the gap without asserting that the person's schedule is empty

#### Scenario: An unrelated remark mentions a date

- **WHEN** a conversation includes a date without a request that depends on the person's plans
- **THEN** the client makes no Planning row read
