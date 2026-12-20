## Context

See `proposal.md` for motivation. The query engine in `add-collection-query-engine` admits rows through `ReadSession.admit` (uniform release, or a per-row decision into `temp.query_admitted`) and releases fields through the caller's `FieldPlan`. Its JSON grammar compiles to parameterized SQL that the engine writes. Reference paths and `related` expansion run through the reference resolver of `collection-row-references`. Continuations bind the caller, policy and store lineage through `cursors.caller_binding`.

Running an agent's SQL on the store connection, even under an authorizer, does not preserve that governance:

- The authorizer reports only the innermost view name for a read. A common table expression that reuses an admitted view's name passes a view-name check.
- The base tables also hold retracted rows and other collections' rows. SQLite can evaluate a caller's expression on such a row before a view's admission predicate. An expression that can fail, such as an integer overflow, then shows whether a hidden row exists.
- Link fields and stored reference values carry information that the projection removes. Filtering on the stored value would reveal a withheld page.
- The planner's statistics cover every row, hidden ones included.

The design below avoids all four. The caller's SQL never runs where hidden data exists.

## Goals / Non-Goals

**Goals:**
- Read-only SQL over the collections that a caller can read.
- The same admission, field release, reference resolution and link projection as the JSON grammar.
- Ordinary SQLite SQL, written by the agent.
- Results that are bounded, typed and honest about values that SQLite cannot hold exactly.

**Non-Goals:**
- Writes and DDL.
- Cross-vault joins.
- Joins to pages and documents; history and as-of joins.
- Full text; saved SQL views.
- Exact percentile and statistical aggregates; regular expressions.
- Keyset cursors over SQL results.
- Many-valued references as join keys.
- Engines other than SQLite.

The JSON grammar's query surface stays as it is; only its link projection changes (§3). It keeps the backend-neutral IR, keyset pages, saved views and the null/missing distinction.

## Decisions

### 1. A sandbox database, never the store

Each SQL call runs the caller's statement on its own temporary SQLite database, the sandbox, in a temporary directory of its own under the system's temporary directory. The store is never attached to it. The caller's text can name only the sandbox's own tables, so no store table, view, schema table or statistic is reachable.

The sandbox follows the read-connection policy of `add-collection-query-engine` §9:
- a bounded page cache;
- `mmap_size=0`;
- `temp_store=FILE`.

A reader's memory stays inside that policy because the sandbox is disk-backed. The call releases the copy reader before the statement runs. The service keeps its outer snapshot to verify the result.

The alternative was an authorizer on the store connection over admitted temporary views. It fails on view-name shadowing and on predicate pushdown into hidden rows, as Context describes.

### 2. Relations and columns

**Relations.** A relation is a store-backed Records or Planning collection whose rows the caller can read. Derived collections are included and are released whole or not at all, as in the JSON grammar. Each relation has two names:
- its title;
- the alias `ref:<collection id>`.

The alias stays stable across renames. A title is not offered as a relation name when any of these holds, compared case-insensitively:
- the collection has no title, or SQL text cannot hold it, for example because it holds a NUL;
- two readable collections share it;
- it starts with `sqlite_`;
- it spells a relation's alias or another relation's text companion name (below);
- it resolves to a SQLite table-valued source.

Such a relation answers to its alias only, and discovery says why. A readable collection whose relation cannot be built, for example because the caller's field plan releases none of its fields, names no relation; `describe` lists it among the unavailable relations with its reason. Other relations still work. A derived collection whose rows are rebuilding stays a relation. A statement that reads it is refused at admission with the JSON grammar's `QUERY_REBUILDING` or `QUERY_BUSY` and a retry hint.

The SQLite module registry also includes modules that need an explicit virtual table. The SQLite compiler distinguishes these from names that resolve as table sources.

**Columns of a relation.** They follow the caller's `FieldPlan`:
- `item_key`, unless the plan withholds it;
- each field that the plan releases whole;
- each released scalar member path, named with `.` between its parts;
- `<field>__ref` for each declared single-valued reference. It is left out when the target's natural key is withheld from the caller, as `reference_resolution.bind` refuses then. A many-valued reference has no `__ref` column.
- `<field>__day` for each instant field: the source-recorded local calendar day of `add-collection-query-engine` §3, or NULL where the time basis is missing.

