## ADDED Requirements

### Requirement: A restricted caller's answers name no withheld page

For a caller that the policy may withhold a page from, the dispatcher SHALL pass the whole answer of every command through the reference gate that excerpts use. The gate SHALL put `[unavailable]` in place of each reference that no page the caller may see answers, embed mark included. An answer whose raw `content` the gate changes SHALL omit `content`. The owner SHALL read every answer as released.

#### Scenario: A released page links a withheld page

- **WHEN** a restricted reader reads a page that the policy releases to it in full
- **AND** the page's body links a page that the policy withholds from that reader, as a wikilink with or without an alias, as an embed or as a vault path
- **THEN** the body carries `[unavailable]` where the link stood and keeps the rest of its text
- **AND** the answer has no raw `content` and names the withheld page nowhere, its outbound links included

#### Scenario: A search result for that page

- **WHEN** a restricted reader's `find` returns the released page
- **THEN** its excerpt carries `[unavailable]` where the link stood and names the withheld page nowhere

#### Scenario: An answer that prints a part of a page

- **WHEN** an answer prints a part of a page: a search excerpt that is cut inside a reference, a unit, a graph node, a title or the lines that an edit preview matched
- **THEN** the part shows no piece of a reference that the whole page's read marks

#### Scenario: A reference field with a hidden entry

- **WHEN** a restricted reader reads a page whose `sources` list names a withheld page, quoted or as an unquoted YAML link
- **THEN** the list carries `[unavailable]` in place of that entry and keeps the others

#### Scenario: The owner reads the page

- **WHEN** the owner reads the same page
- **THEN** the body carries the link as written

### Requirement: A restricted answer never tells whether a hidden page exists

The reference gate SHALL treat a withheld page and an absent page the same, so that a restricted caller's answer or error equals the one from a vault without the withheld pages. A literal path SHALL count as a reference only when it is written as a vault path, and a bare file name only in an error or an adoption answer. A reference that a visible page or file answers, a web address, an anchor of the same page and other prose SHALL stay as written.

#### Scenario: A guessed name

- **WHEN** a restricted writer puts a guessed name in its own page, in any form of reference, and reads or searches that page
- **THEN** each answer is the same whether a withheld page answers the name or no page does

#### Scenario: The product's own examples

- **WHEN** a restricted caller asks for a collection contract, the authoring contract or the starter folders
- **THEN** each example path and suggested folder in the answer stays as written, whether or not a page has that name

#### Scenario: A guess in a request argument that names no path

- **WHEN** a restricted caller sends a guessed reference in an argument such as `mode` or `note_type` and the error repeats it
- **THEN** the error is the same whether a withheld page answers the guess or no page does

#### Scenario: An error that names a hidden file

- **WHEN** the error of a restricted caller's command, or an adoption answer, names a file by its bare file name
- **AND** the caller did not send that name, no visible file has it and the product does not define it in every vault
- **THEN** the text carries `[unavailable]` in its place

#### Scenario: Text that names no hidden page

- **WHEN** a restricted reader reads a page that links a visible page, an image it may see, a web address and an anchor of the same page
- **THEN** each of them stays as written and the answer keeps its raw `content`

### Requirement: A restricted writer cannot write the marker over a reference

A write by a caller whose reads the gate restricts SHALL be refused with `WRITE_REFUSED`, before anything is written, when it drops a stored reference that no page the caller may see answers and adds an `[unavailable]`. The message SHALL tell the writer to leave that text as it is. Neither the decision nor the message SHALL tell whether a withheld page answers the reference.

#### Scenario: A writer writes its gated read back

- **WHEN** a restricted writer reads its own page, which links a page withheld from it, and writes that body back whole
- **THEN** the write is refused with `WRITE_REFUSED` and the stored page keeps the link

#### Scenario: A preview of that write

- **WHEN** the writer sends the same body with `validate_only`
- **THEN** the preview is refused with the same code and message as the commit

#### Scenario: The stored page holds a literal marker

- **WHEN** the stored page holds a literal `[unavailable]` and a link to a withheld page, and the writer drops the literal one and writes the marker over the link
- **THEN** the write is refused and the stored page keeps the link

#### Scenario: A writer edits other text of that page

- **WHEN** the same writer replaces other text of the page
- **THEN** the edit is written and the page keeps the link

#### Scenario: A writer deletes a reference it cannot open

- **WHEN** a restricted writer removes such a reference and writes no marker in its place
- **THEN** the edit is written, whether a withheld page answers the reference or no page does

#### Scenario: The stored page spells the link differently in YAML

- **WHEN** a frontmatter value of the page folds, quotes or escapes a link to a withheld page, and the writer sends back the value that its read showed
- **THEN** the write is refused and the stored page keeps the link

### Requirement: A restricted collection write cannot write the marker over a reference

A manifest revise and its validation, a record update, and each row that a bulk upsert replaces SHALL follow the same rule as a restricted writer's page write. A call that would put `[unavailable]` over a reference SHALL be refused with `WRITE_REFUSED`; a bulk upsert SHALL reject that row and name the reason in its outcome.

#### Scenario: A writer revises a collection from its gated read

- **WHEN** a restricted writer reads a collection's manifest page, which links a page withheld from it, and sends that text back as a revise or for validation
- **THEN** the call is refused with `WRITE_REFUSED` and the stored manifest keeps the link

#### Scenario: A writer replaces a record that links a withheld page

- **WHEN** a restricted writer sends a bulk upsert row or a record update whose text carries `[unavailable]` where the stored record holds the link
- **THEN** that row or update is refused with `WRITE_REFUSED` and the stored record keeps the link
- **AND** an update of the record's other fields is written

## MODIFIED Requirements

### Requirement: Link resolution for restricted readers follows their view

For a reader other than the owner, a derived answer that depends on how a visible page's link resolves SHALL use the resolution a vault without the withheld pages would give, for the links whose candidate set includes a withheld page. A page read's link list SHALL leave out each link that no page the reader may see answers. The owner's resolution and its cost SHALL be unchanged.

#### Scenario: A withheld page shares a visible link's stem

- **WHEN** a withheld page's stem or title collides with a visible link's target
- **THEN** a restricted reader's graph context, context pack, links and inbound counts are those of the twin without the withheld page

#### Scenario: A bare link only a withheld page answers

- **WHEN** a visible page links a bare name that only a withheld page answers
- **THEN** a restricted reader's link list leaves the name out, and the page text and frontmatter show `[unavailable]` in its place, exactly as when no page answers it
