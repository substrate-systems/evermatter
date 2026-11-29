## ADDED Requirements

### Requirement: A page derives a connection to each Entity it names without a link

For each unlinked Entity name in prose, the graph SHALL derive one `mentions` edge with origin `name_mention` from the first matching unit or its page. It SHALL use the longest exact title or alias, suppress ambiguous matches and match one-word names in their NFC-normalised case. It SHALL exclude the page's own Entity and any Entity it already links. Page text SHALL remain unchanged.

#### Scenario: A plain-text name becomes a labelled connection

- **WHEN** a note's body names `Harbour Supply Co`, the exact title of an active Entity, without a link
- **THEN** the graph holds one `mentions` edge from the note to that Entity with origin `name_mention`
- **AND** the note's bytes are unchanged

#### Scenario: An ambiguous or linked name derives no connection

- **WHEN** a note names `Marin`, which two active Entities list as an alias, and links `Kestrel` elsewhere in its body
- **THEN** the graph holds no `name_mention` edge for either name

### Requirement: The connection follows the Entity's names

When an Entity is created, renamed, retired or removed, or its aliases change, the graph SHALL re-derive affected pages. It SHALL use existing name dependencies and lexical candidates for matches whose eligibility changed.
One derivation batch SHALL re-derive at most 20 such pages. It SHALL keep the rest as durable pending work, keep serving reads meanwhile, and report that work as pending until it runs.

#### Scenario: A new Entity connects to the notes that already named it

- **WHEN** two notes name `Oriel Tannery` in prose, and later an Entity titled `Oriel Tannery` is created
- **THEN** after the create commits, both notes hold a `name_mention` edge to the new Entity

#### Scenario: A name that becomes ambiguous loses its connection

- **WHEN** a note holds a `name_mention` edge for `Marin`, and a second Entity gains the alias `Marin`
- **THEN** after the alias commits, the note holds no `name_mention` edge for `Marin`

#### Scenario: A large backlog is queued, not dropped

- **WHEN** a new Entity's title appears in more pages than one derivation batch re-derives
- **THEN** the batch re-derives the bound and keeps the rest as pending work that survives a restart
- **AND** reads keep serving, and status reports the pending work until it runs

### Requirement: The connection derives with its page's other graph rows

In store mode the `name_mention` edges of a page SHALL derive in the same derivation drain batch as the page's other graph rows, from the intent that the page's write commits.
File mode and store mode SHALL derive equal `name_mention` rows for the same bytes and the same Entity names.

#### Scenario: Both modes agree

- **WHEN** the same pages and Entities are written once in file mode and once in store mode
- **THEN** the two graphs hold the same `name_mention` edges

### Requirement: Readers label a derived mention and never count it as a link

Every graph read that returns edges, inbound links or graph context SHALL carry the edge's origin.
The census SHALL count `name_mention` edges on their own, outside the authored and plain-link shares.
The `orphan_entity` audit SHALL count authored inbound links only, and SHALL report Entities that are only mentioned as their own count.

#### Scenario: Inbound links show where a connection came from

- **WHEN** an agent reads the inbound links of an Entity that one note links and another note only names
- **THEN** both notes are listed, and the second carries origin `name_mention`

### Requirement: Deriving mentions stays cheap and discloses nothing

The derivation SHALL read the Entity names as one input built once per pass or commit, with no model call. Deriving a page SHALL read no other page; a name walk step SHALL read only the candidate pages it checks, within its bound.
A restricted reader SHALL see a `name_mention` edge only when the existing edge admission admits both ends.
A wikilink SHALL count as linking every page it can resolve to for some reader, so a withheld page that shares the Entity's name changes no stored row.

#### Scenario: A withheld homonym changes no stored row

- **WHEN** a note links `[[Flint Registry]]` and names it, and a withheld page has the file name `Flint Registry`
- **THEN** the graph holds no `name_mention` edge from the note to the Entity
- **AND** a restricted reader sees the same edges as before the withheld page existed

#### Scenario: A withheld Entity stays withheld

- **WHEN** a restricted reader reads the inbound links of a note that names an Entity the reader may not see
- **THEN** the reader sees no edge to that Entity
