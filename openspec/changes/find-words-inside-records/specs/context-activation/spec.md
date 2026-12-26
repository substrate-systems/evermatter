## MODIFIED Requirements

### Requirement: Recall serves current rows of the collections a turn reaches

`recall_context` SHALL serve a bounded `records` block with released rows, read time and `query_records` call of each strongly reached collection: rows that hold the turn's words first, then the newest. A collection reached only through a weak route (a lexical partial, an ambiguous, carried or named match, a related lead or a skills-block turn item), and not by words, SHALL get a header and the call. Store-held collections SHALL be read without a collection writer.

#### Scenario: A turn names a collection

- **WHEN** a turn names a Records collection exactly, by title or alias, the collection holds rows whose read is bounded, and no row matches by words
- **THEN** the reply serves its newest rows with keys, state fields, dates, read time and the call that reads the rest

#### Scenario: A collection is reached only through a weak route

- **WHEN** a collection reaches the turn only as a lexical partial, an ambiguous, carried or named match, a related lead or a skills-block turn item, and no word of the turn reaches its rows
- **THEN** the reply serves the collection's header and the call that reads it, without rows

#### Scenario: The collection is store-held

- **WHEN** the reached collection is held in the collection store
- **THEN** recall serves its rows without binding a collection writer

### Requirement: A turn-resolved Entity's link to a collection is a strong route

A Records collection SHALL be strongly reached when the turn reaches it by exact title or alias, a claims match, a resolved anchor, a method fit or words inside its rows, or when the page of an Entity that the turn resolves links to it. A link from any other served lead SHALL stay weak, and its entry SHALL be a header with the call.

#### Scenario: A resolved Entity links the collection

- **WHEN** the turn resolves an Entity page, and that page links to a Records collection
- **THEN** the collection is strongly reached, and its entry carries rows

#### Scenario: A link from another lead stays weak

- **WHEN** a served lead that is not a turn-resolved Entity page links to a Records collection
- **THEN** the collection's entry is a header with the call

### Requirement: A cut Records read gives the records_query next step

When the entry of a collection that a strong route other than words reached carries no rows or fewer than exist, `next_action.state` SHALL be `records_query`, unless `index_warming`, `ambiguous`, `method_reset`, `task_refresh`, `refresh_cut` or `review_due` applies. `records_query` SHALL take precedence over `method_selected`, `skill_check` and every later state. A surface that cannot call the Records query SHALL get no records move.

#### Scenario: A budget cut of task context still comes first

- **WHEN** the rows of a collection that a strong route other than words reached are cut and the budget also cut task context
- **THEN** `next_action.state` is `task_refresh`

#### Scenario: A surface without the Records query

- **WHEN** the rows of a collection that a strong route other than words reached are cut on a surface that cannot call the Records query
- **THEN** `next_action` carries no records move

#### Scenario: A collection that no other strong route reached gives no move

- **WHEN** words inside its rows, and at most a weak route besides, reached a collection, and its entry shows fewer rows than the collection holds
- **THEN** `next_action` is the one that the same turn gets without that entry

#### Scenario: Recall ran out of time and found only a row

- **WHEN** a recall did not finish, and a row that matched by words is all that it found
- **THEN** `next_action` says that recall did not finish, and does not say that it found no lead

### Requirement: The records_query move carries the full call

The `records_query` move's `tool` and `args` SHALL hold the surface's full Records query call: the collection and, when the read reached the rows, the read's columns and order. Rows put first by words need not lead it. It SHALL leave the page size to the query. Its `say` SHALL tell the agent to run the call before it says what the collection records. While a strong route other than words exists, the activation SHALL keep the next action's full room until the `records` block is charged.

#### Scenario: Rows cut by the block's bound give the query

- **WHEN** the rows of a collection that a strong route other than words reached exceed the block's bound, none of them was put first by words, and the catalogue is listed on the same turn
- **THEN** `next_action.state` is `records_query`, and its `args`, run as given, return the rows the entry would have shown, then the rows it left out, with the same columns, subject to the query’s row size limit

#### Scenario: A selected row exceeds the query limit

- **WHEN** the first selected store row exceeds the page limit before recall shortens its values
- **THEN** recall reports the read as unavailable and says to request fewer columns
- **AND** a query that reaches an oversized row at the start of any page reports the size limit

#### Scenario: An oversized row follows the preview

- **WHEN** a selected row beyond the preview exceeds the query limit
- **THEN** the lead describes paging without promising every row will fit
- **AND** the query returns the preceding rows and a continuation before reporting the size limit on the next page

### Requirement: Served Records rows say what was left out and carry an edit id only for the unrestricted owner

