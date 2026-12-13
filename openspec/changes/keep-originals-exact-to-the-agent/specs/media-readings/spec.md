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
