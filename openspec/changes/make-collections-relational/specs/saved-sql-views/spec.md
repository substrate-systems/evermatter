## ADDED Requirements

### Requirement: A formula is saved once, as a view on the collection it reports on

`manage_memory` `records.save_view` SHALL take `collection`, `name`, `sql` and `description`. It SHALL compile `sql` with governed SQL discovery under the saver's admission, refusing a statement that does not compile with governed SQL's own repair. It SHALL store `views.<name>` with `sql`, `description` and `reads`, the collection ids and columns that discovery found, through the ordinary revise, within the collection's limit of 32 saved views. Silent `proactive_capture` SHALL allow the save.

#### Scenario: A yield formula is saved
- **WHEN** an agent saves `yield` on a batches collection with a statement over `"ref:<batches id>"` that computes a percentage
- **THEN** the manifest holds `views.yield` with the statement, its description and its read set, and the reply names the view

### Requirement: A saved view names its relations by id

`records.save_view` SHALL refuse a statement that names any relation by title, and the refusal SHALL list for each title the `ref:<collection id>` alias that discovery resolved it to. The server SHALL NOT parse or rewrite the statement's text.

#### Scenario: A title in the body
- **WHEN** an agent saves a statement that names a collection by its title
- **THEN** the save is refused, and the refusal lists the `ref:` alias to use for that title

### Requirement: A save replaces only a view its saver can compile

A `records.save_view` that names an existing view SHALL replace it only when that view compiles for the saver; otherwise it SHALL get the reply for a name that a view already holds, naming nothing in the view.

#### Scenario: A partial reader cannot overwrite a view
- **WHEN** a caller who cannot read a collection that the view `yield` reads saves another `yield` on the same host
- **THEN** the save is refused and `yield` is unchanged

### Requirement: A view has one name in SQL

A view name SHALL be an identifier of at most 64 characters. Governed SQL SHALL read a relation name that contains `@` as `<view>@<host title>` or `<view>@ref:<host id>`, split at the first `@`. A view body SHALL name another view as `<view>@ref:<host id>`.

#### Scenario: A name with an at sign
- **WHEN** a statement reads `"yield@ref:<batches id>"`
- **THEN** governed SQL resolves it to the view `yield` on that collection

### Requirement: A saved view is a relation in every statement

Governed SQL SHALL compile a view's body as a temporary view through the sandbox's authorizer and limits, and resolve the body's relations in the same discovery loop under the caller's admission. Views SHALL nest at most four deep and a cycle SHALL be refused. No resolution SHALL be cached across calls. A refusal for a program that is too large SHALL name the saved views it compiled.

#### Scenario: A statement selects from a view
- **WHEN** an agent runs `SELECT * FROM "yield@Batches"`
- **THEN** the rows are the view's rows under the agent's own admission

#### Scenario: A view that reads itself through another view
- **WHEN** view `a` selects from view `b` and `b` selects from `a`
- **THEN** a statement that reads `a` is refused, naming the cycle

### Requirement: A saved view never reveals what it reads to a caller who cannot read it

A view SHALL return only the rows and fields that the caller can read through its relations. When any part of a view's body cannot compile for the caller, because a relation or column is withheld, missing or invalid, the reply SHALL equal the reply for a view that does not exist, with no database message and no near-match. A view's `sql` and `reads` SHALL be returned only to a caller for whom the view compiles. Only a caller who can read the host manifest SHALL see that a view exists.

#### Scenario: A view over a withheld collection
- **WHEN** a caller who cannot read one collection that a view reads runs the view, and its twin runs a view name that does not exist
- **THEN** both replies are the same, and neither names the withheld collection

### Requirement: A saved view stays valid as its collections change

Manifest load SHALL validate a SQL view against its stored `reads` without the SQL worker. A revise that removes or retypes a column that a view of the same collection reads SHALL be refused, naming the view.

#### Scenario: Removing a column a view reads
- **WHEN** an owner revises a collection to remove `salt`, which its view `yield` reads
- **THEN** the revise is refused, naming `yield`

### Requirement: A stale view names only what its caller can read

A view whose `reads` lost a column or collection SHALL NOT run. A caller from whom nothing surviving in the host or `reads` is withheld SHALL see it as stale, or, when a collection in `reads` was deleted, only a caller from whom nothing in the vault is withheld; any other caller SHALL get the unknown-view reply. Stale diagnostics SHALL name only collections and columns the caller can read. A deleted collection or column SHALL be named only to a caller from whom nothing in the vault is withheld.

#### Scenario: The owner sees a broken view
- **WHEN** a collection that the view `yield` reads is deleted and the vault owner runs `yield`
- **THEN** the view does not run, and the reply says it is stale and names the deleted collection

#### Scenario: A partial reader learns nothing about a deleted collection
- **WHEN** the same collection was withheld from a caller who can read the host, and that caller runs `yield` after the delete
- **THEN** the reply is the unknown-view reply

### Requirement: Saved views follow the governed SQL setting

When governed SQL is off, saving and running a SQL view SHALL return governed SQL's own unavailable reply with the setting that turns it on. JSON saved views SHALL be unaffected.

#### Scenario: Cloud without SQL
- **WHEN** a Cloud cell without the SQL opt-in runs `options.view` for a SQL view
- **THEN** the reply is governed SQL's unavailable reply naming `collections.sql_queries`

### Requirement: A view runs by name from its collection

`query_records` with `collection` and `options.view` naming a SQL view SHALL run that view. A relation name with `@` SHALL resolve only to a view; a collection whose title contains `@` stays reachable by its `ref:` alias. Near-match candidates SHALL NOT list a view.

#### Scenario: Running a view by name
- **WHEN** an agent calls `query_records` with `collection: "Batches"` and `options.view: "yield"`
- **THEN** the reply holds the rows of `yield`, with the same columns as `SELECT * FROM "yield@Batches"`