The `records` block SHALL give a row an edit id, the id that `query_records` returns and `edit_record` accepts, only when the unrestricted owner reads it: the owner with RAW authority, on a connection that no connector boundary limits. The row SHALL be a store row that carries its age or a versioned file row; every other row SHALL carry none. An entry that leaves out rows, unless only words reached it, SHALL lead with the count shown, the total or its absence, and the call to read by page.

#### Scenario: A truncated entry names its counts

- **WHEN** the block shows the unrestricted owner 5 of 9 rows of a store collection
- **THEN** the entry's lead says it shows 5 of 9 and names the call to read by page. Each shown row carries an id that `edit_record` accepts.

#### Scenario: Only the unrestricted owner gets an id

- **WHEN** another audience, or the owner through a connector that limits it, reads a store collection's rows
- **THEN** no served row carries an id, even a row that carries its age

#### Scenario: An edit to a hidden link leaves the preview unchanged

- **WHEN** only a link hidden from the reader changes
- **THEN** the reader's preview shows the same entry as before, and the owner's edit with the id from its own read is accepted

#### Scenario: A file row carries an id for the unrestricted owner alone

- **WHEN** the unrestricted owner and another audience read the rows of a versioned file collection
- **THEN** only the owner's rows carry ids, and the owner's edit by one of them is accepted

#### Scenario: A derived or dataset row carries no id

- **WHEN** the block serves the unrestricted owner rows of a derived collection or of a dataset collection
- **THEN** no served row carries an id

## ADDED Requirements

### Requirement: Words inside rows are looked up only while a setting is on

The setting `EVERMATTER_RECALL_RECORD_WORDS` SHALL switch the lookup of a turn's words inside Records rows and the index that it needs. It SHALL be off by default, and only the value `on` SHALL switch it on. While it is off, no word inside a row SHALL reach a collection or a row, recall SHALL read no word index, and the service SHALL write none. Every requirement on rows that words found applies only while it is on.

#### Scenario: The setting is not set

- **WHEN** the owner's turn holds a word that stands only in a row, and the setting is absent or `off`
- **THEN** the reply is the one that recall gives without the lookup, and says nothing about words inside Records
- **AND** the service starts no pass over Records rows, also after a commit

#### Scenario: The setting is switched on

- **WHEN** the service starts with the setting `on`
- **THEN** a pass brings the index to the store, and recall serves the rows that the turn's words find

### Requirement: Recall reaches a collection by words inside its rows

For the unrestricted owner, `recall_context` SHALL compare the turn's words with the text values of rows in store-held Records collections. A collection SHALL be reached when a value that names the row, or a value of a few words, holds a distinctive word of the turn, or when a short value holds two of its words that few rows hold together and that are both uncommon on pages. Whether a word is distinctive SHALL follow from how many rows, collections and pages hold it, never from a word list.

#### Scenario: Only a row holds the name

- **WHEN** the turn asks about an item by its brand, and the brand stands only in one row's name, however long that name is
- **THEN** the `records` block serves that row and says which words matched

#### Scenario: The name stands in another field

- **WHEN** the brand stands only in a value of a few words in a field that is not the row's key
- **THEN** the row is served in the same way, and the matching value is shown

#### Scenario: A common brand with a second word

- **WHEN** more rows than the bound hold the brand, and one row's value holds the brand and another word of the turn, both uncommon on pages
- **THEN** that row is served, also when the turn names the collection

#### Scenario: A chance word

- **WHEN** one word of the turn stands only in a remark of more than four words or in long text of a row, or in rows of more collections than the bound allows
- **THEN** no collection is reached by that word

#### Scenario: A collection that the turn names

- **WHEN** a turn names a collection exactly, and an older row of it holds a word of the turn that few of its rows hold
- **THEN** that row comes first, also where the collection is too large to be read by date

#### Scenario: A script without spaces

- **WHEN** the turn is a sentence in a script without spaces, and it holds the name that stands in one row
- **THEN** that row is served

### Requirement: A row found by its words counts as something found

When the `records` block serves a row that matched by words, `user_summary` SHALL name the collection among what memory found and SHALL NOT say that nothing matched. The entry SHALL say that its rows matched by words and were not checked for relevance. Its call SHALL return every row that matched, or the entry SHALL say that it does not.

#### Scenario: The row is the only thing found

- **WHEN** a matching row is all that a recall finds
- **THEN** `user_summary` says that memory found it, and never that nothing matched

#### Scenario: Two rows match in different fields

- **WHEN** a word of the turn stands in one field of one row and in another field of another row
- **THEN** the entry's call, run as given, returns both rows

#### Scenario: The rows that were found could not be read in time
- **WHEN** words found rows and the time ended before those rows were read
- **THEN** the reply SHALL say that rows were found and not read
- **AND** it SHALL NOT say that nothing matches the message

