## ADDED Requirements

### Requirement: A save names the pages that its files belong to

`save_source` and `save_evidence` SHALL take one optional field, `belongs_to`: up to eight titles, ids or refs of pages. It SHALL count for every file of the call, and for text that the call sends. The page of each newly stored file SHALL hold one link to each named page, from the write that creates it. No named page SHALL change.

#### Scenario: A picture of a known person

- **WHEN** a client saves a picture through `files` and gives the title of a person's page in `belongs_to`
- **THEN** the picture's page holds one link to the person's page
- **AND** the bytes of the person's page stay as they are

#### Scenario: Each kind of file through each tool

- **WHEN** each tool saves a picture, a PDF, a recording, a Markdown file and text, each with one named page
- **THEN** the page of each file holds the link

#### Scenario: Several files and several pages

- **WHEN** one call saves two files and names two people and one job
- **THEN** the page of each file holds the three links

#### Scenario: Two names for one page

- **WHEN** `belongs_to` holds the title and the ref of one page
- **THEN** the file's page holds one link to it, and the reply names it once

#### Scenario: A held file is adopted

- **WHEN** either tool saves a held file through `adoption` and names a page
- **THEN** the file's page holds the link

#### Scenario: An archive is kept as its members

- **WHEN** `save_evidence` gets `belongs_to` with `archive="members"`
- **THEN** it refuses before it stores anything, and the refusal names `belongs_to`

#### Scenario: A save without the field

- **WHEN** a call leaves `belongs_to` out, or sends an empty list
- **THEN** the reply and the stored page hold nothing about links that they did not hold before this change

#### Scenario: A list that is no list of up to eight names

- **WHEN** `belongs_to` holds nine values, or a value that is not text
- **THEN** the call refuses with an argument error that names `belongs_to`, and it stores nothing

### Requirement: A linked file shows from both pages

The inbound read of a named page SHALL list the file's page. A page read of the named page with the option `links` SHALL list it too. A page read of the file SHALL show its links in the frontmatter field `belongs_to`. This SHALL hold in store mode and in file mode, and for every client, because the vault holds the link.

#### Scenario: The person's page is asked for its links

- **WHEN** a file belongs to a person's page, and a caller reads the inbound links of that page
- **THEN** the list holds the file's page
- **AND** a page read of the person's page with the option `links` lists it too

#### Scenario: A Markdown file kept as proof

- **WHEN** `save_evidence` keeps a Markdown file, whose page has another name than the file
- **THEN** the inbound links of the named page list the file's page, not the original file

#### Scenario: A file that was saved a moment ago

- **WHEN** the owner reads the inbound links of the named page before the file's page is derived
- **THEN** the list holds the file's page

### Requirement: A name links only the page that it names exactly

A value SHALL name a page by its ref, id, path or whole title, with or without link brackets. A title SHALL match apart from upper and lower case. A part of a title, a similar name or a nickname SHALL name nothing. A page in the Sources or Evidence tree SHALL NOT be linked, and it SHALL NOT take a title from another page.

#### Scenario: A stranger with a known first name

- **WHEN** a person's page has a first name and a surname as its title, and a call names a stranger with the same first name
- **THEN** the save links nothing to that person's page

#### Scenario: A saved file has the title of a person's page

- **WHEN** a Source and a person's page have one title, and a call gives that title
- **THEN** the link goes to the person's page

#### Scenario: Only a saved file has the title

- **WHEN** a call gives a title that only a Source or an Evidence page has
- **THEN** the save links nothing for that value

#### Scenario: A title as a page shows it

- **WHEN** a call gives a title inside `[[` and `]]`
- **THEN** the save links the page as it does for the bare title

#### Scenario: A path as a link shows it

- **WHEN** a call gives a page's full path without the file ending, bare or inside `[[` and `]]`
- **THEN** the save links that page

#### Scenario: A current and an archived page share a title

- **WHEN** a call gives a title that one current page and one archived or replaced page have
- **THEN** the save links the current page

### Requirement: A name that links nothing never stops a save

