## ADDED Requirements

### Requirement: A correction decides from the Source's own page and cards

A correction SHALL decide whether its predecessor is canonical from that page, the cards at the names that a card of it can have, and the originals that those cards record.
A card or page of another original SHALL NOT refuse it, whatever its state.
A page at such a name SHALL count as an ordinary page only when it declares no Markdown original.

#### Scenario: A card of another page is outdated

- **WHEN** a card elsewhere names a path that its original left, and an agent corrects a Source that the card does not bind
- **THEN** the correction is written

### Requirement: A correction names the card that the owner repairs

When a card of the predecessor's Markdown original is damaged, a link or does not match it, the correction SHALL refuse with `SOURCE_CARD_OUTDATED` and name the card.
A binary original's card SHALL get it only when it names another folder and the original stands beside it.
It SHALL advise an original's new path only where that stands with the recorded bytes and the caller may read it.
An unrestricted caller SHALL get it under every policy, except for a name that `_access.yaml` excludes.

#### Scenario: The Source's own card names an earlier folder

- **WHEN** the original stands beside its card with the recorded bytes, the card names another folder, and the caller may read all three
- **THEN** the correction refuses with `SOURCE_CARD_OUTDATED`, and names the card, the fields and the path to set

#### Scenario: A card moved without its original

- **WHEN** a card names a path where its original is not stored, and no file with the recorded bytes stands beside the card
- **THEN** no refusal advises to change the path in the card

#### Scenario: Only the card is at the wrong name

- **WHEN** the Markdown original is intact at the path that its card records, and the card's own folder or name is wrong
- **THEN** the refusal names the path to which the owner moves the card

#### Scenario: The owner has a policy that selects by project or tag

- **WHEN** the owner corrects a Source whose card is outdated or a link, or whose Markdown original is gone
- **THEN** the refusal names the card, as in a vault without a policy

### Requirement: A refusal about a card tells a restricted caller nothing withheld

A restricted caller SHALL hear about the card of a Markdown original only when the card and the path that it records each hold a file that is released to them.
For a damaged card, which proves no path, the card's own release SHALL decide.
Otherwise the correction SHALL answer as for an unknown Source.

#### Scenario: The original is withheld

- **WHEN** a caller may read a card but not its Markdown original, which has changed or is gone
- **THEN** both cases give the same answer, which is the answer for an unknown Source

### Requirement: An unfinished check of a correction says so

When a page or the index of identities fails during the check of a predecessor, the correction SHALL refuse with `SOURCE_LOOKUP_INCOMPLETE` and say to send it again.
A busy store or an index that lags SHALL answer with its own code.
A link at a card's name, or a name too long to have a card, SHALL NOT give that answer.

#### Scenario: The identity index fails

- **WHEN** the index of identities cannot be read during a correction
- **THEN** the correction refuses with `SOURCE_LOOKUP_INCOMPLETE` and writes nothing

#### Scenario: The store is busy

- **WHEN** the store refuses the lookup with `COLLECTION_STORE_BUSY`
- **THEN** the correction answers with that code and writes nothing

### Requirement: A second holder of the identity refuses a correction

When another canonical raw page claims the predecessor's identity, the correction SHALL refuse with `SOURCE_ID_SHARED` and name one that the caller may read.
When the caller may read none, it SHALL answer as for an unknown Source.
A page whose bytes a card records as its original SHALL NOT be a holder, also when that card names an earlier path.
An archived copy SHALL NOT be a holder while the index names the predecessor, so it is not looked for.

#### Scenario: Two pages hold one identity

- **WHEN** a second canonical page that the caller may read holds the Source's identity
- **THEN** the correction refuses with `SOURCE_ID_SHARED` and names that page

### Requirement: A successor that left its path is found by its identity

When the receipt's path no longer holds the successor, the resolver SHALL find it by its identity.
When the identity index names no holder, it SHALL also look in the folders of the raw lanes that the scan rule excludes, such as `_archive`.
It SHALL read the body of no page outside those folders for this.
The audit SHALL look the same way, once for all receipts, before it reports that a replacement is gone.

#### Scenario: The successor was archived

- **WHEN** a person moves a successor into an `_archive` folder and a client then reads the replaced Source or saves a note that cites it
- **THEN** the archived successor answers, and the note keeps its source
- **AND** the archived successor can itself be corrected by its path
- **AND** the audit reports no missing replacement

### Requirement: The look into archives tells nothing of a withheld page

An unrestricted caller SHALL cause no look into archive folders when the index names a holder.
For a restricted caller, the work and the answer SHALL NOT depend on whether a successor that they may not read is live, archived or gone.

#### Scenario: The successor is withheld

- **WHEN** a restricted caller reads a replaced Source whose successor they may not read
- **THEN** the answer and the look are the same whether the successor is live, archived or gone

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
It SHALL read that original and refuse with `SOURCE_ORIGINAL_CHANGED` when a binary original's SHA-256 differs from the recorded hash.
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

#### Scenario: The stored original is withheld from the caller

- **WHEN** a caller may read the predecessor but not its intact binary original
- **THEN** the correction gives the same answer as for an original that cannot be read, and copies nothing

#### Scenario: The stored Markdown original no longer matches

- **WHEN** the predecessor's Markdown original differs from its recorded SHA-256 or is gone
- **THEN** the correction refuses with `SOURCE_CARD_OUTDATED`, names the card and writes nothing

#### Scenario: A correction is undone

- **WHEN** an agent corrects the successor back to the predecessor's metadata
- **THEN** a second successor and receipt are written, and every earlier page and receipt remains
