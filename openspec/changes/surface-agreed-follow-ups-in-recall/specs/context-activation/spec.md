## ADDED Requirements

### Requirement: The part agreed_undated holds the owner's agreed items with no date
The part `agreed_undated` SHALL hold each Planning item that no earlier part holds and that meets all these rules:
1. Its status class is `open`, and its status does not declare `awaits`.
2. It holds no start, end or due date from today on.
3. Its `commitment` value has `agreed: true` in the Planning values registry.
4. Its owner value is in its plan's `vault_owner`, or it has none and the plan sets `vault_owner_default`.
5. Its `deferred_until` value is empty, or its day is today or earlier.

#### Scenario: An agreed item with no date
- **WHEN** a plan item is open, has a commitment value with `agreed: true`, has an owner value that its plan lists
  in `vault_owner`, and holds no date
- **THEN** the agenda counts it under `agreed_undated`

#### Scenario: Items that do not qualify
- **WHEN** a plan holds an agreed item owned by a value that `vault_owner` does not list, an item whose commitment
  has `agreed: false`, and an item in a status that declares `awaits`
- **THEN** none of them is in `agreed_undated`, and the awaited item is under `waiting`

#### Scenario: A dated agreed item stays in its dated part
- **WHEN** an agreed item for the owner is due in three days
- **THEN** it is under `next_days` and not under `agreed_undated`

#### Scenario: An old start with no end
- **WHEN** an agreed item for the owner has a start date last week and no end and no due date
- **THEN** it is under `agreed_undated`

#### Scenario: An empty owner value in a plan that defaults to the owner
- **WHEN** a plan sets `vault_owner_default` and holds an agreed, open item with no date and no owner value
- **THEN** the agenda counts it under `agreed_undated`

### Requirement: The part serves up to three rows, rotated by day
The agenda `counts` SHALL hold the part's exact count. The part SHALL serve up to three rows. It SHALL pick them
in the order of a hash of the owner's local day and the row id. A read SHALL write nothing. Each row SHALL carry
its title, its plan's title, its status and its id.

#### Scenario: Five items qualify
- **WHEN** five items qualify
- **THEN** the part counts five and serves the three that come first in the hash order of today and their ids

#### Scenario: One day, one order
- **WHEN** recall runs twice on one local day and no item changes
- **THEN** both replies serve the same rows in the same order

#### Scenario: A new day
- **WHEN** the local day changes
- **THEN** the order comes from the hash of the new day and the ids, with no stored state

### Requirement: A deferral hides an item until its day
An item whose deferral is in force SHALL NOT be a row of the part. `put_off` SHALL count the items that meet rules
1 to 4 of the part, that no earlier part holds, and whose deferral is in force. A row whose deferral has passed
SHALL carry `deferred_until` and `deferral_note` when its plan declares them and the row holds them.

#### Scenario: A deferral in force
- **WHEN** an agreed item for the owner has `deferred_until` set to tomorrow
- **THEN** it is not a row, `put_off` counts it, and on that day it is a row again

#### Scenario: A passed deferral keeps the person's words
- **WHEN** an agreed item has `deferred_until` set to last week and `deferral_note` holding the person's words
- **THEN** the row carries both values

### Requirement: The part states its remainder and its next move
The part SHALL carry `more`, the count of its items that it did not serve, and when `more` is above zero, `read`: a
ready plan query call for one plan, or each plan's title with its count. Beside a row it SHALL carry `move`: raise the
items once per conversation, never in a crisis turn or an autonomous or agent-only session, and record the decision in
the fields that `follow_up` names. With no row, `move` SHALL say only that the items are never raised in such a turn.

#### Scenario: More items than rows
- **WHEN** five items qualify in one plan
- **THEN** the part reports `more: 2` and a ready plan query call for that plan

#### Scenario: Items in two plans
- **WHEN** unserved items sit in two plans
- **THEN** `read` names each plan with its count

### Requirement: The agent raises agreed follow-ups once, and never in a crisis
Recall SHALL keep no record of what it served. The agent SHALL raise the served items once in a conversation with
the person, whatever the first topic is. It SHALL NOT raise them in a crisis turn, or in an autonomous or
agent-only session. "Not now" with no date SHALL stop the reminders for that conversation, write nothing and invent
no date. The person MAY say done, dropped or a date, and the agent SHALL record it.

#### Scenario: An unrelated first turn
- **WHEN** the first message of a conversation is about the person's own work and recall serves two agreed
  follow-ups
- **THEN** the agent answers the message, raises each served item once, and never again in that conversation

