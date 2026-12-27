# governed-sql-queries Specification

## Purpose

Let an agent answer a question over the store-backed Records and Planning collections it can read with one read-only SQL statement, through `query_records`. The statement runs on its own temporary database that holds copies of only the rows, fields and collections that the caller can already read, so SQL never reads what governance withholds, and it runs in a bounded worker off the store thread.

## Requirements

### Requirement: A statement arrives in the existing query object

`query_records` SHALL accept `options.query` as `{"version": 1, "sql": <text>}` with optional `mode` and `execution_profile`, without `collection`. A request that combines `sql` with `collection` or with another query-shaping key or argument SHALL be refused with `QUERY_ARGUMENT_CONFLICT`, and the refusal SHALL say that the statement names its own relations.

#### Scenario: SQL beside a collection

- **WHEN** a caller sends `sql` together with `collection`
- **THEN** the call returns `QUERY_ARGUMENT_CONFLICT`, says to remove `collection`, and runs nothing

### Requirement: SQL runs only on a sandbox of admitted copies

The system SHALL run the statement only on a separate temporary database that holds copies of the caller's admitted current rows, released fields, projected links and resolved references for the relations that the statement reads. The store SHALL NOT be attached to that database. The system SHALL learn the relations and columns that the statement reads by compiling it against empty tables, never by parsing the text itself.

#### Scenario: A join across two collections

- **WHEN** an owner's agent sends `SELECT p.item_key, t.score FROM "Purchases" p JOIN "Tastings" t ON t.purchase__ref = p.item_key`
- **THEN** the reply holds one row for each tasting whose reference resolves to a purchase, with the values that a JSON-grammar read of each row returns, and it counts the tastings whose reference did not resolve

#### Scenario: A common table expression names a hidden collection

- **WHEN** a caller who can read collection A but not collection H sends `WITH "A" AS (SELECT * FROM "H") SELECT * FROM "A"`
- **THEN** the call fails exactly as it fails when H does not exist, and no row is returned

### Requirement: Relations are named by title and by a stable alias

Readable store-backed Records and Planning collections SHALL answer to `ref:<collection id>` without a title lookup. They SHALL also answer to their title and allow both names in one statement. SQL SHALL exclude missing titles, titles SQL text cannot hold, and titles shared by readable collections ignoring case. It SHALL also exclude titles starting with `sqlite_`, matching an alias or another relation's `<name>:text` companion, or naming a SQLite table-valued function.

#### Scenario: Duplicate titles

- **WHEN** a caller can read two collections titled `Notes` and `notes`
- **THEN** neither title names a relation, both aliases do, and a description of either relation reports the title collision

#### Scenario: An exact title in a large catalogue

- **WHEN** a caller queries a unique usable title and the routing proof and read snapshot share a head
- **THEN** the query uses the ownership proof's title index and checks the caller's access to its matches without a second catalogue scan

#### Scenario: An unrelated row write while a query is queued

- **WHEN** a row write advances the store head after the routing proof and leaves the declarations and access unchanged
- **THEN** the query checks the declarations in its read snapshot, reuses their title index, and gives the same result

### Requirement: One unavailable collection does not fail the others

A collection whose relation cannot be built SHALL be left out and listed in discovery with its reason, and SHALL NOT fail statements that do not name it. A statement that reads a derived collection whose rows are rebuilding SHALL be refused with a retry hint, as the JSON grammar refuses it.

#### Scenario: A rebuilding collection

- **WHEN** a statement reads a derived collection whose rows are rebuilding
- **THEN** the call returns the JSON grammar's rebuilding refusal with a retry hint, not an unknown-table error

#### Scenario: An unrepresentable column name

- **WHEN** a collection releases an ordinary field and a field whose name SQLite cannot represent
- **THEN** SQL and its description expose the ordinary field and omit the field with the unrepresentable name

### Requirement: Hidden collections and fields read as absent

A collection that the caller cannot read SHALL have no relation, and naming it SHALL fail exactly as naming a collection that does not exist. A field, member path or `item_key` that the caller's field plan withholds SHALL have no column, and naming it SHALL fail exactly as naming an absent column. A link field, and a link inside an object field, SHALL hold its projected value.

#### Scenario: Withheld field

- **WHEN** a caller selects a field that its field plan withholds
- **THEN** the error equals the error for a field name that does not exist

#### Scenario: Withheld page behind a link

- **WHEN** a row's link field names a page that the caller cannot read, and the caller filters on that column
- **THEN** the result equals the result for a store where the link names no page

#### Scenario: Withheld page behind a link inside an object

