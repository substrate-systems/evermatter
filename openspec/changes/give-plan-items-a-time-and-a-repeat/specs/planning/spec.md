## MODIFIED Requirements

### Requirement: Capture and triage remain deliberate

Planning SHALL support rapid candidate capture and an explicit triage transition without automatic classification. Triage SHALL take only an active-lifecycle outcome, initiative or work item and a non-empty exact `transition`, which MAY name only `kind`, `status`, `priority`, `commitment`, `horizon`, `area` or `parent`. Kind SHALL stay among those three; `area` and `parent` MAY be null to clear them. Triage SHALL revalidate the whole item and hierarchy with the current container hash and item version, and SHALL NOT infer values from text. Every other field SHALL remain add/update-only, except that a closing status on a repeating item also moves the item to its next occurrence.

#### Scenario: Feature request enters inbox cheaply
- **WHEN** a user states a future idea without choosing commitment or horizon
- **THEN** Planning stores it in the default candidate inbox state and does not ask for irrelevant storage details

#### Scenario: Triage promotes intent without copying execution contracts
- **WHEN** a candidate that already carries an opaque companion pointer becomes a committed quarterly initiative
- **THEN** one guarded triage mutation updates only the Planning transition fields while companion-owned requirements and tasks remain absent from the item

#### Scenario: Stale triage refuses
- **WHEN** a direct edit changes the item after the agent read it
- **THEN** triage refuses the prior item version and preserves the human edit

#### Scenario: A bare status closes an occurrence
- **WHEN** triage sets `completed` on a repeating item whose only open occurrence is today's
- **THEN** the item keeps its status and is dated to the next occurrence

## ADDED Requirements

### Requirement: A plan item can be due at a time in a named zone
A Planning item MAY hold `due_time` as the string `HH:MM` and `time_zone` as a name from the packaged IANA rules. A write that sets `due_time` without a zone SHALL store the zone of the person's time zone setting, and SHALL be refused when there is none. A time that a clock change skips SHALL be read by the offset before the change, and a time that occurs twice SHALL be the first of the two.

#### Scenario: The clock changes between two occurrences
- **WHEN** an item due at 19:00 in `Europe/Berlin` repeats weekly across the last Sunday of March
- **THEN** each occurrence is due at 19:00 there, and the two instants differ by one hour less than seven days

#### Scenario: No zone is known
- **WHEN** a write sets `due_time` without `time_zone` and the person has no time zone setting
- **THEN** it is refused, changes nothing, and names `time_zone` with an example

#### Scenario: An unquoted time in an edited page
- **WHEN** a person writes `due_time: 19:00` without quotes in the page of an item
- **THEN** the edit is refused, and the refusal says to put the time in quotes

### Requirement: A plan item can repeat
A Planning item with an open status MAY hold `repeat`, an RFC 5545 recurrence rule of whole days, made of `FREQ`, `INTERVAL`, `BYDAY`, `BYMONTHDAY`, `BYMONTH`, `BYSETPOS`, `UNTIL` and `COUNT`. The rule SHALL run on days alone, so `UNTIL` includes its day. `COUNT` SHALL be stored as `UNTIL`, and a rule that names no day SHALL be stored with the item's day. A rule that is not accepted, or does not give the item's day, SHALL be refused with what to change before any search for a next day.

#### Scenario: The day does not fit the rule
- **WHEN** a write sets `repeat: FREQ=WEEKLY;BYDAY=TU` on an item dated on a Wednesday
- **THEN** it is refused and names the Tuesday before and the Tuesday after

#### Scenario: A rule that matches no day
- **WHEN** a write sets a yearly repeat on 30 February
- **THEN** it is refused at once

#### Scenario: A month without the day
- **WHEN** an item dated 31 January 2027 gets `repeat: FREQ=MONTHLY`
- **THEN** it is saved, and the reply names the next two occurrences, 31 March and 31 May

#### Scenario: Ten times
- **WHEN** an item dated 1 March gets `repeat: FREQ=DAILY;COUNT=10`
- **THEN** the stored rule ends on 10 March

