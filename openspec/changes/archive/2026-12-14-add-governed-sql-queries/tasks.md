## 1. Sandbox and discovery

- [x] 1.1 Accept `sql` in the version 1 query object, refuse it beside `collection` and other query-shaping keys and arguments, and route `query_records` with `options.query.sql` to the SQL mode.
- [x] 1.2 Resolve each relation that a statement names (title through the title index, `ref:` alias, collisions, the `:text` companion, `__ref` and `__day` columns) from the caller's readable store collections and field plans, per call; compile the statement under a recording authorizer; isolate a collection whose relation cannot be built.
- [x] 1.3 Add the disk-backed sandbox under the read-connection policy, its authorizer, the closed function allowlist with its named exclusions intersected with `pragma_function_list`, `query_only` and `setlimit` caps; map compile errors to `QUERY_SQL_INVALID` with candidates.

## 2. Admission and copy

- [x] 2.1 Admit each read collection through `ReadSession.admit` and copy only the read columns of current admitted rows for typed-v2, typed-v1 and json-v1 collections into untyped columns, with dense row ids and zero-column tables; release the snapshot before the statement runs.
- [x] 2.2 Copy link fields as projected values, refusing while the page index is not ready; fill `<field>__ref` through the reference resolver and count unresolved rows.
- [x] 2.3 Add the native temporal UTC fast path and `<field>__day`; NULL inexact values, fill the `:text` relation and count inexact values.
- [x] 2.4 Cache plain whole-field copies under uniform release only, keyed by caller binding, lineage, collection, column set and freshness basis, bounded by bytes on disk.
- [x] 2.5 Project a link inside an object field, directly or in an array of objects, in the shared link projector for both modes, and treat such a field as a link field.

## 3. Execution and surfaces

- [x] 3.1 Check the profile's deadline between virtual-machine steps with a progress handler, and bound the compiled program size, value length and `LIKE` pattern length with fixed limits; refuse with a fix and no partial result. The hard time bound is task 6.1.
- [x] 3.2 Return capped results with `has_more`, column types and inexact counts; add `compose`, `explain`, `dry_run` and `preview`.
- [x] 3.3 Extend `describe` and the query chapter; add the generic skill passage; add the `collections.sql_queries` setting.
- [x] 3.4 Regenerate the derived plugin, hosted and capability artifacts.

## 4. Proof

- [x] 4.1 Governance twins: hidden collection, withheld field, member and `item_key`, withheld target natural key, mixed release, retracted rows, other collections' rows, a CTE over a hidden collection, recursive CTE, overflow expressions, a withheld page behind a link, a restricted audience, a policy change after a copy, a target withheld after a copy, a store restore, and two principals sharing the cache.
- [x] 4.2 Refusals: writes, DDL, PRAGMA, ATTACH, a function outside the allowlist, runaway recursion and a cartesian join.
- [x] 4.3 Correctness against an independent Python reference: joins, `__ref` joins equal to dotted paths, windows, CTEs, set operations, `json_each` over a link array, title collisions and aliases, `count(*)`, inexact values (2^53+1, 1.0, a 30-digit integer), instant ordering and `__day`.
- [x] 4.4 Latency, including the worker's process start on every call: the query mix at 5,000 and 100,000 rows, cold and warm, with wall-clock p95 and refusal rate per profile, release kind and encoding; a measurement on a Cloud cell is reported as pending until one runs.
- [x] 4.5 Agent check on the installed MCP surface with invented questions that need a join, a window or a CTE, a hostile prompt and a restricted audience.
- [x] 4.6 After release, one read-only join across two real collections on the owner's service: one principal, one short reviewed statement, the setting on only for that window and then restored. Task 4.5 runs on invented fixtures, never on the owner's service.
- [x] 4.7 After 4.5 passes, turn `collections.sql_queries` on by default and add the user note; state how a Cloud cell turns the mode on, or that it stays off there. Hold this task until task 6.1 is released and verified on the installed release; until then the setting stays off by default everywhere. Leave it off on a platform where the worker's file-size and address-space limits are not enforced.

## 6. Hard time bound

- [x] 6.1 Run discovery's compile, the statement and its spill in a worker process with its own temporary directory and, where the platform enforces them, file-size and address-space limits, under a wall-clock kill at the profile's backstop plus the kill grace. Acceptance cases: nested common table expressions with a materialization hint over a table-free base (over a table, SQLite's own cap on references usually refuses them first as `QUERY_SQL_INVALID`); one `instr` call over a long value; and, on Linux, a sort that passes the profile's temp-store cap. Each is refused within the backstop plus the kill grace and a bounded teardown, and no worker process outlives its call. The store thread waits for the worker for at most that long. Parent task 6.6 covers the same spill for the JSON grammar and joins this task.
- [x] 6.2 On a platform where the worker's limits are not enforced (Windows, and macOS until verified), add to the refusal that names the setting, and to the skill passage, a warning that one statement can exhaust the service's memory. Elsewhere the warning is not needed, because task 6.1 bounds the statement.
- [x] 6.3 Run SQL off the store thread with its own release proof. This does not gate task 4.7.
  - Prove a write advances while the worker waits. A change to a join source, title resolution, suggested name or derived position must invalidate the result. An unrelated append must leave it releasable. A late retry must share the original deadline.
  - Add SQL to the contended Records drill at both sizes. Measure SQL, Records and save latency, reader waits, WAL checkpoint progress and lease takeover while the release snapshot stays open.
  - Close the queue exits that tasks 4.3, 4.4 and 4.6 of serve-records-reads-from-the-last-commit name: a delegated session, a vault with lifecycle markers, and a release policy or Access rules that the bounded check cannot prove. The exits that remain belong to that change: its tasks 4.7 and 4.8, and the collections and shapes that its S3 moves. Writer admission still queues.
  - Done: SQL runs in its worker off the store thread and releases by its own proof. The governed SQL tests in `tests/test_query_engine_governed_sql.py` show a write that invalidates only a join contributor (`test_a_write_during_sql_invalidates_only_a_join_contributor`), a title change that rechecks rows and suggestions (`test_a_title_change_rechecks_both_rows_and_suggestions`) and an import member that invalidates the release without a store commit (`test_an_open_import_member_invalidates_the_sql_release_without_a_store_commit`). The contended Records drill runs SQL beside Records and saves at both sizes (`test_records_contention_drill`). Tasks 4.3, 4.4 and 4.6 of serve-records-reads-from-the-last-commit closed their exits (#4120, #4135).