Two column names of one relation can match case-insensitively, including generated names. Such columns are named by their name, `#` and their position in the declaration, and discovery lists the mapping.

Names that SQLite cannot represent, such as a field name with a NUL, produce no SQL column. The relation keeps its other columns.

**The text relation.** When the caller can read `item_key`, discovery lists a companion relation named `<name>:text`, keyed by `item_key`. Check the relation's `text_columns` for the values it exposes. The companion omits projected fields. When the key is withheld, discovery and SQL omit the companion entirely. `SELECT *` on the main relation never decodes exact text.

**Resolving names.** Discovery starts from an empty catalogue. Each time SQLite reports a table that it cannot find, the system resolves that one name and compiles again:
- an alias resolves by its collection id without building the title index;
- a title resolves through the title index;
- For `main.<alias>`, discovery tries the stable alias first. If SQLite still needs the name, discovery checks the literal title. SQLite reports qualified names and titles containing dots in the same form.
- For other `main.<name>` spellings, discovery checks the literal title first, then tries `<name>` in `main`.

Only these collections are decided against the caller's authorization and built: a named one, every collection that shares a named title, the close names ranked as candidates for a name that resolves to nothing, and, in `describe`, each collection in the page's stretch. Only a relation that the statement reads is admitted and charged for its copy. A name that resolves to no relation the caller can read fails as `QUERY_SQL_INVALID`, and its candidates are only names that the caller can read. Nothing is kept between calls, so a relation's columns always follow the caller's current field plan.

The ownership proof indexes titles while parsing and caching the current manifests. The in-memory index shares the declaration cache's lifetime. Each proof binds the index to the store instance and head it read. An exact title lookup reuses the index and checks the caller's access to its matches. If the head differs, SQL compares declaration identities and hashes in the pinned reader. It reuses the index when the declarations match. Otherwise, SQL refreshes the proof once within the query budget. A changed ownership boundary uses the existing retry refusal. A stable alias resolves by id. One statement can use both an alias and a usable title for one relation.

**Discovering the reads.** The system compiles the statement against the empty tables of the relations resolved so far, under an authorizer that records the (table, column) pairs it reports. The authorizer misses some reads, such as the shared columns of a NATURAL JOIN, so discovery also reads the compiled program's column opcodes. SQLite's own compiler is the only parser. A collection that the caller cannot read has no table, so naming it fails as a name that does not exist. A withheld field has no column, so naming it fails as an absent column.

The sandbox copies only the discovered columns. SQLite needs a column in each table, so a row-only copy uses one declared name and fills it with NULL. A new column name could add a join key when the statement recompiles, including a key in a CTE. The sandbox checks its authorizer and compiled program for reads of this placeholder and refuses them.

### 3. Admit and copy only what the statement reads

For each relation that the statement reads, the system admits its collection through `ReadSession.admit`. It then copies the read columns of current admitted rows into a sandbox table:

- **Values.** Read through the existing readers for each encoding: the dense native selection for typed-v2, the typed columns for typed-v1, and the selected-value reader for json-v1.
- **Link fields.** Copy as their projected values: a link reads as its page ref, and an array of links as a JSON array of page refs, which `json_each` can unnest. When the page index is not ready, a statement that reads a link column is refused, as the JSON grammar refuses (`awaits_corpus`), with a retry hint. It never gets a silent omission.
- **Links inside objects.** An object field that holds a link, directly or through an array of objects, is projected the same way, and both modes read it alike. A link member reads as its page ref, as plain text. A withheld member is left out, so the object reads like one saved without it. An element of an array of objects keeps its position. Such a field and its link members have no `:text` column. The JSON grammar refuses a filter or sort on such a field, as it does for a link array, and does not use a rollup that reads it.
- **`<field>__ref`.** Fill with the target row's `item_key` through the reference resolver. Use NULL when the reference has no value, does not resolve, or names a row that the caller cannot read. All three read alike.
- **Zero columns.** A statement that reads no column of a relation, such as `count(*)`, gets a table that holds one row for each admitted row.
- **Row ids.** Sandbox row ids are dense and follow the JSON grammar's default order for the caller.

Every release kind copies, uniform included. Retracted rows, other collections' rows and withheld rows never reach the sandbox. No error, overflow or statistic in the sandbox depends on them.

