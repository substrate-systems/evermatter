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

### Requirement: Planning writes accept authored fields only
Add `item` and update `changes` SHALL accept authored fields only and SHALL reject `type`, `collection_id`, `plan_id`, `schema_version`, `item_version` and audit-marker mutation. An update of a repeating item MAY also name `occurrence` or `confirm_occurrence`. An area SHALL NOT become another kind after creation, nor another kind an area; other kind changes SHALL validate the complete final state and hierarchy. The schema SHALL remain independent from templates and the Markdown body.

#### Scenario: A system field refuses
- **WHEN** an update carries `collection_id` in `changes`
- **THEN** the write refuses and changes nothing

#### Scenario: A confirmed occurrence on an ordinary item
- **WHEN** an update carries `confirm_occurrence` for an item without a repeat
- **THEN** the write refuses and says that the item does not repeat

## ADDED Requirements

### Requirement: Some values on a repeating item do not replace
"Guarded Planning mutation and audit" lets each sent value replace the stored one. On a repeating item these SHALL NOT: a closing status and the `lifecycle` beside it, which close an occurrence; an open status that opens one again; `occurrence` and `confirm_occurrence`, which name one; and a day or time sent for a later occurrence, which is kept in `occurrence_changes`. Every other value SHALL replace as before.

#### Scenario: Another field beside a close
- **WHEN** an agent sends `completed` with a new `priority` for a repeating item
- **THEN** the occurrence is closed, the item stays open, and its priority is the new one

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
A Planning item with an open status MAY hold `repeat`, an RFC 5545 recurrence rule of whole days, made of `FREQ`, `INTERVAL`, `BYDAY`, `BYMONTHDAY`, `BYMONTH`, `BYSETPOS`, `UNTIL` and `COUNT`. The rule SHALL run on days alone, so `UNTIL` includes its day. `COUNT` SHALL be stored as `UNTIL`, and a rule that names no day SHALL be stored with the item's day. A rule that is not accepted, or does not give the item's day, SHALL be refused before any search for a next day.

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

#### Scenario: A week that starts on Sunday
- **WHEN** a write sends `FREQ=WEEKLY;BYDAY=TU;WKST=SU`, and another sends it with `INTERVAL=2`
- **THEN** the first is stored without `WKST`, and the second is refused and says to leave `WKST` out

#### Scenario: A finished item
- **WHEN** a write sets `repeat` on a completed item and no open status
- **THEN** it is refused and says to send an open status with it

### Requirement: A time or a repeat needs a single day
An item that holds `due_time` or `repeat` SHALL hold one day: every date role that its plan declares and the item fills SHALL name the same day, in a `date` field. Another item SHALL be refused, naming the fields to change.

#### Scenario: An item of several days
- **WHEN** a write sets `due_time` on an item whose `window_start` is earlier than its `window_end`
- **THEN** it is refused and says to leave out `window_start` or to give both the same day

### Requirement: A closing status closes one occurrence of a repeating item
A write that gives a repeating item a status of class `done` or `dropped` SHALL close one occurrence and date the item to the next that the rule gives. The item SHALL keep its status, its lifecycle and its identity. It SHALL lose its deferral, and `results` SHALL keep only the links that the write added. The reply SHALL begin with the closed and the next occurrence.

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
Without `confirm_occurrence`, a close SHALL pass only for the latest open occurrence whose day has come, and only when its hour has passed or no earlier one is open. It SHALL name `occurrence` when an earlier one is open. Days SHALL be those of the person's zone, as the agenda reads them. An occurrence without an hour SHALL count as passed on its day. Any other close SHALL be refused, with the last close first and then the open occurrences.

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

### Requirement: A close soon after another is refused
Without `confirm_occurrence`, a close SHALL be refused when `last_close` is of the same day, or of the 12 hours before while the hour of this occurrence is ahead or it has none. A close kept in `occurrence_changes` SHALL NOT count here.

#### Scenario: Next week's was cancelled the same morning
- **WHEN** next week's lesson was cancelled at 10:00, and today's, due at 19:00, is closed at 20:00
- **THEN** it is accepted

#### Scenario: The same pills are reported again after midnight
- **WHEN** a daily item due at 23:00 was closed at 23:10, and at 00:20 a second app sends `completed` with the `occurrence` of the row that it read
- **THEN** it is refused, tonight's occurrence stays open, and the refusal begins with the close of 23:10

#### Scenario: Late one evening and on time the next morning
- **WHEN** a daily item due at 08:00 was closed at 23:00, and the next one is closed at 08:10
- **THEN** it is accepted, because its hour has passed

#### Scenario: The item's zone is ahead of the person's
- **WHEN** an item due on 5 March at 01:00 in `Asia/Tokyo` is in part `today` on 4 March for a person in `Europe/Berlin`, and is closed then
- **THEN** the occurrence of 5 March is closed