When the save cannot link a value, it SHALL still store the file and link the other values. The reply SHALL then hold one sentence for that value in `not_linked`. The sentence SHALL name the value and say how to link the file later. The words SHALL be the same for a missing page, one that the caller may not read in full and one that takes no link. A save SHALL wait for page titles that still load at most once, whatever the number of its names.

#### Scenario: One name of three has no page

- **WHEN** a call names two known people and one that has no page
- **THEN** the file is stored and linked to the two known people
- **AND** `not_linked` names the third and says which link to put on which page

#### Scenario: A hidden page answers as a missing one

- **WHEN** a restricted caller names a page that it may not read in full, by title, by path and by ref
- **THEN** each reply equals the reply for a page that does not exist, apart from the value that the caller sent

#### Scenario: A page that takes no link

- **WHEN** a call names a saved file's page, or a page whose path holds a character that a link cannot hold
- **THEN** the sentence has the words for a missing page

#### Scenario: A link that would not read back

- **WHEN** a call names a page whose file name holds a quotation mark or ends in a blank, by title or by path
- **THEN** `linked_to` does not name the page, and the file's page holds no link to it
- **AND** the sentence has the words for a missing page

#### Scenario: Two pages have one title

- **WHEN** a call gives a title that two pages share, and the caller may see both
- **THEN** the save links neither
- **AND** the sentence gives both candidates with their ids

#### Scenario: One of two pages with one title is hidden

- **WHEN** a call gives a title that two pages share, and the caller may see only one
- **THEN** the save links the one that the caller may see, and the reply does not mention another

#### Scenario: Page titles are not ready

- **WHEN** a call gives a title while the server still loads the page titles
- **THEN** the file is stored, and the sentence says that the title could not be checked

#### Scenario: A name that is too long

- **WHEN** a call names a known person and a value of more than 1024 characters
- **THEN** the file is stored and linked to the person
- **AND** the sentence says that the value is too long to name a page, and the save looks no page up for it

#### Scenario: Another save arrives while page titles load

- **WHEN** one caller saves a file or text with three titles while the server still loads the page titles, and a second caller saves text a moment later
- **THEN** both saves are stored
- **AND** the first reply holds one sentence for each title
- **AND** the first save waits for the titles once, and a file save does so before it holds the write boundary

### Requirement: The reply of a save names the pages it linked

When a save commits in the call and links pages, its reply SHALL hold `linked_to`: the titles of those pages, in the order of the call. `linked_to` and `not_linked` SHALL stand in the default reply of both tools, for files and for text. A reply that cannot tell what the save linked SHALL hold neither.

#### Scenario: Files and text through both tools

- **WHEN** each tool saves a file and then text, each with one known name and one unknown name
- **THEN** each default reply holds the title of the known page in `linked_to` and one sentence in `not_linked`

#### Scenario: A file and a repeat in one call

- **WHEN** one call saves a new file and one that is stored already, and names one page
- **THEN** `linked_to` names the page, and the row of the repeated file says that it did not take `belongs_to`

#### Scenario: The reply was lost

- **WHEN** a save committed and its reply is built again from the stored page
- **THEN** the reply holds neither `linked_to` nor `not_linked`

### Requirement: A save that waits resolves its names when it is written

When the server accepts a save for later, it SHALL resolve `belongs_to` when it writes the save, with the rights that the sender has then. The acceptance SHALL NOT say that a page is linked. The settled outcome SHALL hold `linked_to` and `not_linked`, also in its shortened form.

#### Scenario: A busy vault

- **WHEN** a save with one known and one unknown name is accepted for later and then written
- **THEN** the file's page holds the link to the known page
- **AND** the settled outcome names the linked page and the value that linked nothing

#### Scenario: The named page is hidden before the write

- **WHEN** the sender may no longer read a named page in full when the save is written
- **THEN** the save links nothing to it, and the outcome has the words for a missing page

#### Scenario: A long outcome

- **WHEN** the outcome of a save of files, or of text, is too long to be kept whole
- **THEN** its shortened form still holds `linked_to` and `not_linked`

### Requirement: An upload checks its names twice