### 4. The sandbox authorizer and limits

The authorizer allows:
- SELECT;
- reads of the sandbox's own tables;
- the table-valued functions `json_each` and `json_tree`, which SQLite reports to the authorizer as table reads; read discovery skips them;
- recursive common table expressions;
- calls to functions in a closed allowlist.

The allowlist holds SQLite's documented core scalar, aggregate, window, date and time, math and JSON functions, minus the ones below. JSON functions are safe here because they read only sandbox values. At startup, it is intersected with `pragma_function_list` on the running SQLite. This set is fixed by SQLite's specification, so code may hold it.

These functions are excluded by name:
- `load_extension`;
- `randomblob` and `zeroblob`;
- `sqlite_compileoption_get` and `sqlite_compileoption_used`;
- `sqlite_offset`, `sqlite_source_id` and `sqlite_version`;
- `unlikely`, `likely` and `likelihood`;
- `random`, `changes`, `total_changes` and `last_insert_rowid`.

Both the discovery and the sandbox connections turn off SQLite's fallback that reads an unknown double-quoted name as a string literal. A misspelt quoted name therefore fails to compile instead of reading as text. Python's `sqlite3` exposes this switch from Python 3.12. On an older Python the SQL mode returns `QUERY_UNAVAILABLE`, which says so.

The authorizer refuses PRAGMA, ATTACH, DETACH, writes, DDL, transactions and every function outside the allowlist. The sandbox connection runs with `query_only` once the copy finishes. `setlimit` caps string and blob length, SQL length, compound-select terms, expression depth, the compiled program's size and the `LIKE` pattern's length. A program over its size cap refuses as `QUERY_COST_LIMIT`; a pattern over its cap refuses as `QUERY_SQL_INVALID`, because SQLite reports it as a statement error.

### 5. Values

Value columns are declared with no type, so SQLite stores each value as given and never converts it. An integer stays an integer and 1.0 stays real.

| Declared field type | Value in the column |
|---|---|
| integer | INTEGER |
| number | INTEGER or REAL, as stored |
| string | TEXT |
| boolean | 0 or 1 |
| date | `YYYY-MM-DD` |
| instant | Fixed-width UTC text, `YYYY-MM-DDTHH:MM:SS.ffffffZ` |

Fixed-width UTC instants sort and compare correctly as text. A fast path in the native temporal codec renders this form from the stored coordinate. It runs the codec's existing range and precision checks and does not build the local spelling.

A value that SQLite cannot hold exactly reads as NULL in its column. Examples:
- an integer beyond 64 bits;
- text in a number field;
- an object in a scalar field.

For a column listed in `text_columns`, the text relation holds its exact text, including an instant's original spelling with its offset.

The reply reports two counts for each column that the statement read:
- values replaced by NULL, counted over the copied rows, not over the result;
- for each `__ref` column, rows with a reference that did not resolve.

An inner join on that target key also drops rows with no reference. The count excludes those rows and precedes statement filters. To count unmatched source rows, use a left join with the intended predicates and count rows where the target key is NULL.

SQL has one NULL, so a present null and a missing field both read as NULL. Discovery states this. The JSON grammar keeps the distinction.

### 6. Cost

The existing execution profiles bound a call, the copy included:
- the CPU deadline;
- the sandbox's byte cap, which takes the profile's temp-store cap and bounds the copies. SQLite writes a sort's or temporary B-tree's spill to separate temporary files that no per-connection setting bounds. The worker process of the hard bound below limits each such file to the temp cap, and the wall-clock kill bounds how many it can fill. The JSON grammar's temp cap has the same gap, which parent task 6.6 covers;
- the row-visit bound, charged by the rows that each admitted collection copies.

Interactive is the default. A cold copy's cost grows with rows times columns read, and depends on the encoding and the release kind. A new items collection starts as json-v1, and a summary collection publishes typed-v2. A json-v1 copy decodes each stored row, so it costs more than a typed-v2 copy of the same columns. Mixed release pays the shared admission cost for every row, as the JSON grammar does. The release benchmark reports, for each encoding and release kind, the sizes at which each profile refuses a cold copy. `SELECT *` reads every column, including links and `__ref` columns, which are resolved on every call; the cost refusal then says to name the columns needed. A larger collection, or a cold copy that misses the deadline, needs `execution_profile: "analytics"`. Analytics keeps its limit of one session per store.

