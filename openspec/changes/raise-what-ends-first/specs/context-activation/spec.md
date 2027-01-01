## ADDED Requirements

### Requirement: The agenda names the two days of an item that ends
An open plan item ends when it has an end, no start, and a due day on or after that end in another field. Days SHALL be compared as the owner's local days. Its row SHALL give the end as `due`, the day to act by, and the due day as `ends`, the last day. It SHALL sort by its day to act by.

#### Scenario: A voucher to book ahead
- **WHEN** the agenda lists a voucher to book by 16 November that ends on 30 November
- **THEN** its row says `due` 16 November and `ends` 30 November

#### Scenario: A plugin installed before this change
- **WHEN** it prints that row
- **THEN** the line gives both days, as it does for any row with `due` and `ends`

### Requirement: The third mark takes what ends first
The third mark SHALL be drawn from the first of these groups that is not empty:

1. items that end whose day to act by or last day is today or within the next seven days;
2. items that end whose day to act by passed at most seven days ago and whose last day has not passed;
3. the other items whose day is today or ahead;
4. the items whose day is past.

#### Scenario: Slipped items
- **GIVEN** a plan with two tasks due on each day, five items whose day to act by passed more than a week ago and whose last day is two months away, and a voucher in its last week
- **WHEN** the owner recalls anything
- **THEN** the voucher is marked, and none of the five takes the third mark

#### Scenario: Two things that end
- **GIVEN** two items of the first group that are not among the two nearest
- **WHEN** the owner recalls on different days
- **THEN** the third mark goes to one of the two on each day

### Requirement: One line names the marked items that a cut leaves out
When a cut leaves out a marked row, the agenda SHALL carry one line in `raise` that names each marked item that it leaves out, by at most 60 characters of its title and by one day. The words "act by" or "ends" SHALL stand before that day for an item that ends: the day to act by until it has passed, then the last day. Where `raise_rule` is cut too, the line SHALL ask to name them once, and never in a crisis turn or a session without a person.

#### Scenario: Room for two of three
- **WHEN** the agenda's room holds two of three marked rows, two tasks of today and a voucher
- **THEN** the voucher and one task keep their rows, and the line names the other task

### Requirement: The line of the cut marked items is the last to go before the counts
The line in `raise` SHALL leave the reply before the counts do. One line SHALL name the rows that the engine left out and those that the fit or the hook left out, and the hook SHALL print it.

#### Scenario: The reply has no room for the rows
- **WHEN** a fitted reply takes the agenda to its counts, and one line more fits
- **THEN** the marks and `raise_rule` go with the rows, and the line stands beside the counts

#### Scenario: The smallest reply
- **WHEN** not even the line fits
- **THEN** the counts stay alone

## MODIFIED Requirements

### Requirement: Two marks go to the nearest days and one is drawn
Two marks SHALL go to the items whose day is nearest to today, and of two equally near an item that ends and whose last day has not passed SHALL come first, then the one ahead. The third SHALL go to one of the others, drawn by the hash that draws the agreed items of the day.

#### Scenario: A task on every day
- **WHEN** a plan holds a task for each day, old tasks from last month, and a dated item without a last day that is six days away
- **THEN** the third mark is drawn again each day, and that item has the same chance as each other coming item that has no mark

#### Scenario: A voucher in a busy week
- **GIVEN** a plan with two tasks due on each day, and one voucher to act on in seven days whose last day is two weeks later
- **WHEN** the owner recalls anything on any day until the day to act by
- **THEN** the voucher is marked

#### Scenario: A voucher that needs no booking
- **GIVEN** the same plan, and a voucher whose day to act by is its last day, in seven days
- **WHEN** the owner recalls anything on any day until then
- **THEN** the voucher is marked

#### Scenario: A voucher that ended yesterday
- **GIVEN** a plan with one task due on each day, and a voucher that ended yesterday
- **WHEN** the owner recalls anything
- **THEN** the task of tomorrow is marked before the voucher

#### Scenario: Three things that end on the same day
- **GIVEN** a plan with two tasks due on each day, and three vouchers that all end today
- **WHEN** the owner recalls anything
- **THEN** all three are marked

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
- **THEN** the agenda carries no `raise_rule` and no `raise` line, and the rule of `agreed_undated` stays as it is

#### Scenario: The reply keeps only the counts
- **WHEN** a fitted reply takes the agenda to its counts
- **THEN** the marks and the rule go with the rows, and the counts stay

### Requirement: A fitted reply keeps the marked rows longest
A fitted reply SHALL shorten the agenda to the marked rows, `raise_rule` and the agreed follow-ups, then to the marked rows and `raise_rule`, then to its counts with the `raise` line, and only then to its counts. Of the marked rows, one of an item that ends SHALL be cut after the others. An own skill SHALL NOT cost a marked row.

#### Scenario: A busy day beside something that ends
- **WHEN** a day with many tasks leaves no room for a lead, and the agenda without its unmarked rows does
- **THEN** the reply holds the lead, the marked rows and `raise_rule`, and counts the rows that it does not show

### Requirement: The agenda takes reserved, bounded room
Recall SHALL reserve the agenda's size first, and the dated parts SHALL fit a quarter of `limit_chars`.
`agreed_undated` SHALL NOT cost a dated row: it takes the room they leave, and at least seven tenths of that quarter.
Marks and `raise_rule` come on top. In short room the part SHALL cut its names, rows 3 and 2, `read`, `declare`,
then row 1. The agenda SHALL report cut rows and their collections. Only counts, `more`, `put_off`, `raise`, rules
and unchecked coverage MAY exceed the cap.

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
