## ADDED Requirements

### Requirement: Recall finds a Records row by its whole name

For the unrestricted owner, recall SHALL serve the current rows whose whole name stands in the turn or the caller's focus, before any that it reached in another way than by the collection's name. A name is a short text value that is the whole key or the declared title, or that at most five rows of the collection hold in one field. Its words SHALL stand together and in order, apart from letter case, accents, apostrophes and leading stopwords.

#### Scenario: A row is named in a question about it

- **WHEN** a collection keyed by a code holds a row with the title "The Lantern's Hour", and the turn asks "what did I think of the lanterns hour?"
- **THEN** the `records` block serves that row, although the turn does not name the collection and its manifest declares no title lookup

#### Scenario: The words stand apart

- **WHEN** the turn is "the hour was late and the lantern's glass broke"
- **THEN** the name brings no row

#### Scenario: A value that many rows share

- **WHEN** forty rows hold the same city in a field that is neither key nor declared title, and the turn names that city
- **THEN** the city brings none of them as a row found by name

#### Scenario: One title in many rows of a log

- **WHEN** the key is a title and a date, and twelve rows hold the title that the turn says
- **THEN** recall gives the collection, the count and the call that lists the twelve rows, and serves none of them as found by name

#### Scenario: A mark inside the name

- **WHEN** a row is named "Dr. Quill's Clinic" and the turn is "when was I last at dr quills clinic"
- **THEN** recall serves the row

#### Scenario: Names that differ only in a sign

- **WHEN** one row is titled "V" and another "V++", and the turn is "please explain V++"
- **THEN** recall serves only the row titled "V++"

#### Scenario: Two spellings in one turn

- **WHEN** rows are titled "Résumé" and "Resume", and the turn is "compare Résumé and Resume"
- **THEN** recall serves both rows, each counted under its own spelling

#### Scenario: A row was renamed after the index read it

- **WHEN** the current value of the row no longer holds the name
- **THEN** recall does not serve the row for it

### Requirement: A weak name needs its spelling or collection evidence

A name is strong with three non-stopwords, or two with one uncommon word. A strong name SHALL also find its other spellings after the written one. A weak name SHALL need collection evidence or the stored spelling with a capital inside a sentence. A turn or focus containing only the name SHALL accept that spelling at its start. Scripts without capitals waive the capital and position tests. A name of up to three characters inside a longer unspaced run SHALL need collection evidence.

#### Scenario: A title that is also a verb

- **WHEN** a row is titled "Sailing" and the turn asks about "sailing boats"
- **THEN** the name brings no row

#### Scenario: A one-word title inside a sentence

- **WHEN** the turn is "have we watched Quillmere?" and a row has that title
- **THEN** recall serves the row

#### Scenario: The message is only the name

- **WHEN** the turn is "Quillmere?", or the caller's focus is "Quillmere", and a row has that title
- **THEN** recall serves the row

#### Scenario: A strong name in two spellings

- **WHEN** rows are titled "Night Tram: North Line" and "Night Tram North Line", and the turn asks "when does Night Tram: North Line run?"
- **THEN** recall serves the row with the written title first and the other row after it, each counted under its own title

#### Scenario: The sentence ends with a sign that a title has too

- **WHEN** rows are titled "Who Moved Seven Lamps?" and "Who Moved Seven Lamps", and the turn is "have we seen Who Moved Seven Lamps?"
- **THEN** recall serves both rows

#### Scenario: A title of common words

- **WHEN** a row is titled "Two Weeks" and the turn says "back in two weeks"
- **THEN** the name brings no row

### Requirement: A collection word can support a weak row name

A weak name SHALL match any spelling when the same text has a separate stem from the admitted collection's title, summary or field names. Stopword stems and stems in more than half of eligible titles, with at least two title occurrences, SHALL give no evidence. Repeated occurrences of the name SHALL give no evidence and count its rows once. Each qualifying collection SHALL use the normal checks, count, order and bounds. A withheld collection SHALL supply neither evidence nor rows.

#### Scenario: Another word identifies the kind of item

- **WHEN** a collection titled Screenings holds a row named Glimmer and the turn says "did i like the screening glimmer?"
- **THEN** recall serves that row, with the same count and next step as a row found by its written name

#### Scenario: A short name is inside a longer unspaced run