#### Scenario: A crisis turn
- **WHEN** the person's message describes a crisis and recall serves an agreed follow-up
- **THEN** the agent answers the crisis and raises no follow-up in that turn

#### Scenario: An agent-only session
- **WHEN** a session has no person in it, and recall serves an agreed follow-up
- **THEN** the agent raises nothing

#### Scenario: Not now without a date
- **WHEN** the person answers "not now" and gives no date
- **THEN** the agent stops the reminders for that conversation, writes no change and invents no date

#### Scenario: A second conversation
- **WHEN** a later conversation opens on the same vault and the item still qualifies
- **THEN** recall serves it again, and the agent raises it once in that conversation

#### Scenario: Stop reminding me
- **WHEN** the person asks the agent to stop the reminders for an item and gives no reason
- **THEN** the agent asks whether the item is done, dropped, or put off to a date or a period

### Requirement: An unclear answer about a follow-up writes nothing
When the person's answer names no date or period, or leaves it unclear which of done, dropped or put off they chose, the agent
SHALL write nothing. It SHALL NOT set a date that the person's words do not give.

#### Scenario: The person cannot say which
- **WHEN** the agent asks whether an item is done, dropped or put off, and the person answers "done or dropped, I don't know"
- **THEN** the agent records nothing, sets no far-off date to silence the item, and says that it may come up in a later conversation

### Requirement: A dated later is written as a deferral, else as a start date
When the person puts an item off to a date or period, the agent SHALL write the date, or its first day, to `follow_up.deferred_until` when the plan
declares it, and keep the person's words in `deferral_note` when declared. Otherwise it SHALL write the plan's start
field alone and set no end: `dated.starts`, else `window_start` when the plan declares no `dated.ends`. When the plan
has no start field or the product refuses the write, the agent SHALL tell the person and write nothing.

#### Scenario: A plan with a deferral field
- **WHEN** the person says an item can wait until after a named date and the plan declares `deferred_until`
- **THEN** the agent writes that date there and keeps the person's words in `deferral_note`

#### Scenario: A plan that declares its start field
- **WHEN** the plan declares no `deferred_until` and declares `dated.starts`
- **THEN** the agent writes the date to that field alone, and the item leaves `agreed_undated` until that day
- **AND** the item is under `today` on that day and returns to `agreed_undated` after it

#### Scenario: A plan with no declared dates
- **WHEN** the plan declares no `deferred_until`, no `dated.starts` and no `dated.ends`
- **THEN** the agent writes the date to `window_start` alone, with the same effect on the item

#### Scenario: A plan with an end field and no start field
- **WHEN** the plan declares `dated.ends` and no `dated.starts`
- **THEN** the agent tells the person that the plan has no start field and writes nothing

#### Scenario: A plan without window fields
- **WHEN** the plan holds no `window_start` field, and the write sets `window_start`
- **THEN** the write adds both window fields to the plan, with no confirmed revise, and the reply says so

#### Scenario: A single day
- **WHEN** the person puts an item off to one named day
- **THEN** the agent sets the start field only, because an end on that day would leave the item in `ended_open`
  after it

#### Scenario: A write that the product refuses
- **WHEN** the plan's manifest writes its `fields` in flow style and the write is refused
- **THEN** the agent tells the person and writes nothing

### Requirement: The part names a plan that does not say who the owner is
The agenda SHALL name `owner_not_declared`, with the plan's title and a count, for each plan with open, agreed
items that hold no date and that the plan does not say are the owner's or someone else's. That holds for an item with
no owner value when the plan sets no `vault_owner_default`, and for an item with a value when the plan declares no
`vault_owner`. A plan with `vault_owner: []` SHALL add no entry. These items SHALL NOT be in `agreed_undated`.

#### Scenario: A plan with no vault owner list
- **WHEN** a plan holds three agreed, open, undated items with owner values and declares no `vault_owner`
- **THEN** `agreed_undated` counts none of them, and `owner_not_declared` names the plan with the count three

#### Scenario: A plan that holds none of the owner's items
- **WHEN** a plan declares `vault_owner: []` and holds agreed, open, undated items
- **THEN** the agenda counts none of them and names nothing for the plan

### Requirement: The part names commitment values that the registry does not know
The agenda SHALL name `unknown_commitment` with a count: open items with no date whose commitment value the
registry does not hold and that could be the owner's. An item could be the owner's when its plan counts it as the
owner's or names it under `owner_not_declared`. An item with no commitment value SHALL NOT be named.

#### Scenario: A value the registry does not hold
- **WHEN** an open item for the owner has a commitment value that no registry entry names
- **THEN** it is not in `agreed_undated`, and `unknown_commitment` counts it

