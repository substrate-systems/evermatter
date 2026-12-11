## ADDED Requirements

### Requirement: Recall carries the owner's dated agenda
Every recall that is not withheld SHALL carry an `agenda` block for the owner, whatever the turn resolves. Its
parts SHALL be `today` (dated on the owner's local date), `waiting` (open items whose status declares `awaits`
and rows whose state is in `awaiting_states`, any date), `overdue` (open items past `due`), `next_days` (the next seven days) and `ended_open`.

#### Scenario: An untopical question gets the agenda
- **WHEN** the owner asks "What's on my hands today?" and recent activity is all engineering work
- **THEN** the reply carries the agenda with that day's windows, awaited items, overdue items and the next seven
  days, each with its state and id

#### Scenario: A leave request pending approval
- **WHEN** a declared leave row dated ten days ahead has a state listed in `awaiting_states`
- **THEN** it appears under `waiting`

#### Scenario: An approval awaited beyond the horizon
- **WHEN** an open item in an `awaits` status is dated ten days ahead
- **THEN** it appears under `waiting`

#### Scenario: The local day, not UTC
- **WHEN** the owner's zone is three hours ahead of UTC and an appointment starts at 23:30 local time
- **THEN** it appears under the local date on which it starts

### Requirement: Agenda rows are exact
Each agenda part SHALL carry an exact count. A row SHALL carry its title or label, its status or state value, its
dates and an id that the read and edit tools accept. An item SHALL count as open only while its status class is
`open`. An ended window SHALL NOT count as overdue. Records rows SHALL never count as overdue. A row whose `state`
is in `closed_states` SHALL be left out and counted. An open-ended window SHALL be dated by its start.

#### Scenario: An ended window is not overdue
- **WHEN** an open item's window ended yesterday and it has no `due`
- **THEN** it is counted under `ended_open` and not under `overdue`

#### Scenario: A cancelled appointment
- **WHEN** a declared appointment's `state` is in its collection's `closed_states`
- **THEN** no list shows it, and the block counts it as left out

### Requirement: The agenda states what it could not check
The agenda SHALL state the time zone it used, or that it used the UTC date. It SHALL name each declaring collection
that is warming, busy or unavailable, and the Planning collections that declare no dates. It SHALL never present
an unknown as an empty list.

#### Scenario: A day with nothing dated
- **WHEN** nothing is dated for the day and nothing is waiting or overdue
- **THEN** the agenda says so plainly, still names what it could not check, and invents nothing

### Requirement: The agenda takes reserved, bounded room
The agenda's room SHALL be reserved before the packet body is built, capped at one quarter of `limit_chars`, with
at most 12 rows. Rows SHALL be cut in the order today, waiting, overdue, next days, and the block SHALL say how
many were cut and in which collections. When room is short, every list of names SHALL collapse to a count. The
block SHALL never exceed its cap.

#### Scenario: A full map still leaves the agenda its room
- **WHEN** the turn's map would fill the whole reply
- **THEN** the agenda keeps its reserved room, and the map is shortened

#### Scenario: The smallest budget
- **WHEN** a recall asks for `max_chars` 500
- **THEN** the agenda keeps its counts, says that rows were cut, and stays within its cap

### Requirement: The agenda is read first
The agenda block SHALL follow `positions` and precede every other block. `user_summary` SHALL carry one line of
the agenda's counts. The compact reply SHALL keep the agenda, including its warming and unavailable states.

#### Scenario: Order and summary
- **WHEN** a recall carries positions, an agenda and a map
- **THEN** the agenda follows the positions, precedes the map, and `user_summary` carries its counts

### Requirement: Only the owner receives the agenda
The agenda SHALL reach only the owner audience.
- When the owner's connector has a ceiling, or the boundary read fails, the block SHALL say `available: false`
  with the reason.
- A caller who is not the owner SHALL receive no block.
- The final egress filter SHALL apply to the block.

#### Scenario: A shared reader
- **WHEN** a caller who is not the owner recalls
- **THEN** the reply carries no `agenda`
