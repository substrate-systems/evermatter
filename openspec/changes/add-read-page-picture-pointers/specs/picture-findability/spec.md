## ADDED Requirements

### Requirement: A page read carries the pictures its note links

A read of a note released whole to the reader, under the purpose the read declares, SHALL list the pictures it links as the pointers a note hit carries: at most twelve, in link order, from at most two hundred links. A note released only in part, or with a source stripped, SHALL list none. A failed check SHALL NOT fail the read.

#### Scenario: A read lists the released photos a note links

- **WHEN** a reader reads a note released whole that links one photo the reader may receive and one it may not
- **THEN** the read carries one pointer, with that photo's label, media type and file, and no text from the photo's page

#### Scenario: A note released only as an excerpt lists no picture

- **WHEN** a reader may receive only an excerpt of a note that links a photo
- **THEN** the read carries no pointer and no picture flag

#### Scenario: A note released with a source stripped lists no picture

- **WHEN** a reader receives an approved bridge page whole but for its source, and the page links a photo
- **THEN** the read carries no pointer and no picture flag

#### Scenario: A declared purpose that narrows the note lists no picture

- **WHEN** a note is released whole to a reader unless the read declares the purpose `marketing`, and the read declares it
- **THEN** the read carries no pointer

### Requirement: A page read says when its picture list may be short

A read SHALL set `pictures_truncated` when the pointer budget cut the list, `pictures_ambiguous` to the count of links that name several pages the reader may see, at least one a picture, and `pictures_unchecked` with its cause when links were not or could not be checked. It SHALL advise a later read only for a cause that time cures. A page the catalogue holds no row for by design is not unchecked.

#### Scenario: A note past the budget says its pictures were cut

- **WHEN** a note links thirteen photos the reader may receive
- **THEN** the read carries the first twelve in link order and `pictures_truncated`

#### Scenario: A note that links more pages than a read checks says so

- **WHEN** a note links more than two hundred pages, with photos before and after the two hundredth
- **THEN** the read lists the photos among the first two hundred links, and `pictures_unchecked` says the rest went unchecked

#### Scenario: A link that names two photos is counted

- **WHEN** a note links `IMG_0001.jpg`, and two photo pages carry that name
- **THEN** the read carries `pictures_ambiguous` of 1 and names neither page

#### Scenario: A link resolver that is not ready or a failed check is not shown as none

- **WHEN** the link resolver is not resident, or the check fails, for a note that links a photo
- **THEN** the read is served whole with `pictures_unchecked`, and only the not-ready cause advises a later read

#### Scenario: A switched-off catalogue advises no later read

- **WHEN** the lexical backend is switched off, and a note links a photo whose page the page cache does not hold
- **THEN** the read is served whole with `pictures_unchecked`, and it advises no later read

#### Scenario: A resolver that is not ready and a note past the link budget are both named

- **WHEN** the link resolver is not resident for a note that links more than two hundred pages
- **THEN** `pictures_unchecked` names both causes

#### Scenario: A photo page the catalogue lacks a row for leaves the other photos listed

- **WHEN** a note links two photos and the catalogue lacks the row it owes one of them
- **THEN** the read lists the other photo and carries `pictures_unchecked`

#### Scenario: A linked page the catalogue never holds is not unchecked

- **WHEN** a note links a photo and a raw Record that has no catalogue row by design
- **THEN** the read lists the photo and carries no `pictures_unchecked`
