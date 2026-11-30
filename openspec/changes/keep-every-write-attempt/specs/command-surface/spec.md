## ADDED Requirements

### Requirement: A refused typed call names every failing field

When a typed tool refuses a call whose arguments its model does not take, the refusal SHALL name every failing field with what to change in each, not only the first. It SHALL keep withholding the supplied input. A refused covered save SHALL also carry its kept reference and the `review.redeem_save` call that sends all the corrections at once.

#### Scenario: Two wrong fields are named together

- **WHEN** the owner calls `add_record` with one field that the tool does not take and one required field missing
- **THEN** the refusal names both fields and what to change in each
- **AND** it does not repeat the supplied values

#### Scenario: One redeem fixes every named field

- **WHEN** a refused covered save names two failing fields and a kept reference
- **AND** the agent sends one `review.redeem_save` call with both corrections
- **THEN** the save commits