### Requirement: A confirmed close names its occurrence
`confirm_occurrence`, sent in `changes`, SHALL close the open occurrence that it names. Its name SHALL appear in a refusal and in the help of the tool, and SHALL NOT appear in a row. When the named one has come, or is the one that the item stands on, the item SHALL move on from it. Otherwise its status SHALL be kept in `occurrence_changes`, and the item SHALL stay, with its deferral and `results`, and later step over it.

#### Scenario: Next week is cancelled while today's is ahead
- **WHEN** a weekly lesson is due today at 19:00, and at 10:00 an agent sends `cancelled` with `confirm_occurrence` for next week's
- **THEN** today's is still open with its deferral and results, nothing is unmarked, and after today's close the item is dated to the week after next

#### Scenario: The same one is cancelled twice
- **WHEN** a second agent confirms `cancelled` for the occurrence that is already skipped
- **THEN** it is refused, and names the status that is kept for it

#### Scenario: The older one is closed first
- **WHEN** the occurrences of January and February are open and a close confirms January's
- **THEN** the item is dated to February's, which is still open

### Requirement: An occurrence closed ahead can be opened again
An open status with `occurrence` SHALL open an occurrence that `occurrence_changes` holds as closed, on the day and at the time that the series gives. The item's own status SHALL NOT change. The reply SHALL name the occurrence and its day. When `occurrence_changes` does not hold the named occurrence as closed, the write SHALL be refused.

#### Scenario: The cancelled lesson is on after all
- **WHEN** the lesson of 16 March was cancelled ahead, the item stands on 9 March, and an agent sends `status: planned` with `occurrence: 2027-03-16`
- **THEN** 16 March is open again, the item still stands on 9 March with its own status, and the history shows both writes

#### Scenario: An open status beside a copied occurrence
- **WHEN** an agent sends an open status with the `occurrence` of a row that nobody closed
- **THEN** it is refused, and says to leave out `occurrence` to change the status of the item

### Requirement: The kept changes have one format
`occurrence_changes` SHALL map a day that the rule gives, as `YYYY-MM-DD`, to a string: the new day, the new day with `THH:MM` when the move set an hour, or the status that closed it, as in `{"2027-03-16": "2027-03-17T08:00", "2027-03-23": "cancelled"}`. It SHALL hold at most 16 entries, and an entry SHALL leave when the item reaches or steps over its day.

#### Scenario: One moved and one cancelled
- **WHEN** the item stands on 9 March, 16 March is moved to 17 March at 08:00, and 23 March is cancelled
- **THEN** the item holds the example above, and after the closes of 9 and 16 March it is dated 30 March and holds no entry

### Requirement: Only a passed occurrence is recorded as unmarked
When a close moves the item past older open occurrences, they SHALL be recorded as unmarked, never as done or skipped, and the reply SHALL name them. An occurrence whose time is still ahead SHALL NOT be recorded as unmarked.

#### Scenario: Two days were not marked
- **WHEN** a daily item is open since Monday and an agent closes Wednesday's occurrence after its hour
- **THEN** Wednesday is done, and the reply and the history name Monday and Tuesday as unmarked

### Requirement: A move says what it moves
On a repeating item, a write that changes the day or `due_time` SHALL carry either `occurrence`, which changes that occurrence alone, or `repeat`, which changes the series. `time_zone` SHALL change only with `repeat`. With neither or both, the write SHALL be refused and name the two calls. A day, time or zone sent unchanged SHALL count as no change.

#### Scenario: An hour is added to a weekly item
- **WHEN** a write sends only `due_time: 19:00` for an item that repeats without a time
- **THEN** it is refused, and names the call for this occurrence and the call for the series

#### Scenario: A person edits the hour in the page
- **WHEN** a person changes only `due_time` in the page of a repeating item
- **THEN** the edit is refused, and the refusal says that an agent can make the change and gives the two calls

### Requirement: Any open occurrence can move alone
A write with `occurrence` SHALL move the open occurrence that it names, which MAY be a later one that the rule gives, to a day between its two neighbours, both as the rule gives them and as moved. Older open occurrences SHALL stay open. When the item does not stand on the named one, its new day and time SHALL be kept in `occurrence_changes` until the item reaches it. The reply SHALL name the old and the new day, and the occurrences still open before it.

#### Scenario: This week on Wednesday, while last week's is open
- **WHEN** Tuesday 2 March is open, and on Tuesday 9 March a write moves the occurrence of 9 March to Wednesday 10 March
- **THEN** 2 March is still open, the item is in part `today` on 10 March, and a close on that day closes 9 March and records 2 March as unmarked

#### Scenario: Next week on Wednesday, before this week's is closed
- **WHEN** today is Tuesday 9 March, its occurrence is open, and a write moves the occurrence of 16 March to Wednesday 17 March
- **THEN** today's is still open and due today, and after its close the item is dated 17 March, and then Tuesday 23 March

#### Scenario: One occurrence moves to another hour
- **WHEN** the Tuesday occurrence of 9 March moves to Wednesday at 08:00 and is then closed
- **THEN** the next occurrence is Tuesday 16 March at the time of the series

