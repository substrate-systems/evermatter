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
Recall, `query_plan_items(due=...)` and `read_agenda` SHALL each give a repeating item one row, on the latest occurrence whose day has come, and else on the open one. The agenda's order of parts SHALL hold for it, so an item that waits for somebody is in `today` on its day too.

#### Scenario: Nobody closed it since Monday
- **WHEN** a daily item due at 09:00 is open since Monday and the agenda is read on Thursday
- **THEN** recall, `due="today"` and `read_agenda` each hold it once, in part `today`, due on Thursday at 09:00

#### Scenario: Between two weeks
- **WHEN** a weekly item due on Tuesday was not closed and the agenda is read on Thursday
- **THEN** it has one row in part `overdue`, due on that Tuesday

### Requirement: A repeating row holds what its next write needs
The row of a repeating item in `query_plan_items(due=...)` and `read_agenda` SHALL hold `repeat`, the `occurrence` that it stands on, `open_since` when an earlier one is open, and `next`, which is null when the rule gives none. Recall's row SHALL say that the item repeats.

#### Scenario: The agent reads, closes and reads again
- **WHEN** an agent reads a row whose occurrence has come, closes it with values from that row alone, and reads again
- **THEN** the second read holds the item once, under the next occurrence with its time

### Requirement: The agenda never answers from another day's index
Before an agenda read answers, the index entries of repeating items SHALL stand for the person's current day, and those of timed items SHALL come from the current time zone rules. Bringing them up to date SHALL change no item and no history. When that cannot be done, the reply SHALL name those plans as not checked.

#### Scenario: The first read after midnight
- **WHEN** the first read of a new day is a recall, and no item was written since the day before
- **THEN** a daily item is in part `today` for the new day

#### Scenario: The store is busy
- **WHEN** the entries cannot be brought up to date in time
- **THEN** the reply names the plan as not checked, and does not call the agenda complete
