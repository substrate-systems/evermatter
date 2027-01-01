## ADDED Requirements

### Requirement: The agenda names the two days of an item that ends
An open plan item ends when it has an end, no start, and a due day on or after that end. Its row SHALL give the end as `act_by` and the due day as `last_day`, and SHALL hold neither `ends` nor `due`. When both are the same day, the row SHALL give `last_day` alone. It SHALL sort by its day to act by.

#### Scenario: A voucher to book ahead
- **WHEN** the agenda lists a voucher to book by 16 November that ends on 30 November
- **THEN** its row says `act_by` 16 November and `last_day` 30 November

## MODIFIED Requirements

### Requirement: Two marks go to the nearest days and one is drawn
Two marks SHALL go to the items whose day is nearest to today, and of two equally near the one ahead SHALL come first. The third SHALL go to one of the others, drawn by the hash that draws the agreed items of the day, from the first of these groups that is not empty:

1. items that end whose day to act by or last day is today or within the next seven days;
2. items that end whose day to act by passed at most seven days ago and whose last day has not passed;
3. the other items whose day is today or ahead;
4. the items whose day is past.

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

#### Scenario: Slipped items
- **GIVEN** five items whose day to act by passed last month and whose last day is two months away, and a voucher in its last week
- **WHEN** the owner recalls anything
- **THEN** the voucher is marked, and none of the five takes the third mark

#### Scenario: Two things that end
- **GIVEN** two items of the first group that are not among the two nearest
- **WHEN** the owner recalls on different days
- **THEN** the third mark goes to one of the two on each day

### Requirement: The rule rides with the marked items
An agenda with a marked item SHALL carry one rule in `raise_rule`. It SHALL ask the agent to name the marked items once in a conversation, also when the person asks about something else, and never in a crisis turn or a session without a person. It SHALL say how to record that a thing is done, not wanted or put off. The Python agenda, the Rust agenda and the prompt hook SHALL give the same marks and the same rule.

When a fitted reply has no room for the marked rows and the rule, it SHALL put one line in `raise` in their place. The line SHALL name each marked item by its title, shortened where needed, and by one day. For an item that ends, that is the day to act by until it has passed, and then the last day. The line SHALL ask to name them once, and never in a crisis turn or a session without a person. It SHALL leave the reply before the counts do.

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

#### Scenario: The reply has no room for the rows
- **WHEN** a fitted reply takes the agenda to its counts, and one line more fits
- **THEN** the marks and `raise_rule` go with the rows, and the line stands beside the counts

#### Scenario: The smallest reply
- **WHEN** not even the line fits
- **THEN** the counts stay alone

### Requirement: A fitted reply keeps the marked rows longest
A fitted reply SHALL shorten the agenda to the marked rows, `raise_rule` and the agreed follow-ups, then to the marked rows and `raise_rule`, then to its counts with the `raise` line, and only then to its counts. An own skill SHALL NOT cost a marked row.

#### Scenario: A busy day beside something that ends
- **WHEN** a day with many tasks leaves no room for a lead, and the agenda without its unmarked rows does
- **THEN** the reply holds the lead, the marked rows and `raise_rule`, and counts the rows that it does not show
