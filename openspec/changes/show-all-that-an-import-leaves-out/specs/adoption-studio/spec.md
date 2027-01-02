## ADDED Requirements

### Requirement: The left-out list can be read to its end

While more exist, `left_out` SHALL carry `next_after` and a `note` that spells the call for the next ones in the caller's own tool list. The same call with `after` SHALL return the next members in the same order, read from the stage's runs, until every left-out member was listed. Members with one path SHALL stay on one page. A record of an earlier release SHALL lead to the rest in the same way, and can repeat a member. A caller who may not see the whole stage SHALL still get the state alone.

#### Scenario: Somebody reads the list to its end

- **WHEN** a caller repeats the call with each reply's `next_after` until a reply has none
- **THEN** the replies together list every left-out member once

### Requirement: A discarded stage still lists what it left out

The pages after the first SHALL come from the residual record when the stage was discarded.

#### Scenario: The stage was discarded between two pages

- **WHEN** the stage is discarded after the first page was read
- **THEN** the next pages still list the members that were not filed

### Requirement: A large status row is read, not skipped

A page of a run's status view SHALL give each row whole. A row larger than the page's size SHALL come alone on its page. Only a row above 64 KiB SHALL have its long texts and lists cut, and the page SHALL then name that row, its size and the fields that were cut.

#### Scenario: A plan row larger than a page

- **WHEN** a caller pages through a plan whose second row is larger than a page
- **THEN** that row comes whole on a page of its own, and the rows before and after it come in their order

## MODIFIED Requirements

### Requirement: A finished stage lists what it left out

A `done` filing view SHALL carry `left_out`: the number of left-out members by reason code, the first 100 of them as `{path, code}` in stable order, and `truncated` true when more exist. The filer SHALL read them once, when it sees `done`, and store them in the record. `progress.left_out` SHALL be that count, and `remaining` SHALL count each member once.

#### Scenario: A stage with hidden files finishes

- **WHEN** a stage with two hidden files and three eligible files is filed
- **THEN** the filing view says `done`, `left_out.by_reason` counts the two hidden files, `items` lists their paths and codes, and `progress.remaining` is 0

#### Scenario: Thousands of files are left out

- **WHEN** a stage leaves out more than 100 members
- **THEN** `left_out.items` lists the first 100 of them, `truncated` is true and `by_reason` counts all of them
