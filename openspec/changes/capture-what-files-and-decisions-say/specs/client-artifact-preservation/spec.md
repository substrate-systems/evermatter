## ADDED Requirements

### Requirement: An Evidence page is titled by what the file shows

For a call that saves one file, `save_evidence` SHALL accept an optional `title`. The new page's title SHALL be that `title`; without one, the first sentence of `description`, cut at a word boundary within the page title limit; without either, `Evidence: <file name>`. A call with several files SHALL keep each file's name. A title from `title` or `description` SHALL count as set by capture, and media extraction SHALL keep it. Where capture set none, extraction MAY set the title once.

#### Scenario: The agent's title is the page title

- **WHEN** an agent calls `save_evidence` with one file, a `title` and a `description`
- **THEN** the original's page is titled with that `title`

#### Scenario: The description's first sentence is the fallback

- **WHEN** an agent calls `save_evidence` with one file and a `description` and no `title`
- **THEN** the page is titled with the first sentence of the description, cut at a word boundary within the title limit

#### Scenario: A file with neither keeps its file name

- **WHEN** an agent calls `save_evidence` with one file and neither `title` nor `description`
- **THEN** the page is titled `Evidence: <file name>`

#### Scenario: Several files keep their names

- **WHEN** an agent calls `save_evidence` with three files and a `description`
- **THEN** each page is titled `Evidence: <file name>`, so the pages stay distinguishable

#### Scenario: Extraction keeps a capture-set title

- **WHEN** media extraction re-renders the heading of an Evidence page whose title came from `title` or `description`
- **THEN** the page keeps that title

#### Scenario: Extraction may title a page that capture left untitled

- **WHEN** capture set no title and extraction produces a caption
- **THEN** extraction may set the title once
