## ADDED Requirements

### Requirement: An Evidence page is titled by what the file shows

For a one-file call, `save_evidence` SHALL accept an optional `title`. The page title SHALL be that `title`, else the first sentence of `description` within the title limit, else `Evidence: <file name>`. A several-file call SHALL keep each file's name. A stored marker SHALL record that capture set a title, and media extraction SHALL keep it. Where capture set none, extraction MAY set the title once.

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

- **WHEN** media extraction re-renders the heading of an Evidence page whose stored marker says capture set the title
- **THEN** the page keeps that title

#### Scenario: Extraction may title a page that capture left untitled

- **WHEN** capture set no title and extraction produces a caption
- **THEN** extraction may set the title once

#### Scenario: The one-call upload holds a redacted title and refuses an unusable domain at issue

- **WHEN** an agent calls `save_evidence` with `upload`, a `title` that holds a credential and a `domain` that no key can come from
- **THEN** the call is refused before any ticket is issued, and a usable `domain` with the same `title` holds the title with the credential removed, as the caption is held
