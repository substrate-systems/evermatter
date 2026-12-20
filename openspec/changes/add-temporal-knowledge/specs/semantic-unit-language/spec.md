## ADDED Requirements

### Requirement: A rich unit can state when someone observed it

A rich unit MAY state `observed_at` as an ISO date with `observed_at_precision` from the applicable date precision entries. An omitted precision SHALL mean day. Coarser values SHALL use the first day of their period. Validation SHALL reject a precision without its date or a precision that only applies to an end. The observation SHALL supply neither validity nor the event date.

#### Scenario: Only the month is known

- **WHEN** a unit states `observed_at: 2026-04-01` and `observed_at_precision: month`
- **THEN** the reader reports April at month precision without asserting an exact day

#### Scenario: Precision cannot invent an observation

- **WHEN** an author supplies an observation precision without its date
- **THEN** validation identifies the missing observation date
