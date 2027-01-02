## ADDED Requirements

### Requirement: An unlinked page is a whole save

A queued or kept save SHALL close as done when it stores a page that links to no existing page. It SHALL NOT be recorded as a save with input left out, and its receipt SHALL hold what the reply of a direct call holds. A resend of a queued save that failed before this rule SHALL get its failed state and its reference, as every such resend does. A redeem of the kept input, or a new call, SHALL run under this rule.

#### Scenario: A queued note without a link drains whole
- **WHEN** a queued create of a note without a link drains
- **THEN** its row closes as done, and the receipt holds `not_linked_yet`

#### Scenario: A kept save from before this rule lands
- **WHEN** a kept save was refused because its page linked to nothing, and an agent redeems it
- **THEN** the redeem saves the note from the kept input and closes the row

#### Scenario: A resend of an older refusal stays that refusal
- **WHEN** a caller resends a queued save under the same key, inside its retry window, after an earlier release refused it
- **THEN** the call returns the failed state and its reference, and runs nothing
