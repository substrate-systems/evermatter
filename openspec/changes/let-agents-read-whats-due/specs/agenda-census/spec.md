## MODIFIED Requirements

### Requirement: The running service serves the whole agenda on REST only
The system SHALL provide the whole agenda in one reply on the REST surface only, at `POST /api/read_agenda` with no
inputs, listed as a service command. `read_agenda` SHALL NOT be listed as an MCP tool or be a registry CLI command, and agent
listings SHALL NOT offer it. An agent gets pages of the same read through `query_plan_items`.

#### Scenario: The MCP surface does not grow
- **WHEN** the MCP tools are listed
- **THEN** `read_agenda` is not among them

#### Scenario: The registry CLI does not offer it
- **WHEN** the product commands of the CLI surface are listed
- **THEN** `read_agenda` is not among them

## ADDED Requirements

### Requirement: An agent reads what is due across every plan
`query_plan_items` SHALL take `due`: the name of one part of the agenda, or `all` for every part but `open`. The reply
SHALL hold rows of that part from every collection that the census reads, in the order of the parts and by date within
a part. It SHALL apply the census's own rules for the owner, the access ceiling and the access boundary, with the same
refusal codes, before it opens the store. `due` beside a setting of a single plan SHALL be refused with the names of
the fields to leave out.

#### Scenario: Everything due in two plans
- **WHEN** the owner's agent calls `query_plan_items(due="all")` and two plans and a dated Records collection hold dated rows
- **THEN** one reply holds the rows of all three
- **AND** `counts` holds the exact count of every part, `open` included

#### Scenario: One part
- **WHEN** the agent calls `query_plan_items(due="overdue")`
- **THEN** the reply holds overdue rows alone, and `total` is the count of that part

#### Scenario: A connection with an access ceiling
- **WHEN** a connection that may not see the whole vault calls `query_plan_items(due="all")`
- **THEN** the reply refuses with `AGENDA_OWNER_ONLY`, no store read happens, and no title is in the reply

#### Scenario: A plan's filter beside due
- **WHEN** a call holds `due` and `collection`
- **THEN** it is refused, and the refusal says to leave out `collection`, or `due`

### Requirement: A due row holds what a change of it needs
Each row SHALL hold `collection` and `id` as `edit_plan_item`, or `edit_record` for a row of a Records collection, takes
them. The reply SHALL name the kind of rows of each served collection, the fields that hold their state and dates, and
the call that changes a row of each kind.

#### Scenario: A row is completed and another is moved
- **WHEN** the agent completes one returned plan row and sends a new date for another, with values from that reply alone
- **THEN** both edits commit
- **AND** the next reply no longer holds the first row, and holds the second under its new date

### Requirement: The pages of what is due drop nothing silently
A page SHALL follow the row limits and the reply bound of a plan query. A reply that leaves rows out SHALL say so with
`truncated: true` and SHALL carry a `continuation`. A continuation SHALL go on after the last served row, so a change to
a served row makes the next page skip none. A session stop SHALL end the page with a continuation, never as the last page, and SHALL be named in `unchecked`.

#### Scenario: A served row is completed between two pages
- **WHEN** the agent completes a row of the first page and then asks for the next one
- **THEN** the next page starts at the first row that was not served

#### Scenario: A page that would exceed the reply bound
- **WHEN** the rows of a page take more than the reply bound
- **THEN** the page ends early, at one row or more, and its continuation serves the rest

#### Scenario: The day changes between two pages
- **WHEN** a continuation from the day before is sent
- **THEN** the call is refused with `AGENDA_DAY_CHANGED`, and the refusal says to start from the first page

### Requirement: A page of what is due opens with its outcome
The reply SHALL begin with `user_summary`: the day, the counts, how much of the asked part the page holds and what was
not checked. `unchecked` SHALL name everything that the census names there.

A page SHALL also name in `unchecked` what no page can hold: a plan that declares no dates, and, when overdue rows are
asked for, each dated Records collection, whose past-dated rows are not listed. Such a page SHALL NOT say it is complete.

#### Scenario: A dated list holds an open row past its date
- **WHEN** the agent asks for `all` or `overdue`
- **THEN** `complete` is false, and `unchecked` and `user_summary` name the collection

#### Scenario: The store cannot be read
- **WHEN** the collection store is busy
- **THEN** the counts are null, `complete` is false, and `user_summary` says that the agenda could not be read
