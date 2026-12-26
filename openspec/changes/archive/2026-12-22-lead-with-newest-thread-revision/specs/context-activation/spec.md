## ADDED Requirements

### Requirement: A thread leads once, by its newest revision

Before the lanes are fused, each task-discovery lane SHALL count a hit on a thread revision as a hit on the newest revision of that thread that the caller may be served, by thread order and then entry id as the map orders a thread. It SHALL count it once, at the best rank any revision of the thread reached in that lane. Older revisions SHALL stay searchable, so their words still reach the thread.

#### Scenario: Replaced revisions do not crowd out the current one

- **WHEN** a thread holds twenty revisions of one session's work, each replaced by the next, and only the newest says the work is delivered
- **AND** the turn names the work and asks for its state
- **THEN** the leads hold the newest revision
- **AND** no other revision of that thread

#### Scenario: The dense reading is unavailable

- **WHEN** the same turn runs with only the keyword reading
- **THEN** the leads still hold the newest revision and no other revision of that thread

### Requirement: A lead whose page is no longer current says so

A task lead whose page is no longer current, by the rule that decides a page's currency for its methods, SHALL carry `current: false` and the reason "Retrieval lead that is no longer current; read it only for its history." A current lead SHALL carry neither `current` nor `successor_ref`, and its bytes SHALL NOT change. The compact reply SHALL keep both fields on a lead.

#### Scenario: A replaced note still leads

- **WHEN** the turn reaches a compiled note that a later note replaced
- **THEN** its lead carries `current: false` and a reason that says it is no longer current
- **AND** the compact reply keeps the mark

### Requirement: A replaced lead names its successor only to a caller who may see it

For a caller from whom no source is withheld, a lead that is no longer current SHALL carry `successor_ref` when its page's `superseded_by` chain, followed through the first link of each page for at most 16 links, ends at a current page that the caller may be served, as may every page on the way. Its reason SHALL then name that ref, quoted. A caller from whom a source is withheld SHALL get the marks only when the page's own status retires it, and never `successor_ref`.

#### Scenario: The successor is named

- **WHEN** the turn reaches a compiled note whose `superseded_by` names a current note
- **THEN** its lead carries that note's ref as `successor_ref` and a reason that names it
- **AND** the compact reply keeps `successor_ref`

#### Scenario: A restricted caller learns of no page it may not see

- **WHEN** a caller from whom sources are withheld is served a lead whose `superseded_by` names a page withheld from it
- **THEN** the lead carries no `successor_ref`
- **AND** it carries no `current` field unless the page's own status retires it
