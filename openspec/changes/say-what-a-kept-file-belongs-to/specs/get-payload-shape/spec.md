## ADDED Requirements

### Requirement: An empty citation list on a page read says what it counted

When `cited_by` on a page read is `ready` with a `count` of 0, it SHALL hold `note`, one fixed sentence. The sentence SHALL say that the count covers Records rows and plan items only. It SHALL say that the option `links` lists the pages and files that link here. It SHALL be the same for every page and caller, whether or not such links exist. The Python read and the read engine SHALL give the same words.

#### Scenario: Only a file links the page

- **WHEN** a kept file belongs to a person's page, no Records row and no plan item cites the page, and a caller reads it
- **THEN** `cited_by` holds a `count` of 0 and the `note`

#### Scenario: Nothing links the page

- **WHEN** a caller reads a page that nothing links or cites
- **THEN** `cited_by` equals the one of the page that a file links

#### Scenario: The only link is hidden

- **WHEN** a restricted caller reads a page, and the only file that links it is hidden from the caller
- **THEN** the reply equals the reply of a vault without that file

#### Scenario: A row cites the page

- **WHEN** a Records row cites the page
- **THEN** `cited_by` holds no `note`

#### Scenario: The citations are not ready

- **WHEN** `cited_by` has the state `warming` or `unavailable`, or a caller continues a citation list
- **THEN** the answer holds no `note`

#### Scenario: Both readers answer one page

- **WHEN** the Python read and the read engine answer for one page without citations
- **THEN** the two replies are equal
