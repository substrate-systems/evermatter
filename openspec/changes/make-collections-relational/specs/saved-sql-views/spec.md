## ADDED Requirements

### Requirement: A formula is saved once, as a view on the collection it reports on

`manage_memory` `records.save_view` SHALL take `collection`, `name`, `sql`, `description` and an optional `automatic`. It SHALL compile `sql` with governed SQL discovery under the saver's admission, refusing a statement that does not compile with governed SQL's own repair. It SHALL store `views.<name>` with `sql`, `description` and `reads`, the collection ids and columns that discovery found, through the ordinary revise, within the collection's limit of 32 saved views.

#### Scenario: A yield formula is saved
- **WHEN** an agent saves `yield` on a batches collection with a statement over `"ref:<batches id>"` that computes a percentage
- **THEN** the manifest holds `views.yield` with the statement, its description and its read set, and the reply names the view

### Requirement: An unasked save follows the capture setting

A save that the user asked for SHALL proceed under every `proactive_capture` setting. A save the agent starts unasked SHALL carry `automatic: true` and follow the disposition that `new_fields` follows: under `silent` it saves; under `advisory` or `off` it SHALL be refused before anything compiles or is written. The refusal SHALL carry the proposed view and say to propose it to the user, then save it without `automatic` once the user confirms.

#### Scenario: An unasked save under advisory capture
- **WHEN** `proactive_capture` is `advisory` and an agent saves `yield` with `automatic: true`
- **THEN** the save is refused, nothing is written, and the refusal holds the proposed view and says to propose it to the user

### Requirement: Only records.save_view writes a view's statement and read set

A view's `reads` SHALL always be the read set that governed SQL discovery computed for its `sql` when `records.save_view` saved it. No other write SHALL add a SQL view or change the `sql` or `reads` of one, and each such write SHALL be refused with `INVALID_SAVED_VIEW`, naming `views.<name>` and `records.save_view`. Other writes MAY keep a view as stored, change its description or remove it.

#### Scenario: A revise brings its own read set
- **WHEN** a writer revises a collection to add a SQL view whose `reads` names a column of another collection
- **THEN** the revise is refused with `INVALID_SAVED_VIEW`, naming the view and `records.save_view`, and the manifest is unchanged

#### Scenario: A description changes
- **WHEN** a writer revises a collection and changes only the description of `yield`
- **THEN** the revise is stored, and `yield` keeps its statement and read set

### Requirement: Every manifest write refuses a changed statement

A revise and its validation, a create and its validation, a frontmatter field edit of `views`, a write of a manifest page, a new manifest page, and edit-back of a manifest view SHALL each apply the `INVALID_SAVED_VIEW` refusal; edit-back SHALL hold the edit. A file collection SHALL hold no SQL view, since governed SQL reads only store collections. Because `records.save_view` is refused while governed SQL is off, no write stores a SQL view's statement while it is off.

#### Scenario: A page write changes a statement
- **WHEN** a writer rewrites the manifest page with a different `sql` for the saved view `yield`
- **THEN** the write is refused, and `yield` keeps its stored statement and read set

#### Scenario: A note that is not a manifest
- **WHEN** a writer edits the `views` field of a note that is not a collection manifest, giving an entry a `sql` key
- **THEN** the edit is stored as sent, since only a manifest holds saved views

### Requirement: A saved view names its relations by id

`records.save_view` SHALL refuse a statement that names any relation by title, and the refusal SHALL list for each title the `ref:<collection id>` alias that discovery resolved it to. The server SHALL NOT parse or rewrite the statement's text.

#### Scenario: A title in the body
- **WHEN** an agent saves a statement that names a collection by its title
- **THEN** the save is refused, and the refusal lists the `ref:` alias to use for that title

### Requirement: A save replaces only a view its saver can compile

A `records.save_view` that names an existing view SHALL replace it only when that view is a SQL view whose `sql` and `reads` the saver is shown, by the rule that decides who sees them, and that compiles for the saver or is stale to it; otherwise it SHALL get the reply for a name that a view already holds, naming nothing in the view.

#### Scenario: A partial reader cannot overwrite a view
- **WHEN** a caller who cannot read a collection that the view `yield` reads saves another `yield` on the same host
- **THEN** the save is refused and `yield` is unchanged

### Requirement: A writer keeps a view it cannot see as stored

A revise, a field edit of `views` and a manifest page write SHALL carry forward a view whose statement is withheld from the writer only as stored or as a page read shows it. Any other change, removal or rename of that view SHALL get the reply for a view that does not exist.

#### Scenario: A partial writer revises from its page read
- **WHEN** a writer from whom the statement of `fed` is withheld adds a field with a revise built from its page read
- **THEN** the revise is stored, and `fed` keeps its statement and read set

