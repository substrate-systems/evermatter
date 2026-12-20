# agenda-census Specification

## Purpose

The agenda census gives a script on the owner's machine the whole agenda in one answer, read through the running service within a deadline. The script never opens the vault itself. Each part is named and counted, and an unread or partial part says so.

## Requirements

### Requirement: The running service serves the whole agenda on REST only
The system SHALL provide `read_agenda` on the REST surface only, at `POST /api/read_agenda`, listed as a service
command. It SHALL NOT be an MCP tool or a registry CLI command, and agent listings SHALL NOT offer it. It SHALL
take no inputs and answer in one reply.

#### Scenario: The MCP surface does not grow
- **WHEN** the MCP tools are listed
- **THEN** `read_agenda` is not among them

#### Scenario: The registry CLI does not offer it
- **WHEN** the product commands of the CLI surface are listed
- **THEN** `read_agenda` is not among them

### Requirement: The census reply states its time, day and coverage
A `read_agenda` success SHALL carry `as_of` as an ISO UTC instant, `day` with its date and time zone, `complete`,
`unchecked`, `coverage`, exact `counts` per part, `row_schema` and `rows`. `rows` and `coverage` SHALL be null, and
`counts` SHALL hold null for every part, when the read stopped before its counts were done or the store could not be read. `row_schema` SHALL list the
parts in order, the row kinds, the state classes and the meaning of `last_change_age_s`.

#### Scenario: A full read of a small agenda
- **WHEN** the owner's store holds two plans and one dated Records collection, all ready, and every collection
  declares `follow_up` with `deferred_until`
- **THEN** the reply has `complete: true`, an empty `unchecked` list and every agenda row
- **AND** each count equals the number of rows in its part

#### Scenario: No time zone is set
- **WHEN** the owner has no time zone setting
- **THEN** `day` names the UTC date and says that no time zone is set

### Requirement: Coverage names each Records collection's window
Each Records collection's entry in `coverage` SHALL state that rows dated today and in the next seven days are
served and past-dated rows are not.

#### Scenario: A Records collection's window
- **WHEN** a dated Records collection holds an open booking dated yesterday and one dated tomorrow
- **THEN** the census serves the booking dated tomorrow and not the one dated yesterday
- **AND** `coverage` names the collection's served window

### Requirement: Each census row has a stable id and its follow-up facts
Each row SHALL carry `id`, made of the collection id and the row's stable `part_head`, and `part_id`, the full
versioned id. It SHALL carry `title`, `row_kind`, `collection_id`, `collection`, `part`, `state`, `state_class`,
`starts`, `ends`, `due`, `commitment`, `horizon`, `owner_key`, `deferral` and `last_change_age_s`. `state` SHALL
be the stored value. `ends` SHALL carry its value even when it equals `starts`. A value that is unknown SHALL be
null, never zero or an empty list.

#### Scenario: An edit keeps the id
- **WHEN** the owner edits a plan item's title between two census reads
- **THEN** the row's `id` is the same in both replies and its `part_id` differs

#### Scenario: Last change age
- **WHEN** a row was last written, by an edit or an import, at a known commit time
- **THEN** `last_change_age_s` is the whole seconds from that commit time to `as_of`

#### Scenario: A write during the census
- **WHEN** a write commits while the census reads the store
- **THEN** no row has a `last_change_age_s` below zero, because `as_of` follows every write that the read holds

#### Scenario: A plan row's state
- **WHEN** a plan item has the status `waiting`, whose registry class is `open`
- **THEN** the row has `state: "waiting"` and `state_class: "open"`

#### Scenario: A Records row with no state role
- **WHEN** a dated Records collection declares no state role
- **THEN** its rows have `state_class: null`

#### Scenario: A one-day window
- **WHEN** a booking starts and ends on the same date
- **THEN** its row carries that date in both `starts` and `ends`

### Requirement: Plan rows carry their triage values with registry attributes
A plan row SHALL carry `commitment` and `horizon`, each as its stored value with the attributes that the
Planning values registry holds for it. The census SHALL pass the attributes through and SHALL NOT map a value to
a meaning. Records rows SHALL carry null for both.

