## ADDED Requirements

### Requirement: A total says which values it did not read whole

The older aggregates `sum`, `avg` and `profile` SHALL leave a time such as `1:30:00` out of the numbers. When they leave a value that is not blank out, or read only a part of it, the reply SHALL carry a `note` with both counts. A unit, a leading operator, or a comma that can separate thousands SHALL count as read in part. Filters and sorting SHALL NOT change.

#### Scenario: A time and a unit

- **WHEN** a caller asks for the sum of a column that holds `1:30:00`, `45 min` and `5`
- **THEN** the sum is 50, and the note says that one value was left out and one was read only in part

#### Scenario: A bound and grouped digits

- **WHEN** the column holds `<5` or `1,234`
- **THEN** the number that is read stays 5 or 1.234, and the note counts the value as read in part

#### Scenario: Plain numbers

- **WHEN** each value is a plain number or blank
- **THEN** the reply carries no note
