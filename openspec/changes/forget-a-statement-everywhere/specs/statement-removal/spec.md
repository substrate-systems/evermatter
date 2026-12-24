## ADDED Requirements

### Requirement: Finding is read-only and reads every file

Find SHALL take known pages or sentences and up to ten wordings, and SHALL change nothing. It SHALL read every file in the memory, program state and log folders, wherever the log folder is set, not only places that a list names. It SHALL search the call list and program logs and name each that holds a wording. It SHALL read the assistant helpers' folders in the user's cache when they are on this computer, else SHALL name `helper files on your other computers` as not searched.

#### Scenario: A place that no rule names

- **WHEN** a file in a searched folder, of a kind that no requirement names, holds a wording
- **THEN** find reports that file

#### Scenario: A program log in a folder set elsewhere

- **GIVEN** the log folder is set outside the program state folder
- **WHEN** a program log there holds a wording
- **THEN** find reports it and names the log as holding the words

#### Scenario: Find changes nothing

- **WHEN** find completes
- **THEN** every page, version, store row and record holds the bytes it held before, except that the call list may gain a line for find itself
- **AND** that line holds no wording

#### Scenario: Helper files

- **WHEN** a helper file in the user's cache on this computer holds a wording
- **THEN** find reports it

#### Scenario: No helper folder on this computer

- **GIVEN** no helper folder is on the computer that runs the program
- **WHEN** find runs
- **THEN** the reply names `helper files on your other computers` as not searched

### Requirement: Letters are compared one way

Finding SHALL treat upper and lower case as equal, SHALL keep accents distinct, and SHALL count line breaks and runs of spaces as one space. Text and wordings SHALL be compared after Unicode NFC. Each wording SHALL also be compared in its file-name form, in page text, links, file names and logged paths. Text held inside JSON, base64 or gzip SHALL be unpacked before it is compared, including the original of an imported collection and a compressed export.

#### Scenario: Case and line breaks

- **WHEN** a page holds `MIRA` at the end of one line and `SWIMS` at the start of the next, and the wording is `Mira swims`
- **THEN** find reports the page

#### Scenario: Accents are kept

- **WHEN** a page holds `Míra swims`, its file name does not hold the wording and the only wording is `Mira swims`
- **THEN** the page is not counted as holding the wording

#### Scenario: One accent stored in two ways

- **WHEN** a page holds `Míra` with the accent as a separate character and the wording holds it as one character
- **THEN** find reports the page

#### Scenario: The file-name form

- **WHEN** the wording is `Mira swims`, a page's file is `mira-swims.md`, another page links to `[[mira-swims]]` and a log line holds that path
- **THEN** find reports all three

#### Scenario: Packed text

- **WHEN** a base64 original inside a record store and a gzip part of an export each hold a wording
- **THEN** find reports both

#### Scenario: A number, a date and a choice in a record

- **WHEN** rows hold the number 734219, the date 2026-03-14 and the choice `Diabetes`, and each is a wording
- **THEN** find reports each row by its values as a reader sees them, in every form in which the record store keeps rows

### Requirement: Findings come as found, to be read and not checked

Find SHALL reply with three lists. Found: a page in full, any other place by the passage or the entry that holds a wording. To be read: every other text that a link ties to a found page, and what a found version, recap, row, save or draft says beyond the shown pages; at most 50 in one reply, with the number not read and the way to the next ones. Not checked: every file it could not read, counted by kind. The reply SHALL say that texts with no link to a found page are in neither list.

#### Scenario: A second sentence on a found page

- **WHEN** a page holds a wording in one sentence and says the same in other words in another
- **THEN** the found list shows the whole page

#### Scenario: A second sentence only in an earlier version

- **GIVEN** an earlier version holds a wording in one paragraph and says the same in other words in another that the page no longer has
- **WHEN** find runs
- **THEN** the found list shows the first and the to-be-read list holds the second

#### Scenario: One entry of a long log

- **WHEN** one entry of a log of 60 MB holds a wording
- **THEN** find shows that entry and says that the rest of the log was not read for other words
- **AND** the rest is in no list

#### Scenario: Other words on linked pages

- **GIVEN** ten sentences that say the statement in other words stand in texts that a link ties to found pages
- **WHEN** find runs
- **THEN** each of the ten is in the found list or the to-be-read list

#### Scenario: Other words on a page without a link

- **GIVEN** one such sentence stands on a page with no link to a found page
- **WHEN** find runs
- **THEN** it is in neither list
- **AND** the reply says that texts with no link were not read

#### Scenario: More than fifty texts to read

- **WHEN** 60 texts belong in the to-be-read list
- **THEN** 50 are listed and the reply says that 10 were not read
- **AND** the next call for that list gives those 10

### Requirement: A long found list comes in parts

No reply of find SHALL, as JSON in UTF-8, be larger than 64 KB. A longer list SHALL come in parts, each with the number of places not shown yet and a way to fetch the next ones. A text shown for its words SHALL hold a wording. A page longer than one part SHALL go on in the next. A call SHALL be able to fetch one listed place in full, in parts where it is long, except a place that is listed without its text.

#### Scenario: A long page with many earlier versions

- **GIVEN** a page of forty paragraphs and forty earlier versions of it hold a wording
- **WHEN** find runs and each next part is fetched
- **THEN** no reply is larger than 64 KB and the parts together name each of the forty-one places once

#### Scenario: The words in one of many texts of a place

- **WHEN** a stored reply keeps 180 texts and one of them holds a wording
- **THEN** find shows that text

### Requirement: Find misses nothing without saying so

Before it ends, a search SHALL look over all files once more and read again each that is new or changed, except what can be rebuilt. A file or folder that cannot be read to its end, raises an error or costs more than one file may SHALL count as not checked, and the search SHALL go on. The reply SHALL say that what is saved or moved during that last look, and words in a spelling unknown to the search, can be missing and, when a database was read, that bytes of deleted rows can stand in it.

#### Scenario: A page that moves during the search

- **GIVEN** a page that holds a wording stands in a folder that was not read yet
- **WHEN** it is moved into a folder that was already read, and the search goes on to its end
- **THEN** find reports the page

#### Scenario: A stored file that cannot be read to its end

- **WHEN** ordinary text with a wording follows the packed part of a file, or a stored reply makes its reader fail
- **THEN** find searches what it can read, counts the file as not checked and reads the other files

#### Scenario: Words in a spelling that the search does not know

- **WHEN** another program stored the words in a form that the search cannot read, and nothing in the file shows it
- **THEN** the reply has said that such words can be missing, and does not claim that no place is left

#### Scenario: A small file that unpacks into very much

- **WHEN** a packed file or a stored reply would take more memory or time than one file may have
- **THEN** find stops reading it, counts it as not checked and ends in time

#### Scenario: Rows that were deleted earlier

