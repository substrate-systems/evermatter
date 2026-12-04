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