#### Scenario: A finished item
- **WHEN** a write sets `repeat` on a completed item and no open status
- **THEN** it is refused and says to send an open status with it

### Requirement: A time or a repeat needs a single day
An item that holds `due_time` or `repeat` SHALL hold one day: every date role that its plan declares and the item fills SHALL name the same day, in a `date` field. Another item SHALL be refused, naming the fields to change.

#### Scenario: An item of several days
- **WHEN** a write sets `due_time` on an item whose `window_start` is earlier than its `window_end`
- **THEN** it is refused and says to leave out `window_start` or to give both the same day

### Requirement: A closing status closes one occurrence of a repeating item
A write that gives a repeating item a status of class `done` or `dropped` SHALL close one occurrence and date the item to the next that the rule gives. This is the one exception to the rule of "Guarded Planning mutation and audit" that a sent value replaces the stored one: the item SHALL keep its status, its lifecycle and its identity. It SHALL lose its deferral, and `results` SHALL keep only the links that the write added. The reply SHALL begin with the closed and the next occurrence.

#### Scenario: Done
- **WHEN** the occurrence of Tuesday 2 March of a weekly item has come and an agent sets the item to `completed`
- **THEN** the item is open and dated Tuesday 9 March, and the reply names both days

#### Scenario: Skipped
- **WHEN** an agent sets it to `cancelled`
- **THEN** the item is dated 9 March, and the reply says that this occurrence was skipped and how to end the series

#### Scenario: Done and archived in one call
- **WHEN** an agent sends `completed` with `lifecycle: archived` for a repeating item
- **THEN** the occurrence is closed, and the reply says that the item was not archived because it repeats

#### Scenario: A status that the vault added
- **WHEN** a vault status of class `done` is set on a repeating item
- **THEN** it closes the occurrence as `completed` does

### Requirement: An unclear close is refused
Without `confirm_occurrence`, a close SHALL pass only for the latest occurrence whose day has come, when its hour has passed or no earlier one is open, and when no other one was closed on the same day. It SHALL name `occurrence` when an earlier one is open. Days SHALL be read in the item's zone, or else the person's. Any other close SHALL be refused, with the last close first and then the open occurrences.

#### Scenario: Two apps report the same occurrence
- **WHEN** a second agent reads the item after the first one closed this week's occurrence, and sends `completed` with the `occurrence` of the row that it read
- **THEN** it is refused, and the refusal begins with when and how this week's occurrence was closed

#### Scenario: An old row
- **WHEN** an agent sends `completed` with `occurrence: 2027-03-02` from an old row, and 9 March has come
- **THEN** it is refused and lists both days

#### Scenario: Shortly after midnight
- **WHEN** a daily item due at 23:00 is open since yesterday, and at 00:20 an agent closes today's occurrence
- **THEN** it is refused, and the refusal says that yesterday's is open and that today's hour has not come

#### Scenario: Early on the same day
- **WHEN** a weekly item is due today at 19:00, no earlier one is open, and an agent sets it to `completed` at 17:00
- **THEN** today's occurrence is closed

### Requirement: A confirmed close names its occurrence
`confirm_occurrence`, sent in `changes`, SHALL close the occurrence that it names, which SHALL be one that has come and is open, or the first one to come. Its name SHALL appear in a refusal and in the help of the tool, and SHALL NOT appear in a row. Earlier open occurrences that a close passes over SHALL be recorded as unmarked, never as done or skipped, and the reply SHALL name them.

#### Scenario: Next week is cancelled ahead
- **WHEN** an agent sends `cancelled` with `confirm_occurrence` for next week's occurrence, and none is open before it
- **THEN** that occurrence is skipped, and the item is dated to the week after

#### Scenario: The older one is closed first
- **WHEN** the occurrences of January and February are open and a close confirms January's
- **THEN** the item is dated to February's, which is still open

### Requirement: A move says what it moves
On a repeating item, a write that changes the day or `due_time` SHALL carry either `occurrence`, which changes that occurrence alone, or `repeat`, which sets the series from the day and time in the write. `time_zone` SHALL change only with `repeat`. With neither or both, the write SHALL be refused and name the two calls. A value sent unchanged SHALL count as no change.

