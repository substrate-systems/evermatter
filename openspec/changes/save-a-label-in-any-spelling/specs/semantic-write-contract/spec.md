## MODIFIED Requirements

### Requirement: A Line Type Sent As The Kind Is The Label Of The Line
A `kind` that is no governed kind but a registered category SHALL be read as the label of the line. A replacement that names no category SHALL take it as its category. An added or replaced line whose category names the same label SHALL drop the kind and follow the rules of a call without one. Beside a category, any other unregistered kind SHALL be left out and named in the reply. Without a category, or beside a field that needs a named kind, it SHALL be refused with the admitted kinds.

#### Scenario: A changed fact
- **WHEN** a caller replaces a line with `kind: fact` and no category
- **THEN** the replacement is stored with the category `fact`

#### Scenario: A label sent twice
- **WHEN** a caller adds a line with a date, `category: fact` and `kind: fact`
- **THEN** the line is stored once with the category `fact` and its date

#### Scenario: A kind that contradicts the category
- **WHEN** a caller adds a line with `category: routine` and `kind: fact`
- **THEN** the write is refused and the page keeps its bytes

#### Scenario: A misspelt kind
- **WHEN** a caller replaces a line with no category and a kind that is neither a governed kind nor a registered category
- **THEN** the write is refused, the refusal lists the admitted kinds, and the page keeps its bytes

#### Scenario: A word that is no kind beside a category
- **WHEN** a caller adds a line with `category: fact` and a kind that is neither a governed kind nor a registered category
- **THEN** the line is stored with the category `fact` and no kind, and the reply names the word
