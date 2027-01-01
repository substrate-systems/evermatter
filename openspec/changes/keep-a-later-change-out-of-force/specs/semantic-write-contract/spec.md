## ADDED Requirements

### Requirement: A Replacement May Carry An End

A write that replaces one claim of a note SHALL accept `until` beside `as_of`, and SHALL write both on the replacement. It SHALL refuse an `until` before its `as_of` and leave the page unchanged.

#### Scenario: A temporary change is saved

- **WHEN** `add_observation` with `replaces` sends `as_of` and `until`
- **THEN** the replacement holds both dates
- **AND** the replaced claim's text is unchanged
