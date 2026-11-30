# planning

## ADDED Requirements

### Requirement: Planning items may link to their results

A Planning item MAY declare `results`: at most 16 link values naming the record, plan item or page where its outcome lives. A collection SHALL accept `results` only after declaring it in `item_schema.fields`, as `motivation` requires. Each value SHALL be canonicalised and resolved as a collection `link` value is, and an unresolved value SHALL commit with a warning. `results` SHALL NOT satisfy `parent` or `area` or feed hierarchy edges.

#### Scenario: A completed outcome links to its record

- **WHEN** an update completes a work item and sets `results` to a record's canonical ref
- **THEN** the item commits with the ref, and the record's citations list the item

#### Scenario: More than sixteen results is refused

- **WHEN** an add or update supplies 17 `results`
- **THEN** validation refuses before canonical publication, naming the limit

### Requirement: Completion without a linked result is advised, not refused

An update that moves an item to a status whose registry `class` is `done` and leaves `results` empty SHALL commit and report `no_result_linked`. The status class SHALL be read from the `planning-values` registry, never from a status key.

#### Scenario: Completion without a result

- **WHEN** an update completes an item whose `results` is empty
- **THEN** the update commits and its reply reports `no_result_linked`

### Requirement: A cited page may list plan items as derived pointers

A page MAY list the Planning items whose canonical `motivation` or `results` values name it, read through the `page-citations` seam under the reader's visibility. Such a listing SHALL NOT be a graph edge, a recall hit or a stored relation, and plan items SHALL stay outside semantic recall and the relation graph.

#### Scenario: A cited page lists the plan item

- **WHEN** a Planning item's `motivation` names a page the reader may see, and the reader may see the item
- **THEN** reading that page lists the item among its citations, and the item is still not a recall hit and creates no graph edge

## MODIFIED Requirements

### Requirement: Bounded multi-horizon Planning query
Planning query SHALL reuse the structured filter/aggregate grammar and 64 KiB response bound and SHALL default to 100 rows and cap at 1,000. It SHALL support exact horizon and date-window filters, deterministic sort, bounded pagination, `active`/`archived`/`all` lifecycle selection, saved views, projection, bounded grouping, and optional hierarchy expansion. Newly scaffolded manifests SHALL declare `inbox`, `week`, `month`, `quarter`, `year`, and `multi-year` views over active lifecycle. A compatible hand-authored manifest SHALL expose only views it declares; missing views refuse and are never synthesized, while explicit horizon filters remain available.

`hierarchy_mode` SHALL be `none`, `ancestors`, or `descendants`; depth SHALL default to 3 and cap at 8; hierarchy nodes SHALL default to 100 and cap at 500. Expansion SHALL start from the normal page, leave page totals unchanged, and return either null for `none` or exactly `{mode, roots, nodes, edges, max_depth, max_nodes, truncated}`. `roots` is the ordered page plan IDs, `nodes` is the deterministic authorized expanded row list, and each edge is exactly `{parent, child}`. Aggregates and CSV SHALL refuse hierarchy expansion.

Every query response SHALL contain exactly `collection_id`, `snapshot`, `rows`, `returned`, `total_matched`, `truncated`, `continuation`, `derived`, `generated_at`, `rendered`, `output_format`, `aggregate`, `query`, `source_versions`, `view`, `hierarchy`, `agent_history`, `unresolved_links`, and `links_without_page`. Rows SHALL contain `collection_id`, `plan_id`, `item_version`, `body`, and projected schema fields; `body` is the complete authorized Markdown body and may be omitted only by explicit column projection. `query` SHALL contain the normalized effective filter/projection/sort/date/lifecycle/hierarchy definition; `source_versions` entries SHALL be exact `{path, hash}` mappings; `view` SHALL be null or exact `{name, definition, identity}`; `agent_history` SHALL be null or exact `{status, complete, truncated, events}` capped at 50 content-free events; `generated_at` SHALL be an ISO-8601 UTC datetime; `derived` SHALL be true; absent optional payloads SHALL be null, not omitted.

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

#### Scenario: A query lists the saved link values it shows as text
- **WHEN** a reader that nothing could be withheld from queries items whose link field holds a value that names no page
- **THEN** `links_without_page` lists that value, with its count and a note an agent can repeat
- **AND** `links_without_page` is null when every returned link value names a page

#### Scenario: Source change invalidates continuation
- **WHEN** a direct edit changes an authorized item between paginated Planning requests
- **THEN** a continuation bound to the prior snapshot refuses rather than skipping or duplicating work

#### Scenario: No computed progress rollup appears
- **WHEN** a caller queries an outcome with descendants and Records evidence descriptors
- **THEN** the result may show authored fields and bounded relationships but does not invent completion percentages, capacity, or success judgments
