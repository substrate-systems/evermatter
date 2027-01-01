## ADDED Requirements

### Requirement: A Replacement May Carry An End

A write that replaces one claim of a note SHALL accept `until` beside `as_of`, and SHALL write both on the replacement. It SHALL refuse an `until` before its `as_of` and leave the page unchanged.

#### Scenario: A temporary change is saved

- **WHEN** `add_observation` with `replaces` sends `as_of` and `until`
- **THEN** the replacement holds both dates
- **AND** the replaced claim's text is unchanged

### Requirement: The Replacement Of A Planned Claim Has A Start

A write that replaces one claim of a note, and states no `as_of`, SHALL write the owner's day as the replacement's `as_of` when the replaced claim starts after that day and the replacement does not end before it. The commit of a preview SHALL write the day of the preview. In any other case the write SHALL add no start that the caller did not state.

#### Scenario: A planned change is called off without a date

- **WHEN** `add_observation` with `replaces` names a claim whose `as_of` is still to come and sends no `as_of`
- **THEN** the replacement holds today as its `as_of`

#### Scenario: A claim that has started is replaced without a date

- **WHEN** `add_observation` with `replaces` names a claim whose `as_of` has passed and sends no `as_of`
- **THEN** the replacement holds no `as_of`
