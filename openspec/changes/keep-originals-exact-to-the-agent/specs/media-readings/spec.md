## ADDED Requirements

### Requirement: Readings link text to a region

A reading SHALL record the original's SHA-256 and size, a region or time range, its text, a confidence that is null when unmeasured, bounded alternatives and its reader, and SHALL depend on no one model.

#### Scenario: A client attaches a reading

- **WHEN** a client attaches a reading for a region of a stored image
- **THEN** a later view of that image returns the reading with its region and reader

### Requirement: Readings keep their history

A revision SHALL keep the earlier unit readable, a retraction SHALL mark a unit retracted without removing it, and search SHALL read only the latest unretracted revision of a chain.

#### Scenario: A reading is revised

- **WHEN** a reading is revised
- **THEN** both units stay readable and search finds only the revision's text

#### Scenario: A reading is retracted

- **WHEN** a reading is retracted
- **THEN** the unit stays readable, marked retracted, and search no longer finds its text

### Requirement: A person's or client's reading outranks server text in its region

Search SHALL index a client or person reading whatever its confidence, SHALL remove only the base words whose boxes lie inside its region, and SHALL keep every other base word searched.

#### Scenario: A client corrects one word

- **WHEN** a client attaches a reading for the region of one OCR word
- **THEN** search finds the client's text for that word and still finds the OCR text of every other word of the image

#### Scenario: A client corrects text that has no boxes

- **WHEN** a client attaches a reading for an image whose searched text came from a reader without word boxes
- **THEN** search finds the client's text in addition, and the attach reply says the base text could not be narrowed

### Requirement: Server OCR keeps its word boxes

Server OCR SHALL store its words as readings with their boxes and confidences.

#### Scenario: A scanned page is read

- **WHEN** OCR reads a stored image
- **THEN** each word is a server reading with its box and a confidence

### Requirement: Readings stay bound to their original

An attach SHALL be refused when the reading names a hash other than the bound original's.

#### Scenario: A reading for another file

- **WHEN** a reading names a different hash
- **THEN** the attach is refused

### Requirement: Readings live in one bounded block of the image's Source page

The image's Source page SHALL hold its readings in one fenced JSON block under `## Readings`, before its extracted text, and SHALL count the block's units in the `reading_units` field. One page SHALL keep at most 256 client and person units in 256 KiB, and one attach SHALL carry at most 64 readings and retractions.

#### Scenario: A hand edit breaks the block

- **WHEN** the block's JSON, shape or count no longer reads
- **THEN** search withholds the block and reads the extracted text whole, no writer changes the block, and an attach is refused with `READINGS_DAMAGED` until the block is restored

#### Scenario: A page is full

- **WHEN** an attach would pass the page's bound
- **THEN** the attach is refused with `READINGS_FULL` and the page stays as it was

### Requirement: The readings format is recorded before its first block

The vault's state SHALL record `media-readings-v1` before the first readings block is written, so that a runtime that cannot read the block refuses the vault. An extraction that cannot record it SHALL save its text without word boxes, and an attach that cannot record it SHALL be refused with a code that asks for a retry.

#### Scenario: An older runtime meets a vault with readings

- **WHEN** a runtime that does not support `media-readings-v1` opens a vault whose state records it
- **THEN** the runtime refuses the vault

### Requirement: Revisions name the latest reading

A revision or retraction SHALL name the latest reading of its chain, and an attach that names an earlier one SHALL be refused with `READING_STALE` and the id of the latest. A server reading SHALL be corrected only by a reading for its region. A repeat of the same attach SHALL write nothing.

#### Scenario: Two readers revise the same reading

- **WHEN** an attach revises a reading that another attach already revised
- **THEN** the attach is refused and names the latest reading of the chain

### Requirement: Readings survive reprocess and export

A new extraction SHALL replace the server readings with the words of its own pass and SHALL keep every client and person reading. A reprocess SHALL keep the earlier server readings with the earlier text on its prior page. An export SHALL carry the readings as the page's own bytes.

#### Scenario: A read image is reprocessed

- **WHEN** an image with a client reading is reprocessed
- **THEN** the reading stays current and still narrows the new text, and the prior page holds the earlier words with their boxes

### Requirement: An attach during a download costs one retry

A download whose original's page an attach changed during the download SHALL succeed when the client retries the same link, and SHALL never serve other bytes than the original's.

#### Scenario: A download races an attach

- **WHEN** an attach commits while a download of the same original is in flight
- **THEN** the retried download returns the original's exact bytes

### Requirement: Readings cost bounded work

Server OCR SHALL keep word boxes for at most 2,000 words in 192 KiB per pass; a pass past either bound SHALL keep its text without boxes. Search SHALL test each current reading against the server words of its page only. A view SHALL list at most 100 overlapping readings and SHALL count the readings it leaves out.

#### Scenario: A dense page is read

- **WHEN** OCR reads more words than the bound
- **THEN** the page keeps its text without word boxes, and a later reading is added beside the text
