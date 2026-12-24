## ADDED Requirements

### Requirement: A correction decides from the Source's own page and cards

A correction SHALL decide whether its predecessor is canonical from that page and the cards at the names that a card of it can have.
A card or page of another original SHALL NOT refuse it, whatever its state.
A page at such a name SHALL count as an ordinary page only when it declares no Markdown original.

#### Scenario: A card of another page is outdated

- **WHEN** a card elsewhere names a path that its original left, and an agent corrects a Source that the card does not bind
- **THEN** the correction is written

### Requirement: A correction names the card that the owner repairs

When a card of the predecessor is damaged, is a link or does not match its original, the correction SHALL refuse with `SOURCE_CARD_OUTDATED` and name the card.
It SHALL advise a new path only when the original stands there with the recorded bytes and the caller may read it.
A caller who may not read the card, or the original's recorded path, SHALL get the answer for an unknown Source, whether or not the original is stored.

#### Scenario: The Source's own card names an earlier folder

- **WHEN** the original stands beside its card with the recorded bytes, the card names another folder, and the caller may read all three
- **THEN** the correction refuses with `SOURCE_CARD_OUTDATED`, and names the card, the fields and the path to set

#### Scenario: A card moved without its original

- **WHEN** a card names a path where its original is not stored, and no file with the recorded bytes stands beside the card
- **THEN** no refusal advises to change the path in the card

#### Scenario: The original is withheld

- **WHEN** a caller may read a card but not its Markdown original, which has changed or is gone
- **THEN** both cases give the same answer, which is the answer for an unknown Source

### Requirement: An unfinished check of a correction says so

When the check of a predecessor cannot finish, the correction SHALL refuse with `SOURCE_LOOKUP_INCOMPLETE` and say to send it again.
A link at a card's name, or a name too long to have a card, SHALL NOT give that answer.

#### Scenario: The identity index fails

- **WHEN** the index of identities is busy or cannot be read during a correction
- **THEN** the correction refuses with `SOURCE_LOOKUP_INCOMPLETE` and writes nothing

### Requirement: A second holder of the identity refuses a correction

When another canonical raw page claims the predecessor's identity, the correction SHALL refuse with `SOURCE_ID_SHARED` and name one that the caller may read.
When the caller may read none, it SHALL answer as for an unknown Source.
A page whose bytes a card records as its original SHALL NOT be a holder, also when that card still names an earlier path.

#### Scenario: Two pages hold one identity

- **WHEN** a second canonical page that the caller may read holds the Source's identity
- **THEN** the correction refuses with `SOURCE_ID_SHARED` and names that page

### Requirement: A successor that left its path is found by its identity

When the receipt's path no longer holds the successor, the resolver SHALL find it by its identity.
When the identity index names no holder, it SHALL also look in the folders of the raw lanes that the scan rule excludes, such as `_archive`.
It SHALL read no page outside those folders for this, and none of them when the index names a holder.

#### Scenario: The successor was archived

- **WHEN** a person moves a successor into an `_archive` folder and a client then reads the replaced Source or saves a note that cites it
- **THEN** the archived successor answers, and the note keeps its source
- **AND** the archived successor can itself be corrected by its path

### Requirement: The successor of a metadata-only correction keeps what the call omits

The successor of a metadata-only correction SHALL take its title from the call.
It SHALL take its URL, kind, domain, projects, tags, document form and reason for capture from the call when the call sets them, and from the predecessor when the call omits them.
It SHALL take its compiled-note backlinks from the predecessor.

#### Scenario: The backlinks stay with the current Source

- **WHEN** an agent corrects only the title of a binary Source that a note was compiled from
- **THEN** the successor has the new title and lists that note

### Requirement: The successor of a metadata-only correction is captured anew

The successor of a metadata-only correction SHALL receive its own identity check.
The successor's original SHALL be queued for media processing when it is committed, as every binary Source capture SHALL be, so its page receives the document's text without waiting for a file-watcher event.
A correction SHALL NOT be answered with an earlier Source that holds the same bytes.

#### Scenario: The same bytes are already stored

- **WHEN** a metadata-only correction reuses the bytes of its predecessor
- **THEN** a new Source is written, and the reply does not answer with the predecessor

## MODIFIED Requirements

### Requirement: A metadata-only correction reuses the predecessor's original

`capture_source` SHALL accept a correction without `files`, `content` or `passages` when the predecessor has a stored original.
It SHALL read that original and refuse with `SOURCE_ORIGINAL_CHANGED` when its SHA-256 differs from the predecessor's recorded hash.
It SHALL store those bytes as the successor's original under the predecessor's original filename and content type.
The predecessor page and its original SHALL remain byte-identical, and every existing correction guard SHALL apply.

#### Scenario: A wrong DOI is corrected without a re-upload

- **WHEN** an agent corrects a binary Source with the predecessor's current page hash, a reason and the document's own DOI, and sends no file
- **THEN** one successor and one receipt are written
- **AND** the successor's original has the predecessor's SHA-256 and the successor lists the predecessor's backlinks
- **AND** the predecessor page and original are unchanged

#### Scenario: A corrected Source is processed

- **WHEN** a metadata-only correction of a PDF Source commits
- **THEN** the successor's page records `processing_state: pending` and a media job exists for its original

#### Scenario: A correction that names only what was wrong keeps the rest

- **WHEN** an agent corrects a binary Source with no file, the same title, a new URL, new tags and the correction, and omits every other field
- **THEN** the successor has the new URL and tags
- **AND** the successor keeps the predecessor's kind, domain, projects, document form and reason for capture

#### Scenario: The stored original no longer matches

- **WHEN** the predecessor's binary original differs from its recorded SHA-256
- **THEN** the correction refuses with `SOURCE_ORIGINAL_CHANGED` and writes nothing

#### Scenario: The stored Markdown original no longer matches

- **WHEN** the predecessor's Markdown original differs from its recorded SHA-256 or is gone
- **THEN** the correction refuses with `SOURCE_CARD_OUTDATED`, names the card and writes nothing

#### Scenario: A correction is undone

- **WHEN** an agent corrects the successor back to the predecessor's metadata
- **THEN** a second successor and receipt are written, and every earlier page and receipt remains
