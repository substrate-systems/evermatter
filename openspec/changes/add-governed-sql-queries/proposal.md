## Why

An agent can filter, sort, group and aggregate one Records or Planning collection, and it can follow a declared reference up to two hops. It cannot join collections on an ordinary field, compute a value, use a window function, a common table expression, a subquery or a set operation. Owners keep related data in several collections and expect the store to answer the questions that SQLite answers over related tables.

The JSON query grammar in `add-collection-query-engine` grows one operator at a time. Each new operator costs a grammar entry, a compiler path and a parity suite, so the grammar does not reach the read side of SQL. The same change settled "no raw SQL from users or agents", because unconfined SQL would read rows and fields that governance withholds.

## What Changes

- `query_records` accepts `options: {"query": {"version": 1, "sql": "SELECT …"}}`, with the existing `mode` and `execution_profile` keys and without `collection`. `sql` excludes `collection` and every other query-shaping key and argument. No tool name and no top-level argument is added.
- The relations are the store-backed Records and Planning collections that the caller can read, each named by its title and by a stable `ref:<collection id>` alias. File-mode collections are not relations, and a vault without a store refuses the mode with `QUERY_UNAVAILABLE`. In production, a summary collection is a relation only while its summary release is enabled.
- The SQL runs on its own temporary SQLite database, never on the store. That database holds copies of only the rows, fields and collections that this caller can already read, and only the columns that the statement uses.
- SQLite compiles the statement against empty tables to report the (table, column) pairs that it reads, resolving each relation name that it cannot find and compiling again. The store admits and copies only those.
- An authorizer on the sandbox allows reads of the sandbox tables and a closed set of SQLite functions, and refuses everything else.
- Values are stored as given. A value that SQLite cannot hold exactly reads as NULL, with a per-column count in the reply; a companion relation `<name>:text` holds every value's exact text. Instants read as fixed-width UTC text, and `<field>__day` holds the source-recorded local day.
- A declared single-valued reference appears as a `<field>__ref` column that holds the resolved target key, so a join through it equals the existing dotted path, and the reply counts the references that did not resolve.
- Plain whole-field copies under uniform release are cached, keyed by caller, policy, store lineage and freshness. Links, references and mixed-release copies are copied on every call.
- `describe` lists the relations that the caller can read, their columns and types, the join keys, the SQLite version and the features that it has, and pages within the read cap.
- The SQL mode needs Python 3.12 or later, whose `sqlite3` can stop SQLite reading a misspelt double-quoted name as text. On Python 3.11 a SQL request returns `QUERY_UNAVAILABLE`, and the JSON grammar still runs.
- A configuration setting turns the SQL mode on or off. It shipped off until the real-model agent check passed and a hard time bound was released and verified (task 6.1), as the parent's default-off rule requires. Task 4.7 then turns it on by default on supported personal Linux installs; Cloud and Hosted stay opt-in, and an unreadable config keeps it off (design §10).
- This change amends `add-collection-query-engine`. Unconfined SQL stays excluded. Agent SQL that runs only over governed copies is allowed.

Out of scope: writes and DDL, cross-vault joins, joins to pages and documents, history and as-of joins, full text, saved SQL views, exact percentile and statistical aggregates, regular expressions, many-valued references as join keys and engines other than SQLite.

## Capabilities

### New Capabilities

- `governed-sql-queries`: read-only SQL over sandboxed copies of admitted collection rows, with field release, reference resolution, value honesty, bounded cost and discovery.

### Modified Capabilities

- `structured-collections`: a link inside an object field, directly or in an array of objects, is projected as a link for every reader and counts as a link field, whatever the SQL mode's setting. A reader who may not see the page no longer gets its link text, and a filter, sort or rollup on such a field is refused or not used, as for a link field.

- `collection-query-engine`: no canonical spec exists yet, so this change edits the active change `add-collection-query-engine` directly. Its proposal, design and spec delta now exclude unconfined SQL only, scope the grammar's SQL refusal to grammar fields, and place the SQL mode outside the IR's engine-neutrality promise.

## Impact

- New module `src/evermatter/query_engine/governed_sql.py`; the query validator and route accept and dispatch `sql`; the query chapter and the generic skill teach when to use SQL.
- A fast path in the native temporal codec renders an instant as fixed-width UTC text without the local spelling.
- No canonical stored state, schema revision or migration. The only files are a derived, disposable copy cache in the store's state directory. The kill switch or a revert undoes the change.
- The tool schema grows by the one `sql` key inside the existing `query` object.
- The link projection change applies to the JSON grammar, the flat Records and Planning query, timelines and saved views on release, with the SQL mode on or off. A selection on an object field that holds a link is refused while the link index warms, as for any link field.