- **WHEN** an object field's member links a page that the caller cannot read
- **THEN** the object reads in both modes as one saved without that member

### Requirement: Hidden rows never change an answer

Rows that the caller cannot read, retracted rows and other collections' rows SHALL NOT change a result, an error, a plan or a refusal. The one exception SHALL be a deadline refusal under mixed release, whose admission decides every row as the JSON grammar does.

#### Scenario: Hidden-row twin with an overflow expression

- **WHEN** one store holds a hidden row whose `amount` is `-9223372036854775808`, its twin holds no such row, and the caller sends `SELECT count(*) FROM "Ledger" WHERE abs(amount) > 0` against each
- **THEN** both calls return the same result and neither returns an error

### Requirement: The sandbox runs only reads with allowlisted functions

The sandbox SHALL allow SELECT, reads of its own tables, the table-valued functions `json_each` and `json_tree`, recursive common table expressions and a closed allowlist of SQLite's documented scalar, aggregate, window, date and time, math and JSON functions that the running SQLite provides. The allowlist SHALL exclude `load_extension`, `randomblob`, `zeroblob`, `random`, the `sqlite_` introspection functions, `likely`, `unlikely`, `likelihood` and the change-count functions.

#### Scenario: A function outside the allowlist

- **WHEN** a caller calls `load_extension('x')`
- **THEN** the call returns `QUERY_UNSUPPORTED`, naming the function

### Requirement: Refused and invalid statements name a repair

The sandbox SHALL refuse PRAGMA, ATTACH, DETACH, writes, DDL, transaction control and any function outside the allowlist with `QUERY_UNSUPPORTED`, naming the construct. A statement that SQLite cannot compile SHALL return `QUERY_SQL_INVALID` with SQLite's message and the closest relation or column names as candidates.

#### Scenario: A write statement

- **WHEN** a caller sends `DELETE FROM "Ledger"`
- **THEN** it is refused with `QUERY_UNSUPPORTED`, and the store is unchanged

#### Scenario: A misspelt column

- **WHEN** a caller selects `calroies` from a relation that has `calories`
- **THEN** the call returns `QUERY_SQL_INVALID` with `calories` among the candidates

### Requirement: A quoted name never reads as text

A double-quoted name that names no relation or column SHALL fail as `QUERY_SQL_INVALID` and SHALL NOT read as a string literal. Where the runtime cannot turn that fallback off, a SQL request SHALL return `QUERY_UNAVAILABLE`, which names the runtime that it needs. Text that continues EXPLAIN SHALL return `QUERY_UNSUPPORTED`.

#### Scenario: A misspelt quoted column

- **WHEN** a caller sends `SELECT "calroies" FROM "Meals"` against a relation that has `calories`
- **THEN** the call returns `QUERY_SQL_INVALID` and no row holds the text `calroies`

### Requirement: Values are exact or NULL, and counted

Value columns SHALL be declared with no type, so that SQLite stores each value as given. A stored value that SQLite cannot hold exactly SHALL read as NULL in its column. The reply SHALL report, for each column that the statement read, the number of copied values that read as NULL for this reason. A computed column SHALL report its type as `expression`.

#### Scenario: Large and real numbers

- **WHEN** a number field holds `123456789012345678901234567890`, `9007199254740993` and `1.0` in three rows
- **THEN** the column reads NULL, `9007199254740993` as an integer and `1.0` as a real, and the reply counts one inexact value

### Requirement: Exact text, instants and local days stay readable

When the caller can read `item_key`, the relation `<name>:text` SHALL hold the exact stored text of the values listed in `text_columns`, keyed by `item_key`. Discovery and execution SHALL omit the companion when the caller cannot read the key. An instant SHALL read as fixed-width UTC text with microsecond precision. `<field>__day` SHALL hold an instant's source-recorded local day, or NULL where the time basis is missing.

#### Scenario: The caller can read a field but cannot read the key

- **WHEN** a caller can read a title but cannot read `item_key`
- **THEN** the caller can select the title, discovery omits the text relation and SQL refuses a query against that companion

#### Scenario: Instants with different offsets sort by time

- **WHEN** two rows hold `2024-01-01T10:00:00+02:00` and `2024-01-01T09:30:00Z`
- **THEN** `ORDER BY start` returns the first row before the second, the values read `2024-01-01T08:00:00.000000Z` and `2024-01-01T09:30:00.000000Z`, `start__day` reads `2024-01-01` for both, and the text relation reads the original spellings

### Requirement: A single-valued reference reads as its resolved target key

