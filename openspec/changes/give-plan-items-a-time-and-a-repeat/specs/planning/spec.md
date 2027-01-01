## ADDED Requirements

### Requirement: A plan item can be due at a time in a named zone
A Planning item MAY hold `due_time` as `HH:MM` and `time_zone` as a name from the packaged IANA rules. A write that sets `due_time` without a zone SHALL store the zone of the person's time zone setting, and SHALL be refused when there is none. A time that a clock change skips SHALL be read by the offset before the change, and a time that occurs twice SHALL be the first of the two.

#### Scenario: The clock changes between two occurrences
- **WHEN** an item due at 19:00 in `Europe/Berlin` repeats weekly across the last Sunday of March
- **THEN** each occurrence is due at 19:00 there, and the two instants differ by one hour less than seven days

#### Scenario: No zone is known
- **WHEN** a write sets `due_time` without `time_zone` and the person has no time zone setting
- **THEN** it is refused, changes nothing, and names `time_zone` with an example

### Requirement: A plan item can repeat
A Planning item with a status MAY hold `repeat`, an RFC 5545 recurrence rule without `COUNT` and without a part shorter than a day. The item's day SHALL be that of its open occurrence. A rule that is not accepted, or that does not give the item's day, SHALL be refused with what to change before any search for a next day. The reply to a write that sets `repeat` SHALL name the next two occurrences.

#### Scenario: The day does not fit the rule
- **WHEN** a write sets `repeat: FREQ=WEEKLY;BYDAY=TU` on an item dated on a Wednesday
- **THEN** it is refused and names the Tuesday before and the Tuesday after

#### Scenario: A rule that matches no day
- **WHEN** a write sets a yearly repeat on 30 February
- **THEN** it is refused at once

#### Scenario: A month without the day
- **WHEN** an item dated 31 January 2027 gets `repeat: FREQ=MONTHLY`
- **THEN** it is saved, and the reply names 31 March as an occurrence and no day in February

### Requirement: A time or a repeat needs a single day
An item that holds `due_time` or `repeat` SHALL hold one day: every date role that its plan declares and the item fills SHALL name the same day, in a `date` field. Another item SHALL be refused, naming the fields to change.

#### Scenario: An item of several days
- **WHEN** a write sets `due_time` on an item whose `window_start` is earlier than its `window_end`
- **THEN** it is refused and says to leave out `window_start` or to give both the same day

### Requirement: A closing status closes the open occurrence of a repeating item
A write that gives a repeating item a status of class `done` or `dropped` SHALL close its occurrence and SHALL date the item to the next day and time that the rule gives. The item SHALL keep its stored status and its identity, and SHALL lose its deferral. The reply SHALL begin with the occurrence that was closed and the next one. When the rule gives no later occurrence, the item SHALL take the sent status.

#### Scenario: Done
- **WHEN** the occurrence of Tuesday 2 March of a weekly item has come and an agent sets the item to `completed`
- **THEN** the item is open and dated Tuesday 9 March, and the reply names both days

#### Scenario: Skipped
- **WHEN** an agent sets it to `cancelled`
- **THEN** the item is dated 9 March, and the reply says that this occurrence was skipped and how to end the series

#### Scenario: The last occurrence
- **WHEN** the rule holds `UNTIL=20270302` and the occurrence of 2 March is set to `completed`
- **THEN** the item is `completed`

#### Scenario: A status that the vault added
- **WHEN** a vault status of class `done` is set on a repeating item
- **THEN** it closes the occurrence as `completed` does

### Requirement: An unclear close asks for the occurrence
A close MAY name its `occurrence`, which SHALL be the open one or a later one whose day has come. Without the name, exactly one occurrence SHALL have come by the current day, in the item's zone or else in the person's. Otherwise the write SHALL be refused, change nothing and list the days to choose from. Earlier occurrences that a named close passes over SHALL be recorded as unmarked, never as done or skipped.

#### Scenario: Two days are open
- **WHEN** a daily item is open since yesterday and an agent sets it to `completed` without naming a day
- **THEN** it is refused and lists yesterday and today

#### Scenario: Today is named
- **WHEN** the agent sends the same status with today's `occurrence`
- **THEN** the item is dated tomorrow, and `last_occurrence` names today and says that yesterday stayed unmarked

#### Scenario: Two apps report the same occurrence
- **WHEN** a second agent reads the item after the first one closed this week's occurrence, and sets it to `completed`
- **THEN** it is refused, because next week's occurrence has not come, and the item keeps its day

### Requirement: Moving an occurrence leaves the series alone
A write that changes the day or `due_time` of a repeating item without `repeat` SHALL change the open occurrence alone. The next occurrence SHALL follow from the day and time that the rule gave, which `occurrence` holds. The reply SHALL say that the later occurrences keep their day and time. A write with `repeat` SHALL set the series from the day and time that the item then holds.

#### Scenario: One occurrence moves
- **WHEN** the Tuesday occurrence of 9 March moves to Wednesday at 08:00 and is then closed
- **THEN** the next occurrence is Tuesday 16 March at the time of the series

#### Scenario: The whole series moves
- **WHEN** a write sends `repeat: FREQ=WEEKLY;BYDAY=WE` with the day 10 March
- **THEN** the following occurrence is Wednesday 17 March

### Requirement: A series ends on request only
`repeat: null` SHALL remove the repeat and leave an ordinary item, and a closing status in the same write SHALL close that item. A write that closes an occurrence together with `lifecycle: archived`, a day or a time SHALL be refused, naming the two calls to choose from.

#### Scenario: The person stops the series
- **WHEN** a write sends `status: cancelled` with `repeat: null`
- **THEN** the item is `cancelled` and has no next occurrence

### Requirement: The history holds every closed occurrence
Each close SHALL set `last_occurrence` to the closed occurrence, the sent status and the first unmarked day, if any, in the same write. `plan_memory(action="history")` SHALL show each close, move and change of the series with its time and reason. A write that sets the series back to a closed day SHALL remove `last_occurrence` and keep the earlier versions.

#### Scenario: Three closes are read back
- **WHEN** a weekly item was done, skipped and done
- **THEN** its history and current row together name the three occurrences with their statuses, and the collection holds one item

#### Scenario: A close is undone
- **WHEN** an agent sends `repeat` with the day of the occurrence that it closed by mistake
- **THEN** that occurrence is open again, and the history shows the mistake and its repair

### Requirement: Planning adds and owns the schedule fields as a set
A write that sets `due_time` or `repeat` on a plan that declares none of `due_time`, `time_zone`, `repeat`, `occurrence` and `last_occurrence` SHALL add all five, under the rules of the window fields. Planning SHALL give these names their meaning only in a plan that declares all five with their fixed types. A write of `last_occurrence`, or of `occurrence` without a closing status, SHALL be refused.

#### Scenario: A plan with its own field of the same name
- **WHEN** a plan declares only a free-text field `repeat`, whose values are words such as "sometimes"
- **THEN** its items are read and written as before, and a write of `due_time` is refused and names `repeat` as the field in the way

#### Scenario: An item without a time or a repeat
- **WHEN** a plan declares the five fields and an item holds none of them
- **THEN** the item is validated, dated, closed and archived as an item of a plan without them