#### Scenario: An item with no commitment
- **WHEN** an open item has no commitment value
- **THEN** it is not in `agreed_undated`, and the agenda names nothing for it

### Requirement: Follow-ups kept in Records are named as not checked
The agenda SHALL name `follow_ups_in_records` for each collection that declares `follow_up` and whose
`semantic_profile` is not planning, whether or not it declares `dated`, with the records query route of the active
surface as `read_with`, while the room lasts.
A Records row SHALL NOT join `agreed_undated`. The agenda SHALL find such a collection without building a date index
for it.

#### Scenario: A dated Records collection declares a follow-up
- **WHEN** a dated Records collection declares `follow_up`
- **THEN** the agenda names it under `follow_ups_in_records`, and none of its rows is in `agreed_undated`

#### Scenario: A Records collection with no dates
- **WHEN** a Records collection declares `follow_up` and declares no `dated`
- **THEN** the agenda names it under `follow_ups_in_records`, and the store holds no date index state for it

### Requirement: The gaps of the part ride inside the agenda block as counts
The agenda SHALL carry `owner_not_declared`, `unknown_commitment` and `follow_ups_in_records` in the part's `gaps`,
as counts that carry names while the room lasts. The part's object SHALL exist when only gaps exist. The counts
line and `user_summary` SHALL NOT carry any of them.

#### Scenario: Only a gap
- **WHEN** a plan holds agreed, open, undated items and declares no `vault_owner`
- **THEN** the block carries `gaps.owner_not_declared` for the plan, and the counts line does not mention it

#### Scenario: A short reserve
- **WHEN** the reserve cannot hold the names in `gaps`
- **THEN** the block keeps the counts of the gaps and drops their names

### Requirement: The part asks once whose items a plan holds
When `owner_not_declared` holds a count, the part SHALL carry `declare`: one line that names the plans and tells
the agent to ask the person once, never in a crisis turn, and to record only their answer in each plan's
`follow_up`. In an agent-only session the line SHALL keep the question out of the agent's report too. `declare` SHALL NOT name a plan
that declares `vault_owner` or `vault_owner_default`. When `declare` does not fit, the gap's count SHALL stay.

#### Scenario: A plan that does not say whose items it holds
- **WHEN** a plan holds agreed, open, undated items, declares no owner keys, and the reserve has room
- **THEN** the part carries `declare` naming the plan, and the hook renders it right after the part's first row

#### Scenario: A plan that answered holds an item outside the answer
- **WHEN** a plan declares an owner key and the key does not place one of its agreed, undated items
- **THEN** the item stays a counted gap, and no `declare` asks about the plan again

#### Scenario: A scheduled session writes a report
- **WHEN** a session with no person in it reads `declare` and writes a report for later
- **THEN** the report does not ask whose items the plans hold, and a later conversation with the person asks once

#### Scenario: Every plan declares its owner
- **WHEN** no gap `owner_not_declared` exists
- **THEN** the part carries no `declare`

### Requirement: The counts line names agreed follow-ups
When the count of `agreed_undated` is above zero, the one line of the agenda's counts in `user_summary` SHALL say how
many agreed follow-ups for the owner have no date. A count of zero with an unchecked entry beside it SHALL read as
none found in what was checked.

#### Scenario: Three follow-ups
- **WHEN** the part counts three
- **THEN** the counts line says three agreed follow-ups for the owner have no date

#### Scenario: A plan that is warming
- **WHEN** the date index of a plan is warming after an upgrade
- **THEN** the agenda names the plan as warming, shows none of its parts, and never counts its follow-ups as zero

## MODIFIED Requirements

### Requirement: Recall carries the owner's dated agenda
Every recall that is not withheld SHALL carry an `agenda` block for the owner, whatever the turn resolves, except
as "The agenda states what it could not check" says for a vault that keeps its collections in files. Its
parts SHALL be `today`, `waiting` (status declares `awaits`, any date), `overdue` (past `due`, or past the end
of a window with no start), `next_days` (next seven days), `ended_open` and `agreed_undated`. A row SHALL appear
in the first part, in that order, whose rule it meets.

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

#### Scenario: An agreed item with no date
- **WHEN** an open item for the owner has an agreed commitment and no date
- **THEN** the agenda carries it under `agreed_undated`, after every dated part

### Requirement: The limits agree with the agenda
The `limits` of a recall SHALL NOT say that Planning items were not read for a collection that the agenda read.
Because the agenda shows only a plan's dated and waiting items and up to three agreed follow-ups with no date,
`limits` SHALL say so for that plan and keep the route to its other items.