Each declared single-valued reference SHALL have a `<field>__ref` column that holds the target row's `item_key`, unless the target's natural key is withheld from the caller; then it SHALL have no such column. The value SHALL be NULL when the reference has no value, does not resolve, or names a row that the caller cannot read. A many-valued reference SHALL have no `__ref` column.

#### Scenario: Withheld and missing targets read alike

- **WHEN** one row names a target row that the caller cannot read and its twin names a target that does not exist
- **THEN** both rows read NULL in `<field>__ref`

### Requirement: Reference joins agree with paths and count misses

A join through `<field>__ref` SHALL return the same pairs as the dotted path through that reference. For each `__ref` column read, the reply SHALL count copied rows with a reference that did not resolve. This count SHALL exclude absent references and SHALL NOT imply how many rows the join drops.

#### Scenario: Unresolved references are counted

- **WHEN** an inner join through `site__ref` drops three rows whose site does not resolve
- **THEN** the reply counts three unresolved rows for `site__ref`

### Requirement: Cost is bounded and refusals carry a fix

The call, its copy included, SHALL be checked against the profile's CPU deadline between SQLite steps, and SHALL run within the profile's temp-store cap on the copies and its row-visit bound. A call that passes the deadline, the temp-store cap, the row-visit bound or the compiled-program limit SHALL return `QUERY_COST_LIMIT` with what to change, and no rows, partial result or counts. `dry_run` and `preview` SHALL report the copy's visits and report CPU time as unknown.

#### Scenario: Runaway recursion

- **WHEN** a caller sends a recursive common table expression with no stop condition
- **THEN** the call returns `QUERY_COST_LIMIT` within the profile's deadline and returns no rows

### Requirement: A hard time bound gates the default

The progress handler cannot stop a statement's compile, one function call over a long value, or a sort's spill. Each caller's statement SHALL compile and run in a child process with its own temporary directory and a wall-clock kill at the profile's backstop plus a short grace, and the wait for a killed child SHALL be bounded. The child SHALL have file-size and address-space limits where the platform enforces them. The mode SHALL NOT default to on where it cannot.

#### Scenario: A statement that only a function call or a spill can slow

- **WHEN** a statement spends its time in one function call over a long value, in a sort's spill, or in compiling nested common table expressions
- **THEN** the call returns `QUERY_COST_LIMIT` within the backstop plus the kill grace and a bounded teardown, and no child process outlives the call

### Requirement: Cached copies never outlive their basis

The system SHALL cache only plain whole-field columns of a collection under uniform release. The cache key SHALL bind the principal, the authorization, the store lineage, the collection, the column set and the collection's freshness basis. Link columns, `__ref` columns, member paths, copies under mixed release and a restricted caller's copies SHALL be copied on every call. The cache SHALL be bounded by bytes per store.

#### Scenario: A visible change refreshes the copy

- **WHEN** a caller queries a collection, a row in it changes, and the caller sends the same statement again
- **THEN** the second result reflects the change

#### Scenario: Policy changes after a copy

- **WHEN** a caller queries a collection, the owner then withholds a field from that caller, and the caller sends the same statement again
- **THEN** the second call fails as for an absent column

#### Scenario: Two principals

- **WHEN** the owner and a restricted principal send the same statement in turn
- **THEN** each result equals the result of a run with an empty cache

#### Scenario: A restricted caller repeats a statement

- **WHEN** a restricted caller sends the same statement twice
- **THEN** each call copies the rows again and reports no cached copy

### Requirement: Results are capped and name their sources

`execute` SHALL return at most 1,000 rows and 64 KiB, set `has_more` for further rows and list the collection refs read. One oversized row SHALL return `QUERY_RESULT_TOO_LARGE`. Each attempt SHALL copy one snapshot and close its copy reader before execution.

#### Scenario: The catalogue changes during a read beside the store thread

- **WHEN** another commit changes a title before release
- **THEN** the service checks rows and suggestions against the outer snapshot and retries within the remaining budget or withholds the answer

#### Scenario: A large result

- **WHEN** a statement selects 5,000 rows
- **THEN** the reply holds at most 1,000 rows within 64 KiB, reports `has_more: true` and lists the collections read

### Requirement: Modes report without running

`compose` SHALL report the relations and columns that the statement reads without copying or running it. `explain` SHALL add the query plan over the sandbox copies.

#### Scenario: Compose a join

- **WHEN** a caller composes a join of two collections
- **THEN** the reply names both relations and the columns read, and no row is copied or returned

### Requirement: Discovery lists what the caller can read

