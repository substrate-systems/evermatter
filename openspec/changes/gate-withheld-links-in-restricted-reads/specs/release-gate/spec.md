## ADDED Requirements

### Requirement: A restricted caller's page and search answers name no withheld page

For a caller that the policy may withhold a page from, the dispatcher SHALL pass the whole `read_memory`, `get`, `find` and `ask_memory` answer through the reference gate that excerpts use. The gate SHALL put `[withheld]` in place of each reference to a withheld page, embed mark included, and leave such a name out of `links.outbound`. An answer whose raw `content` the gate changes SHALL omit `content`. The owner SHALL read every answer as released.

#### Scenario: A released page links a withheld page

- **WHEN** a restricted reader reads a page that the policy releases to it in full
- **AND** the page's body links a page that the policy withholds from that reader, as a wikilink with or without an alias, as an embed or as a vault path
- **THEN** the body carries `[withheld]` where the link stood and keeps the rest of its text
- **AND** the answer has no raw `content` and names the withheld page nowhere, its outbound links included

#### Scenario: A search result for that page

- **WHEN** a restricted reader's `find` returns the released page
- **THEN** its excerpt carries `[withheld]` where the link stood and names the withheld page nowhere

#### Scenario: The owner reads the page

- **WHEN** the owner reads the same page
- **THEN** the body carries the link as written

### Requirement: A restricted writer keeps the references it cannot read

A restricted writer's write of a page SHALL keep each reference of the stored page that the reference gate withholds from that writer, at least as many times as the stored page holds it. A restricted writer is every caller whose reads the gate restricts, with or without a write ceiling. A write that drops or rewrites one SHALL be refused with `WRITE_REFUSED` and a message that tells the writer to keep those links, before anything is written.

#### Scenario: A writer writes its gated read back

- **WHEN** a restricted writer reads its own page, which links a page withheld from it, and writes that body back whole
- **THEN** the write is refused with `WRITE_REFUSED` and the stored page keeps the link

#### Scenario: A writer edits other text of that page

- **WHEN** the same writer replaces other text of the page
- **THEN** the edit is written and the page keeps the link

#### Scenario: The stored page spells the link differently in YAML

- **WHEN** a frontmatter value of the page folds, quotes or escapes a link to a withheld page, and the writer sends back the value that its read showed
- **THEN** the write is refused and the stored page keeps the link

### Requirement: A restricted collection write keeps the references it cannot read

A manifest revise and its validation, a record update, and each row that a bulk upsert replaces SHALL keep the references withheld from a restricted writer, as its page write does. A call that would drop or rewrite one SHALL be refused with `WRITE_REFUSED`; a bulk upsert SHALL reject that row and name the reason in its outcome.

#### Scenario: A writer revises a collection from its gated read

- **WHEN** a restricted writer reads a collection's manifest page, which links a page withheld from it, and sends that text back as a revise or for validation
- **THEN** the call is refused with `WRITE_REFUSED` and the stored manifest keeps the link

#### Scenario: A writer replaces a record that links a withheld page

- **WHEN** a restricted writer sends a bulk upsert row or a record update whose text carries `[withheld]` where the stored record holds the link
- **THEN** that row or update is refused with `WRITE_REFUSED` and the stored record keeps the link
- **AND** an update of the record's other fields is written
