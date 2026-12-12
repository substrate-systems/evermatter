## ADDED Requirements

### Requirement: Recall carries the owner's dated agenda
Every recall that is not withheld SHALL carry an `agenda` block for the owner, whatever the turn resolves, except
as "The agenda states what it could not check" says for a vault that keeps its collections in files. Its
parts SHALL be `today`, `waiting` (status declares `awaits`, any date), `overdue` (past `due`, or past the end
of a window with no start), `next_days` (the next seven days) and `ended_open`. A row SHALL appear in the first
part, in that order, whose rule it meets.

#### Scenario: An untopical question gets the agenda
- **WHEN** the owner asks "What do I have on today?" and recent activity is all engineering work
- **THEN** the reply carries the agenda with that day's windows, awaited items, overdue items and the next seven
  days, each with its state and id

#### Scenario: An approval awaited beyond the horizon
- **WHEN** an open item in an `awaits` status is dated ten days ahead
- **THEN** it appears under `waiting`

#### Scenario: An item retracted from its plan
- **WHEN** a dated item or row is retracted
- **THEN** the next agenda does not list it

### Requirement: The agenda reads the owner's local day
`today` and the day bounds SHALL be the owner's local date in their `time_zone`. A `date` value SHALL be compared
with the local date. A `datetime` value SHALL be compared as a UTC instant against the bounds of the local day,
and one without an offset SHALL be read as UTC.

#### Scenario: Ahead of UTC
- **WHEN** the owner's zone is three hours ahead of UTC and an appointment starts at 23:30 local time
- **THEN** it appears under the local date on which it starts

#### Scenario: Behind UTC
- **WHEN** the owner's zone is America/New_York and an item's window is the date 12 December
- **THEN** the item is not listed as today on 11 December, whatever the UTC clock reads

### Requirement: Agenda rows are exact
Each agenda part SHALL carry an exact count. A row SHALL carry its title or label, its status or state value, its
dates and an id that the read and edit tools accept. A Planning item SHALL count only while its status class is
`open`; a status with no readable class SHALL be left out and named as unchecked. A Records row SHALL count unless
its `state` is in `closed_states`; such rows SHALL be counted as left out. Records rows SHALL never count as
overdue.

#### Scenario: An ended window is not overdue
- **WHEN** an open item's window, which has a start, ended yesterday and it has no `due`
- **THEN** it is counted under `ended_open` and not under `overdue`

#### Scenario: A cancelled appointment
- **WHEN** a declared appointment's `state` is in its collection's `closed_states`
- **THEN** no list shows it, and the block counts it as left out

#### Scenario: A status with no readable class
- **WHEN** an item's status is not in the Planning values the caller can read
- **THEN** the item is in no list, and the block names that status as unchecked

#### Scenario: An open-ended window
- **WHEN** an open item has `window_start` and no `window_end`
- **THEN** it is dated by its start day alone: it is listed on that day and never counts as ended

#### Scenario: A window with only an end
- **WHEN** an open item has `window_end` and no `window_start`
- **THEN** it is a due date: listed in next days within the seven days before its end day, in today on that day,
  and in overdue after it

### Requirement: The agenda states what it could not check
The agenda SHALL state the time zone it used, or that it used the UTC date. It SHALL name each declaring collection
that is warming, busy or unavailable, and each Planning collection that declares no dates. A vault that
keeps its collections in files has no date index and SHALL get no block; a store vault whose store cannot be read
SHALL get an unavailable one. It SHALL never present an unknown as an
empty list.

#### Scenario: Some collections live in files
- **WHEN** a store vault also holds a file-backed plan or a file-backed Records collection that declares `dated`
- **THEN** the agenda states that its counts cover the store and that it did not check file collections

#### Scenario: The Planning status registry could not be read
- **WHEN** the Planning status registry is unavailable
- **THEN** the agenda names the affected plans as unchecked and still shows the Records it could read

#### Scenario: A day with nothing dated
- **WHEN** nothing is dated for the day and nothing is waiting or overdue
- **THEN** the agenda says so plainly, still names what it could not check, and invents nothing

### Requirement: The agenda takes reserved, bounded room
The agenda's room SHALL be reserved before the packet body, capped at a quarter of `limit_chars` in serialized
JSON, and it SHALL hold at most 12 rows. Rows SHALL be kept in the order today, waiting,
overdue, next days, so next days is cut first. The block SHALL say how many rows were cut and in which
collections. When room is short, each list of names SHALL collapse to a count. Only the counts and what went
unchecked MAY exceed the cap, so the block never vanishes for lack of room.

#### Scenario: A full map still leaves the agenda its room
- **WHEN** the turn's map would fill the whole reply
- **THEN** the agenda keeps its reserved room, and the map is shortened

#### Scenario: The smallest budget
- **WHEN** a recall asks for `max_chars` 500
- **THEN** the agenda keeps its counts and says that rows were cut; nothing but its counts exceeds the cap

### Requirement: The agenda is read first
The agenda block SHALL follow `positions` and precede every other block. `user_summary` SHALL carry one line of
the agenda's counts. The compact reply SHALL keep the agenda, including its warming and unavailable states.
The hook SHALL shorten unchecked details before dropping known counts. If only a status line fits, the hook SHALL
still say whether the agenda is incomplete or unavailable.

#### Scenario: Order and summary
- **WHEN** a recall carries positions, an agenda and a map
- **THEN** the agenda follows the positions, precedes the map, and `user_summary` carries its counts

### Requirement: The limits agree with the agenda
The `limits` of a recall SHALL NOT say that Planning items were not read for a collection that the agenda read.
Because the agenda shows only a plan's dated and waiting items, `limits` SHALL say so for that plan and keep
the route to its other items.

#### Scenario: A plan the agenda read
- **WHEN** the agenda read a plan collection and the packet body did not
- **THEN** `limits` says the agenda shows only that plan's dated and waiting items, and names the tool for the rest

#### Scenario: The agenda compresses its plan names
- **WHEN** the agenda cannot name which reached plans it checked
- **THEN** `limits` says their coverage is unclear and gives the route to read them

### Requirement: Hook sessions carry the agenda
A client whose hook gives it recall context, and that skips `recall_context`, SHALL still receive the agenda's
counts line and its rows, within the hook's own size ceiling.

#### Scenario: A hook session asks what is on today
- **WHEN** a hook-driven session receives its session context
- **THEN** the context carries the agenda's counts and rows

### Requirement: Only the owner receives the agenda
The agenda SHALL reach only the owner audience.
- When the owner's connector has a ceiling, or the boundary read fails, the block SHALL say `available: false`
  with the reason.
- A caller who is not the owner SHALL receive no block.
- The final egress filter SHALL apply to the block.

#### Scenario: A shared reader
- **WHEN** a caller who is not the owner recalls
- **THEN** the reply carries no `agenda`

#### Scenario: An owner with a ceiling
- **WHEN** the owner's connector has a ceiling
- **THEN** the agenda says `available: false` with the reason
