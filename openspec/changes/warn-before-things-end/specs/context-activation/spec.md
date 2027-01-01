## RENAMED Requirements

- FROM: `### Requirement: A dated later is written as a deferral, else as a start date`
- TO: `### Requirement: A dated later is written as a deferral`

## ADDED Requirements

### Requirement: Recall marks the dated plan items to raise
The agenda SHALL mark up to three listed plan items with `raise`. An item qualifies when its end or due day is past, today or within the next seven days, in `today`, `waiting`, `overdue` or `next_days`, and its deferral does not hold it back to a later day. A row of a Records collection SHALL carry no mark.

#### Scenario: A voucher in its last weeks
- **WHEN** a voucher's day to act by is in five days and twelve tasks were due weeks ago
- **THEN** the voucher is one of the marked items

#### Scenario: A deadline kept in the plan's own field
- **WHEN** a plan declares a `due` field and an open item is due in three days
- **THEN** the item is marked

#### Scenario: Put off to a later day
- **WHEN** an item that ends in five days holds a deferral until the day after tomorrow
- **THEN** the agenda lists the item without a mark until that day

#### Scenario: The shop never answered
- **WHEN** an item waits for an answer about an extension and its date is three days away or past
- **THEN** the item is marked

#### Scenario: Only a record is near
- **WHEN** the only row in `next_days` comes from a Records collection
- **THEN** no row is marked, and the agenda carries no rule for it

### Requirement: Two marks go to the nearest days and one is drawn
Two marks SHALL go to the items whose day is nearest to today, and of two equally near the one ahead SHALL come first. The third SHALL go to one of the others, drawn by the hash that draws the agreed items of the day. The draw SHALL take an item whose day is past only when no other is left.

#### Scenario: A task on every day
- **WHEN** a plan holds a task for each day, old tasks from last month, and a voucher whose day is six days away
- **THEN** the third mark is drawn again each day, and the voucher has the same chance as each other coming item that has no mark

### Requirement: The rule rides with the marked items
An agenda with a marked item SHALL carry one rule in `raise_rule`. It SHALL ask the agent to name the marked items once in a conversation, also when the person asks about something else, and never in a crisis turn or a session without a person. It SHALL say how to record that a thing is done, not wanted or put off. The Python agenda, the Rust agenda and the prompt hook SHALL give the same marks and the same rule.

#### Scenario: A question about something else
- **WHEN** a person asks for a recipe in an app that has the connector alone, and one item is marked
- **THEN** the answer gives the recipe and names the item in one line

#### Scenario: A crisis
- **WHEN** the person's first message is about an emergency
- **THEN** the agent does not name the item

#### Scenario: Marked items and agreed ones
- **WHEN** the agenda carries two marked items and three agreed ones with no date
- **THEN** a reply of the default size lists all five, and the hook shows all five
- **AND** the agent names at most three items in all, the marked ones first

#### Scenario: Nothing is marked
- **WHEN** no listed item qualifies
- **THEN** the agenda carries no `raise_rule`, and the rule of `agreed_undated` stays as it is

#### Scenario: The reply keeps only the counts
- **WHEN** a fitted reply takes the agenda to its counts
- **THEN** the marks and the rule go with the rows, and the counts stay

### Requirement: Marked rows are cut last
When the dated rows are cut, by their number or by room, a marked row SHALL go after every row without a mark. The marks and `raise_rule` SHALL add their own size to the agenda's room, and SHALL NOT take room from a dated row or from `agreed_undated`, except in a hook whose ceiling is too short for all.

#### Scenario: Old tasks and one voucher
- **WHEN** twelve tasks are overdue and a voucher's day to act by is in five days
- **THEN** the agenda lists the voucher, and counts the tasks that it cuts

### Requirement: A fitted reply keeps the marked rows longest
A fitted reply SHALL shorten the agenda to the marked rows, `raise_rule` and the agreed follow-ups, then to the marked rows and `raise_rule`, and only then to its counts. An own skill SHALL NOT cost a marked row.

#### Scenario: A busy day beside something that ends
- **WHEN** a day with many tasks leaves no room for a lead, and the agenda without its unmarked rows does
- **THEN** the reply holds the lead, the marked rows and `raise_rule`, and counts the rows that it does not show

## MODIFIED Requirements

### Requirement: A fitted reply keeps its status

A fitted reply SHALL keep `user_summary` with the vault's name, `limits`, `next_action`, `later_turns`, `store`, the abstention, the continuity token, the caller's unsettled saves and an order to discard held skills. It MAY shorten them only when a find, such as a lead or a rule, would otherwise get no room: first the agenda to its counts, cut rows and unchecked coverage, marked rows last, then `user_summary`, `limits` and `next_action` to a short sentence each. An update notice then waits.

#### Scenario: The agenda gives up its rows

- **WHEN** the agenda's rows leave no room for anything that the turn reached, and none of them is marked, or the marked ones alone leave no room either
- **THEN** the agenda keeps its counts, the number of rows not shown and its unchecked coverage

