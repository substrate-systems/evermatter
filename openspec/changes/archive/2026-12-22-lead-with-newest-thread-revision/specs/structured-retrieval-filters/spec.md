## ADDED Requirements

### Requirement: A project-filtered search names the matches its filter left out

A search with a non-empty query and a project filter SHALL, on its first page and outside deep search, add a sentence to its `notice` that counts the matches the same request finds by keyword among pages that declare no project, and says to search without the project filter to see them. With no such match, the notice SHALL be unchanged. A request with no query SHALL get no such sentence.

#### Scenario: Session revisions declare no project

- **WHEN** a keyword search for a word, limited to a project, finds two of the project's pages
- **AND** three more pages that declare no project match the same word
- **THEN** the notice says that 3 more matches belong to no project and to search without the project filter to see them

#### Scenario: A listing without a query

- **WHEN** a request with no query lists a project's pages
- **THEN** its notice carries no such sentence

### Requirement: The unfiled-match count says how sure it is

The count SHALL read as exact only for a keyword-mode request whose count is under its limit, and SHALL otherwise read "At least N". A caller from whom a source is withheld, and a request whose count could not run, SHALL be told only that more matches may belong to no project, with no count.

#### Scenario: The count reaches the limit

- **WHEN** the pages that declare no project match at least as many times as the request's limit
- **THEN** the notice says that at least that many more matches belong to no project

#### Scenario: A restricted caller gets no count

- **WHEN** a caller from whom sources are withheld runs a project-filtered search with a query
- **THEN** the notice says only that more matches may belong to no project