### Requirement: An entry reached by words is not the whole list

A collection that words and no other strong route reached SHALL get matching rows only. Its entry SHALL lead with their count, give the call that reads them, and say after the sentences on the matching rows that any other rows of the list were not read or counted, unless the reply serves the list's sums. Words SHALL give no entry when no matching row passes release. The entry SHALL be a header without rows when its rows may not be shown, were not read in time, or lack room in the reply.

#### Scenario: Every matching row is shown

- **WHEN** only words reached a collection, and the entry shows all its matching rows
- **THEN** the entry says, after the sentences on the matching rows, that any other rows of the list were not read or counted

#### Scenario: The sums of the list stand in the reply

- **WHEN** words found rows of a collection whose sums the same reply serves
- **THEN** the entry says where the sums stand, and does not say that other rows were not counted

#### Scenario: The rows may not be shown

- **WHEN** words found rows whose names the reply may not show
- **THEN** the collection gets a header with its call, and `user_summary` does not say that nothing matched

### Requirement: An entry says how to read the rows that it does not show

When the matching rows may not all stand on the first page of the entry's call, the entry SHALL say to read page by page. An entry without room for its rows SHALL still count them, and `limits` SHALL NOT call them unchecked. When the reply has no room for any entry and recall found nothing else, `user_summary` SHALL say that recall reached Records.

#### Scenario: The rows lack room

- **WHEN** the entry of a collection that words reached has no room for its rows
- **THEN** it counts the rows and says how to read them
- **AND** neither `limits` nor `user_summary` says that they were not checked or that nothing matched

### Requirement: The word lookup is honest about its coverage

When the lookup was not done in full for a readable collection that the index covers, whatever the cause, `limits` SHALL say that words inside some Records were not checked and name the Records query. For collections that the index never covers, `limits` SHALL say so only when the recall found nothing. Recall SHALL NOT write the index or wait for it. A matching row SHALL be served only if its current released values still hold the words that matched.

#### Scenario: A change that the index has not read

- **WHEN** a collection changed after the index last read it
- **THEN** the reply says that words inside some Records were not checked

#### Scenario: The lookup was cut

- **WHEN** the block's deadline ends the lookup, the page counts cannot be read, or the message holds more words than the lookup takes
- **THEN** the reply says that words inside some Records were not checked

#### Scenario: A collection that is never indexed

- **WHEN** a readable collection is kept in files, and the recall finds a page
- **THEN** `limits` says nothing about words inside Records

#### Scenario: The index names a collection that is gone

- **WHEN** the index still holds a collection that the store lacks, and words find rows there and elsewhere
- **THEN** the other collections are served, and the reply says that words inside some Records were not checked

#### Scenario: A row changed since it was indexed

- **WHEN** an indexed row no longer holds the word, or was retracted
- **THEN** recall does not serve it as a match

#### Scenario: A collection arrives by import or restore

- **WHEN** a collection's rows were replaced by an import, or the store was restored from a copy
- **THEN** the index reads that collection again before it counts as checked

### Requirement: Words alone bring at most two collections

Of the collections that words and no other strong route reached, the reply SHALL serve at most two. The one whose best row holds more words of the turn SHALL come first, then the one whose best row changed later. The reply SHALL count the others in the block's `omitted`, and a word that only their rows hold SHALL be said, with its collection where that can be named, as a word of rows that the reply does not show.

#### Scenario: The words reach three collections

- **WHEN** three words of the turn each stand in one row of another collection
- **THEN** the reply serves two of the collections and counts the third as omitted
- **AND** `limits` names the word of the third and its collection, with the Records query

### Requirement: A word that rows hold is never kept silent

This covers the values that the word index holds: names, and values of a few words, in text fields that refer to no other row. When such a value holds a word that is uncommon on pages, and the lookup was done in full, the reply SHALL show a row with it, name it in an entry, or say in `limits` that rows not shown hold it. `limits` SHALL name at most two such words and say when there are more. It SHALL name no word whose rows are all shown, or whose rows no longer hold it.

#### Scenario: Too many rows hold the word

- **WHEN** the turn's only word that rows hold stands in one row more than the bound, in one collection
- **THEN** `limits` names the word and the Records query

#### Scenario: Too many collections hold the word

- **WHEN** the word stands in one row each of more collections than the bound
- **THEN** `limits` names the word in the same way

#### Scenario: There are more words than are named

- **WHEN** three such words of the turn stand only in rows that the reply does not show
- **THEN** `limits` names two of them and says that Records hold more words of the message

#### Scenario: The word stands in a value that the index does not hold

