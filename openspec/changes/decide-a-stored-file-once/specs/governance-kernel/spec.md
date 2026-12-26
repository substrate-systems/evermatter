## ADDED Requirements

### Requirement: A stored original and its page have one release decision

Each scope that names the page describing a stored original SHALL also name the original, except the residual scope and a scope that serves a read view. These scopes SHALL only add to those of the original's own selectors and descriptor. When that page exists and cannot be decided, the original SHALL be `UNRESOLVED`. For a restricted caller, a stored Markdown original SHALL be released only at the lower of its levels as an original and as a page. Read as a page, it is decided by its own text.

#### Scenario: The page carries a restricting tag

- **WHEN** a scope withheld from a caller selects the page of a stored file by its tag
- **THEN** the caller gets the file by no door that hands out its bytes, frames or sound
- **AND** the unrestricted owner still gets it

#### Scenario: The page is open

- **WHEN** no scope withheld from the caller names the page or the file
- **THEN** the caller gets the file as before

#### Scenario: A Markdown original restricts itself

- **WHEN** the front matter of a stored Markdown original puts it in a scope withheld from a caller
- **THEN** the caller is refused the page and the original alike

#### Scenario: A dataset under rules by place alone

- **WHEN** every scope of the policy selects by path or reference, and a dataset card lies in another folder than its data file
- **THEN** the card and the data file are each decided by their own place

### Requirement: Rules name an item by its stored path

A release decision for a restricted caller SHALL refuse a path that is not written as the vault stores it. A door that accepts other spellings SHALL resolve the path once, decide on the stored path and open that path. A refusal SHALL read as the one for a missing item.

#### Scenario: A path with a doubled separator

- **WHEN** a restricted caller asks for frames of a withheld video with another spelling of its path
- **THEN** the answer is that of a missing file

### Requirement: A download strips nothing

A door that hands out complete bytes SHALL require a full release without stripped identities.

#### Scenario: A page is released with a stripped identity

- **WHEN** a caller may read a page only with an identity stripped from it
- **THEN** its file is not handed to that caller
