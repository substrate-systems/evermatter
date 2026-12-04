## ADDED Requirements

### Requirement: A page read carries the pictures its note links

A read of a note released whole to the reader, under the purpose the read declares, SHALL carry the picture pointers a note hit carries, at most three from at most twenty links. A read whose pictures the budget cut SHALL say so, and a read whose pictures could not be checked SHALL say so, never listing none. A note released only in part SHALL list none. A failed check SHALL NOT fail the read.

#### Scenario: A read lists the released photos a note links

- **WHEN** a reader reads a note released whole that links one photo the reader may receive and one it may not
- **THEN** the read carries one pointer, with that photo's label, media type and file, and no text from the photo's page

#### Scenario: A note released only as an excerpt lists no picture

- **WHEN** a reader may receive only an excerpt of a note that links a photo
- **THEN** the read carries no pointer and no picture flag

#### Scenario: A declared purpose that narrows the note lists no picture

- **WHEN** a note is released whole to a reader unless the read declares the purpose `marketing`, and the read declares it
- **THEN** the read carries no pointer

#### Scenario: A note past the budget says its pictures were cut

- **WHEN** a note links four photos the reader may receive
- **THEN** the read carries three pointers and `pictures_truncated`

#### Scenario: Pictures that could not be checked are not shown as none

- **WHEN** the link resolver is not resident, or the check fails, for a note that links a photo
- **THEN** the read is served whole with `pictures_unchecked` and no pointer