- **WHEN** a database of the program was read
- **THEN** the reply of find, and later the answer of the removal, say that bytes of deleted rows can still stand in a database file

### Requirement: A closed folder stays closed to find

While a folder is closed to assistants, find SHALL show a stored text, title or name only if each page or collection it belongs to is known to stand outside closed folders now: by id, or by a path where a page stands and which no other page has left. A bin entry without such a page SHALL be judged by the path it left. Any other place SHALL be named by its kind and folder without its text, a file in a closed folder by that folder or its memory id alone, also when a later call asks for it.

#### Scenario: A waiting save, a record and a recording in a closed folder

- **GIVEN** a failed save, a row of a collection and the text read out of a recording hold a wording, and their folder is closed
- **WHEN** find runs and each place is asked for in full
- **THEN** each is named without its text

#### Scenario: A page that was moved into a closed folder

- **WHEN** an earlier version holds a wording and its page now stands in a closed folder
- **THEN** find names the version without its text

#### Scenario: A log entry about a page that was moved into a closed folder

- **GIVEN** a log entry and a failed save name a page by its old path, and the page now stands in a closed folder
- **WHEN** they hold a wording
- **THEN** find names both without their text, also when another page stands at the old path now

#### Scenario: A save whose page is not known

- **WHEN** a folder is closed and a failed save names a page by a path at which no page stands
- **THEN** find names the save without its text

#### Scenario: The names of files in a closed folder

- **WHEN** a file in a closed folder holds a wording, is linked to a found page or cannot be read
- **THEN** no reply holds its file name or the names of the folders below the closed one

#### Scenario: A bin entry from an open folder

- **WHEN** another folder is closed and a bin entry whose page stood in an open folder holds a wording
- **THEN** find shows the entry

#### Scenario: A linked text in a closed folder

- **WHEN** a page in a closed folder links to a found page and holds no wording
- **THEN** it is not shown, and the reply counts it as not read

### Requirement: What a closed folder hides can still be removed

A save, a bin entry or another thing that a removal may delete whole and that does not itself stand in a closed or write-protected folder SHALL go when the call marks it although a closed folder hid its text, after the person was told so. This is the one exception to the rules that such a thing is shown in full first. Any other place that a closed folder hides, a version, a row or a log entry among them, SHALL NOT be deleted whole.

#### Scenario: A failed save in a closed folder

- **GIVEN** find named a failed save without its text because its folder is closed
- **WHEN** the person is told so and the call marks the save
- **THEN** the reply hands over the existing confirmation without the text

#### Scenario: A log entry of a closed folder

- **WHEN** find named a log entry without its text because of a closed folder and the call marks it whole
- **THEN** the removal is refused and nothing changes

### Requirement: The ways out of a hidden text are told

When a closed folder hides the text of found places, the reply of find SHALL say how many they are, that no sentence in them can be cut while they are hidden, and the two ways out: the owner opens the folder and finds again, or marks whole a save or another such thing that does not itself stand there. It SHALL say that an open folder can be read and searched by every assistant that uses the memory.

#### Scenario: A page in a closed folder

- **WHEN** a page in a closed folder holds a wording
- **THEN** the reply counts it among the places that were not shown and tells both ways out and what opening means
- **AND** it says that a removal never changes or deletes a file in that folder, so for the page only opening helps

#### Scenario: Nothing is hidden

- **WHEN** no found place is hidden by a closed folder
- **THEN** the reply says nothing of closed folders

### Requirement: A protected folder is not written

A file in a folder that the owner has closed or protected against writing SHALL stay as it is, with its earlier versions and its rows. The reply before the yes SHALL name each found file of that kind, or its folder alone where that is closed, and SHALL say that the owner lifts the protection first and then finds again. The answer after the removal SHALL name it as a place that can still hold the words.

#### Scenario: A page in a folder protected against writing

- **WHEN** a found page stands in a folder that is protected against writing and the call marks a sentence on it
- **THEN** the reply before the yes names the page and how to lift the protection
- **AND** the page and its earlier versions are unchanged after the removal

#### Scenario: A folder protected after the yes was asked for

- **WHEN** the owner protects a folder between the reply before the yes and the yes
- **THEN** no file in it changes and the answer names what stayed

### Requirement: What cannot be rebuilt is read first

Find SHALL read pages, versions, record stores, saves, stored replies and logs first, then every other file, and last the files and tables that the program can build again. One of those that holds a wording SHALL be listed once, without a text. When the time runs out, the reply SHALL count what was not read by kind and SHALL NOT say that the words were not found, and the next call SHALL go on from the last place read, inside a long file too, or say to start again where that place is lost.

#### Scenario: A large search file and a small record store

- **GIVEN** a search file takes longer to read than the call may last and a record store holds a wording
- **WHEN** find runs
- **THEN** the reply lists the record store and counts the search file as not checked

#### Scenario: The time runs out before a place with the words

- **WHEN** the time runs out and no place read so far holds a wording
- **THEN** the reply says that the search is not complete
- **AND** calls that follow reach the last file, also past a file that takes longer than one call, and for an owner with no command line

#### Scenario: A linked text read before its page was found

- **GIVEN** the first call read a text that links to a page, and a later call found the wording on that page
- **WHEN** the last call of the search replies
- **THEN** the lists of all calls together hold what one search without a time limit would list
- **AND** each reply before the last says that linked texts can still be missing

### Requirement: A secret is compared and never shown

Find SHALL compare a kept sign-in, key or token by whole words only, name it by location and kind only, and say that longer words there can be missing. A removal SHALL leave it. The part of the program that owns it SHALL declare the field, or the file when it holds nothing else; text beside it is shown and cleaned as usual. The same SHALL hold for a file in the memory folder, no page and cleaned by no requirement here, that reading refuses or whose path there has a part that starts with a dot.

#### Scenario: A wording that occurs in a sign-in

- **GIVEN** the program's folder holds a sign-in with a refresh token
- **WHEN** find runs with a word that stands in it, and again with that file as a known page
- **THEN** both replies name the place and its kind, and neither holds any text of it

#### Scenario: A token is guessed letter by letter

- **WHEN** find runs with the first letters of a kept token, and again with one letter more
- **THEN** no reply differs from one for letters that stand nowhere

#### Scenario: A secret beside the words

- **WHEN** a stored reply holds a wording in its result and a commit token in another field
- **THEN** find shows the passage of the result and not the token, and a removal replaces the text of the reply

#### Scenario: A page version

- **WHEN** a kept version of a page, which reading by its own path refuses, holds a wording
- **THEN** find shows its passage and a removal cleans it
- **AND** where the owner has closed the page's folder, find names the version without its text, as it names the page

#### Scenario: A token in the memory folder

