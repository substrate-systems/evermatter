# picture-findability Specification

## Purpose

A stored picture is found by its album, folder, camera and capture day, not only by its file name or any text in it. A search hit names the picture in words, and a note hit carries pointers to the pictures the note links, so an agent can find, order and view a person's photos without hints.

## Requirements

### Requirement: A picture's metadata is search text

An image page SHALL carry metadata terms derived only from its own frontmatter and path: its album names, the folder names of its collection paths, an upload's scope folders, its camera, and its stated capture day as an ISO date and in words. Full-text rows, the lexical corroboration check, scan-mode full text and embedding chunks SHALL read them, in every index mode. They SHALL NOT be written to the page and SHALL follow the frontmatter on the next index.

#### Scenario: A photo is found by its album and month

- **WHEN** a photo's page records album `Summer trip`, collection path `Day 2/20240714_180233.jpg` and capture date `2024-07-14`, and its body holds no text
- **THEN** the photo's derived terms hold `Summer trip`, `Day 2`, `2024-07-14`, `14 July 2024` and `July 2024`, and not `20240714_180233.jpg`
- **AND** a full-text search for "summer trip July 2024" over a vault of that photo and twenty unrelated pages ranks the photo first
- **AND** the photo's page bytes are unchanged

#### Scenario: An album recorded on a second path counts

- **WHEN** the photo was first imported from `Photos from 2024/` and its `also_imported_from` records album `Summer trip`
- **THEN** its derived terms hold `Summer trip`

#### Scenario: A corrected date moves the terms

- **WHEN** the photo's capture date is corrected to `2024-08-02`
- **THEN** after the next index its derived terms hold `August 2024` and not `July 2024`

### Requirement: A picture hit carries a readable label

A picture hit SHALL carry a `label` built from its album, last folder name, capture date and capture time, or from its tree's label when it has no album, with missing parts left out. The label SHALL NOT be searched or used to resolve links, and the hit's `title` and `path` SHALL be unchanged.

#### Scenario: Two photos from one day are told apart

- **WHEN** two photos of album `Summer trip`, folder `Harbour`, were taken on 14 July 2024 at 18:02 and 18:05
- **THEN** their hits carry the labels `Summer trip · Harbour · 14 Jul 2024 18:02` and `Summer trip · Harbour · 14 Jul 2024 18:05`
- **AND** each hit's `title` is still its stored title

### Requirement: A note hit carries the pictures it links

A result page SHALL carry at most three picture pointers (path, label, media type, file), shared by its note hits in rank order, taken from at most twenty links per note as the reader's link listing reads them and resolved over the pages that reader may see. A note hit whose linked pictures the budget cut SHALL say so. Each pointer SHALL pass the reader's release check on its own, SHALL NOT clear other hit content when dropped, and SHALL NOT be stored on a shared cached candidate.

#### Scenario: A note's embedded photos ride on its hit

- **WHEN** a note embeds two stored photos and a search returns the note
- **THEN** the note's hit carries two picture pointers with each photo's label and file

#### Scenario: A note past the budget says its pictures were cut

- **WHEN** a search returns two notes that each embed two stored photos
- **THEN** the result carries three pointers in all, and the second note's hit marks that its pictures were cut

#### Scenario: A withheld picture is not pointed at

- **WHEN** a note embeds a photo that the requesting reader may not receive
- **THEN** the note's hit carries no pointer to that photo

#### Scenario: Another reader's hidden picture does not block resolution

- **WHEN** a note links `IMG_0001.jpg`, the reader may see exactly one picture with that name, and another picture with that name is hidden from the reader
- **THEN** the note's hit points at the visible picture

### Requirement: The next action shows pointed-at pictures

A search result whose only viewable pictures are note-hit pointers SHALL carry the next action `media_view` for the first of them, under the same rule as a picture hit. A surface that does not serve the picture kind SHALL get no such move.

#### Scenario: An agent shows a photo found through its note

- **WHEN** a search returns only a note whose hit points at a stored photo, on a surface that serves picture views
- **THEN** the result's next action is `media_view` with the complete call that shows that photo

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

A read SHALL set `pictures_truncated` when the pointer budget cut the list, `pictures_ambiguous` to the count of links that name several pages the reader may see, at least one a picture, and `pictures_unchecked` with its cause when links were not or could not be checked. It SHALL advise a later read only for a cause that time cures. A page the catalogue never owes a row is not unchecked.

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

- **WHEN** the catalogue is switched off, and a note links a photo whose page the page cache does not hold
- **THEN** the read is served whole with `pictures_unchecked`, and it advises no later read

#### Scenario: A resolver that is not ready and a note past the link budget are both named

- **WHEN** the link resolver is not resident for a note that links more than two hundred pages
- **THEN** `pictures_unchecked` names both causes

#### Scenario: A photo page the catalogue lacks a row for leaves the other photos listed

- **WHEN** a note links two photos and the catalogue lacks the row it owes one of them
- **THEN** the read lists the other photo and carries `pictures_unchecked`

#### Scenario: A linked page the catalogue never holds is not unchecked

- **WHEN** a note links a photo and a raw Record that the catalogue never owes a row
- **THEN** the read lists the photo and carries no `pictures_unchecked`
