# media-readings Specification

## Purpose

Keep text readings with the media region they describe. Make current readings available in views and search, with their provenance and revisions.

## Requirements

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

Search SHALL index a client or person reading whatever its confidence, SHALL remove only the base words whose boxes lie inside its region, and SHALL keep every other base word searched. The reading's text SHALL stand beside the base text, as one line without the characters that a page parser reads as structure.

#### Scenario: A client corrects one word

- **WHEN** a client attaches a reading for the region of one OCR word
- **THEN** search finds the client's text for that word and still finds the OCR text of every other word of the image

#### Scenario: A client corrects text that has no boxes

- **WHEN** a client attaches a reading for an image whose searched text came from a reader without word boxes
- **THEN** search finds the client's text in addition, and the attach reply says the base text could not be narrowed

#### Scenario: A reading holds markup

- **WHEN** a reading's text holds a heading, a code fence, a wiki link or a comment opener
- **THEN** search finds its words, and no heading, fence, link or comment forms in the searched text

### Requirement: Server OCR keeps its word boxes

Server OCR SHALL store each word of the searched text as a server reading: its box, its confidence and its place in that text, and not its text again. The page SHALL record which extracted text the places count in, and the words SHALL locate nothing once that text changes.

#### Scenario: A scanned page is read

- **WHEN** OCR reads a stored image
- **THEN** each searched word is a server reading with its box and a confidence, and a view shows its text from the extracted text

### Requirement: Readings stay bound to their original

An attach SHALL be refused when the reading names a hash other than the bound original's.

#### Scenario: A reading for another file

- **WHEN** a reading names a different hash
- **THEN** the attach is refused

### Requirement: Readings live in one bounded block of the image's Source page

The image's Source page SHALL hold its readings in one fenced JSON block under `## Readings`, before its extracted text, and SHALL count the block's units in the `reading_units` field. One page SHALL keep at most 256 client and person units for the image's current bytes in 256 KiB, and one attach SHALL carry at most 64 readings and retractions. A region SHALL be at least 0.00001 of the image wide and high after it is rounded to five decimals.

#### Scenario: A hand edit breaks the block

- **WHEN** the block's JSON, shape or count no longer reads, the `reading_units` field is gone, the block stands after the extracted text, or a server word's span runs past the extracted text that its batch names
- **THEN** search withholds the block whole and reads the extracted text whole, no writer changes the block, and an attach is refused with `READINGS_DAMAGED` until the block is restored

#### Scenario: Extracted text that looks like a block

- **WHEN** the extracted text of an image holds a `## Readings` heading and a JSON fence, and the page holds its own block before the text or counts no readings
- **THEN** reads and search treat that fence as the image's text, and an attach writes the page's block before the extracted text

#### Scenario: A page is full

- **WHEN** an attach would pass the page's bound
- **THEN** the attach is refused with `READINGS_FULL`, the refusal says whether fewer readings would fit or none can, and the page stays as it was

#### Scenario: A region too small to store

- **WHEN** a reading's width or height rounds below 0.00001
- **THEN** the attach is refused with `READING_REGION_INVALID` and names the smallest side

### Requirement: A plain read of the Source page leaves the readings out

Every read that serves an image's Source page text to an agent (a read without `include_raw`, a fetch, a context and a review's context) SHALL serve it without the readings block, SHALL say that it left them out, and SHALL carry no content hash or page id, so that no whole-body edit made from it deletes the readings. `include_raw` SHALL return the whole page, and a view of the image SHALL list the readings that overlap each part it shows.

#### Scenario: An agent reads an OCR'd image's Source page

- **WHEN** an agent reads, fetches, or takes the context or review context of the Source page of an image that OCR read
- **THEN** the text holds the extracted text and no readings block, a capped text keeps the extracted text, and the reply says the readings were left out

### Requirement: The readings format is recorded before its first block

The vault's state SHALL record `media-readings-v1` before the first readings block is written, so that a runtime that cannot read the block refuses the vault. The first extraction that keeps word boxes SHALL record it, whether or not a reading is ever attached. An extraction that cannot record it SHALL save its text without word boxes, and an attach that cannot record it SHALL be refused with a code that asks for a retry.

#### Scenario: An older runtime meets a vault with readings

- **WHEN** a runtime that does not support `media-readings-v1` opens a vault whose state records it
- **THEN** the runtime refuses the vault

#### Scenario: The state cannot record the format during an extraction

- **WHEN** OCR reads an image while the vault's state cannot record `media-readings-v1`
- **THEN** the page keeps the extracted text, holds no readings block, and the state records nothing

### Requirement: Only a readings write records the format

An attach refused for its own arguments or targets SHALL record nothing in the vault's state. An archive carries no state record, so a vault restored from an export SHALL record `media-readings-v1` at its next extraction with word boxes or its next attach.

#### Scenario: A refused attach

- **WHEN** an attach is refused because it names a reading the image does not hold
- **THEN** the vault's state does not record `media-readings-v1`

### Requirement: Revisions name the latest reading

A revision or retraction SHALL name the latest reading of its chain, and an attach that names an earlier one SHALL be refused with `READING_STALE` and the id of the latest. A server reading SHALL be corrected only by a reading for its region.

#### Scenario: Two readers revise the same reading

- **WHEN** an attach revises a reading that another attach already revised
- **THEN** the attach is refused and names the latest reading of the chain

### Requirement: A repeated attach writes nothing while its readings are current

A repeat of the same attach SHALL write nothing while every reading it saved is current. Once one of them was revised or retracted, the same attach SHALL save its readings again. The reply SHALL state whether each reading it names is current, or which later reading revised or retracted it.

#### Scenario: A retried attach

- **WHEN** an attach is sent again while every reading it saved is current
- **THEN** the page does not change and the reply names the same readings as current

#### Scenario: A withdrawn reading is attached again

- **WHEN** a reading was retracted and the same attach that saved it is sent again
- **THEN** the attach saves the reading as a new unit, the reply names it as current, and search finds its text again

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

Server OCR SHALL keep word boxes for at most 2,000 words per pass, encoded in at most 160 KiB, one bound for the job result and the page; a pass past either bound SHALL keep its text without boxes. Search SHALL test each current reading against the server words of its page only. A view SHALL list at most 100 overlapping readings and SHALL count the readings it leaves out, and SHALL read each page once per call.

#### Scenario: A dense page is read

- **WHEN** OCR reads more words than the bound
- **THEN** the page keeps its text without word boxes, and a later reading is added beside the text