- **WHEN** the settings of a version control tool, a `.env` file and the settings of an editor's plugin each hold a wording and a token
- **THEN** find names each file and shows none of its text
- **AND** a program log in a state folder under a folder that starts with a dot is shown as usual, and so is a page in such a folder of the memory

### Requirement: Another memory's words are not shown

In a log or a store of replies that several memories share, an entry that names another memory SHALL be compared by whole words and listed by place and kind only, and a removal SHALL leave it. One that names none SHALL count as this memory's own when neither the state folders nor the shared folder show another; otherwise it SHALL be listed that way, marked as shared, and cleaned only when the call marks it, past-search lines aside. Other state folders SHALL be counted as not searched, unnamed.

#### Scenario: One memory on the computer

- **GIVEN** the computer holds the state folder of one memory and a stored reply names no memory
- **WHEN** that reply holds a wording
- **THEN** find shows its passage

#### Scenario: Two memories on one computer

- **GIVEN** the computer serves two memories, from one state root or from two, and a stored reply that names neither holds a page title of memory B
- **WHEN** the owner of memory A finds with a word of that title
- **THEN** the reply lists the place as shared and does not hold the title

#### Scenario: A memory folder that was moved

- **GIVEN** the memory folder was moved and its earlier state folder is still there
- **WHEN** find runs
- **THEN** the reply counts one state folder as not searched and does not give its name

### Requirement: A file that cannot be read is counted as not checked

A picture, recording, PDF or other saved document SHALL be judged by the text read out of it. One with no such text, an original whose only copy is in a separate store, and any file that cannot be read SHALL be counted as not checked and SHALL NOT be counted as free of the words.

#### Scenario: Three kinds of unread file

- **GIVEN** a recording with no text read out of it, an original whose only copy is in a separate store and a file that cannot be opened
- **WHEN** find runs
- **THEN** the not-checked list counts three files, each under its kind

#### Scenario: Keys inside a record store

- **WHEN** a record store holds the program's own short keys beside its rows and every row was read
- **THEN** the store is not counted as not checked

### Requirement: Removal acts only on what the caller marked in a list

A removal SHALL act only on the places and sentences that the call marks in a find list and, where a requirement here says so, on unmarked copies of the wording. The find reply SHALL say that such copies go too. It SHALL tell the assistant to drop lookalikes, to mark the exact sentence in each place, to show the person what remains and the number of files not checked, and to ask before it removes.

#### Scenario: The reply carries the steps

- **WHEN** find replies with found places
- **THEN** the reply tells the assistant to drop lookalikes, mark the sentences, show them with the not-checked count and ask before it removes

#### Scenario: A lookalike stays

- **GIVEN** the wording `Mira` also finds a page about `Miranda`
- **WHEN** the call marks only sentences about Mira
- **THEN** every version of the page about Miranda is unchanged

### Requirement: A removal takes two calls

The first call of a removal SHALL carry the marks, change nothing and give the reply before the yes: each marked sentence with what remains around it, each thing that goes whole, what stays and what is lost. The second call SHALL name that reply. It counts as the person's yes, and the removal SHALL start at once. A second call that names no such reply SHALL be refused and change nothing. The rules on a current list hold for both calls.

#### Scenario: The first call

- **WHEN** a removal is called with marks for the first time
- **THEN** no file and no store changes, and the reply shows what goes, what stays and what is lost

#### Scenario: A sentence in forty versions

- **WHEN** what the first call has to show is longer than one reply may be
- **THEN** it comes in parts as a long found list does, and a second call is refused until every part was fetched

#### Scenario: The second call without the first

- **WHEN** a removal is called as confirmed and names no reply of a first call
- **THEN** it is refused and nothing changes

### Requirement: A marked value that is no text becomes empty

When the call marks a number, a date, a choice or another value that is no text, removal SHALL make it empty in the current row by a new version, and in place in every earlier version and in a retracted row. Where the collection does not allow the field to be empty, that value SHALL stay and the answer SHALL name the row as still holding it; a sentence marked in the same row is cut all the same.

#### Scenario: A choice that may be empty

- **WHEN** the call marks the choice `Diabetes` in a row whose field may be empty
- **THEN** the field is empty in the row and in each version that held the choice, and every other value stays

#### Scenario: A field that must have a value

- **WHEN** the marked value stands in a field that must have one
- **THEN** that value is unchanged and the answer names the row as still holding it
- **AND** a sentence marked in the same row is cut

### Requirement: A removal without a current list is refused

The server SHALL refuse a removal that names no find list, and one when a marked text, or the page or record that holds it, has changed since the list was made, other than by this removal. New lines in a log SHALL NOT cause a refusal. A refused removal SHALL change nothing. The server cannot check that the person said yes; that stays with the assistant.

#### Scenario: No list

- **WHEN** removal is called with no find list
- **THEN** it is refused and nothing changes

#### Scenario: A marked page changed

- **WHEN** another write changes a page with a marked sentence after the list was made and removal is called with that list
- **THEN** it is refused and nothing changes
- **AND** the refusal says to find again

#### Scenario: A log that grew

- **WHEN** a listed log gained lines after the list was made and no marked text, page or record changed
- **THEN** the removal is not refused

### Requirement: A list lasts until the removal is done

From the second call until the removal is done, its marks and check numbers SHALL be kept, so that a program that starts again can go on. A list that is lost before the yes SHALL be refused with the word to find again.

#### Scenario: The program starts again

- **WHEN** the program starts again before the yes, and in another run after it
- **THEN** the first removal is refused with the word to find again, and the second goes on where it stopped

### Requirement: Only the owner with full access finds or removes

Find and removal SHALL be served only to the owner of the memory with full access. Every other caller SHALL get one same refusal whether or not any stored text holds the wording, and SHALL learn no page, place, count or name from it.

#### Scenario: A restricted reader

- **WHEN** a restricted reader calls find with a wording on a page it cannot see, find with a wording that stands nowhere, and removal with or without a list
- **THEN** every call gets the same refusal, which names no page, place or count
- **AND** nothing changes

### Requirement: Only the marked sentence is cut

Removal SHALL cut the marked sentence from the page and from every earlier version, recap and row version that holds it, and SHALL keep every other sentence letter for letter. It SHALL NOT delete a whole version. Whole deletion SHALL be limited to the cases that this capability names.

#### Scenario: Every version keeps the rest

- **WHEN** the sentence stands in a page and in its earlier versions and removal completes
- **THEN** no version holds it and every version still exists
- **AND** every other sentence of every version is byte-identical

### Requirement: An unmarked replacement takes whole words only

Where a removal replaces a wording that no mark names as a stretch, as in a log line, a stored reply, the title or file name of a page that the call marks, or a link to such a page, it SHALL act on whole words only. An edge of a match SHALL count as whole where a letter on either side of it belongs to a script that puts no spaces between words. In the path of a page that goes whole, letters inside a longer word SHALL count too.

