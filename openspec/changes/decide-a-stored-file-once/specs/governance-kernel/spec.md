## ADDED Requirements

### Requirement: A stored original and its page have one release decision

Each scope that holds the page describing a stored original SHALL also restrict the original. A read view or a write ceiling SHALL admit an original only when it admits its page too. A picture of a scene SHALL also take the scopes of its video. For a restricted caller, an original whose page cannot be decided SHALL be withheld, and a stored Markdown original SHALL be released only at the lower of its levels as an original and as a page.

#### Scenario: The page carries a restricting tag

- **WHEN** a scope withheld from a caller selects the page of a stored file by its tag
- **THEN** the caller gets the file by no door that hands out its bytes, frames or sound
- **AND** the unrestricted owner still gets it

#### Scenario: The page is open

- **WHEN** no scope withheld from the caller names the page or the file
- **THEN** the caller gets the file

#### Scenario: A read view shows the page

- **WHEN** the scope of a read view selects only one of an original and its page
- **THEN** a caller under that view does not get the original

#### Scenario: A video is withheld

- **WHEN** a scope withheld from a caller names a video or its page
- **THEN** the caller gets no stored picture of its scenes

#### Scenario: An unreadable page under rules by place

- **WHEN** every scope selects by path or reference and the page of an original cannot be read
- **THEN** the unrestricted owner still gets the original

#### Scenario: A dataset under rules by place

- **WHEN** every scope selects by path or reference, and a dataset card lies in another folder than its data file
- **THEN** the card and the data file are each decided by their own place

### Requirement: Rules name an item by its stored path

A door that opens a file by its path SHALL resolve the path once, decide on the stored path and open that path. A release decision for a restricted caller SHALL accept the stored path alone. A refusal SHALL read as the one for a missing item.

#### Scenario: A video is asked for by its path

- **WHEN** a restricted caller asks for frames of a withheld video
- **THEN** the answer is that of a missing file

### Requirement: A download strips nothing

A door that hands out complete bytes SHALL require a full release without stripped identities.

#### Scenario: A page is released with a stripped identity

- **WHEN** a caller may read a page only with an identity stripped from it
- **THEN** its file is not handed to that caller
