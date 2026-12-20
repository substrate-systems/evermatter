## ADDED Requirements

### Requirement: A strong Records reach gives the records block its own bound

When the turn strongly reaches at least one readable Records collection, the `records` block SHALL be bounded by `records_max_chars`, counted in charged characters as `used_chars` is, and charged outside the packet's `used_chars`, as the skills catalogue is. No other lane SHALL give up room for it. A block that holds weak routes only SHALL stay inside `max_chars`.

#### Scenario: Full lanes still leave a strong reach its rows

- **WHEN** a turn routes to a Records collection through its claims, the map and the turn slice spend all the room they are given, and the agenda and capture policy are owed
- **THEN** the packet carries the collection's entry with rows

#### Scenario: A strong reach leaves the other lanes unchanged

- **WHEN** a turn strongly reaches a Records collection
- **THEN** the map, the turn slice and the leads equal those served for the same turn without the block, and the packet's charged characters grow by at most `records_max_chars`

#### Scenario: Weak routes stay inside the packet's room

- **WHEN** every Records collection reaches the turn only through weak routes
- **THEN** the block's headers are charged inside `max_chars`

### Requirement: A turn-resolved Entity's link to a collection is a strong route

A Records collection SHALL be strongly reached when the turn reaches it by exact title or alias, a claims match, a resolved anchor or a method fit, or when the page of an Entity that the turn resolves links to it. A link from any other served lead SHALL stay weak, and its entry SHALL be a header with the call.

#### Scenario: A resolved Entity links the collection

- **WHEN** the turn resolves an Entity page, and that page links to a Records collection
- **THEN** the collection is strongly reached, and its entry carries rows

#### Scenario: A link from another lead stays weak

- **WHEN** a served lead that is not a turn-resolved Entity page links to a Records collection
- **THEN** the collection's entry is a header with the call

### Requirement: A link to a withheld collection names nothing

A link to a collection that the caller may not read, or whose release cannot be decided in time, SHALL be as if absent: no entry, title, path or next step names the collection, and it does not make another collection's name ambiguous.

#### Scenario: A link to a collection the caller may not read

- **WHEN** a served page links to a collection that a rule withholds from the caller, whether the link is strong or weak
- **THEN** the reply is the one the caller would get if the collection did not exist

### Requirement: Served Records rows say what was left out and carry an edit id only for the unrestricted owner

The `records` block SHALL give a row an edit id, the id that `query_records` returns and `edit_record` accepts, only when the unrestricted owner reads it: the owner with RAW authority, on a connection that no connector boundary limits. The row SHALL be a store row that carries its age or a versioned file row; every other row SHALL carry none. An entry that leaves out rows SHALL lead with the count shown, the total or its absence, and the call to read by page.

#### Scenario: A truncated entry names its counts

- **WHEN** the block shows the unrestricted owner 5 of 9 rows of a store collection
- **THEN** the entry's lead says it shows 5 of 9 and names the call to read by page. Each shown row carries an id that `edit_record` accepts.

#### Scenario: Only the unrestricted owner gets an id

- **WHEN** another audience, or the owner through a connector that limits it, reads a store collection's rows
- **THEN** no served row carries an id, even a row that carries its age

#### Scenario: An edit to a hidden link leaves the preview unchanged

- **WHEN** only a link hidden from the reader changes
- **THEN** the reader's preview shows the same entry as before, and the owner's edit with the id from its own read is accepted

#### Scenario: A file row carries an id for the unrestricted owner alone

- **WHEN** the unrestricted owner and another audience read the rows of a versioned file collection
- **THEN** only the owner's rows carry ids, and the owner's edit by one of them is accepted

#### Scenario: A derived or dataset row carries no id

- **WHEN** the block serves the unrestricted owner rows of a derived collection or of a dataset collection
- **THEN** no served row carries an id

### Requirement: A cut Records read gives the records_query next step

When a strongly reached collection's entry carries no rows, or fewer rows than exist, `next_action.state` SHALL be `records_query`, unless `index_warming`, `ambiguous`, `method_reset`, `task_refresh`, `refresh_cut` or `review_due` applies. `records_query` SHALL take precedence over `method_selected`, `skill_check` and every later state. A surface that cannot call the Records query SHALL get no records move.

#### Scenario: A budget cut of task context still comes first

- **WHEN** a strongly reached collection's rows are cut and the budget also cut task context
- **THEN** `next_action.state` is `task_refresh`

#### Scenario: A surface without the Records query

- **WHEN** a strongly reached collection's rows are cut on a surface that cannot call the Records query
- **THEN** `next_action` carries no records move

### Requirement: The records_query move carries the full call

The `records_query` move's `tool` and `args` SHALL hold the surface's full Records query call: the collection and, when the read reached the rows, the read's columns and order. It SHALL leave the page size to the query. Its `say` SHALL tell the agent to run the call before it says what the collection records. While a strong reach exists, the activation SHALL keep the next action's full room until the `records` block is charged.

#### Scenario: Rows cut by the block's bound give the query

- **WHEN** a strongly reached collection's rows exceed the block's bound and the catalogue is listed on the same turn
- **THEN** `next_action.state` is `records_query`, and its `args`, run as given, return the rows the entry would have shown, then the rows it left out, with the same columns, subject to the query’s row size limit

#### Scenario: A selected row exceeds the query limit

- **WHEN** the first selected store row exceeds the page limit before recall shortens its values
- **THEN** recall reports the read as unavailable and says to request fewer columns
- **AND** a query that reaches an oversized row at the start of any page reports the size limit

#### Scenario: An oversized row follows the preview

- **WHEN** a selected row beyond the preview exceeds the query limit
- **THEN** the lead describes paging without promising every row will fit
- **AND** the query returns the preceding rows and a continuation before reporting the size limit on the next page

### Requirement: A collection served whole is not called partly read

When the `records` block serves every row and value of every collection that the turn reached, and the recall was incomplete, `limits` SHALL say that the reply holds every row of those collections. It SHALL still point at `query_records` for what the person has beyond those rows. It SHALL NOT say that recall served only their newest rows.

#### Scenario: Every row is in an incomplete recall

- **WHEN** the block serves all five rows of the only reached collection and other leads did not fit the reply
- **THEN** `limits` says that the reply holds every row of that collection, and points at `query_records` for anything beyond those rows

### Requirement: Served Records rows say how current they are

A row that the `records` block serves SHALL carry `changed` under the row-age rules of the `records` capability, or state that its age is unknown. The entry sentence SHALL name at most the three most recently changed served rows whose date-passed note fires, under the same rules, and SHALL count the rest. A date that the row shows in its key SHALL fire the note as a date value does.

#### Scenario: Many passed dates are capped
- **WHEN** five served rows carry a date-passed note
- **THEN** the entry sentence names the three most recently changed and says two more carry the note

#### Scenario: A derived collection's ages are unknown

- **WHEN** the block serves rows of a derived collection, whose rows keep no write time in the store
- **THEN** the entry states once that their ages are unknown, and no row carries `changed`

#### Scenario: A held-back link is named as the reason

- **WHEN** a reader who reads every field, but from whom egress may hold back a link, reads a collection with a link field
- **THEN** no row carries `changed`, and the entry says that a link that may be held back is the reason

#### Scenario: A date passed since the row last changed

- **WHEN** a served row's `date` field holds a value that passed yesterday, and the row last changed last month
- **THEN** the entry sentence names the row, the field, its value and the row's last change, and does not say that it renewed or ended
