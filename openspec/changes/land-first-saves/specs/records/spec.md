## ADDED Requirements

### Requirement: A new row may state the date that it holds

A Records collection without value timelines SHALL accept `effective_at` on a new row when a top-level field of that row holds the same value, and SHALL store the row as sent. It SHALL refuse `effective_at` with `TIMELINE_UNAVAILABLE` on a new row that does not hold the value and on every edit, and the refusal SHALL name the accepted form.

#### Scenario: The row holds the date

- **WHEN** a new row in a file collection has `date: 2026-03-07` and the call states `effective_at: 2026-03-07`
- **THEN** the row is stored with its date

#### Scenario: The row does not hold the date

- **WHEN** a new row in a file collection has no field with the value that `effective_at` states
- **THEN** the call is refused with `TIMELINE_UNAVAILABLE` and nothing is written

### Requirement: An age or a term is measured in calendar units

The measurement-unit vocabulary SHALL hold the week as a unit of time, and the month and the year as units of a quantity of their own in which a year is 12 months. A month or a year SHALL NOT convert to days. The refusal of an unknown unit SHALL compare a symbol as the caller wrote it, or in another case, and SHALL compare only names after folding.

#### Scenario: An age in years

- **WHEN** a new number field takes `{value: 9, unit: years}`
- **THEN** the field declares the year as its unit and stores `9`

#### Scenario: A year named for a field in days

- **WHEN** a field that declares the day takes `{value: 1, unit: year}`
- **THEN** the write is refused and nothing is converted

### Requirement: Money is measured in its own currency

The measurement-unit vocabulary SHALL hold each active ISO 4217 currency as a unit with its code as symbol, and each currency SHALL be its own quantity, so no conversion between two currencies exists. A code that ISO 4217 later retires SHALL stay in the vocabulary. A write that names another currency than the field declares SHALL be refused.

#### Scenario: A price in a new field

- **WHEN** a new number field takes `{value: 12.5, unit: EUR}`
- **THEN** the field declares the euro as its unit and stores `12.5`

#### Scenario: Another currency

- **WHEN** a field that declares the euro takes `{value: 10, unit: USD}`
- **THEN** the write is refused and nothing is converted
