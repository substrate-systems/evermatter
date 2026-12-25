## ADDED Requirements

### Requirement: A new row may state the date that it holds

A Records collection without value timelines SHALL accept `effective_at` on a new row when a top-level field of that row holds the same value, and SHALL store the row as sent. It SHALL refuse `effective_at` with `TIMELINE_UNAVAILABLE` on a new row that does not hold the value and on every edit, and the refusal SHALL name the accepted form.

#### Scenario: The row holds the date

- **WHEN** a new row in a file collection has `date: 2026-03-07` and the call states `effective_at: 2026-03-07`
- **THEN** the row is stored with its date

#### Scenario: The row does not hold the date

- **WHEN** a new row in a file collection has no field with the value that `effective_at` states
- **THEN** the call is refused with `TIMELINE_UNAVAILABLE` and nothing is written

### Requirement: Money is measured in its own currency

The measurement-unit vocabulary SHALL hold each active ISO 4217 currency as a unit with its code as symbol, and each currency SHALL be its own quantity, so no conversion between two currencies exists. A code that ISO 4217 later retires SHALL stay in the vocabulary. A write that names another currency than the field declares SHALL be refused.

#### Scenario: A price in a new field

- **WHEN** a new number field takes `{value: 12.5, unit: EUR}`
- **THEN** the field declares the euro as its unit and stores `12.5`

#### Scenario: Another currency

- **WHEN** a field that declares the euro takes `{value: 10, unit: USD}`
- **THEN** the write is refused and nothing is converted
