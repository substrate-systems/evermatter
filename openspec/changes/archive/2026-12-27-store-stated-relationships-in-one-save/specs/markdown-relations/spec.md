# markdown-relations

## MODIFIED Requirements

### Requirement: History Follows The End's Precision
Every reader that decides whether a unit or edge has ended SHALL apply one rule: with `day` precision it is history from the day after `until`; with `month` or `year` from the first day of that month or year; with `on_or_before` from the day before `until`, because the end has come and the day a person names can be one ahead of the reader's.

#### Scenario: Ended this year
- **WHEN** a unit recorded today has `until` on the last day of this year and `until_precision: year`
- **THEN** it is history today

#### Scenario: Former, recorded today
- **WHEN** a unit has `until` equal to today and `until_precision: on_or_before`
- **THEN** it is history today

#### Scenario: Former, recorded where the next day has begun
- **WHEN** a unit has `until` one day after the reader's day and `until_precision: on_or_before`
- **THEN** it is history on the reader's day
