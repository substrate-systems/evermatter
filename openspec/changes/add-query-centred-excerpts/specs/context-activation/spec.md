## ADDED Requirements

### Requirement: A task lead shows the part of its page that matches the turn

A served `task_context` lead SHALL carry `excerpt`, chosen from its released page text without origin carriers as a
search hit's excerpt is chosen, for the content words of the turn and focus. It SHALL carry none when no query word
occurs; it is a skill lead; the release changed the body; the page is served as a method; a named lead is re-added
for links; case folding changes the text length; or no room remains after every lead, link and method.

#### Scenario: A lead shows the line that answers the turn

- **WHEN** a lead's page opens with unrelated text and holds the turn's words in a later line
- **THEN** the lead's `excerpt` shows that line

#### Scenario: A lead whose release changed its text carries no excerpt

- **WHEN** the caller's release strips or redacts part of a lead page's body
- **THEN** the lead carries no `excerpt`

### Requirement: A lead's excerpt is charged and never costs the lead

A lead's excerpt SHALL count in the task block's allowance. Every lead, link and method SHALL be seated before any
excerpt is computed. A lead that fits only without its excerpt SHALL be served without it, and a later shorter
excerpt MAY still be served. A lead excerpt SHALL remove every wikilink whose target is unresolved or refused by the
task-link release walk. The compact reply SHALL keep a lead's `excerpt` and no other block's; the hook SHALL show none.

#### Scenario: An excerpt never costs a lead

- **WHEN** the allowance holds a lead only without its excerpt
- **THEN** the lead is served without `excerpt`, and `budget.used_chars` stays within `budget.limit_chars`

#### Scenario: An excerpt never displaces another lead, link or method

- **WHEN** the allowance is tight
- **THEN** the leads, their links and `links_omitted` counts, and the methods served are exactly those served
  with excerpts off