A save with `upload` SHALL resolve `belongs_to` before it issues the ticket. Its reply SHALL name in `not_linked` each value that will link nothing. When the file arrives, the save SHALL judge each resolved page again by its ref. It SHALL link a page that has moved. It SHALL NOT link one that is gone or that the caller may no longer read in full.

#### Scenario: A wrong name in the first call

- **WHEN** either tool is called with `upload` and a value that names no page
- **THEN** the reply names the value before any byte is sent, and the ticket still works
- **AND** the arriving save does not try that value again

#### Scenario: The file arrives

- **WHEN** each tool issues a ticket with a known name, and the file is sent
- **THEN** the file's page holds the link

#### Scenario: The named page moves before the file arrives

- **WHEN** a named page is moved or gets a new title after the ticket was issued
- **THEN** the file's page links the page at its new place

#### Scenario: The named page is gone or hidden before the file arrives

- **WHEN** a named page is deleted, or withheld from the caller, after the ticket was issued
- **THEN** the file is stored without that link
- **AND** the answer to the send names the page in the words that the call used, and it is the same in both cases

#### Scenario: Another page takes the title before the file arrives

- **WHEN** a named page is deleted and a new page gets its title before the file arrives
- **THEN** the file is not linked to the new page

#### Scenario: A picture's meaning is still asked for

- **WHEN** a picture with a named page arrives in one piece
- **THEN** the answer to the send holds `linked_to`, and it still asks for what the picture means

#### Scenario: A picture without named pages

- **WHEN** a picture arrives through an upload of either tool, and the call has no `belongs_to`
- **THEN** the answer to the send asks for what the picture means, and holds no `linked_to`

#### Scenario: The status of an upload is read later

- **WHEN** a caller reads the status of an upload whose file was linked to one page and not to another
- **THEN** the answer names the file's page and has the sentence for the page that was not linked, in the words of the call
- **AND** it holds no title of a linked page

#### Scenario: A large file is sent in parts

- **WHEN** a file is sent in parts, and a page that the call names is gone when the last part arrives
- **THEN** the answer to the send has the sentence for that page

#### Scenario: A page without a stored id moves

- **WHEN** a named page that stores no id moves before the file arrives
- **THEN** the save treats it as gone

#### Scenario: Another page stands at the path of a page without a stored id

- **WHEN** a named page that stores no id is deleted, and a page with another title is made at its path before the file arrives
- **THEN** the save does not link the new page, and the sentence has the words for a missing page
- **AND** a page that is made again at its path with the same title is linked

### Requirement: A file that is stored already gains no link

When the vault already holds the same bytes or text, the save SHALL write no link. When the call names a page that the stored file's page does not link, `fields_not_applied` SHALL list `belongs_to`. Its `kept` value SHALL name only pages that the caller may read in full. A stored link that the caller may not see SHALL NOT change the reply. When the call names a value that links nothing, the reply SHALL hold its sentence in `not_linked`, as the reply of a first save does. When `kept` can name no page, it SHALL NOT say that the stored page has none.

#### Scenario: The same file for another person

- **WHEN** a stored file belongs to one person's page, and a call sends it again and names another person
- **THEN** the stored page keeps its bytes
- **AND** the reply lists `belongs_to` as not saved, and says how to keep it

#### Scenario: The same file for the same person

- **WHEN** a call sends a stored file again with the pages that it is linked to
- **THEN** `fields_not_applied` does not list `belongs_to`

#### Scenario: The same file with a name that has no page

- **WHEN** a call sends a stored file or text again and names only a value that has no page
- **THEN** `not_linked` holds the sentence for that value, with the stored page as the one to link later
- **AND** the reply holds no `linked_to`

#### Scenario: The stored link is a path inside the managed folder

- **WHEN** the stored page links a person by the path inside the managed folder, and a call sends the file again
- **THEN** a call that names that person lists nothing, and a call that names another person gives the stored link in `kept`
- **AND** a stored link that names no page by its path reads as "no page that this reply can name"

#### Scenario: The stored page links a hidden page

- **WHEN** a restricted caller sends a stored file again, and its page links a page that the caller may not see
- **THEN** the reply equals the reply for a stored file without that link

#### Scenario: The same text under one identity