#### Scenario: A move reaches the next occurrence
- **WHEN** an occurrence of a weekly item moves to the day of the next one
- **THEN** it is refused, because the new day must lie between its neighbours

### Requirement: The series changes from now on
A `repeat` sent with a changed day, time, zone or status SHALL set the series, also when the rule is the stored one. With a day, the series SHALL start there. Without a day, it SHALL stay where it is, the rule SHALL be checked against `occurrence`, and the open occurrences SHALL take the new time, except one that was moved to an hour of its own. The reply SHALL name each open occurrence and entry that the series no longer holds.

#### Scenario: From now on at eight
- **WHEN** a write sends the stored rule `FREQ=WEEKLY;BYDAY=TU` and `due_time: 20:00` for an item that repeats at 19:00
- **THEN** the open occurrence and all later ones are due at 20:00, on the same days as before

#### Scenario: At eight, in a week that was moved
- **WHEN** the occurrence of Tuesday 9 March was moved to Wednesday 10 March without an hour, and a write sends the stored rule and `due_time: 20:00`
- **THEN** it is accepted, and the item is due on Wednesday 10 March at 20:00 and then on Tuesday 16 March at 20:00

#### Scenario: The same rule is sent with a day that it does not give
- **WHEN** a write sends the stored rule `FREQ=WEEKLY;BYDAY=TU` again beside a Wednesday
- **THEN** it is refused, because the day does not fit the rule

#### Scenario: A rule without a day beside a new day
- **WHEN** a write sends `repeat: FREQ=WEEKLY` with a new day for an item that repeats on Tuesdays
- **THEN** it is refused, and asks for the day in the rule

#### Scenario: The series starts later
- **WHEN** 2 March is open and a write sends the stored rule with the day 16 March
- **THEN** the item is dated 16 March, and the reply names 2 March and 9 March as left behind

### Requirement: A changed series keeps the changes that still fit
When `repeat` sets the series, entries of `occurrence_changes` on days that the rule still gives SHALL stay, except one on the day where the series starts.

#### Scenario: The series starts on a cancelled day
- **WHEN** 16 March was cancelled ahead, and a write sends the stored rule with the day 16 March
- **THEN** the item is dated 16 March, which is open, and the reply says that its cancellation is gone

#### Scenario: Another weekday
- **WHEN** 16 March was cancelled ahead on a Tuesday series, and the rule changes to Thursdays
- **THEN** the entry is gone, and the reply names it

### Requirement: A series ends without a wrong status
`repeat: null` SHALL remove the repeat, `occurrence` and `occurrence_changes` and leave an ordinary item, and a closing status in the same write SHALL close that item. When the rule gives no later occurrence, a close of class `done` SHALL give the item the sent status. A close of class `dropped` SHALL leave the item open without a day or a repeat, and the reply SHALL ask for the item's own status.

#### Scenario: The person stops the series
- **WHEN** a write sends `status: cancelled` with `repeat: null`
- **THEN** the item is `cancelled` and has no next occurrence, and no occurrence that was moved or cancelled ahead is left on it

#### Scenario: The last of ten lessons is skipped
- **WHEN** nine occurrences were done and the last one is set to `cancelled`
- **THEN** the history holds the skipped one, and the item is open and not `cancelled`

### Requirement: The history holds every closed occurrence
A close that moves the item on SHALL set `last_close` to the closed occurrence, the sent status, the time of the close and the first unmarked occurrence, if any. `plan_memory(action="history")` SHALL show each close, move and change of the series with its time and reason. A close of a later occurrence SHALL leave `last_close` as it is. A write that sets the series back to a closed day SHALL remove `last_close` and keep the earlier versions.

#### Scenario: Three closes are read back
- **WHEN** a weekly item was done, skipped and done
- **THEN** its history and current row together name the three occurrences with their statuses, and the collection holds one item

#### Scenario: The last close is undone
- **WHEN** the last occurrence was closed by mistake and an agent sends the stored `repeat`, that day and an open status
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
A write that sets `due_time` or `repeat` on a plan that declares none of `due_time`, `time_zone`, `repeat`, `occurrence`, `occurrence_changes` and `last_close` SHALL add all six, under the rules of the window fields. The first four SHALL be strings and the last two objects of strings. Planning SHALL give these names their meaning only in a plan that declares all six so. A write of `last_close` or `occurrence_changes`, or of `occurrence` without a close, a move or a reopening, SHALL be refused.

#### Scenario: A plan with its own field of the same name
- **WHEN** a plan declares only a free-text field `repeat`, whose values are words such as "sometimes"
- **THEN** its items are read and written as before, and a write of `due_time` is refused, names `repeat` as the field in the way, and says to use another plan

#### Scenario: An item without a time or a repeat
- **WHEN** a plan declares the six fields and an item holds none of them
- **THEN** the item is validated, dated, closed and archived as an item of a plan without them