Exceeding a bound returns `QUERY_COST_LIMIT` with a change that applies to the call. A statement that passes a bound is told to filter in the statement or read fewer columns. A copy that passes a bound is told to read fewer columns or collections, because a filter cannot shrink the copy. Only a call under interactive is told to use analytics. The refusal names the step that ran out. Assembling and sizing the result count against the query budget. SQL checks expiry after sizing each row and before returning success. A refusal reports no row or step counts and no partial result.

A progress handler on the sandbox checks the deadline between SQLite virtual-machine steps, every 200,000 of them. It covers runaway recursion and cartesian joins. Three paths escape it. Compiling nested common table expressions grows in time and memory with each level, because SQLite copies the parse tree for each reference before it builds a program. One function call, such as `instr` over a long value, is one step. A sort's spill writes to SQLite's temporary directory between checks. The program-size, value-length and pattern-length limits cap one call, not the compile.

A worker process bounds all three (task 6.1). Each call starts one worker that imports no store code. The process start is a cost on every SQL call, which task 4.4 measures against the latency bounds. The parent keeps every decision: it resolves relations, builds the copies and turns the worker's refusal data into the call's refusal. The worker compiles discovery's statement against empty tables that the parent creates by sending `CREATE TABLE` text. After the copy, the parent closes its connection and the worker opens the sandbox file, seals it, checks it and runs the statement. The worker has no environment of the service. It has its own temporary directory, and file-size and address-space limits where the platform enforces them (Linux); each file of a spill is limited to the profile's temp cap. Messages are JSON lines, never pickle.

The copy and spill files can together exceed the profile's cap. Parent task 6.6 tracks combined storage for both query modes.

The parent waits until the profile's wall-clock backstop plus a 250 ms grace for the worker's own refusal.
It then kills the worker's process group and waits at most one second for it to leave.
A killed or dead worker returns `QUERY_COST_LIMIT`.

The service runs SQL beside the store thread where the ordinary snapshot can prove release.
The service keeps its outer snapshot for release and closes the copy reader before execution.
When a statement or a spelling suggestion uses the title index, the service verifies the index against current declarations.
A row append elsewhere leaves those declarations intact. An exact alias needs no title index.
The service checks row commits for the collections the read consulted.
It also checks the position of each derived source, which can advance between commits.
The service checks the caller, access rules, ownership and contributors again before it releases rows or suggestions.
If a contributor changed, a retry shares the original profile deadline through release.
When the deadline ends, the service withholds the answer. Worker teardown keeps its separate allowance.

The store admits one SQL worker at a time, as it did on the store thread.
This keeps concurrent reads from multiplying the worker memory allowance.
A competing SQL call gets a retryable busy answer. An analytics call holds its analytics slot through worker teardown.

Delegated sessions and vaults with lifecycle markers still need history from the queue.
Tasks 4.3 and 4.4 of serve-records-reads-from-the-last-commit move those checks to the snapshot.
Until that change's task 4.6, an unproved policy or Access check also keeps the queue path and the worker's wall bound.
Task 6.3 remains open until the queue only admits the writer and never waits for SQL execution.

On Linux the worker checks both resource limits before discovery and keeps any stricter inherited limit.
Where the platform lacks verified limits, including Windows and macOS, one statement can exhaust the service's memory.
Those platforms keep SQL off by default. Task 4.7 holds the default change elsewhere until the installed checks pass.

### 7. Copy cache

Version 1 caches only plain whole-field columns of a collection under uniform release whose freshness basis exists (`uniform_basis` returns one), as table files in the store's state directory. The key holds:
- the `cursors.caller_binding` inputs: principal, authorization and store lineage;
- the collection;
- the column set;
- the collection's maintained freshness basis.

A visible change to rows, policy, declaration or lineage changes the key, so the cache never serves a stale copy.

The cache never holds these, which are copied fresh on every call:
- link columns;
- `__ref` columns;
- member paths;
- any copy under mixed release.

The values of links and references depend on other collections and on page policy. A mixed-release basis costs as much as the copy itself.

The cache is bounded by bytes on disk per store, 256 MiB by default, and evicts the least recently used entry. A lookup that finds an entry for the same caller, collection and columns under an older basis deletes that entry at once. A call that finds every table in the cache charges no row visits for the copy.