#### Scenario: A move reaches the next occurrence
- **WHEN** the open occurrence of a weekly item moves to the day of the next one
- **THEN** it is refused, because the new day must lie before the next occurrence

#### Scenario: A rule without a day beside a new day
- **WHEN** a write sends `repeat: FREQ=WEEKLY` with a new day for an item that repeats on Tuesdays
- **THEN** it is refused, and asks for the day in the rule

#### Scenario: One occurrence moves
- **WHEN** the Tuesday occurrence of 9 March moves to Wednesday at 08:00, with its `occurrence`, and is then closed
- **THEN** the next occurrence is Tuesday 16 March at the time of the series

#### Scenario: An hour is added to a weekly item
- **WHEN** a write sends only `due_time: 19:00` for an item that repeats without a time
- **THEN** it is refused, and names the call for this occurrence and the call for the series

#### Scenario: The same rule is sent with a move
- **WHEN** a write sends the stored rule `FREQ=WEEKLY;BYDAY=TU` again beside a Wednesday
- **THEN** it is refused, because the day does not fit the rule

### Requirement: A series ends without a wrong status
`repeat: null` SHALL remove the repeat and leave an ordinary item, and a closing status in the same write SHALL close that item. When the rule gives no later occurrence, a close of class `done` SHALL give the item the sent status. A close of class `dropped` SHALL leave the item open without a day or a repeat, and the reply SHALL ask for the item's own status.

#### Scenario: The person stops the series
- **WHEN** a write sends `status: cancelled` with `repeat: null`
- **THEN** the item is `cancelled` and has no next occurrence

#### Scenario: The last of ten lessons is skipped
- **WHEN** nine occurrences were done and the last one is set to `cancelled`
- **THEN** the history holds the skipped one, and the item is open and not `cancelled`

### Requirement: The history holds every closed occurrence
Each close SHALL set `last_close` to the closed occurrence, the sent status, the time of the close and the first unmarked occurrence, if any. `plan_memory(action="history")` SHALL show each close, move and change of the series with its time and reason. A write that sets the series back to a closed day SHALL remove `last_close` and keep the earlier versions.

#### Scenario: Three closes are read back
- **WHEN** a weekly item was done, skipped and done
- **THEN** its history and current row together name the three occurrences with their statuses, and the collection holds one item

#### Scenario: The last close is undone
- **WHEN** the last occurrence was closed by mistake and an agent sends `repeat`, that day and an open status
- **THEN** the occurrence is open again, and the history shows the mistake and its repair

### Requirement: Every write route gives a close one meaning
An update, a triage, a resumed or retried write, a curation step and an accepted edit of a stored item's page SHALL all follow the rules for repeating items, for plans in the store and plans kept in files. A route that cannot follow them SHALL refuse the write.

#### Scenario: A plan in the store
- **WHEN** an agent sets a repeating item of a stored plan to `completed`, by triage or by update
- **THEN** one occurrence is closed and the series goes on

#### Scenario: A person edits the page
- **WHEN** a person writes `status: completed` in the page of a repeating item whose only open occurrence has come
- **THEN** that occurrence is closed, and the page shows the next one

### Requirement: Planning adds and owns the schedule fields as a set
A write that sets `due_time` or `repeat` on a plan that declares none of `due_time`, `time_zone`, `repeat`, `occurrence` and `last_close` SHALL add all five, under the rules of the window fields. The first four SHALL be strings, and `last_close` an object with the strings `occurrence`, `status`, `at` and `unmarked_from`. Planning SHALL give these names their meaning only in a plan that declares all five so. A write of `last_close`, or of `occurrence` without a close or a move, SHALL be refused.

#### Scenario: A plan with its own field of the same name
- **WHEN** a plan declares only a free-text field `repeat`, whose values are words such as "sometimes"
- **THEN** its items are read and written as before, and a write of `due_time` is refused, names `repeat` as the field in the way, and says to use another plan

#### Scenario: An item without a time or a repeat
- **WHEN** a plan declares the five fields and an item holds none of them
- **THEN** the item is validated, dated, closed and archived as an item of a plan without them
