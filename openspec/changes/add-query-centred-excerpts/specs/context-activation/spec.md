## ADDED Requirements

### Requirement: A task lead shows the part of its page that matches the turn

Recall SHALL match turn and focus words against released page text as search does, excluding origin carriers and wikilinks.
It SHALL skip changed bodies, skills, methods, named leads restored for links, leads with timed passages and text that changes under NFKC or whose case fold changes length.
It SHALL omit excerpts without a match.

#### Scenario: A lead shows the line that answers the turn

- **WHEN** a lead's page opens with unrelated text and holds the turn's words in a later line
- **THEN** the lead's `excerpt` shows that line

#### Scenario: The focus and the original turn both reach a lead

- **WHEN** a refresh supplies a new focus that also reaches the page
- **THEN** recall chooses the excerpt using the focus even if the original turn would fill the term limit

#### Scenario: A lead whose release changed its text carries no excerpt

- **WHEN** the caller's release strips or redacts part of a lead page's body
- **THEN** the lead carries no `excerpt`

### Requirement: A lead's excerpt is charged and never costs the lead

Recall SHALL charge excerpts to the task budget after all leads, methods, links and recurrence pointers.
It SHALL skip an excerpt that does not fit and try the next.
Compact recall SHALL retain candidate excerpts only. The hook SHALL request routes without excerpts.

#### Scenario: An excerpt never costs a lead

- **WHEN** the allowance holds a lead only without its excerpt
- **THEN** the lead is served without `excerpt`, and `budget.used_chars` stays within `budget.limit_chars`

#### Scenario: An excerpt never displaces another lead, link or method

- **WHEN** the allowance is tight
- **THEN** the leads, their links and `links_omitted` counts, and the methods served are exactly those served
  with excerpts off

#### Scenario: An unresolved link crosses the end of the window

- **WHEN** a match precedes a wikilink longer than the excerpt
- **THEN** the excerpt shows neither its target nor its alias

#### Scenario: A hook asks for routes

- **WHEN** the retrieval hook requests task context with `initiator="product_hook"`
- **THEN** the compiler skips lead excerpts and leaves the routes, links and methods available

#### Scenario: An optional scan has too little time or space

- **WHEN** the packet has room only for a recurrence pointer or the remaining time covers only the final check
- **THEN** recall skips the excerpt and retains its authorization checks and pointer allocation

#### Scenario: The scan budget cannot cover the body

- **WHEN** a whole body would exceed the remaining scan allowance of 262144 characters per call
- **THEN** recall skips that body and still rechecks its lead