### 8. Results and modes

**`execute`.**
- Returns at most the JSON grammar's row page bound, 1,000 rows, and 64 KiB, fetching one row more to report `has_more`. There is no cursor: the agent narrows the statement, aggregates it or adds LIMIT and OFFSET.
- Reads one store snapshot.
- Reports each column's declared type, or `expression` for a computed column.
- Lists the refs of the collections that the statement read.

**`compose`.** Compiles against the catalogue and reports the relations and columns read. The result shape uses SQLite's view labels. `execute` preserves the cursor's labels. Use explicit aliases that are distinct ignoring case to keep labels consistent across modes.

**`explain`.** Adds SQLite's query plan over the sandbox copies. This plan names only relations the caller can read and holds only admitted rows, so this change amends `add-collection-query-engine` §9: raw plan text is allowed for the SQL mode.

**`dry_run` and `preview`.** Admit and report the row visits that the copy would charge. CPU time is reported as unknown.

**Errors.**
- A statement that SQLite cannot compile against the catalogue returns `QUERY_SQL_INVALID`. The reply carries SQLite's message, which can name only the caller's own relations and columns, and the closest relation or column names as candidates.
- A refused construct returns `QUERY_UNSUPPORTED`, naming the construct. Text that continues EXPLAIN, such as `QUERY PLAN SELECT …`, is refused this way; the `explain` mode gives the plan.

### 9. Discovery

`describe` for the query route lists each readable relation's display title and stable SQL alias. It reports an exact count for a uniform collection with at most the SQL result row limit. Larger uniform collections and mixed collections report an unknown count. This leaves a large collection the same count allowance as any other relation on the page. The page gets display titles from the collections it examines and skips title usability checks and the title index. It also lists:
- the dialect `sqlite` and its version;
- the features present, such as RIGHT and FULL JOIN on SQLite 3.39 or later, and `string_agg` where present;
- the function groups;
- the profiles' bounds;
- the null rule.

`describe` for one collection adds the usable SQL names, title collisions, columns, types, `__ref` join keys, and column collision mapping. It accepts a top-level `execution_profile` and defaults to `interactive`. A cost refusal under that profile tells the caller to use `analytics`.

The list pages. A page builds only the relations it lists: at most 25, fewer when it has used half the CPU budget or would pass the read cap. Collections that the caller cannot read still cost their decision, so a page can end on its share of the budget before it lists anything. Each page also lists, as unavailable relations, the readable collections in its stretch that name no relation, with the reason. A page that ends early returns `next_cursor`, which `describe.after` takes back. The cursor is encrypted with the store's cursor key and bound to the caller and the store lineage, so it can stop on a collection the caller cannot read without naming it.

The generic skill's Records reference gains a short passage on when to use SQL. Use SQL for joins, computed values, windows and set operations. Use the JSON grammar for paged listing, saved views and the null/missing distinction.

### 10. The request, the kill switch and other engines

`query_records` takes the statement as `options.query = {"version": 1, "sql": …}`, without `collection`. A request that also gives `collection` or another query-shaping key or argument is refused with `QUERY_ARGUMENT_CONFLICT`. The refusal says that the statement names its own relations.

The machine's owner can disable SQL with `collections.sql_queries`. When SQL is off, a `sql` key returns `QUERY_UNAVAILABLE` with the setting and how to enable it.

After the installed checks pass, personal Linux installs enable SQL by default when SQLite enforces strict names and the worker enforces both resource limits. Cloud and Hosted keep SQL off unless the operator sets `collections.sql_queries` to true. A missing file uses the default. An unreadable or damaged file might contain an explicit opt-out, so it leaves SQL off. The JSON grammar remains available.

One strict reading of the machine config file decides whether it is readable, for SQL and for every writer of that file. The file is unreadable when it cannot be opened or read, is not UTF-8 text, is not valid JSON, is not a JSON object, repeats a key, holds a non-standard constant or a number out of range, or sits behind a symbolic link (of the file or of a folder above it) whose target is missing. A missing file with no such link is a new install. The reader states the cause, such as the JSON error with its line and column, and never the file's path.

