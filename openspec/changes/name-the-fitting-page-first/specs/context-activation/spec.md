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

### Requirement: Contact text ends where another block starts

A contact section SHALL end at the next heading of its level or above. A first heading of level 1 is the page's title and SHALL NOT open a contact section. A contact item SHALL take with it every following line that is indented by at least two columns more than its marker, also after blank lines, and an unindented line right after its text, unless that line is a heading, a code fence, another list item, a block quote or a thematic break. Fenced text SHALL NOT be read as a heading or an item.

#### Scenario: The page is named after a contact category
- **WHEN** a page's title heading is `# Contact` and prose follows it
- **THEN** that prose describes the page

#### Scenario: A quote follows a phone number
- **WHEN** a block quote stands right after a `[contact]` item
- **THEN** the item is left out and the quote is read

### Requirement: Descriptions follow the contact categories

The context catalogue SHALL store with each row what its description was made on: the SHA-256 digest, in hexadecimal, of the rule's revision and the contact spellings in code point order, joined by line feeds, in UTF-8. A row with another value SHALL get a new description in a background pass that commits in batches. A pass that is stopped SHALL keep its finished batches.

#### Scenario: The owner adds a category to the contact role
- **WHEN** the vault's role override adds a category to the contact role and no page changes
- **THEN** each description is made again once, and lines of that category describe no page

### Requirement: Old descriptions delay nothing

The stored rows SHALL serve until then, and an old description SHALL NOT count as a page that the listing misses, delay the listing of a changed page, or make the catalogue abstain. Each batch SHALL be a job of its own in the vault's background slot, so that another job waits for one batch at most. No request SHALL run that pass in a managed runtime.

#### Scenario: A catalogue from before this rule
- **WHEN** a managed runtime opens a catalogue whose rows hold no such value
- **THEN** it serves the stored rows, also to a restricted caller, and schedules one pass

#### Scenario: The pass is stopped and a page is saved
- **WHEN** the pass is stopped halfway and a new page is saved
- **THEN** the new page is listed without waiting, and the next pass visits only the pages that the first one left

### Requirement: A broken registry file changes no description

While a registry file cannot be read, the catalogue SHALL keep the contact spellings of its last fold.

#### Scenario: The role file is broken for a while
- **WHEN** the vault's role override cannot be read
- **THEN** no description is made again, and lines of the categories that it had added still describe no page