#### Scenario: A longer name in a link

- **WHEN** the wording is `John Smith`, one link reads `John Smith` and points to a page that goes whole, and another reads `John Smithson` and points to one that stays
- **THEN** the first reads `removed on request`, the second is unchanged and the answer names its page

#### Scenario: A page about someone else

- **WHEN** the wording is `Mira` and the call does not mark the page `Mira Lopez`
- **THEN** that page keeps its title and its file name, and links to it are unchanged

#### Scenario: A script without spaces

- **WHEN** the wordings are `田中` and `Mira`, and log lines that no mark names hold `田中さんは糖尿病です` and `Miraは泳ぐ`
- **THEN** the letters of the wordings go from both lines

#### Scenario: A path with an ending

- **WHEN** the wording is `Mira` and the page `miral-diabeet.md` is marked whole
- **THEN** it gets a path without `mira` before it is deleted

### Requirement: A longer word that stays is named

A longer word that holds the letters of a wording and that no mark names SHALL stay. The answer SHALL name its place and SHALL say that it can be the same word with an ending, which goes when it is marked or given as a wording. That SHALL NOT make a removal unfinished.

#### Scenario: A form with an ending

- **WHEN** the wording is `Mira` and a log line that no mark names holds `Miral`
- **THEN** the line is unchanged, and the answer names the log and says how that form can go too

### Requirement: Named things are deleted whole, after they are shown

Only what the call marks whole after it was shown in full, a closed folder aside, SHALL be deleted whole: a bin entry; a page; an unfinished upload or downloaded link; text read out of media but never applied; a waiting save; a saved document that no derived collection needs. Of an original longer than one reply, its entries with the words, name, kind and size are enough. A page's history SHALL go with it. Links to it SHALL become plain words, or `removed on request` where they hold a wording.

#### Scenario: A page only about the statement

- **WHEN** the call marks a page whole in a list whose reply contained it
- **THEN** the page and its earlier versions are deleted and the bin holds nothing of them
- **AND** a link to it whose text and target hold no wording becomes plain words, and any other link to it reads `removed on request`

#### Scenario: A page that the reply did not contain

- **WHEN** the call marks a page whole and the list's reply did not contain it
- **THEN** the removal is refused and nothing changes

#### Scenario: A long text that was shown by passage only

- **WHEN** the call marks a bin entry of 200 KB whole and only the passage with the words was shown
- **THEN** the removal is refused and says to fetch the whole text first

#### Scenario: A recording or a picture

- **WHEN** the call marks a recording whole whose read-out text was shown in full, and a picture with no such text that was named with its kind
- **THEN** both count as shown and the removal is not refused for that

#### Scenario: A saved export too long to show

- **WHEN** the call marks a saved text export of 100 MB whole after find showed the entries with the words, its name, its kind and its size
- **THEN** it counts as shown

#### Scenario: A bin entry

- **WHEN** a bin entry holds the words and the call marks it whole
- **THEN** the entry and its side file are deleted
- **AND** where the deletion that made the entry is not finished, the removal waits for it first

#### Scenario: Text read out but never applied

- **WHEN** a recording has text that holds the words and was never applied to a page
- **THEN** the text is shown first, then the result is deleted and its job is closed
- **AND** the job does not produce the text again

#### Scenario: An unfinished upload

- **WHEN** an unfinished upload or a downloaded link holds the words
- **THEN** it is shown before it is deleted
- **AND** one that does not hold them is left to expire

### Requirement: A page deleted whole leaves only the proof of its deletion

A page that a removal deletes SHALL take the way of every deletion, its proof and its bin entry included. The same removal SHALL delete that bin entry once the deletion is recorded as finished, and before the removal reports done. Because the proof keeps the page's path for good, a page whose path holds a wording SHALL first get a path without one, in another folder where the folder's name holds it.

#### Scenario: The name of a page that goes whole holds the words

- **WHEN** such a page is marked whole
- **THEN** it is renamed before it is deleted, and the lasting proof of its deletion holds only the new path

#### Scenario: The folder of a page that goes whole holds the words

- **WHEN** a page is marked whole in a folder whose name holds the words
- **THEN** it leaves that folder before it is deleted, and the lasting proof of its deletion holds none of the words

#### Scenario: A stop between the deletion and the bin

- **WHEN** the server stops after the page went to the bin and before that entry is gone
- **THEN** the removal goes on after the start, deletes the entry and only then reports done

### Requirement: A title or file name with the words is renamed

Where the title or file name of a marked page that stays holds the words, removal SHALL give it a name without them that no deletion proof holds, and SHALL repoint links to it. It SHALL NOT record the old name anywhere, and SHALL take older old paths with the words out of the page. The answer SHALL say that an old outside link then finds nothing. A path with the words in a log, journal or index line SHALL follow the page's present path, or read `removed on request` where the page was deleted.

#### Scenario: A file name with the words

- **GIVEN** a page moved before, whose old-path entry and present file name hold the words
- **WHEN** removal completes
- **THEN** the page has a new name and links in the memory resolve to it
- **AND** no page field, history entry, activity log, journal or index line holds either old name
- **AND** the answer says that an old link from outside now finds nothing

### Requirement: A new path is never more open than the old one

A path that a removal gives to a page SHALL be withheld from every reader from whom the old path was withheld, and SHALL stay under every rule that governed the old one. Where no such path exists, the page SHALL keep its path, in the page and in the proof of its deletion, and the answer SHALL name it as still holding the words.

#### Scenario: A rule withholds a folder

- **GIVEN** an access rule that withholds a folder whose name holds the words
- **WHEN** a page in that folder is marked whole
- **THEN** at no step of the removal can a reader see the page who could not see it before
- **AND** where every path without the words would be more open, the page is deleted under its old path and the answer names that path

#### Scenario: A rule matches the old file name

- **GIVEN** an access rule that matches the file name of a page that stays
- **WHEN** a removal would give the page a name that the rule does not match
- **THEN** it chooses a path that is withheld from the same readers, or keeps the name and names it

### Requirement: Some paths with the words stay and are named

A folder whose name holds the words SHALL keep its name. The original of a derived collection and its page SHALL keep their names, because a rebuild finds the original by them. The answer SHALL name each as still holding the words.

#### Scenario: A folder name with the words

- **GIVEN** a page that stays in a folder whose name holds the words
- **WHEN** a removal cuts a sentence from the page
- **THEN** the page stays in its folder and the answer names the folder as still holding the words

#### Scenario: The export of a listening history

- **GIVEN** a collection derived from an export whose file name holds the words
- **WHEN** a removal completes
- **THEN** the export and its page keep their names, the answer names them, and the collection can be built again

### Requirement: A saved original is never changed inside

