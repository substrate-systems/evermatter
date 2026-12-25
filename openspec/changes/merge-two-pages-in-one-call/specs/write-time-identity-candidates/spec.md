## ADDED Requirements

### Requirement: A second page for a known name is questioned before it is made

When an active entity page of the same type has a name that contains the new name in whole words, or is contained in it, entity creation SHALL write nothing and return the existing identity decision. It SHALL name at most five candidates and count the rest. The assistant SHALL answer from the conversation, and SHALL ask the person only when it cannot tell. The candidates SHALL be pages that the caller may see.

#### Scenario: A short name for a known person

- **WHEN** the assistant creates the person "Bryony" and the page "Bryony Vale" exists
- **THEN** nothing is written, and the answer names "Bryony Vale" and says how to add the fact there

#### Scenario: Another person with the same first name

- **WHEN** the assistant creates "Bryony Hale" and the page "Bryony Vale" exists
- **THEN** the page is created without a question

#### Scenario: A page of another type

- **WHEN** the assistant creates the person "Vale" and the organisation "Vale Foods" exists
- **THEN** the page is created without a question

### Requirement: A second person can have a merged name

When an accepted `distinct` creates an entity whose path a live page reserves, the creation SHALL take the next free numbered file name and keep the title. It SHALL NOT refuse with `ENTITY_EXISTS`, and SHALL NOT take the reserved path. Without an accepted decision the creation SHALL be questioned or refused as before.

#### Scenario: A second Bryony after a merge

- **WHEN** "Bryony" was merged into "Bryony Vale", and the assistant creates another "Bryony" with an accepted `distinct`
- **THEN** a page with the title "Bryony" is created under a numbered file name
- **AND** the old path still leads to "Bryony Vale"

### Requirement: The person's own answer at creation is remembered

An identity decision with the outcome `distinct` SHALL accept a mark that the person said so. With the mark, the new page and each candidate SHALL be recorded as different, as a no to a merge offer is. Without it, the decision SHALL let only this creation pass.

#### Scenario: The person says that they are two people

- **WHEN** the person says that "Bryony" is not "Bryony Vale", and the assistant creates the page with that mark
- **THEN** the pair is never offered as one page

#### Scenario: The assistant decides alone

- **WHEN** the assistant creates "Bryony" as distinct without the mark, and both pages later gain the same handle
- **THEN** the pair is offered once
