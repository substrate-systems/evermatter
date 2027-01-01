## ADDED Requirements

### Requirement: The agenda reads a timed item by its instant
The agenda and the census SHALL place a plan item with `due_time` by the instant of its day, time and zone, on the day of the person who reads it, as a deadline whatever its window fields hold. They SHALL serve that instant with its offset, and beside it the stored day, `due_time` and `time_zone`, which a change takes as they are. An item without `due_time` SHALL keep its day as it is.

#### Scenario: The item's zone is ahead of the person's
- **WHEN** an item is due on 5 March at 01:00 in `Asia/Tokyo` and the person's zone is `Europe/Berlin`
- **THEN** it is in part `today` on 4 March, and the row names 5 March as the day to change

#### Scenario: The hour has passed
- **WHEN** an item was due at 09:00 today and is still open at noon
- **THEN** it is in part `today`, with its time

#### Scenario: Both window fields hold the day
- **WHEN** a timed item with the same day in `window_start` and `window_end` is open one day later
- **THEN** it is in part `overdue`, not in `ended_open`

### Requirement: A repeating item due today is listed as due today
Recall, `query_plan_items(due=...)` and `read_agenda` SHALL each place a repeating item once, on the latest open occurrence whose day has come, and else on the one that it stands on. The agenda's order of parts SHALL hold for it, so an item that waits for somebody is in `today` on its day too.

#### Scenario: Nobody closed it since Monday
- **WHEN** a daily item due at 09:00 is open since Monday and the agenda is read on Thursday
- **THEN** recall counts it once in `today`, and `due="today"` and `read_agenda` each hold it once there, due on Thursday at 09:00

#### Scenario: Between two weeks
- **WHEN** a weekly item due on Tuesday was not closed and the agenda is read on Thursday
- **THEN** it has one row in part `overdue`, due on that Tuesday

#### Scenario: Today's was cancelled last week
- **WHEN** the lesson of today was cancelled ahead and the one of last week is still open
- **THEN** the item is in part `overdue`, due last week, `next` is next week's, and a close of last week's dates the item to next week

### Requirement: A repeating item takes no nearest mark
Recall marks the two dated plan items nearest to today with `raise`, and one that it draws from the others. A repeating item SHALL take no nearest mark, and MAY be the drawn one. Its part, its row and the counts SHALL stay as they are for any other item.

#### Scenario: Two daily habits and a voucher
- **WHEN** two daily items are due today, and an ordinary item ends tomorrow
- **THEN** recall marks the ordinary item

#### Scenario: Only repeating items are due
- **WHEN** every dated item of the person repeats
- **THEN** recall marks at most one of them, and counts all that are due today

### Requirement: A repeating row holds what its next write needs
The row of a repeating item in `query_plan_items(due=...)` and `read_agenda` SHALL hold `repeat`, the `occurrence` that it stands on, `open_since` when an earlier one is open, and `next`, the next open occurrence after it with its day and time, or null. Recall's row SHALL say that the item repeats.

#### Scenario: The agent reads, closes and reads again
- **WHEN** an agent reads a row whose occurrence has come, closes it with values from that row alone, and reads again
- **THEN** the second read holds the item once, under the next occurrence with its time

### Requirement: The agenda never answers from another day's index
Before an agenda read answers, the index entries of repeating items SHALL stand for the person's current day, and those of timed items SHALL come from the current time zone rules. Bringing them up to date SHALL change no item and no history. A save SHALL place its entry for the day that the index stands for, not for the day of the clock. When that cannot be done, the reply SHALL name those plans as not checked.

#### Scenario: The first read after midnight
- **WHEN** the first read of a new day is a recall, and no item was written since the day before
- **THEN** a daily item is in part `today` for the new day

#### Scenario: A save is audited after midnight
- **WHEN** a repeating item was saved before midnight, and its save is audited after midnight and before an agenda read
- **THEN** the audit finds the stored entry right

#### Scenario: The store is busy
- **WHEN** the entries cannot be brought up to date in time
- **THEN** the reply names the plan as not checked, and does not call the agenda complete