- SQL reads an unreadable file as off. So does a `collections` entry that is not an object; `collections.sql_queries` turns SQL on when it is `true` or `"on"`. SQL keeps the code `QUERY_UNAVAILABLE`; its setting reports the cause under `unreadable` instead of the owner's "off", and the refusal asks the owner to repair the file, not to set a value the file may already hold.
- A writer of the machine config replaces the whole file, so it refuses to write over an unreadable one, and nothing is written. It writes through a symbolic link to its target, so the owner's file stays the one read. It never writes a value the strict reader refuses, such as `Infinity`.
- A settings call that names a setting kept in the machine config checks the file while it validates the call, before any write, so a refusal that says nothing changed holds for every setting in the call. Settings kept in vault files (involvement, notices, time zone) do not read the machine config.
- In the settings tool the refusal has its own code, `SETTINGS_CONFIG_UNREADABLE`, and names the file without its path, because remote agents receive it. The `mode`, `prominence` and `dreamer` commands print the path at the owner's terminal. Setup reports the step as skipped with the cause, the terminal UI shows the cause without the path, and auto-quiet, which runs in the background, logs the refusal as a warning and does not change the mode.

A wrong refusal costs the owner their machine-config writes, and auto-quiet's mode changes, until they repair a file that is already damaged. Writing over it instead would silently drop an opt-out and turn SQL on.

Other readers of the machine config, such as the capture envelope's stored overrides, keep the lenient reading and their own defaults. That predates this change and stays outside it; the next change that touches the envelope gives it the same strict reading.

The sandbox stays SQLite whatever engine holds the store, because it holds copies, so agent SQL keeps one dialect. A Postgres dialect would be a later change with its own governed relations, for example security-barrier views under a role that may only SELECT.

## Capability map

| Capability | This change |
|---|---|
| WHERE, ORDER BY, LIMIT/OFFSET, projection | Yes; keyset cursors stay in the JSON grammar |
| Arithmetic, CASE, COALESCE, CAST, string, date and math functions | Yes, from the allowlist |
| Aggregates, DISTINCT, GROUP BY any expression, HAVING, FILTER, group_concat | Yes |
| Inner, left, cross and self joins on any column, many-to-many | Yes |
| RIGHT and FULL JOIN, string_agg | Where the running SQLite has them |
| Join through a declared single-valued reference | Yes, through `<field>__ref` |
| Group by source-local day | Yes, through `<field>__day` |
| Window functions, subqueries, common table expressions, recursive CTEs | Yes, under the deadline |
| UNION, INTERSECT, EXCEPT | Yes |
| Many-valued references, object members and array elements as relations | Later |
| Exact percentile, median, variance, correlation | Later |
| Full text, joins to pages, history and as-of joins, saved SQL views | Later |
| GROUPING SETS, ROLLUP, CUBE, LATERAL, DISTINCT ON | Not in SQLite |
| Regular expressions | Excluded until a linear-time engine is allowlisted |
| JSON functions | Yes, over sandbox values, such as unnesting a link array with `json_each` |
| Writes, DDL, PRAGMA, ATTACH, extensions | Excluded |
| Cross-vault joins | Excluded |

## Risks / Trade-offs

- **Two query languages.** An agent must choose between SQL and the JSON grammar. Discovery and the skill passage state when to use each.
- **Cold copy cost.** The first call over a large collection pays for decoding the columns it reads. Copying only those columns, the instant fast path and the uniform-release cache bound the cost. Mixed-release copies, links and references pay on every call. A json-v1 copy under uniform release pays its decode once and is then cached. The release benchmark measures each.
- **Timing under mixed release.** Admission decides every row, hidden ones included, as the JSON grammar does. A deadline refusal can therefore depend on hidden rows. A result, an error other than a deadline refusal, and a plan do not.
- **Python before 3.12.** Its `sqlite3` cannot turn off the double-quoted string fallback, so the SQL mode is unavailable there and the JSON grammar still runs.
- **Disk.** Sandbox files use the call's own temporary directory under the system's temporary directory, within the sandbox byte cap. A statement's sort spill goes to the worker's own temporary directory, each file limited to the temp cap where the platform enforces it, and SQLite deletes it when the call ends. The cache uses the store's state directory within its bound.

## Migration Plan

No stored state changes. Deploy with the release. Undo with the setting or a revert.
