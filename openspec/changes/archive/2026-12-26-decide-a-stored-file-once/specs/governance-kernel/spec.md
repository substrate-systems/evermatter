## ADDED Requirements

### Requirement: A stored original is decided with its page

Query-time membership gives a stored original its own scope set. A decision about the original SHALL also use the set of the page that describes it and, for a picture of a scene, the sets that the place, the classes and the page of its video give. A rule, a denial and a read view SHALL each hold for every set. For a restricted caller, an original whose page cannot be decided SHALL be withheld, and a captured Markdown original SHALL get the lower of its levels as an original and as a page. A Markdown file outside the captured material is a note: a read of it as a page SHALL use its own scopes, and a download of it SHALL also use a page beside it that has a field of a stored original.

#### Scenario: The page carries a restricting tag

- **WHEN** a scope withheld from a caller selects the page of a stored file by its tag
- **THEN** the caller gets the file by no read of its bytes, frames or sound
- **AND** the unrestricted owner still gets it

#### Scenario: The page is open

- **WHEN** every scope selects by path or reference, and no scope withheld from the caller names the page or the file
- **THEN** the caller gets the file

#### Scenario: A page only shares the name

- **WHEN** every scope selects by path or reference, a page beside a file declares a shipped type that no capture has and no field of a stored original, and a scope withheld from the caller names that page
- **THEN** the caller gets the file, and every answer is the one without that page

#### Scenario: A page may describe the file

- **WHEN** a page beside a file is damaged, declares no shipped type or declares the type of a capture, the file is captured material or no Markdown file, and a scope withheld from the caller names that page
- **THEN** the caller does not get the file

#### Scenario: A Markdown note has another note beside it

- **WHEN** a Markdown file lies outside the captured material, and a readable page beside it has no field of a stored original
- **THEN** every answer about the file is the one without that page

#### Scenario: A captured Markdown file is read as a page

- **WHEN** a page describes a captured Markdown file, and a restricted caller gets that page below full disclosure
- **THEN** no read, search or embedded passage gives the caller text of the file
- **AND** the unrestricted owner still reads it

#### Scenario: A read view shows the page

- **WHEN** the scope of a read view selects only one of an original and its page
- **THEN** a caller under that view does not get the original

#### Scenario: A video is withheld

- **WHEN** a scope withheld from a caller names a video or its page
- **THEN** the caller gets no stored picture of its scenes

#### Scenario: An unreadable page under rules by place

- **WHEN** every scope selects by path or reference and the page of an original cannot be read
- **THEN** the unrestricted owner still gets the original

#### Scenario: A scope set of the original stays its own

- **WHEN** a scope selects an original and no scope selects its page
- **THEN** the residual scope holds the page and not the original
- **AND** a caller from whom the residual scope is withheld gets neither

### Requirement: A dataset card is the page of its data file where a scope needs it

A dataset card can lie in another folder than its data file. When the place of the data file leaves open whether a scope selects it by project, tag, type or class, the card SHALL be the page of its data file. Otherwise a card in another folder and the data file SHALL each be decided by their own place.

#### Scenario: A scope selects by tag

- **WHEN** a scope withheld from a caller selects the dataset card by its tag, and names no place
- **THEN** the caller gets no data file

#### Scenario: Every scope selects by place

- **WHEN** a scope withheld from a caller selects the folder of the card and not that of the data file
- **THEN** the caller gets the data file and not the card

### Requirement: Rules name an item by its stored path

A local read of video or audio SHALL resolve the path once, decide on the stored path and open that path. A release decision for a restricted caller SHALL accept the stored path alone. A refusal SHALL read as the one for a missing item.

#### Scenario: A video is asked for by its path

- **WHEN** a restricted caller asks for frames of a withheld video
- **THEN** the answer is that of a missing file

### Requirement: An original leaves only unstripped

A read that hands out the complete bytes, the frames or the sound of an original SHALL require a full release without stripped identities.

#### Scenario: A page is released with a stripped identity

- **WHEN** a caller may read a page only with an identity stripped from it
- **THEN** its file is not handed to that caller
