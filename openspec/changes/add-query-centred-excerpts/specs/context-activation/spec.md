## ADDED Requirements

### Requirement: A task lead shows the part of its page that matches the turn

A served `task_context` lead SHALL carry `excerpt`, chosen from its released page text without origin carriers as a
search hit's excerpt is chosen, for the content words of the turn and the focus. A lead SHALL carry no `excerpt`
when no such word occurs, when it is a skill lead, or when the caller's release changed the page's body.

#### Scenario: A lead shows the line that answers the turn

- **WHEN** a lead's page opens with unrelated text and holds the turn's words in a later line
- **THEN** the lead's `excerpt` shows that line

#### Scenario: A lead whose release changed its text carries no excerpt

- **WHEN** the caller's release strips or redacts part of a lead page's body
- **THEN** the lead carries no `excerpt`

### Requirement: A lead's excerpt is charged and never costs the lead

A lead's excerpt SHALL count in the task block's allowance as part of the lead's line. A lead that fits only
without its excerpt SHALL be served without it. The compact reply SHALL keep a lead's `excerpt` and no other
block's. The start-of-turn hook SHALL show no excerpt.

#### Scenario: An excerpt never costs a lead

- **WHEN** the allowance holds a lead only without its excerpt
- **THEN** the lead is served without `excerpt`, and `budget.used_chars` stays within `budget.limit_chars`