#### Scenario: Agreed work
- **WHEN** a plan item has `commitment: committed` and `horizon: week`
- **THEN** its row carries `commitment: {value: "committed", attributes: {agreed: true}}` and
  `horizon: {value: "week", attributes: {}}`

#### Scenario: A candidate
- **WHEN** a plan item has `commitment: uncommitted`
- **THEN** its row carries `commitment: {value: "uncommitted", attributes: {agreed: false}}`

### Requirement: The census lists every open plan item
The census SHALL serve each row in the first part whose rule it meets, in the recall agenda's order: today,
waiting, overdue, the next seven days and ended but open. It SHALL serve every other open plan item in the part
`open`. A plan that declares no dates SHALL NOT make the reply incomplete. `coverage` SHALL name it.

#### Scenario: An undated open item
- **WHEN** a plan item is open, not awaited and has no dates
- **THEN** the census serves it in part `open`

#### Scenario: A plan with no date declaration
- **WHEN** a plan declares no dates and holds open items
- **THEN** its items are served in part `open`, `coverage` names the plan, and `complete` stays true

### Requirement: Rows with no delivery state are coverage, not unchecked
A plan row with no status, such as an area, SHALL NOT be served and SHALL NOT appear in `unchecked`. `coverage`
SHALL count such rows per plan. They SHALL NOT make `complete` false.

#### Scenario: A plan holds an area
- **WHEN** a plan holds one area and one open work item
- **THEN** the census serves the work item, `coverage` counts one row with no delivery state for that plan, and
  `complete` is true

### Requirement: One reply holds the census up to a row cap
The census SHALL answer in one reply, with no cursor. Rows SHALL be ordered by part, then by the start, due date
or end, then by row id. A reply SHALL hold at most 2,000 rows. When more rows qualify, the reply SHALL serve
every row of the parts before the cut, and in the part where the cut falls, rows of its collections in
collection-id order up to the cap. It SHALL set `complete: false`, name `truncated` and keep every count exact.

#### Scenario: More rows than the cap
- **WHEN** 2,001 open rows qualify
- **THEN** the reply holds 2,000 rows, `complete` is false, `unchecked` names `truncated`, and the counts add up
  to 2,001

#### Scenario: Exactly the cap
- **WHEN** 2,000 open rows qualify
- **THEN** the reply holds all of them and `unchecked` does not name `truncated`

### Requirement: The census names everything it did not check
`complete` SHALL be true only when every row of every store collection on the agenda was read and served. Each
`unchecked` entry SHALL name its reason and, where one applies, its collection. A warming, busy or unavailable
collection, a file collection, a failed file discovery, a status with no readable class, a cut at the cap, a
read session that times out or reaches its cost limit, or a whole-store failure SHALL make `complete` false.

#### Scenario: A collection is warming
- **WHEN** one collection's date index is still building
- **THEN** `complete` is false and `unchecked` names that collection with reason `warming`

#### Scenario: No file collections
- **WHEN** the vault keeps every collection in the store
- **THEN** no `unchecked` entry concerns file collections

#### Scenario: A plan kept in a file
- **WHEN** the vault also keeps a plan in files
- **THEN** `complete` is false and `unchecked` names that plan with reason `file_collection`

#### Scenario: Statuses with no class in two plans
- **WHEN** two plans each hold a status that the Planning registry does not classify
- **THEN** `unchecked` holds one `unclassed_status` entry per status and plan, each naming its plan

### Requirement: The census counts before it titles rows
The census SHALL count each part per collection before it titles any row. It SHALL then walk the parts in the
agenda's order and, within a part, the collections in collection-id order, titling each part of a collection only
while the cap allows, until it holds 2,000 rows plus one, so that it never titles more.

#### Scenario: An agenda past the cap
- **WHEN** 2,500 rows qualify across three collections, 600 of them dated and 1,900 in part `open`
- **THEN** the census titles at most 2,001 rows, serves all 600 dated rows, cuts in part `open`, and keeps each
  count exact

