## MODIFIED Requirements

### Requirement: Filtered and sorted Records queries are bounded by the page

Store Records queries with filters, sorts or aggregates SHALL decide over released rows within the Records profile. Their unaffected replies SHALL match legacy evaluation. Byte-budgeted MCP replies SHALL match governed selection, order and totals before legacy response shaping. When selection can change the answer, the query SHALL use the whole read under the same deadline.

#### Scenario: Selection reads only the necessary values

- **WHEN** a store query uses the selection path
- **THEN** it reads only values needed for selection, date bounds and aggregates
- **AND** it hydrates only returned rows and leading rows used to infer default columns
- **AND** a byte-budgeted reply can hydrate one additional row to decide where to stop

#### Scenario: A filter on a small collection does not time out
- **WHEN** a caller filters a 154-row store collection by `startswith` on a string field while background passes run
- **THEN** the matching rows return within the interactive profile, with no `QUERY_TIMEOUT`

#### Scenario: A filter on a 5,000-row collection
- **WHEN** a caller filters a 5,000-row store collection with a limit of 10
- **THEN** the page returns at p95 within 300 ms, and its continued row sequence equals the governed selection before response shaping

### Requirement: The default query_records reply carries one copy of its rows

A `query_records` reply SHALL include governed rows and metadata and omit `rendered` unless the caller requests a supported `options.output_format`. Flat structured MCP row replies use the projection and page bounds below. Typed queries, saved views, aggregates, derived dataset adapters, explicit exports and direct `record_memory` replies SHALL retain their current contracts.

#### Scenario: A default query returns structured rows
- **WHEN** `query_records` reads a collection without `options.output_format`
- **THEN** the reply contains the governed row page or fragment with identifiers, provenance and continuation as specified below
- **AND** it omits `rendered`

#### Scenario: An export specifies a format
- **WHEN** the caller requests JSON, Markdown or CSV with `options.output_format` on a query supporting that format
- **THEN** the reply includes the requested rendering and the governed structured result

## ADDED Requirements

### Requirement: Flat query_records replies fit a byte budget

Flat structured MCP `query_records` row replies SHALL fit within 32 KiB of UTF-8 when serialized as an MCP tool result. The limit includes both representations, response metadata and continuation. The reply uses a query fingerprint in place of the raw query echo. Explicit exports, saved views, aggregates, derived dataset adapters and typed queries SHALL retain their existing contracts.

#### Scenario: Ordinary browse of a collection with long-text columns

- **WHEN** a caller queries without filters, a sort, explicit columns or full detail
- **THEN** each row carries its identity and the released fields outside the collection's declared long-text columns
- **AND** the reply states how many released columns it omitted

#### Scenario: Explicit selection requests exact values

- **WHEN** a caller asks for columns or passes `options.detail="full"`
- **THEN** the query preserves the exact governed values of the selected columns or all released columns, respectively

#### Scenario: The requested rows exceed the byte budget

- **WHEN** the next complete row would exceed the byte budget
- **THEN** the reply stops at the last completed row and reports a continuation
- **AND** replaying the continuation with the same query returns the next matching row in order

#### Scenario: One row exceeds the byte budget

- **WHEN** the next row alone would exceed the byte budget
- **THEN** the reply makes progress through bounded fragments of the exact released row and its provenance
- **AND** the caller can reconstruct the row and continue to the following row using the same query

#### Scenario: A continued query loses release or snapshot validity

- **WHEN** a caller follows a continuation after a relevant change to the snapshot or its release
- **THEN** the query applies the existing continuation and governance checks before it releases a row or fragment
- **AND** a resumed fragment also verifies that the entire released row representation still matches
