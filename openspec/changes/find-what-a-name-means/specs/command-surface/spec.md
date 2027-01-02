## ADDED Requirements

### Requirement: A Read Finds What A Name Means

A page read, or a read of one Records or Planning collection, SHALL try a name that no exact rule resolves once more. A collection SHALL answer to its folder's exact name, and a page to its path without `.md` or to its skill folder. Else a title, or a collection's folder, SHALL match when only case, spaces, hyphens or underscores differ. One match SHALL be read and named in `read_as`. Several SHALL refuse with `AMBIGUOUS_REFERENCE` or `AMBIGUOUS_COLLECTION`.

#### Scenario: A collection is named by its folder
- **WHEN** a caller queries `harbour-checks` and one collection in the folder `Harbour Checks` is titled `Quay inspections`
- **THEN** its rows are returned
- **AND** `read_as` names the title and the manifest path

#### Scenario: Two collections fit a loose name
- **WHEN** a caller queries `harbour_checks` and two collections are titled `Harbour Checks` and `Harbour-Checks`
- **THEN** the refusal is `AMBIGUOUS_COLLECTION` with both manifest paths, and no row is returned

### Requirement: A Dash That Is No Separator Counts In A Name

Where a read compares names without their separators, a dash at the end, or one directly before a digit and not directly after a letter or digit, SHALL count as part of the name.

#### Scenario: A minus is part of the name
- **WHEN** a caller reads `Freezer at -18` and the only page is titled `Freezer at 18`
- **THEN** the refusal is `NOT_FOUND` and names that title

### Requirement: A Name That Is Only Near Is Refused With The Nearest Titles

A name that lacks a word, is shortened or ends otherwise SHALL NOT be taken for a page or a collection. Its refusal SHALL keep its code and name up to three visible pages or collections with the nearest titles, each with a value that the next call accepts. Pages that share one title SHALL each be named by path as well.

#### Scenario: A shortened title is refused with the nearest titles
- **WHEN** a caller queries `Harbour Checks` and the collections are titled `Harbour Yard Checks` and `Port Harbour Checks`
- **THEN** the refusal is `INVALID_COLLECTION_PATH`, names both titles and carries both manifest paths as `candidates`
- **AND** a second call with any of these values returns rows

#### Scenario: The start of a page title is refused with the whole title
- **WHEN** a caller reads `Harbour checks in spring` and a page is titled `Harbour checks in spring: what the crew found`
- **THEN** the refusal is `NOT_FOUND` and names that title

### Requirement: A Loose Name Shows And Changes Nothing More

A write, and a check of a write, SHALL keep the exact resolution of names. Only what the caller may see SHALL be read, counted or named, and a withheld page or collection SHALL give byte for byte the refusal of one that does not exist. The comparison of page titles SHALL use the title index and open no page.

#### Scenario: A withheld collection fits the name
- **WHEN** the only collection that a name fits is withheld from the caller
- **THEN** the refusal equals the one in a vault without that collection

#### Scenario: A save uses a loose name
- **WHEN** a caller adds a record to `harbour-checks` and no collection has that exact title
- **THEN** the save is refused as before and nothing is written

### Requirement: A Page Read Opens A Row Link And An Episode Id

A page read given the canonical link of a Records row or a Planning item SHALL return that row, as a query of its collection returns it to the same caller, with an `outcome` and the id of its collection. A page read given an episode id that no page has as its title SHALL return the newest recap of that episode. A row or a recap that the caller may not see SHALL be refused as one that does not exist. Each refusal SHALL be `NOT_FOUND` and name the tool that finds the row or the recap.

#### Scenario: A row link is read
- **WHEN** a caller reads a row link that an earlier reply gave
- **THEN** the reply holds the row with its fields and its id

#### Scenario: A row link names a withheld collection
- **WHEN** the collection of the link is withheld from the caller
- **THEN** the refusal equals the one for a collection that does not exist

#### Scenario: An episode id is read
- **WHEN** a caller reads the id under which an episode was saved
- **THEN** the reply is the newest recap of that episode