### Requirement: A read that stops early serves the parts it titled
When the read session's deadline passes after the counts, the census SHALL serve the rows it titled, SHALL name
each part of a collection whose rows it did not title with `session_timeout`, its collection and its part, and
SHALL keep the exact counts. `QUERY_COST_LIMIT` SHALL stop the read the same way, with `session_cost_limit`. A
deadline that passes while a collection is admitted SHALL be named `session_timeout`, never `busy`. A stop before
the counts are done SHALL serve null rows.

#### Scenario: The read session times out after the dated parts
- **WHEN** the read passes its session's time bound after it titled every dated part, before part `open`
- **THEN** the reply is a success with `complete: false` and every dated row
- **AND** `unchecked` names part `open` of each collection with `session_timeout`, and every count is exact

#### Scenario: The read reaches its cost limit
- **WHEN** the read reaches its session's cost limit after it titled part `today` of both of two collections
- **THEN** the reply serves those rows, and `unchecked` names each later part that holds rows, per collection,
  with `session_cost_limit`

#### Scenario: The read session times out before the counts are done
- **WHEN** the read passes its session's time bound before it has counted every collection
- **THEN** the reply is a success with `complete: false`, `unchecked` naming `session_timeout` for the whole
  store, null rows, a null count for every part and null coverage

### Requirement: Follow-up roles that are missing or invalid are coverage
A collection with no `follow_up` declaration SHALL serve `owner_key: null` and `deferral: null` on its rows, and
`coverage` SHALL name it with `no_owner_role`. A declaration without `deferred_until` SHALL be named in
`coverage` with `no_deferral_role`. A stored `follow_up` declaration that is invalid SHALL serve its rows with
null owner values, and `coverage` SHALL name it with `invalid_follow_up`. None of these SHALL make `complete`
false. A `link` field SHALL NOT serve as the owner.

#### Scenario: Owner values from a declaration
- **WHEN** a plan declares `follow_up: {owner: assignee, deferred_until: snooze_until}` and an item has
  `assignee: contractor` and `snooze_until: 2026-12-20`
- **THEN** the row has `owner_key: "contractor"` and `deferral: {until: "2026-12-20", words: null}`

#### Scenario: No declaration
- **WHEN** a plan declares no `follow_up`
- **THEN** its rows have `owner_key: null` and `deferral: null`, `coverage` names the plan with
  `no_owner_role`, and `complete` is unchanged

#### Scenario: A stored invalid declaration
- **WHEN** a stored plan manifest carries a `follow_up` that names a missing field
- **THEN** its rows are served with null owner values, `coverage` names the plan with `invalid_follow_up`, and
  `complete` is unchanged

### Requirement: Only the owner reads the census
`read_agenda` SHALL refuse every caller that is not the owner with unrestricted access with
`AGENDA_OWNER_ONLY`, before it opens the store. A connector ceiling SHALL refuse with that code. An access
boundary that cannot be read SHALL refuse with `AGENDA_BOUNDARY_UNREADABLE`.

#### Scenario: A guest calls the REST route
- **WHEN** a guest principal posts to `/api/read_agenda`
- **THEN** the reply is `{success: false, error: {code: "AGENDA_OWNER_ONLY", ...}}` and no store read happens

#### Scenario: An unreadable boundary
- **WHEN** the owner posts and the vault's access boundary cannot be read
- **THEN** the reply refuses with `AGENDA_BOUNDARY_UNREADABLE` and no store read happens

#### Scenario: The local listener's token
- **WHEN** a script posts with the local token on the local listener
- **THEN** the call runs as the owner

### Requirement: Recall and the census read the agenda once
Recall's agenda block and the census SHALL use one reading of the part rules. Recall SHALL keep its row caps and
its reserve. For one store and one day, recall's counts SHALL equal the census counts of the same parts.

#### Scenario: Counts agree
- **WHEN** recall and the census read the same store at the same instant
- **THEN** each of recall's counts equals the census count of that part

#### Scenario: Recall keeps its caps
- **WHEN** the store holds twenty rows for today
- **THEN** recall's block shows at most twelve rows and counts twenty, and the census serves all twenty

#### Scenario: Recall keeps its file sentence
- **WHEN** recall reads the agenda of a store vault
- **THEN** its counts line still ends "File collections, if present, were unchecked."
