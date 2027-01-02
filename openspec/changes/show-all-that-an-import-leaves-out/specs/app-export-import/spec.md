## ADDED Requirements

### Requirement: A photo keeps its whole caption

The photo Source SHALL hold the whole description of its paired sidecar, after the redaction that every caption passes. A caption longer than 65,536 characters MAY be cut, and the Source SHALL then say that it is cut short and where all of it is.

#### Scenario: A caption of several pages

- **WHEN** a paired sidecar's description has thousands of words
- **THEN** the photo's Source holds them to the last one

### Requirement: A long title is whole on the page

A page title SHALL hold at most the first 200 characters of an item's title. When that cuts the title of a chat or a note, its Source SHALL hold the whole title once, as text outside the transcript. The transcript SHALL NOT change for it, because a repeated import finds the Source of an item by the bytes of its transcript. A message's Source holds its whole subject among its headers.

#### Scenario: A chat with a long title is imported twice

- **WHEN** an export holds a chat whose title is longer than a page title, and the same export is imported again
- **THEN** the chat has one Source, which holds the whole title
- **AND** the second import counts it as already in the vault

### Requirement: A long mail or note body is read to its end

HTML and note markup longer than one parse gets SHALL be read in further pieces, each of bounded size, and the border of two pieces SHALL NOT change the text. A start tag that stays open for longer than a piece SHALL be left out. Another construct that stays open for longer, or a parser fault in a body of several pieces, SHALL end the reading, and the text SHALL then say that it is cut short and where all of it is.

#### Scenario: A body longer than one piece

- **WHEN** a message's only body is HTML of several pieces
- **THEN** its Source holds the text of the last piece too, and does not say that it is cut short

#### Scenario: A comment that never ends

- **WHEN** a body opens a comment and does not close it for longer than a piece
- **THEN** its Source holds the text before the comment and says that the export holds all of it

### Requirement: A chat, mail or note longer than the import reads stays a page with text

The transcript of a chat, mail or note SHALL stay within the size up to which the import reads a file as text. When it would be longer, its title, its headers and the list of its attachments SHALL stay, the end of its messages or body SHALL be left out, and the text SHALL say that it is cut short and where all of it is. For a chat it SHALL also say how many messages there are.

#### Scenario: A body whose text is longer than the import reads

- **WHEN** the converted text of a mail or note is longer than the size up to which the import reads a file as text
- **THEN** it has one Source with its own title, its headers and the start of its text
- **AND** the text ends by saying that the export holds all of it

#### Scenario: A chat longer than the import reads

- **WHEN** the messages of a chat are together longer than that size
- **THEN** the chat has one Source with its own title and its first messages, which says that it is cut short and where all of it is
- **AND** the same export imported again counts it as already in the vault

#### Scenario: A long chat that went on

- **WHEN** a later export holds the same chat with one more message behind the cut
- **THEN** the import files the chat again, and its text says how many messages it has

### Requirement: A runaway title is cut and says so

A whole title longer than 65,536 characters MAY be cut, and the Source SHALL then say that it is cut short and where all of it is.

#### Scenario: A title of megabytes

- **WHEN** an export holds a chat whose title is several megabytes long
- **THEN** its Source holds the first 65,536 characters of the title and says that the file holds all of it

### Requirement: A note's link and the names of attachments are whole

A note's Source SHALL hold the whole link that the note came from and every tag, and a note's or message's Source SHALL hold the whole name of each attachment that stays in the export. A value longer than 65,536 characters MAY be cut, and the Source SHALL then say that it is cut short and where all of it is.

#### Scenario: A signed link

- **WHEN** a note's link is 3,000 characters long
- **THEN** its Source holds the link to its last character

### Requirement: An item that was filed cut short can be imported whole

A repeated import of a mail or note that an earlier release filed cut short, or with a cut link or attachment name, SHALL file it once more, with its whole text, or up to the size that an import reads as text when it is longer. A mail or note above that size that an earlier release kept as an opaque file SHALL be filed once more as such a page. The earlier Source SHALL stay as it is.

#### Scenario: A long mail of an earlier import

- **WHEN** a mailbox is imported again whose long message an earlier release filed cut short
- **THEN** that message gets a second Source with its whole text, and every other message counts as already in the vault
