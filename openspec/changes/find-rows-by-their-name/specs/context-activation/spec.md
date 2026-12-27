## ADDED Requirements

### Requirement: Recall finds a Records row by its whole name

For the unrestricted owner, recall SHALL serve the current rows whose whole name stands in the turn or the caller's focus, whatever else the turn reached. A name is a short text value that is part of the key or the declared title, or that at most five rows of the collection hold in one field. Its words SHALL stand together and in order, apart from letter case, accents, apostrophes and leading stopwords.

#### Scenario: A row is named in a question about it

- **WHEN** a collection keyed by a code holds a row with the title "The Lantern's Hour", and the turn asks "what did I think of the lanterns hour?"
- **THEN** the `records` block serves that row, although the turn does not name the collection and its manifest declares no title lookup

#### Scenario: The words stand apart

- **WHEN** the turn is "the hour was late and the lantern's glass broke"
- **THEN** the name brings no row

#### Scenario: A value that many rows share

- **WHEN** forty rows hold the same city in a field that is neither key nor declared title, and the turn names that city
- **THEN** the city brings none of them as a row found by name

#### Scenario: A mark inside the name

- **WHEN** a row is named "Dr. Quill's Clinic" and the turn is "when was I last at dr quills clinic"
- **THEN** recall serves the row

#### Scenario: A row was renamed after the index read it

- **WHEN** the current value of the row no longer holds the name
- **THEN** recall does not serve the row for it

### Requirement: A weak name counts only as it is written

A name is strong when it has three words that are no stopwords, or two of which one is uncommon in the vault. Every other name is weak, and SHALL find its row only when the turn writes it exactly as the row does, with a capital letter where the script has capitals, and not at the start of a sentence.

#### Scenario: A title that is also a verb

- **WHEN** a row is titled "Sailing" and the turn asks about "sailing boats"
- **THEN** the name brings no row

#### Scenario: A one-word title inside a sentence

- **WHEN** the turn is "have we watched Quillmere?" and a row has that title
- **THEN** recall serves the row

#### Scenario: A title of common words

- **WHEN** a row is titled "Two Weeks" and the turn says "back in two weeks"
- **THEN** the name brings no row

### Requirement: A row found by name comes first and stays bounded

A row found by its name SHALL come before rows that recall serves only for being new, and after those of a collection that the turn named. Recall SHALL serve at most five rows for one name and at most three collections found by name, and SHALL give the count and the `query_records` call for the rest. When a reply has no room for the rows, it SHALL keep the collection's title and that call before any lead that shares only words with the turn, and name the call as the next step.

#### Scenario: Many rows share a name

- **WHEN** 40 rows hold the name that the turn says
- **THEN** the entry serves five and names the call that lists all 40

#### Scenario: A small reply

- **WHEN** the reply has no room for the row
- **THEN** it names the collection and the call that reads the row

### Requirement: Recall says when names were not checked

When the lookup of names was cut by time or left out, or its index has not read a commit yet, `limits` SHALL say that names in Records were not checked in full. For a collection that the index never covers, `limits` SHALL say so when recall found nothing. The reply SHALL then not say that memory holds nothing on the subject.

#### Scenario: The index is behind

- **WHEN** a commit has changed rows that the index has not read
- **THEN** `limits` says that names in some Records were not checked, and gives the call that checks

#### Scenario: One collection is kept in files

- **WHEN** recall found leads, and one collection is kept in files
- **THEN** the reply says nothing of names that were not checked

### Requirement: The setting for row names is on by default

`EVERMATTER_RECALL_ROW_NAMES` SHALL be on unless it is set to `off`. With `off`, recall and title lookup SHALL answer as they do without this capability. An engine that cannot serve a row found by name SHALL hand that recall to one that can.

#### Scenario: The setting was off for a while

- **WHEN** rows changed while the setting was `off`, and it is switched on again
- **THEN** a collection counts as checked only after a pass has read its changes

#### Scenario: The engine finds a name

- **WHEN** the Rust engine reads a turn that holds the name of a row
- **THEN** the recall is served with that row

### Requirement: The lookup of names tells a restricted caller nothing

A caller other than the unrestricted owner SHALL get neither a row, a count nor a limit from the lookup of names.

#### Scenario: A restricted caller says a hidden name

- **WHEN** a restricted caller's turn holds the name of a row that it may not read
- **THEN** the reply is the same as when no such row exists