- **WHEN** a call sends stored text again with its `source_identity` and names a page that the stored page does not link
- **THEN** the reply lists `belongs_to` as not saved

#### Scenario: The same held file is adopted again

- **WHEN** `save_evidence` adopts a held file that is stored already and names a page that the stored page does not link
- **THEN** the reply lists `belongs_to` as not saved

#### Scenario: The same file through an upload

- **WHEN** a stored file is sent again through `upload` with a named page
- **THEN** the answer to the send says that the details of this save were not added

### Requirement: The links of a kept file last

`belongs_to` SHALL stay on the file's page when that page is drawn again, moves or gets another kind. When a named page moves, its link SHALL follow, as links in other pointer fields do. A curation `edit` step SHALL be able to change or clear `belongs_to` on the file's page. It SHALL leave every other byte of that page, and an undo SHALL bring the links back.

#### Scenario: The page of a file is drawn again

- **WHEN** a recording belongs to a person's page, and Evermatter draws the recording's page again
- **THEN** the page still holds the link

#### Scenario: A named page moves

- **WHEN** a page that a Source and an Evidence file belong to is moved
- **THEN** both files' pages link its new place, and its inbound links still list both

#### Scenario: The file's page gets another kind

- **WHEN** a Source with `belongs_to` is given another kind and moves to another folder
- **THEN** its page still holds the links

#### Scenario: A wrong link is taken back

- **WHEN** a curation `edit` step clears `belongs_to` on an Evidence page, and the step is then undone
- **THEN** the named page loses the file from its inbound links, and has it again after the undo
- **AND** no other byte of the Evidence page changed

### Requirement: A hidden page at either end of a link tells nothing

A reply SHALL show a `belongs_to` link only as far as the caller may see both pages. On the file's page, a link to a hidden page SHALL read as a link to a page that does not exist. A hidden file SHALL be absent from the links and the count of the page that it names. A receipt that is read later SHALL follow the caller's rights at that time.

#### Scenario: The reader may see the file and not the person

- **WHEN** a restricted caller reads a file's page as text, with `include_raw` and with `links`
- **THEN** no reply holds the title, path or ref of the hidden page
- **AND** each reply equals the reply for a file whose linked page never existed

#### Scenario: The reader may see the person and not the file

- **WHEN** a restricted caller reads the inbound links of a person's page, and its page with `links`
- **THEN** each reply equals the reply of a vault without the hidden file

#### Scenario: One file belongs to a visible and a hidden page

- **WHEN** a restricted caller reads the inbound links of the visible page
- **THEN** the row of the file, with the line that it quotes, names no hidden page

#### Scenario: A restricted login reads the outcome of a waiting save

- **WHEN** a login that may not read stored details asks for the outcome of a save that waited
- **THEN** the answer holds neither `linked_to` nor `not_linked`

### Requirement: A link fetch says that it links no page

A `save_source` call that only fetches an address SHALL go on when it carries `belongs_to`. It SHALL link no page. Its reply SHALL say so in `not_linked`, in one fixed sentence that repeats no value and says how to link the saved page.

#### Scenario: A fetch with a named page

- **WHEN** a call sends a title, an https `url` and `belongs_to`, and nothing else
- **THEN** the fetch starts as it does without `belongs_to`
- **AND** the reply holds the fixed sentence

#### Scenario: A fetch with an unknown name

- **WHEN** the value in such a call names no page
- **THEN** the reply holds the same sentence

### Requirement: The save tools ask which pages a file belongs to

The text of `belongs_to` in both tools SHALL ask for the pages that the file is about, by titles or ids from recall or search. It SHALL say to leave out what has no page, and never to guess. The sentence of `save_source` that asks an assistant to keep a shown file SHALL also ask for these pages. The sentence on linking named identities SHALL keep its words.

#### Scenario: A client that sees only the tools

- **WHEN** a client lists the tools of a server without a plugin
- **THEN** `save_source` asks for the pages of a shown file in the sentence that asks to keep it
- **AND** both save tools say in `belongs_to` where the names come from and what to leave out

#### Scenario: The tools that write notes

- **WHEN** the same client reads the tools that carry the sentence on linking named identities
- **THEN** that sentence has the words that it had before this change