#### Scenario: A partial writer removes a view it cannot see
- **WHEN** the same writer revises the host without `fed`
- **THEN** the revise is refused with the reply for a view that does not exist, and `fed` is unchanged

### Requirement: A view has one name in SQL

A view name SHALL be an identifier of at most 64 characters. Governed SQL SHALL read a relation name that contains `@` as `<view>@<host title>` or `<view>@ref:<host id>`, split at the first `@`, and SHALL resolve it only to a view; a collection whose title contains `@` stays reachable by its `ref:` alias. A view body SHALL name another view as `<view>@ref:<host id>`. Near-match candidates SHALL NOT list a view.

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

A view SHALL return only the rows and fields that the caller can read through its relations. When any part of a view's body cannot compile for the caller, because a relation or column is withheld, missing or invalid, the reply SHALL equal the reply for a view that does not exist, with no database message and no near-match.

#### Scenario: A view over a withheld collection
- **WHEN** a caller who cannot read one collection that a view reads runs the view, and its twin runs a view name that does not exist
- **THEN** both replies are the same, and neither names the withheld collection

### Requirement: A read set is checked against the caller before the store

Before any check of whether what a view reads still exists, a caller from whom anything in the vault is withheld SHALL get the reply for a view that does not exist, unless it reads every collection that `reads` names and, in each, every column named there, or the collection with every field it declares.

#### Scenario: A read set names a field of a withheld collection
- **WHEN** a view's `reads` names a column of a collection withheld from the caller, and the caller runs it
- **THEN** the reply equals the reply for a view that does not exist, whether or not that column exists

### Requirement: A view's statement is shown only to a caller who reads all it reads

A view's `sql` and `reads` SHALL be shown, by inspect, by a read of the manifest page and in any manifest text a reply hands back, only to a caller from whom nothing in the vault is withheld, or to one that reads the host and every collection that `reads` names with every field each declares. Any other caller SHALL see the view's name, relation and description only. Only a caller who can read the host manifest SHALL see that a view exists.

#### Scenario: A partial reader inspects a collection
- **WHEN** a caller who reads the host whole but not a collection that the view `fed` reads inspects the host
- **THEN** `fed` is listed with its name, relation and description, and without its `sql` and `reads`

### Requirement: A saved view stays valid as its collections change

Manifest load SHALL validate a SQL view against its stored `reads` without the SQL worker. A revise that removes or retypes a column that a view of the same collection reads SHALL be refused, naming the view.

#### Scenario: Removing a column a view reads
- **WHEN** an owner revises a collection to remove `salt`, which its view `yield` reads
- **THEN** the revise is refused, naming `yield`

### Requirement: A saved SQL view stays in the store

A domain-pack export SHALL leave every SQL view out of each collection it writes, whoever exports, with the view's description, statement and read set; JSON views stay. A store export back to files SHALL block a collection that holds a SQL view and name each such view to remove first.

#### Scenario: A pack of a collection with a SQL view
- **WHEN** the owner exports a pack holding Batches, whose view `fed` reads Sites
- **THEN** the pack's Batches manifest has no `fed`, and no part of the pack names Sites or holds `fed`'s statement

#### Scenario: A store export of a collection with a SQL view
- **WHEN** the owner previews an export of the store to files, and one collection holds the SQL view `counted`
- **THEN** that collection is blocked with a reason that names `views.counted`, and nothing is written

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

#### Scenario: A cell with SQL off
- **WHEN** a Hosted cell without the SQL opt-in, or a Cloud cell that turned SQL off, runs `options.view` for a SQL view
- **THEN** the reply is governed SQL's unavailable reply naming `collections.sql_queries`

### Requirement: A view runs by name from its collection

`query_records` with `collection` and `options.view` naming a SQL view SHALL run that view. It SHALL page like any other query: `limit`, from 1 to the largest page a query takes, caps the rows of one reply, and a reply with more rows SHALL return a `continuation` that the next call sends with the same `collection` and `options.view` to read the following rows. No other query argument SHALL go with a SQL view.

#### Scenario: Running a view by name
- **WHEN** an agent calls `query_records` with `collection: "Batches"` and `options.view: "yield"`
- **THEN** the reply holds the rows of `yield`, with the same columns as `SELECT * FROM "yield@Batches"`

#### Scenario: Paging a view
- **WHEN** an agent runs `yield` by name with `limit: 1` and then sends the reply's `continuation`
- **THEN** the first reply holds the first row and a continuation, and the second holds the next row

#### Scenario: A limit past the largest page
- **WHEN** an agent runs `yield` by name with a `limit` larger than the largest page a query takes
- **THEN** the call is refused with `INVALID_RECORD_QUERY`, naming the largest page and `continuation`