#### Scenario: A plan the agenda read
- **WHEN** the agenda read a plan collection and the packet body did not
- **THEN** `limits` says the agenda shows only that plan's dated and waiting items and up to three agreed
  follow-ups with no date, and names the tool for the rest

#### Scenario: The agenda compresses its plan names
- **WHEN** the agenda cannot name which reached plans it checked
- **THEN** `limits` says their coverage is unclear and gives the route to read them

### Requirement: Hook sessions carry the agenda
A client whose hook gives it recall context, and that skips `recall_context`, SHALL still receive the agenda's
counts line and rows, within the hook's size ceiling. The hook SHALL order its lines as heading, dated lines, part
header, `move`, first row, `declare`, then the second and third rows. It SHALL cut the dated lines and the part's
lines apart, with the block's own rooms. `move` SHALL show whenever a part row shows, and not without one. Its
part list SHALL name each part that recall names.

#### Scenario: A hook session asks what is on today
- **WHEN** a hook-driven session receives its session context
- **THEN** the context carries the agenda's counts and rows

#### Scenario: A hook session with agreed follow-ups
- **WHEN** a hook-driven session starts and the owner has agreed follow-ups with no date
- **THEN** the context carries the dated lines, then the header with the follow-ups' count, the `move` line and the
  rows

#### Scenario: A hook session with a gap
- **WHEN** a hook-driven session starts and a plan declares no `vault_owner` and holds an agreed, open item with no
  date
- **THEN** the header carries the gap counts, and the context holds no separate gap line
- **AND** in short room the header may give the gaps as a count of items and a count of collections, with no reason

#### Scenario: A hook session with a short ceiling
- **WHEN** the hook's ceiling leaves room for fewer lines than the agenda holds
- **THEN** the context keeps the dated lines that it keeps in a vault with no follow-ups
- **AND** the part drops its third and second rows, then `declare`, then its first row with `move`

#### Scenario: A client cap cuts the session context again
- **WHEN** the client's own cap is smaller than the rendered session context
- **THEN** the hook trims the skills and collections list before it trims the agenda
- **AND** the hook trims follow-ups before dated lines
- **AND** the notice about omitted context can displace several short dated lines when the day alone would just fit

#### Scenario: No room beyond the dated room
- **WHEN** the hook has no room left beyond the dated lines' room
- **THEN** the heading still counts the follow-ups and their gaps, and those words are all that may cost a dated line

### Requirement: The agenda states what it could not check
The agenda SHALL state the time zone it used, or that it used the UTC date. It SHALL name each declaring collection
that is warming, busy or unavailable, and each Planning collection that declares no dates. It SHALL carry the gaps of
`agreed_undated` as counts. A vault that keeps its collections in files has no date index and SHALL get no block; a
store vault whose store cannot be read SHALL get an unavailable one. It SHALL never present an unknown as an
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

#### Scenario: A gap of the part
- **WHEN** a plan declares no `vault_owner` and holds an agreed, open item with no date
- **THEN** the part's `gaps` names the plan, and the counts line does not

### Requirement: The agenda takes reserved, bounded room
Recall SHALL reserve the agenda's serialized size before building the reply, and the dated parts SHALL fit a quarter
of `limit_chars`. `agreed_undated` SHALL NOT cost a dated row: it takes the room they leave, and at least seven tenths
of that quarter. In short room the part SHALL cut its names, its rows 3 and 2, `read`, `declare`, then its first row.
The agenda SHALL report its cut rows and their collections. Only counts, `more`, `put_off`, `move` and unchecked
coverage MAY exceed the cap.

#### Scenario: A full map still leaves the agenda its room
- **WHEN** the turn's map would fill the whole reply
- **THEN** the agenda keeps its reserved room, and the map is shortened

#### Scenario: The smallest budget
- **WHEN** a recall asks for `max_chars` 500
- **THEN** the agenda keeps its exact counts, says how many rows were cut, and preserves unchecked coverage

#### Scenario: A tight reserve with many dated rows
- **WHEN** twelve dated rows and three agreed follow-ups do not fit the reserve
- **THEN** the agenda keeps the dated rows that it keeps in a vault with no follow-ups
- **AND** the third and second follow-ups go first, then `read`, then the first follow-up
- **AND** `more` still equals the count minus the rows served

#### Scenario: The cut keeps a short move beside the count
- **WHEN** the cut leaves no row of the part, and `more` counts its items
- **THEN** the short `move` stays beside `more`, so the agent that knows the items exist also knows when never to raise them
- **AND** the reply stays within its own limit at the smallest budget
