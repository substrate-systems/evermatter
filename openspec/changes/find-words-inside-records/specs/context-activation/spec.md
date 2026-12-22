## ADDED Requirements

### Requirement: Recall reaches a collection by words inside its rows

For the unrestricted owner, `recall_context` SHALL compare the turn's words with the rows of store-held Records collections. It SHALL reach a collection when a distinctive word of the turn stands in a value that names one of its rows, or when one row holds two of the turn's words and one is distinctive. A word SHALL be distinctive only within declared bounds on the collections, rows and pages that hold it, never by a word list.

#### Scenario: Only a row holds the name

- **WHEN** the turn asks about an item by its brand, and no title, alias or claim of a collection matches but one row's name holds the brand
- **THEN** the `records` block serves that row with its collection and says which words matched

#### Scenario: A common word reaches nothing

- **WHEN** the only word of the turn that rows hold stands in rows of more collections than the bound allows
- **THEN** no collection is reached by that word

#### Scenario: A chance word in a long note

- **WHEN** one distinctive word of the turn stands only in a free-text field of a row and no other word of the turn stands in that row
- **THEN** the collection is not reached by words

### Requirement: Rows that hold the turn's words come first

In a collection that the turn reached, the entry SHALL serve the rows that hold the turn's words before its newest rows, whatever the collection's size and whether or not it has a date to order by. An entry reached only by words SHALL serve matching rows only. The entry SHALL say that these rows matched by words and were not checked for relevance.

#### Scenario: A large collection without a date

- **WHEN** the turn names a collection above the scan bound with no date field, and one row holds another word of the turn
- **THEN** the entry serves that row instead of reporting that the collection is too large

#### Scenario: An old row that the turn names

- **WHEN** the turn names a collection ordered by date, and a word of the turn stands only in its oldest row
- **THEN** that row is served first and the newest rows fill the remaining places

### Requirement: The word lookup is honest about its coverage

When the word index is building, behind the store, missing or unreadable, `limits` SHALL say that words inside Records were not fully checked and name the Records query. Recall SHALL NOT wait for the index. A served row SHALL pass the same release as every other Records row and SHALL still hold the words in its current released values.

#### Scenario: A row saved a moment ago

- **WHEN** a row was saved after the index last read the store
- **THEN** the reply says that words inside Records were not fully checked

#### Scenario: A row changed since it was indexed

- **WHEN** an indexed row no longer holds the word, or was retracted
- **THEN** recall does not serve it as a match

### Requirement: The word lookup tells a restricted caller nothing

A caller other than the unrestricted owner SHALL get the `records` block without the word lookup. The reply SHALL be the same whether or not a row that the caller may not read holds a word of the turn.

#### Scenario: A hidden row holds the word

- **WHEN** a restricted caller's turn holds a word that stands only in a row withheld from that caller
- **THEN** the reply equals the reply for the same vault without that row

### Requirement: The word index is derived and leaves with its rows

The word index SHALL be a separate file that recall can lose without losing a fact. It SHALL follow the store's change log, so a row saved by any writer reaches it, and no save SHALL wait for it. When data is erased from the store, the erase SHALL remove the index file before it reports that the data is gone.

#### Scenario: The file is deleted

- **WHEN** the index file is deleted while the service runs
- **THEN** recall works, says that words inside Records were not fully checked, and the index is built again

#### Scenario: Erased data

- **WHEN** a source whose words stand in an indexed row is erased
- **THEN** no index file that holds those words remains when the erase reports success
