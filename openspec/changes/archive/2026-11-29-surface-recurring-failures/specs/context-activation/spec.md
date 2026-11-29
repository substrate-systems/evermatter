## ADDED Requirements

### Requirement: Recall serves prior-attempt pointers for recurring groups

The recall packet SHALL carry a `recurrence` block of at most two pointers from the `recurring_outcomes` projection for the caller's view. A group SHALL qualify when its group page or its bound collection's manifest is served in the same packet as an anchor, a task-context lead or a method. The block SHALL be absent when no group qualifies.

#### Scenario: A served diagnosis carries its history

- **WHEN** task context serves a diagnosis page that is the group page of a recurring group
- **THEN** the packet carries a pointer for that group

#### Scenario: A served collection carries its recurring groups

- **WHEN** task context serves the manifest of a bound incident collection and no group page, and one group of that collection has four open rows
- **THEN** the packet carries a pointer for that group

#### Scenario: Nothing qualifies

- **WHEN** no recurring group page or bound collection is served and no served page or resolved anchor has a matching project
- **THEN** the packet carries no `recurrence` block

### Requirement: A prior-attempt pointer is small and changes no ranking

Qualifying groups SHALL be ordered by open count, then latest date, then group identity. Each pointer SHALL carry the group title and reference, the open count with its first and last dates, `regressed` where it applies, the two latest open row references, and no unit text. The block SHALL count against the packet budget, SHALL become overflow references when the budget is spent, and SHALL NOT change any other lane.

#### Scenario: The budget is spent

- **WHEN** the packet's prose budget is exhausted before the block
- **THEN** each qualifying pointer appears as an overflow reference and no other lane loses an item to it

### Requirement: The project rule follows project admission

For a caller admitted to the project registry, a group SHALL also qualify when a served page or resolved anchor has a project that the bound collection's `claims.match.project` declares. A caller that may not read the project registry SHALL qualify groups by the served page and collection rule only. The project of a served page or anchor SHALL NOT qualify a group for that caller.

#### Scenario: A restricted caller gets no project-derived pointer

- **WHEN** a caller without project admission is served a page whose project matches a bound collection, and no recurring group page is served
- **THEN** the packet carries no `recurrence` block

#### Scenario: Work on a product meets its recurring failures

- **WHEN** a turn does not name the product, task context serves a page whose `projects` names `example`, and a bound incident collection declares `claims.match.project: [example]` with a group of twelve open rows
- **THEN** the packet carries a `recurrence` pointer for that group with open count twelve and its two latest open rows