- **WHEN** a one-to-three-character name appears inside that run
- **THEN** recall serves it only when another word of the same text supports the name in its collection

#### Scenario: More than one collection can supply a word

- **WHEN** a turn says a weak name twice and contains a word of each of two eligible collections holding that name
- **THEN** each collection counts each of its matching rows once, within the normal recall bounds

### Requirement: A likely weak name points at the title lookup

When only the tests of a weak name fail and a finished recall found nothing else, the reply SHALL open by saying that a title may match in Records, and name the tool that checks it. Its next step SHALL stay as it is without the name. A weak name of one word SHALL open the reply only when the turn writes it with a capital inside a sentence, or holds nothing but that name.

#### Scenario: An everyday word in small letters

- **WHEN** the turn is "is the shop open?", a row is titled "Open", and recall finds nothing else
- **THEN** the reply and its next step are the same as without that row

#### Scenario: The message is only the name in small letters

- **WHEN** the turn is "quillmere?", a row is titled "Quillmere", and recall finds nothing else
- **THEN** the reply opens by saying that a title may match in Records, and does not say that nothing matches

#### Scenario: The next step stays

- **WHEN** the turn is "quillmere?", and the next step without that row is a search or the check of the owner's skills
- **THEN** that step stays

### Requirement: A row found by name comes first and stays bounded

A row found by its name SHALL come before rows that are only new, and after those of another collection that the turn named. Recall SHALL serve at most five rows for one name and three collections found by name, with the count and the `query_records` call for the rest. When a reply has no room for the rows, it SHALL keep the collection's title and that call before any lead that shares only words with the turn. That call SHALL be the next step unless a move that ranks above it applies.

#### Scenario: Two fields hold the name

- **WHEN** four rows hold the name in one field, four others in a second field, and one row in both
- **THEN** the entry serves five rows and counts nine

#### Scenario: Two spellings share the five rows

- **WHEN** one row holds a strong name as the turn writes it, and eight rows hold another spelling of it
- **THEN** the entry serves the row with the written spelling and four others, and counts both spellings

#### Scenario: Many rows share a name

- **WHEN** 40 rows hold the name that the turn says
- **THEN** the entry serves five and names the call that lists all 40

#### Scenario: The turn names the collection and the row

- **WHEN** the turn names both, and five newer rows are in the same collection
- **THEN** the row found by name comes first

#### Scenario: A small reply

- **WHEN** the reply has no room for the row
- **THEN** it names the collection and the call that reads the row

### Requirement: Recall says when names were not checked

When the lookup of names was cut by time or left out, or its index has not read a commit yet, `limits` SHALL say that names in Records were not checked in full. For a collection that the index never covers, or whose rows are released one by one, `limits` SHALL say so when recall found nothing. The reply SHALL then not say that memory holds nothing on the subject. A recall that ran out of time SHALL say that first.

#### Scenario: The index is behind

- **WHEN** a commit has changed rows that the index has not read
- **THEN** `limits` says that names in some Records were not checked, and gives the call that checks

#### Scenario: The recall ran out of time

- **WHEN** a recall ran out of time, found nothing, and did not check the names in full
- **THEN** its first sentence says that the search did not finish, and `limits` names the unchecked names

#### Scenario: A row was found before the time ended

- **WHEN** a recall ran out of time after it found a row by its name
- **THEN** the reply serves the row, and its first sentence says that the time ran out

#### Scenario: The name stands in a long message

- **WHEN** a turn has more than 512 words, or its lookup ran out of time, and a name was found before that
- **THEN** recall serves the row, and `limits` says that names were not checked in full

#### Scenario: The owner's own rule withholds one row

- **WHEN** a policy withholds one row of a collection from the owner, and the turn is the name of that row, of another row of that collection, or of no row
- **THEN** the reply serves no row by name, `limits` says that names were not checked in full, and it is the same in all three cases

#### Scenario: One collection is kept in files

- **WHEN** recall found leads, and one collection is kept in files
- **THEN** the reply says nothing of names that were not checked

### Requirement: The setting for row names is on by default

`EVERMATTER_RECALL_ROW_NAMES` SHALL be on unless it is set to `off`. With `off`, recall and title lookup SHALL answer as they do without this capability. An engine that cannot serve a row found by name SHALL hand that recall to one that can. Only where the client's wait is measured to be too short for that SHALL it keep its reply and name the title lookup as the next step.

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
