## MODIFIED Requirements

### Requirement: Reviewed-none apply flow is the governed path

`adoption_studio(action="apply-proposal")` for compilation, supersession, and reconciliation-replace SHALL commit through the two-phase governed creation: validate to bind a draft, then commit. When the validation returns a `relation_review_hash`, the commit SHALL carry `relation_disposition="reviewed_none"`, that hash, and the approver's `why` as the relation review reason. Pages committed this way SHALL resurface through the relation-debt queue.

#### Scenario: Approval rationale rides the governed write

- **WHEN** a reviewer approves a compilation proposal whose content carries no typed relation
- **THEN** the created page records a reviewed-none disposition whose review reason is the approver's `why`
- **AND** the page appears in the relation-debt queue on its normal schedule
