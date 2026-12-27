## ADDED Requirements

### Requirement: A total says which values it did not read whole

`sum`, `avg` and `profile` of the `aggregate` option of `query_dataset`, `record_memory` and `plan_memory` SHALL leave a time such as `1:30:00` out of the numbers. When they leave a value that is not blank out, or read only a part of it, the reply SHALL carry a `note` with both counts. When no number is left, the note of `sum` and `avg` SHALL say that the column has no numeric values.

#### Scenario: A time and a unit

- **WHEN** a caller asks for the sum of a column that holds `1:30:00`, `45 min` and `5`
- **THEN** the sum is 50, and the note says that one value was left out and one was read only in part

#### Scenario: A bound and grouped digits

- **WHEN** the column holds `<5` or `1,234`
- **THEN** the number that is read stays 5 or 1.234, and the note counts the value as read in part

#### Scenario: Plain numbers

- **WHEN** each value is a plain number, such as `0,125`, or blank
- **THEN** the reply carries no note

#### Scenario: A total without a number

- **WHEN** each value of the column is a time
- **THEN** `sum` and `avg` answer null with `n` 0 and the note that the column has no numeric values

### Requirement: A value counts as read in part when its number is not all of it

A unit, a leading operator, or a comma that can separate thousands SHALL count as read in part; a comma after a leading 0 separates no thousands.

#### Scenario: A decimal comma

- **WHEN** a column holds `0,125` and `1,234`
- **THEN** the note counts one value as read only in part

### Requirement: A profile takes its numbers from the same values

In a profile of the `aggregate` option, `min`, `max`, `sum` and `avg` SHALL come from the same numbers. `min:` and `max:` of the same option, filters and sorting SHALL NOT change.

#### Scenario: A time beside numbers

- **WHEN** a column holds `4`, `9` and `1:30:00`
- **THEN** its profile gives `min` 4, `max` 9, `sum` 13 and `avg` 6.5, with the note

#### Scenario: A profile without a number

- **WHEN** each value of the column is a time
- **THEN** its profile gives no `min`, `max`, `sum` or `avg`, and the note gives the counts
