## ADDED Requirements

### Requirement: Activation records due items in the released response

A current MCP activation with an observed final response SHALL record whether that response carries a due item in the optional `due_delivered` field of `activation_result`. A delivered item MAY record its registered category as `due_category`. No item reference, fingerprint, anchor or other packet material SHALL enter these fields. An older row without the delivery field SHALL remain valid and supply no recorded delivery observation.

#### Scenario: A delivered due item is counted

- **WHEN** the final activation response carries a due prediction check
- **THEN** the call ledger records `due_delivered: true` and the registered category

#### Scenario: Final filtering withdraws the due item

- **WHEN** final filtering removes the material that justified an attached due item
- **THEN** the call ledger records `due_delivered: false` and no category
