## ADDED Requirements

### Requirement: The agenda reads a timed item by its instant
The agenda and the census SHALL place a plan item with `due_time` by the instant of its day, time and zone, on the day of the person who reads it. They SHALL serve that instant with its offset. An item without `due_time` SHALL keep its day as it is. When the packaged time zone rules change, the plans that hold times SHALL be indexed again.

#### Scenario: The item's zone is ahead of the person's
- **WHEN** an item is due on 5 March at 01:00 in `Asia/Tokyo` and the person's zone is `Europe/Berlin`
- **THEN** it is in part `today` on 4 March

#### Scenario: The hour has passed
- **WHEN** an item was due at 09:00 today and is still open at noon
- **THEN** it is in part `today`, with its time

### Requirement: The agenda lists the open occurrence of a repeating item once
A repeating item SHALL have one row, for its open occurrence. The row that `query_plan_items(due=...)` and `read_agenda` serve SHALL also hold `repeat`, `occurrence`, `time_zone` when the item has one, and `next`: the first occurrence after the open one whose day is today or later. `next` SHALL be null when the rule gives none.

#### Scenario: The agent reads, closes and reads again
- **WHEN** an agent reads a due row of a weekly item, closes it with values from that row alone, and reads again
- **THEN** the second read holds the item once, under the next occurrence with its time

#### Scenario: Yesterday's occurrence is still open
- **WHEN** a daily item due at 09:00 was not closed yesterday
- **THEN** it has one row in part `overdue`, whose `next` is today at 09:00