A saved document, picture, recording or export that was brought in whole SHALL NOT be changed inside. The person SHALL choose for each to remove it whole or keep it, except an original that feeds a derived collection. Its read text, older readings, part pages and previews SHALL follow it. A kept one SHALL be named as still holding the words. Originals that an imported collection keeps inside the record store are not this case.

#### Scenario: The original is kept

- **WHEN** the person keeps a saved recording that holds the words
- **THEN** its bytes and its read text are unchanged
- **AND** the answer says that both still hold the words

#### Scenario: The original is removed

- **WHEN** the person chooses to remove the original whole
- **THEN** the original, its read text, older readings, part pages and previews are deleted

### Requirement: A Source with a custody record goes whole or stays

A Source with a custody record SHALL NOT be cut or renamed. Find SHALL say whether `sources.erase` would accept it, and if not, that its words stay. When the call marks an accepted one whole, removal SHALL remove it through that operation, and the answer SHALL say that the whole Source went. One that the operation refuses, or that the person keeps, SHALL stay unchanged and be named as still holding the words.

#### Scenario: The Source can be erased

- **WHEN** such a Source holds the words, the call marks it whole and `sources.erase` accepts it
- **THEN** the find reply said that it can go, but only whole
- **AND** the whole Source is removed through that operation and the answer says so

#### Scenario: The Source cannot be erased

- **GIVEN** `sources.erase` would refuse such a Source, because it was never signed up for erasure or because a page refers to it
- **WHEN** find lists it and a removal completes
- **THEN** find said that its words stay, the Source is unchanged and the answer names it as still holding the words

### Requirement: Copies in a separate store follow their original

A copy of an original in a separate store SHALL follow the original. When the person removes the original whole, the copy SHALL be removed where the program may delete. Where it may not, the answer SHALL name the store as still holding the document and say who can delete it there, and SHALL NOT call the document removed.

#### Scenario: A store that allows deleting

- **WHEN** an original with a copy in a store where the program may delete is removed whole
- **THEN** the copy is removed too

#### Scenario: A store that forbids deleting

- **WHEN** an original with a copy in a store whose key may not delete versions is removed whole
- **THEN** the answer names that store as still holding the document and says who can delete it there
- **AND** the answer does not call the document removed

### Requirement: Places that cannot be cleaned are named

The answer SHALL name as still holding the words every place that holds them and is not cleaned: records of clean-up runs and recap journals that carry a run's plan; store copies set aside after a conflict; collections that still keep rows as files; permission receipts whose path holds them; and any other place the running release cannot clean. An uncleaned place that a closed folder hides SHALL be named as one that can hold the words or only their letters. Each SHALL stay unchanged.

#### Scenario: A clean-up record and a permission receipt

- **WHEN** the words stand in a record of a clean-up run and in the path of a permission receipt
- **THEN** both are unchanged and the answer names each as still holding them

#### Scenario: A store copy set aside after a conflict

- **WHEN** a set-aside copy of another computer's store holds the words
- **THEN** the copy is unchanged and the answer names it
- **AND** the answer says that the person can delete it when the conflict is settled

#### Scenario: A collection that keeps rows as files

- **WHEN** a row of such a collection holds the words
- **THEN** its rows, history and log are unchanged and the answer names the collection
- **AND** the answer offers to move the collection into the record store first

#### Scenario: A place with no cleaner yet

- **WHEN** a place that holds a wording has no cleaner in the running release
- **THEN** the answer names it as still holding the words

#### Scenario: A place whose text is not shown

- **WHEN** a page in a closed folder holds a wording as whole words, and one in another closed folder holds it only inside a longer word
- **THEN** the answer names both folders and says the same of each: it can hold the words or only their letters

### Requirement: Faces, voices and declared names stay and are named

Faces and voice profiles SHALL stay unchanged. The answer SHALL name each whose name holds a wording, and those that may come from a removed picture or recording, with the existing command that deletes them. Field and choice names of a collection, by which stored rows are read, the folder name of a collection, the file name of a row, and type declarations, which are the program's own text, SHALL also stay, and the answer SHALL name each that holds a wording.

#### Scenario: A face and a voice

- **WHEN** a face and a voice profile carry a name that holds a wording
- **THEN** both are unchanged
- **AND** the answer names `manage_faces` for the face and `remove-speaker` for the voice

#### Scenario: A choice name of a collection

- **WHEN** a choice name in a collection's stored form holds a wording
- **THEN** it is unchanged and the answer names the collection and the field

#### Scenario: A collection's folder name

- **WHEN** the folder of a collection holds a wording in its name
- **THEN** the folder keeps its name and the answer names it as still holding the words

#### Scenario: A row's file name

- **WHEN** words are cut from a row whose own file holds a wording in its name
- **THEN** the file's text holds none of the words, the file keeps its name and the answer names it

### Requirement: The answer claims only what was done

A removal answer SHALL say at most that the words are gone from the places that were marked and, as whole words, from those that the program cleans itself, and that texts with no link to a found page, and the rest of a long file shown by entry, were not read. It SHALL NOT say that all is gone. It SHALL name what is not removed: backups, exports, copies the program may not delete, another program's history of the folder, the chat in the app, other devices' copies and state folders not searched.

#### Scenario: The answer after a removal

- **WHEN** a removal completes
- **THEN** the answer says what was removed and that texts with no link were not read
- **AND** it makes no claim that everything is gone

#### Scenario: Backups, exports and restore leftovers

- **WHEN** backups, exports or restore leftovers exist
- **THEN** they are unchanged and the answer names them with their date

#### Scenario: A synced folder

- **WHEN** other computers sync the memory folder
- **THEN** the answer says only that they take the change over when they are next on

### Requirement: A found place left unmarked is named

The answer SHALL name each place that find listed, that the call did not mark and that still holds the words, and SHALL say that it was left as it is. That SHALL NOT make a removal unfinished.

#### Scenario: A page about someone else and a forgotten one

- **GIVEN** find listed the page `Mira Lopez` and a second page that says that Mira swims
- **WHEN** a removal completes that marked neither
- **THEN** the answer names both as places that still hold the words

### Requirement: Removal leaves no new copy

The writes of a removal SHALL make no page history entry. Its progress SHALL hold places and check numbers and never words; a place whose path holds a wording SHALL be recorded by memory id or hash. The wordings SHALL come with each call. Neither they nor the text that a reply shows SHALL enter the past-search list, the save queue, any log, or any stored reply or claim. A cut-off run SHALL ask for them again.

#### Scenario: A search through all files after a removal

- **WHEN** every file is searched with the reader that find uses, and also as raw bytes
- **THEN** the wordings are found only in places that the answer named
- **AND** the number of files that could not be read is the number in the answer

#### Scenario: The wordings stay out of records

- **WHEN** find and removal have run, a page whose path holds a wording was renamed and a failed save was shown in full
- **THEN** no log, past-search line, queued save, progress record, stored reply or stored claim written by them holds a wording

