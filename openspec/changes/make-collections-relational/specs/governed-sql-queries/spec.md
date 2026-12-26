## MODIFIED Requirements

### Requirement: Relations are named by title and by a stable alias

Readable store-backed Records and Planning collections SHALL answer to `ref:<collection id>` without a title lookup, and to their title, both allowed in one statement. SQL SHALL exclude missing titles, titles SQL text cannot hold, titles containing `@` (saved views), and titles shared by readable collections ignoring case. It SHALL also exclude titles starting with `sqlite_`, matching an alias or another relation's `<name>:text` companion, or naming a SQLite table-valued function.

#### Scenario: Duplicate titles

- **WHEN** a caller can read two collections titled `Notes` and `notes`
- **THEN** neither title names a relation, both aliases do, and a description of either relation reports the title collision

#### Scenario: An exact title in a large catalogue

- **WHEN** a caller queries a unique usable title and the routing proof and read snapshot share a head
- **THEN** the query uses the ownership proof's title index and checks the caller's access to its matches without a second catalogue scan

#### Scenario: An unrelated row write while a query is queued

- **WHEN** a row write advances the store head after the routing proof and leaves the declarations and access unchanged
- **THEN** the query checks the declarations in its read snapshot, reuses their title index, and gives the same result

#### Scenario: A title with an at sign

- **WHEN** a caller can read a collection titled `Batches@2026`
- **THEN** that title names no relation, its `ref:` alias does, and a statement that names `Batches@2026` resolves it only as a saved view
