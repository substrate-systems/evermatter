## ADDED Requirements

### Requirement: A revert may deprecate a root vault relation without a replacement

A promotion revert SHALL deprecate a used vault relation that has no parent with no `replaced_by`.
Its edges SHALL stay readable under its own key, and the menu SHALL stop offering it.
Every other deprecation SHALL keep naming an active replacement.

#### Scenario: A reverted root relation keeps its edges readable

- **WHEN** the owner reverts the promoted relation `mentors`, which has no parent and two edges use
- **THEN** `mentors` is deprecated with no replacement, a filter for `mentors` returns both edges, and no menu offers it