#### Scenario: The first recall of a conversation on a chat surface

- **WHEN** a packet carries `later_turns` and the reply is cut at any size
- **THEN** the reply holds `later_turns`, because the engine does not offer it to a call with a token

#### Scenario: A limit names query_records and the status is short

- **WHEN** a released limit says that rows were not searched or may be missing, and `limits` takes its short form
- **THEN** `limits` still sends the agent to `query_records`, with the names of collections that were not searched

#### Scenario: Agreed follow-ups without their rule

- **WHEN** the agenda is reduced to its counts
- **THEN** neither its counts nor `user_summary` counts the agreed follow-ups, whose rule on when to raise them left with their part

### Requirement: The agenda takes reserved, bounded room
Recall SHALL reserve the agenda's serialized size first, and the dated parts SHALL fit a quarter of `limit_chars`.
`agreed_undated` SHALL NOT cost a dated row: it takes the room they leave, and at least seven tenths of that quarter.
Marks and `raise_rule` come on top. In short room the part SHALL cut its names, rows 3 and 2, `read`, `declare`,
then row 1. The agenda SHALL report cut rows and their collections. Only counts, `more`, `put_off`, the rules and
unchecked coverage MAY exceed the cap.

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

### Requirement: A dated later is written as a deferral
When the person puts an item off to a date or period, the agent SHALL write the date, or its first day, to
`deferred_until`, and keep the person's words in `deferral_note`. Where the plan's `follow_up` names other fields for
them, it SHALL write to those. It SHALL set no start and no end for it. A plan that names no field for the day gains
one from that write. When the product refuses the write, the agent SHALL change what the refusal names, or tell the
person that the item is not put off.

#### Scenario: A plan with a deferral field
- **WHEN** the person says an item can wait until after a named date and the plan names its own field for the day
- **THEN** the agent writes that date there

#### Scenario: A plan without a deferral field
- **WHEN** the person puts an agreed item with no date off to next month, in a plan whose manifest has no `follow_up`
- **THEN** the write saves the first of that month in `deferred_until` and the person's words in `deferral_note`
- **AND** the item leaves `agreed_undated` until that day, and returns to it on that day

#### Scenario: A single day
- **WHEN** the person puts an item off to one named day
- **THEN** the agent sets no end, because an end on that day would leave the item in `ended_open` after it

#### Scenario: A write that the product refuses
- **WHEN** the plan's manifest writes its `fields` in flow style and the write is refused
- **THEN** the agent adds the fields that the refusal names, or tells the person that the item is not put off

### Requirement: Hook sessions carry the agenda
A client that takes recall context from its hook SHALL still receive the agenda's counts and rows, within the hook's
ceiling. The hook SHALL order its lines as heading, marked rows, `raise_rule`, other dated rows, ended-but-open line,
part header, `move`, row 1, `declare`, rows 2 and 3. It SHALL cut the dated lines and the part's lines apart, with the
block's own rooms. `move` SHALL show whenever a part row shows, and not without one. Its part list SHALL name each
part that recall names.

#### Scenario: A hook session asks what is on today
- **WHEN** a hook-driven session receives its session context
- **THEN** the context carries the agenda's counts and rows

#### Scenario: A hook session with agreed follow-ups
- **WHEN** a hook-driven session starts and the owner has agreed follow-ups with no date
- **THEN** the context carries the dated lines, then the header with the follow-ups' count, the `move` line and the
  rows

#### Scenario: A hook session with marked items
- **WHEN** a hook-driven session starts, and the agenda holds a marked item in `next_days`, an unmarked one in `today`
  and agreed follow-ups
- **THEN** the context carries the marked item's line, the raise rule, the unmarked item's line, and then the
  follow-ups' header, their `move` line and their rows

#### Scenario: A hook session with a gap
- **WHEN** a hook-driven session starts and a plan declares no `vault_owner` and holds an agreed, open item with no
  date
- **THEN** the header carries the gap counts, and the context holds no separate gap line
- **AND** in short room the header may give the gaps as a count of items and a count of collections, with no reason

#### Scenario: A hook session with a short ceiling
- **WHEN** the hook's ceiling leaves room for fewer lines than the agenda holds
- **THEN** the context keeps the dated lines that it keeps in a vault with no follow-ups
- **AND** the part drops its third and second rows, then `declare`, then its first row with `move`
- **AND** a raise rule past its own room takes the room of the follow-ups, and one that still does not fit is left out

#### Scenario: A client cap cuts the session context again
- **WHEN** the client's own cap is smaller than the rendered session context
- **THEN** the hook trims the skills and collections list before it trims the agenda
- **AND** the hook trims follow-ups before dated lines
- **AND** the notice about omitted context can displace several short dated lines when the day alone would just fit

#### Scenario: No room beyond the dated room
- **WHEN** the hook has no room left beyond the dated lines' room
- **THEN** the heading still counts the follow-ups and their gaps, and those words are all that may cost a dated line