#### Scenario: Continuing without the wordings

- **WHEN** a cut-off removal is called again without the wordings
- **THEN** it asks for them and changes nothing

### Requirement: A cut-off removal continues and ends the same

Removal SHALL first clean everything that a chat could be handed and then the other copies. It SHALL be able to stop at any step and be continued, and SHALL end in the same state as a run that was never cut off.

#### Scenario: Cut off at any step

- **WHEN** the program stops at any step of a removal, a rename among them, and the removal is continued with the same list
- **THEN** it is not refused for its own changes and the end state equals that of an uninterrupted run

#### Scenario: What a chat could be handed goes first

- **WHEN** a removal is cut off while it cleans the other copies
- **THEN** no reply that serves current pages, rows, recaps or search results holds the words, except from a place that is named as staying

### Requirement: No reading reply gives the words back

No reply to a reading call made after a removal SHALL give the words from a place that was cleaned, including a reply about old versions or history. A place that the answer named as not cleaned MAY still be read and show them.

#### Scenario: Old versions are asked for

- **WHEN** the history of an affected page or row is read after a removal
- **THEN** no reply holds the words

#### Scenario: Search and recall after a removal

- **GIVEN** every place that holds the words can be cleaned
- **WHEN** search, recall, context and record reads ask about the forgotten thing
- **THEN** no reply holds the words

#### Scenario: Places that were named

- **GIVEN** the answer named a record of a clean-up run as not cleaned
- **WHEN** every reading tool is asked after the removal
- **THEN** each reply that holds the words serves a place that the answer named

### Requirement: A removal is its own event in the record history

In the record store a removal SHALL be an event in the collection's chain. For each older event and collection description that held the words, and always for a collection's import, it SHALL keep the old check number and one of what is stored after the cut. The checker SHALL accept a named event or description only when the old number is the named one and the new one fits what is stored; the newest removal counts. Every other event SHALL be checked as before.

#### Scenario: Writing works after a removal

- **GIVEN** words were removed from a typed collection and from an imported collection
- **WHEN** the program restarts
- **THEN** a new row can be saved, the history can be read and a copy of the store verifies

#### Scenario: History that no removal stands behind

- **WHEN** history is changed with no removal event that names the change, even with a mark outside the chain; or a named event is changed again; or the newest removal event is taken out
- **THEN** the checker refuses the history

#### Scenario: A named event in another form

- **WHEN** a removal names an event that lost a version, an effect, a source or its row, holds more than an event of its kind writes, or was given another operation or an earlier description while what it wrote is still stored, with the number of that form
- **THEN** the checker refuses the history
- **AND** an event of a kind that the checker does not know is refused when a removal names it

#### Scenario: A version put under another event

- **WHEN** a removal names an event whose version was put under the import or under another event of one row
- **THEN** the checker refuses the history, also when the removal names the import as well, because the event is left without its version
- **AND** a version that the import wrote is accepted only under the import, with a number that covers it

#### Scenario: A second removal from the same row

- **WHEN** a second statement is forgotten from the same row
- **THEN** writing, history reads and the check of a store copy work again
- **AND** only the newest new number of an event is compared

#### Scenario: An imported collection still exports

- **WHEN** an imported collection is exported after a removal
- **THEN** the export succeeds

### Requirement: What rests on a removal alone is said

Once words of an event are replaced, nobody can make its own number again. The checker SHALL then prove that it is one complete event of its kind that fits the rows and events around it. That it was the same event before rests on the removal. An inspection of a collection SHALL say in a sentence for how many changes and descriptions the history no longer proves that they are as first saved, and nothing of it where no removal is.

#### Scenario: A collection is inspected after a removal

- **WHEN** a removal cut two events and one description of a collection and the owner inspects the collection
- **THEN** the reply says that the history can be read and checked, but for two changes and one description no longer proves that they are as first saved
- **AND** it holds none of the words

### Requirement: Stored numbers stay so that neighbour events verify

A cut event, version or description SHALL keep its own stored number; only the removal event SHALL carry the new one. An update or a retraction that follows a cut version, and an event under a cut description, SHALL be checked as before, against the stored numbers. No removal needs to name them.

#### Scenario: An update and a retraction after a cut version

- **GIVEN** words are cut from a version that a later event updates and from one that a later event retracts
- **WHEN** the program restarts and checks the history from its first event
- **THEN** both later events verify and a new row can be saved

#### Scenario: A collection description

- **GIVEN** an earlier collection description holds the words and fifty ordinary events stand under it
- **WHEN** a removal completes
- **THEN** the description holds none of the words and the fifty events verify
- **AND** a description changed with no removal event that names it is refused

### Requirement: The new check number covers a fixed list

The check number of a cut event SHALL cover a fixed list with a format number: the fields of the event's own number, its effects, each version by its stored number and the number of its cut values, its sources, its time facts and, for an imported event, the number of its original text after the cut. For a description it SHALL cover the text and the fields declared in it. It SHALL NOT cover whole table rows, so that a later column or another stored form of values does not break it.

#### Scenario: An upgrade after a removal

- **WHEN** a later release adds a column to a history table or stores values in another form
- **THEN** events that were cut before the upgrade still verify

#### Scenario: The original text of an imported event

- **WHEN** words are cut from the original text that an imported event keeps
- **THEN** the event verifies under the removal
- **AND** a later change to that text with no removal event is refused

### Requirement: The record history is cut in a set order

Current rows and the current collection description SHALL change first, by an ordinary new version. Older values SHALL be cut by decoding and encoding again. The new check numbers SHALL come from a trial cut that is undone; then the removal event SHALL be written while the history is whole, then the real cut, then a check of the whole history from its first event, all in one transaction. A long list SHALL be split over several events, each naming its own part. No row SHALL be deleted.

#### Scenario: A cut typed value still reads

- **WHEN** words are cut from a typed value
- **THEN** the store reads the value back and the history verifies

#### Scenario: The program stops inside the cut

- **WHEN** the program stops at any point of the transaction
- **THEN** the store holds either the whole history from before the removal or the whole removal
- **AND** the same triggers as before

#### Scenario: A long list

- **WHEN** more events are cut than one receipt holds
- **THEN** each receipt names its own part of the list, all of them verify, and the list counts only once its last part is stored

#### Scenario: A wrong number or a damaged neighbour

- **WHEN** the removal event names a wrong new number, or the cut changes an event that the removal does not name
- **THEN** the check before the commit fails and the store holds the whole history from before the removal

### Requirement: A retracted row is cut in place

A retracted row and its versions SHALL be cut in place, as older versions are. Removal SHALL NOT revive the row.

#### Scenario: A retracted row