- **WHEN** a word of the turn stands only in a link, a list or an enum value, or is a name of digits only
- **THEN** the reply does not have to say so

#### Scenario: The rows of an entry were not read

- **WHEN** words found rows, and the time ended before they were read
- **THEN** `limits` names their words, because the entry does not

#### Scenario: A row that is served holds the word

- **WHEN** the word stands in more rows than the bound, and a served row holds it together with another word of the turn
- **THEN** `limits` does not name it

### Requirement: A word that is not shown is named with its lists

For each word that `limits` names, it SHALL name at most two lists that hold it in a row that is not shown, as examples: whenever a list is named, the reply SHALL say that further lists may hold the word. A word without a named list SHALL stand apart. `limits` SHALL describe the Records query, on every list that may hold the word, with a filter on a text field. A list that the caller may not see SHALL never be named. When no list can be named, `limits` SHALL still name the word.

#### Scenario: One list holds the word

- **WHEN** a further collection, which the reply does not serve, holds the word
- **THEN** `limits` names the word and that collection's title, and the query that it describes returns the row
- **AND** it says that further lists may hold the word

#### Scenario: More lists hold the word than are named

- **WHEN** the turn names two collections, the reply serves three, and a word stands in two further collections
- **THEN** the reply does not say or suggest that the lists that it names are all that hold the word

#### Scenario: Two words stand in different lists

- **WHEN** two such words stand in rows of two different lists
- **THEN** `limits` names each word with its own list

#### Scenario: The caller may not see the list

- **WHEN** the only list that holds the word is withheld from the caller when its name is read
- **THEN** `limits` names the word and no list

#### Scenario: The names have no room

- **WHEN** the reply does not fit its size with the names of the lists
- **THEN** the names go before any other part of the reply, and `limits` still names the words and the Records query

#### Scenario: The cut reply has room for the names

- **WHEN** that reply, once cut, has room for the names of the lists beside everything that it holds
- **THEN** `limits` names the lists

### Requirement: The summary does not deny a word that rows hold

When recall found nothing else, `user_summary` SHALL name the words that `limits` names, and SHALL NOT say that nothing in memory matches. It has two exceptions, and in both `limits` SHALL still name the words. When a block is unchanged since the caller got it, `user_summary` SHALL say that first. When the time ran out or a part of memory could not be read, it SHALL say that memory did not finish searching.

#### Scenario: Only rows that are not shown hold a word

- **WHEN** too many rows hold the turn's only word that rows hold, and recall finds nothing else
- **THEN** `user_summary` names the word and the Records query

#### Scenario: Time ran out

- **WHEN** the same recall did not finish
- **THEN** `user_summary` says so, and `limits` names the word

#### Scenario: Everything was searched

- **WHEN** a word in rows that are not shown is all that `limits` holds
- **THEN** `user_summary` names it, also beside something found, and does not say that memory could not search everything

### Requirement: A gap in the lookup is never dropped from the limits

`limits` holds at most four sentences. When the word lookup ran and `limits` has no room for a sentence about something that was not looked up, one of the sentences kept SHALL say so. When that sentence is the one on words inside Records, the sentence kept SHALL say that such words were not checked. Without the lookup, `limits` SHALL stay as it was.

#### Scenario: More gaps than limits

- **WHEN** the list of Records collections could not be loaded, the turn reached a collection and a plan that were not read, rows that are not shown hold a word, and the word lookup did not finish
- **THEN** `limits` holds four sentences, and one of them says that words inside some Records were not checked

### Requirement: The word lookup tells a restricted caller nothing

A caller other than the unrestricted owner SHALL get the reply that the lookup's absence would give. The reply SHALL be the same whether or not a row that the caller may not read holds a word of the turn.

#### Scenario: A hidden row holds the word

- **WHEN** a restricted caller's turn holds a word that stands only in a row withheld from that caller
- **THEN** the reply equals the reply for the same vault without that row

### Requirement: An engine without the lookup hands the recall over

While the lookup is switched on, an engine that serves recall and does not have the lookup SHALL hand the unrestricted owner's recall to the engine that has it. It SHALL NOT answer without the lookup.

#### Scenario: Another engine serves recall

- **WHEN** the setting is `on`, and an engine without the lookup receives the owner's recall
- **THEN** the reply is the one that the engine with the lookup gives

### Requirement: The word index is derived

The word index SHALL be a separate file that holds word stems and row numbers of current rows only. Losing it SHALL lose no fact, and no save SHALL wait for it. A retracted or changed row's old words SHALL leave it when the index next reads the collection.

#### Scenario: The file is deleted

- **WHEN** the index file is deleted while the service runs
- **THEN** recall works, says that words inside some Records were not checked, and the index is built again