Paged `describe` SHALL build only listed relations within the read cap. It SHALL show aliases and titles without checking title usability or loading the title index. It SHALL show the exact count for uniform collections at or below the SQL result row limit. Larger or mixed-release counts SHALL read as unknown. It SHALL list the dialect, version, features, function groups, profile bounds, and that missing fields and present nulls both read as NULL.

#### Scenario: Many collections

- **WHEN** a caller can read more relations than fit the read cap
- **THEN** the description returns a page and a continuation, and the page lists, with the reason, each readable collection in its stretch that names no relation

#### Scenario: Many collections the caller cannot read

- **WHEN** a caller pages through the description while most collections, sorting before its own, are hidden from it
- **THEN** each page answers within the profile's budget, the pages reach the caller's relations, and no reply or continuation names a hidden collection

#### Scenario: A large readable collection

- **WHEN** a page lists a uniform collection above the SQL result row limit, followed by another readable collection
- **THEN** it reports the large collection's count as unknown and can continue listing relations within the same budget

### Requirement: A collection's description lists its columns

`describe` for one collection SHALL list its usable SQL names and title collisions. It SHALL list its columns, types, `__ref` join keys, and column name collisions as the caller's field plan releases them. It SHALL accept an optional top-level `execution_profile` and default to `interactive`. An interactive cost refusal SHALL tell the caller to retry with `execution_profile` set to `analytics`.

#### Scenario: Discovery under a restricted audience

- **WHEN** a caller who can read one of two collections asks for the query route's description
- **THEN** it lists only that collection's relation, and the collection's description lists only its released columns

### Requirement: The SQL mode can be turned off

The owner SHALL be able to disable SQL with `collections.sql_queries`. When disabled, `sql` and `describe` SHALL return `QUERY_UNAVAILABLE` with the setting and how to enable it.

After the agent and hard time bound checks pass, SQL SHALL default to on only for personal installs with strict SQLite names and verified worker memory and file size limits.

#### Scenario: Managed defaults

- **WHEN** Cloud or Hosted runs without an explicit SQL opt-in
- **THEN** the service keeps SQL off

#### Scenario: Local default

- **WHEN** a supported personal installation has no SQL setting and the installed checks have passed
- **THEN** the caller can run a governed SQL query without configuring the mode

#### Scenario: Unreadable settings

- **WHEN** the configuration is invalid, unreadable or a symbolic link with no target
- **THEN** SQL stays off and the JSON grammar still works

#### Scenario: A settings write meets unreadable settings

- **WHEN** the configuration is unreadable and the owner or an agent changes any machine setting
- **THEN** the write is refused before any setting in the call changes, the file keeps its bytes and SQL stays off

#### Scenario: The refusal names the cause

- **WHEN** an agent sends a statement or a settings change while the configuration is unreadable
- **THEN** the refusal says that the configuration file cannot be read and that the owner repairs it, without the file's path

#### Scenario: Turned off

- **WHEN** the owner turns `collections.sql_queries` off and an agent sends a statement
- **THEN** the call returns `QUERY_UNAVAILABLE`, which names the setting, and JSON-grammar queries still run

### Requirement: Warm SQL calls meet the Records load target under uniform release

For store collections under uniform release, a statement that filters one collection and returns at most 100 rows SHALL have a wall-clock p95 of at most 300 ms at 5,000 rows under the interactive profile. At 100,000 rows under the analytics profile, with the copy cached, it SHALL have a p95 of at most 1 s. This change sets no bound for a cold call at 100,000 rows.

#### Scenario: Measured on generated data

- **WHEN** the release benchmark runs the one-collection filter on generated collections of 5,000 and 100,000 rows
- **THEN** the bounds above hold for wall-clock p95, and the join, window and grouping mix is reported without a bound

### Requirement: A cold copy that passes a bound refuses with a fix that applies

A cold call whose copy passes the CPU deadline or the wall-clock backstop SHALL refuse with `QUERY_COST_LIMIT` and a fix that applies under the call's current profile. A refused copy fills no cache. The release benchmark SHALL report the cold refusal rate per profile.

#### Scenario: Cold copy under analytics

- **WHEN** a cold call under analytics passes the wall-clock backstop while it copies
- **THEN** the refusal names reading fewer columns or collections, and does not name the analytics profile

### Requirement: The benchmark reports what has no bound

The release benchmark SHALL report cold and warm wall-clock p95 and refusal rate per profile under mixed release and for json-v1 and typed-v1 collections, without a bound.

#### Scenario: Mixed release measured

- **WHEN** the release benchmark runs the mix under mixed release
- **THEN** it records p95 and refusal rate for each profile, cold and warm