- **WHEN** a retracted row held the words and a removal completes
- **THEN** neither the row nor its versions hold them, the row is still retracted and has no new version
- **AND** the history verifies, and a later write with its key is accepted

### Requirement: History triggers are lifted only inside the removal

History rows refuse changes by trigger. Inside the transaction of the cut, removal SHALL take away the update triggers of exactly the tables it cuts, SHALL put them back from their stored text, and SHALL check before the commit that the set of triggers is the same as before. It SHALL NOT leave a lasting exception or a weaker trigger.

#### Scenario: The store after a removal

- **WHEN** a removal completes and the program opens the store again
- **THEN** the store holds the same triggers as before and refuses a change to a history row

### Requirement: Files are rewritten after a cut

After a removal took words from a database of the program, the record store, a search file, the saves, the stored replies and the media results among them, the program SHALL compact that file and empty its journal. The store's copy in the memory folder SHALL be written again from the cleaned store and SHALL replace the old one.

#### Scenario: No old bytes stay

- **WHEN** a removal completes and every database that it took words from, its journal and the store's copy in the memory folder are searched as raw bytes
- **THEN** a wording is found only in what the answer named as not cleaned

### Requirement: The checker ships one release before any removal

A release that checks removal events, marked as a step of the record store's version number, SHALL ship at least one release before the first release that can make one. A program older than that checker SHALL refuse every store that the checker release has migrated, with or without a removal, and SHALL change nothing in it. The checker release SHALL be able to read, verify and write a record store with everything that a removal wrote there.

#### Scenario: An older program opens a migrated store

- **WHEN** a program older than the checker opens a migrated store, with or without a removal
- **THEN** it refuses the store and the store's bytes are unchanged

#### Scenario: The release before removal

- **WHEN** the first release that can remove ships
- **THEN** the release before it already verifies a removal event

#### Scenario: Back to the checker release

- **WHEN** a removal has completed and the checker release opens the record store
- **THEN** the history verifies and a new row can be saved

### Requirement: Old numbers stay true or are named as lost

The check numbers of a cut page's versions SHALL be computed again, in order. For affected pages only, a link proof SHALL read `unverified`, a recap SHALL no longer show the exact earlier text, a skill page SHALL need approval again without showing what changed, and an imported file SHALL read as not proven exact, which stops a clean-up step relying on it. A correction receipt and a release grant SHALL keep the old number, which no longer matches.

#### Scenario: Page history still reads

- **WHEN** words are cut from the versions of a page
- **THEN** every version of that page passes its check and can be read, except one whose origin note binds a cut Source

#### Scenario: What pointed at an old version

- **GIVEN** words are cut from a skill page that a link proof and a recap point at
- **WHEN** each is read
- **THEN** the proof reads `unverified`, the exact earlier text is reported as no longer available, and the skill needs approval again with no difference shown

#### Scenario: An imported original

- **WHEN** words are cut from an imported original
- **THEN** the proof that it is the exact original reads not proven
- **AND** a clean-up step that relied on the proof stops

#### Scenario: A page that did not hold the words

- **WHEN** a page never held the words
- **THEN** its version numbers, link proofs and approvals are unchanged

#### Scenario: A correction receipt

- **WHEN** words are cut from a replaced Source that a correction receipt names
- **THEN** the receipt's number of the old text is unchanged and no longer matches
- **AND** the answer names that as lost

### Requirement: Losses are named before the yes

The reply before the yes SHALL name each loss that this capability names and that the removal will cause, and the answer after it each that it caused. For a collection with a cut event or description the loss is that its history no longer proves that these are as first saved. A link on a page in a protected folder to a page that gets a new name or goes is one as well.

#### Scenario: A row whose history is cut

- **WHEN** the call marks a sentence in an earlier version of a row
- **THEN** the reply before the yes says that the history of that collection can be read and checked afterwards, but no longer proves that the changed entries are as first saved

### Requirement: Origin notes of a cut Source are named as lost

An origin note that binds a cut Source SHALL stay as it is and no longer match. Page history SHALL then leave out each version with that note, also of a page that never held the words, and the answer SHALL name that as lost.

#### Scenario: A page compiled from a cut Source

- **GIVEN** a page that never held the words has versions with an origin note that binds a Source
- **WHEN** words are cut from that Source
- **THEN** the page and its versions keep their bytes, and its history leaves those versions out
- **AND** the answer names that as lost

### Requirement: Archived row files and imported originals lose the words

Words SHALL be cut from the archive of converted row files and from the original files that an imported collection keeps inside the record store, and each file's check number SHALL be computed again. An export SHALL then give the cleaned file, no longer the exact original.

#### Scenario: A kept original of an imported collection

- **WHEN** words stand in a kept original and a removal completes
- **THEN** an export of the collection holds none of them and succeeds

#### Scenario: A converted row file

- **WHEN** words stand in a file of the row archive
- **THEN** they are cut and the archive's list verifies with the file's new number

### Requirement: An original that feeds a derived collection stays and is named

An original from which a collection derives its rows SHALL NOT be removed, because the rows are rebuilt and checked from it, and the rows SHALL stay with it. The answer SHALL name the original and the collection as still holding the words.

#### Scenario: A listening history holds the words

- **GIVEN** a collection whose rows are derived from an export that holds the words
- **WHEN** the person asks to remove that export whole
- **THEN** the export and the rows stay, and the answer names both as still holding the words

### Requirement: Store pages and the page journal are cleaned as pages are

In a store vault, pages and held pages SHALL be cleaned as pages are. The page journal SHALL keep each entry's sequence, revision, operation, origin, time and `sha256`, and SHALL lose the words: a reason that holds them is replaced, a path that holds them follows the rename rule, and neither is emptied. Its update trigger SHALL be lifted and put back as for history rows. An entry SHALL be cleaned only after the projector, search cleaners and every other follower of the journal have passed it.

#### Scenario: A journal entry with the words

- **WHEN** the reason or path of a journal entry holds the words
- **THEN** it is replaced, not emptied
- **AND** the entry's sequence, revision, operation, origin, time and `sha256` are unchanged, and the journal refuses changes as before

#### Scenario: A reader that has not passed the entry

- **GIVEN** the projector or a search cleaner has not passed a journal entry that holds the words
- **WHEN** removal reaches the journal
- **THEN** the entry is unchanged until that reader has passed it, and is then cleaned
- **AND** no file or search row under the old path is left

### Requirement: A waiting save is shown in full before it is dropped

A waiting, kept or failed save, or a refused draft, that holds the words SHALL be shown in full, a closed folder aside: it may be the only copy. The person SHALL choose to save it again without the sentence or to drop it. A failed or kept save SHALL be dropped only by the person's own confirmation, which the server sees; removal SHALL hand it over, SHALL NOT complete it, and SHALL count it as holding the words until then. While a save is under way, removal SHALL wait for it or refuse to start.

