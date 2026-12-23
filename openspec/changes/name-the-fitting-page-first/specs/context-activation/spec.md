## ADDED Requirements

### Requirement: The recall reply names what the message reached first

`user_summary` SHALL name up to three leads by title: the turn slice's items first, then the task-context candidates, then the recorded positions. When the slice has three or more items and there is a candidate, the third name SHALL be the first candidate's. The number of leads SHALL count all of them.

#### Scenario: One page fits and many candidates do not
- **WHEN** the turn slice holds the page about the shed and the task context holds eleven coding sessions
- **THEN** `user_summary` says that memory found 12 leads and names the shed page first

#### Scenario: The best page is a candidate
- **WHEN** the slice holds four pages and the first candidate is the page about the shed
- **THEN** `user_summary` names two pages of the slice and then the shed page

### Requirement: The next step names the turn slice only while it lists something

The `task_read` step SHALL tell the agent to open a ref from the turn slice first, then from the task context, when the reply holds a turn-slice item. Otherwise it SHALL name the task context alone. A reply that was cut to its size SHALL follow what it still holds. The retrieve hook's copy SHALL hold the same sentences.

#### Scenario: The slice is empty
- **WHEN** the slice has no item and the task context holds candidates, or methods alone
- **THEN** the step names the task context and does not name the turn slice

#### Scenario: The slice lists a page
- **WHEN** the slice has an item and the task context holds a candidate or a method
- **THEN** the step names the turn slice first

### Requirement: A page's description leaves out headings and contact

A description taken from a page's lede SHALL be read from its prose without headings, without the unit metadata rows under a heading, and without the lines and sections whose category the role registry gives to a role with the contact intent, under any spelling that the vault's registry resolves to it. The text that pages are matched by SHALL NOT change.

#### Scenario: A list stands right under its heading
- **WHEN** a page's first list follows its heading with no blank line
- **THEN** the page's description is that list's text

#### Scenario: A person's page starts with a phone number
- **WHEN** a person's page starts with a `[contact]` line, right under the heading or after a blank line, and the message asks about something else
- **THEN** the number stands nowhere in the reply, and the description is the next line that is not contact

### Requirement: Descriptions follow the contact categories

The context catalogue SHALL record the revision of the description rule and the contact spellings that its descriptions were made on. When either differs from the current one, one background fold SHALL make every description again. The stored rows SHALL serve until it lands, and no request SHALL run that fold in a managed runtime.

#### Scenario: The owner adds a category to the contact role
- **WHEN** the vault's role override adds a category to the contact role and no page changes
- **THEN** one full fold makes the descriptions again, and lines of that category describe no page

#### Scenario: A catalogue from before this rule
- **WHEN** a managed runtime opens a catalogue that records no basis for its descriptions
- **THEN** it serves the stored rows and schedules one fold