#### Scenario: A failed save with the words

- **WHEN** a failed save holds the words
- **THEN** the reply shows it in full and hands over the existing confirmation
- **AND** until the person confirms, the save is unchanged and the answer counts it as holding the words

#### Scenario: Saved again without the sentence

- **WHEN** the person chooses to save it again
- **THEN** the new save lacks the sentence and the old one is dropped by the same confirmation

#### Scenario: A memory that cannot take a confirmation

- **WHEN** a failed save holds the words and the memory cannot take a person's confirmation
- **THEN** the save stays and the answer names it

#### Scenario: A save under way

- **WHEN** removal is called while a save that holds the words is under way
- **THEN** removal waits until that save ends, or refuses and changes nothing

### Requirement: Stored data built from the words is cleaned

Search data, meaning data, the links map, claims, context lists, the sensed model, table values, usage counts and the due list SHALL hold none of the words after a removal, except in a name or in what is built from a place that the answer names as staying. Derived record files, views and history pages SHALL be built again from the cleaned store. Past-search lines that hold the words SHALL be deleted without being shown. Check numbers in the readings list SHALL stay.

#### Scenario: Derived stores

- **WHEN** a removal completes
- **THEN** no derived store, view or history page holds the words, except in a name or in what is built from a place that the answer names as staying

#### Scenario: A past search

- **WHEN** a past-search line holds the words
- **THEN** it is deleted without being shown

### Requirement: A removal is done only when every cleaner has reported

Removal SHALL call each derived store's own cleaner and wait for it, also for the sensed model, which otherwise drops a page on a later tick. It SHALL compact the search files itself. It SHALL say `done` only when every cleaner has reported, and until then SHALL name the ones still open. A read that began before the cut MAY finish from its own snapshot. A builder that read a place before the cut SHALL NOT publish what it read for reuse afterwards.

#### Scenario: A cleaner that has not reported

- **WHEN** one cleaner has not reported
- **THEN** the reply does not say `done` and names that store as open

#### Scenario: All cleaners have reported

- **WHEN** a removal says `done`
- **THEN** the sensed model and every other derived store hold none of the words, except in a name or in what is built from a place that the answer names as staying, without waiting for a background tick

#### Scenario: A builder that started before the cut

- **GIVEN** a builder of search data read a page before the words were cut
- **WHEN** it finishes after the cut
- **THEN** its result is not published and no later reply uses it

### Requirement: A stored reply keeps its identity and loses its text

A stored reply for repeats that holds the words SHALL NOT be deleted, because it stops a save from running twice. Its text SHALL become `removed on request` and its identity SHALL stay. A check value that the reply carries SHALL be written again with it. A repeat of that request SHALL get the replaced reply and SHALL write nothing.

#### Scenario: A repeat after a removal

- **GIVEN** a save whose stored reply held the words
- **WHEN** the same request is sent again after the removal
- **THEN** the reply says `removed on request` and nothing is written

#### Scenario: A reply tied to a saved Source

- **GIVEN** a stored reply whose check value covers its text
- **WHEN** removal replaces the text and the request is sent again
- **THEN** the reply passes its check and nothing is written

### Requirement: Logs, receipts and reasons lose only their words

In the activity log, its archives and both index files, date and kind SHALL stay, the path SHALL stay unless it holds a wording, and title and reason SHALL read `removed on request`; in an entry about a row only the reason SHALL change. A correction or import receipt SHALL still lead to its page: a path that holds a wording follows the page to its new name, and a correction's reason is replaced the same way.

#### Scenario: A log entry with the words

- **WHEN** the title or reason of an activity entry holds the words
- **THEN** its date and kind are unchanged, and its path too unless it holds a wording
- **AND** its title and reason read `removed on request`

#### Scenario: An entry about a row

- **WHEN** an entry about a row holds the words in its reason
- **THEN** only the reason changes and the path still matches the row

#### Scenario: A receipt

- **WHEN** the reason of a correction receipt, or a path in a correction or import receipt, holds the words
- **THEN** the reason reads `removed on request`, the path is the one that its page has now, and the receipt still proves its import or correction

### Requirement: A review decision outlives the removal

A review decision SHALL stay and SHALL still hold, with a reason that holds the words replaced and the numbers stored over it computed again in the same write. A page whose text, links or file name a removal changes SHALL keep a decision that was in force before, and SHALL NOT ask for a new review. A page that loses its last connection through a removal SHALL stay, and its next edit asks for a review.

#### Scenario: The reason holds the words

- **WHEN** the reason of a review decision holds the words
- **THEN** the reason reads `removed on request`, and the decision still holds when the page is read or edited next

#### Scenario: A page is cut and renamed

- **GIVEN** a page without connections and with a decision in force
- **WHEN** a removal cuts a sentence from it and renames it
- **THEN** the next edit of the page asks for no review

#### Scenario: The only link stood in the sentence

- **WHEN** a removal cuts the sentence that holds a page's only link
- **THEN** the page stays, an audit reports it as unconnected, and its next edit asks for a review

### Requirement: Pointer-write records lose the words and their undo

A pointer-write record and its operation map SHALL lose the words from path, reason and link text, and SHALL keep their check numbers. The pointer write can then no longer be reverted, which the answer SHALL name as lost.

#### Scenario: A pointer-write record

- **WHEN** a pointer-write record holds the words in its path, reason or old link text
- **THEN** the record and its operation map hold none of them, and a revert of that write refuses and changes nothing
- **AND** the answer names that as lost

### Requirement: A recap journal is cut and its numbers computed again

Words in a recap journal SHALL be cut and the numbers that chain its lines SHALL be computed again. A recap that is being written at that moment SHALL have its next step refused and SHALL read the journal again. A journal that carries the plan of a clean-up run is not cleaned.

#### Scenario: A recap in progress

- **WHEN** a removal cuts a journal while a recap is being written
- **THEN** the next step of that recap is refused until it has read the journal again

### Requirement: Forgetting does not write the words back

The removal reply SHALL tell the assistant not to save what was forgotten. The system SHALL NOT keep a list of forbidden words, because such a list would be a record of what was forgotten.

#### Scenario: The reply after a removal

- **WHEN** a removal completes
- **THEN** the reply tells the assistant not to save what was forgotten
- **AND** no file holds a list of forgotten words

### Requirement: A restore says which removals may be back

After a restore, when the present memory can still be read, the restore report SHALL say that removals newer than the backup may be back, with their dates. When the present memory cannot be read, the report SHALL NOT say that there were none.

#### Scenario: The present memory is there

- **WHEN** a backup older than a removal is restored while the present memory can be read
- **THEN** the report says that the removal may be back and gives its date

#### Scenario: The present memory is gone

- **WHEN** a backup is restored and the present memory cannot be read
- **THEN** the report does not say that no removal is newer than the backup
