## ADDED Requirements

### Requirement: A page derives a connection to each Entity it names without a link

For each unlinked Entity name in prose, the graph SHALL derive one `mentions` edge with origin `name_mention` from the first matching unit or its page. It SHALL use the longest exact title or alias and match one-word names in their NFC-normalised case. An ambiguous longest match SHALL yield no edge, and no shorter match SHALL replace it. It SHALL exclude the page's own Entity and any Entity it already links. Page text SHALL remain unchanged.

#### Scenario: A plain-text name becomes a labelled connection

- **WHEN** a note's body names `Harbour Supply Co`, the exact title of an active Entity, without a link
- **THEN** after the note derives, the graph holds one `mentions` edge from the note to that Entity with origin `name_mention`
- **AND** the note's bytes are unchanged

#### Scenario: An ambiguous or linked name derives no connection

- **WHEN** a note names `Marin`, which two active Entities list as an alias, and names `Kestrel`, an active Entity, in prose while it links `Kestrel` elsewhere in its body
- **THEN** the graph holds no `name_mention` edge for either name

### Requirement: A page that holds media-extracted text derives no mention

A page whose frontmatter `media_type` is a kind that a model reads (image, audio or video) holds text that a model extracted from the media. It SHALL derive no name mention. The graph rows, the lexical candidate terms and a name walk's check SHALL all read the page's text through the one function that decides this, in file mode and in store mode.

#### Scenario: A screenshot's text names an Entity and derives nothing

- **WHEN** the extracted text of an image companion page holds the exact title of an active Entity, and an authored note holds the same words
- **THEN** the graph holds a `name_mention` edge from the note to the Entity
- **AND** the graph holds no `name_mention` edge from the companion page
- **AND** a name walk for that title offers the companion page no candidate key

### Requirement: An Entity type decides whether its names derive mentions

The entity-types registry SHALL give each type the closed attribute `name_mentions`, either `derive` or `skip`, `derive` by default. The core pack SHALL set `skip` for `concept`. The names of an Entity whose type is `skip` SHALL derive no mention. A vault SHALL set the value of any active type in its entity-types overlay; the overlay value replaces the pack's. Code SHALL branch on the attribute value, never on a type key.

#### Scenario: A concept titled with an ordinary word derives nothing until the overlay says so

- **WHEN** a Concept Entity is titled `Surface`, and a note holds the word `Surface` in ordinary text
- **THEN** the graph holds no `name_mention` edge from the note to that Entity, while it holds one to a Library Entity that the note also names
- **AND** after the overlay sets `concept` to `derive`, the graph holds the edge to the Concept Entity as well

### Requirement: The connection follows the Entity's names

When an Entity is created, renamed, retired or removed, or its aliases change, the graph SHALL re-derive affected pages. It SHALL use existing name dependencies and lexical candidates for matches whose eligibility changed.
One derivation batch SHALL re-derive at most 20 such pages. It SHALL keep the rest as durable pending work, keep serving reads meanwhile, and report that work as pending until it runs.

#### Scenario: A new Entity connects to the notes that already named it

- **WHEN** two notes name `Oriel Tannery` in prose, and later an Entity titled `Oriel Tannery` is created
- **THEN** once derivation has run (in store mode, once the drain has run the Entity's walk), both notes hold a `name_mention` edge to the new Entity

#### Scenario: A name that becomes ambiguous loses its connection

- **WHEN** a note holds a `name_mention` edge for `Marin`, and a second Entity gains the alias `Marin`
- **THEN** once derivation has run, the note holds no `name_mention` edge for `Marin`

#### Scenario: A large backlog is queued, not dropped

- **WHEN** a new Entity's title appears in more pages than one derivation batch re-derives
- **THEN** the batch re-derives the bound and keeps the rest as pending work that survives a restart
- **AND** reads keep serving, and status reports the pending work until it runs

### Requirement: An Entity's inbound read reports mentions that are still pending

While name work runs for one of an Entity's current names, or for a name that its own change started, the Entity's inbound read SHALL report `pending` and serve the mentions that exist.
In store mode, once that work has failed on a page, the read SHALL report `incomplete` instead, until a step gets past that page. Each state SHALL carry an outcome that says so.
A restricted reader SHALL hear either state only for work that an Entity it may see started or restarted.

#### Scenario: The mention list says it is still being built

- **WHEN** a new Entity's title appears in more pages than one derivation batch re-derives, and an agent reads the Entity's inbound links
- **THEN** the derived mentions report the state `pending` and list the mentions that exist
- **AND** once the pending work has run, the same read reports the state `available`

#### Scenario: A walk that keeps failing says the list may be incomplete

- **WHEN** in store mode the name work for an Entity's title fails on a page and waits for its retry, and an agent reads the Entity's inbound links
- **THEN** the derived mentions report the state `incomplete`, say that some pages could not be checked yet, and list the mentions that exist

### Requirement: The connection derives with its page's other graph rows

In store mode the `name_mention` edges of a page SHALL derive in the same derivation drain batch as the page's other graph rows, from the intent that the page's write commits.
File mode and store mode SHALL derive equal `name_mention` rows for the same bytes and the same Entity names.

#### Scenario: Both modes agree

- **WHEN** pages and Entities are written in store mode, and a file-mode graph is rebuilt from the same bytes
- **THEN** the two graphs hold the same `name_mention` edges, including after an Entity title change

### Requirement: Readers label a derived mention and never count it as a link

Edge reads, inbound links, recall connections and graph context SHALL carry each derived edge's origin.
Find ranking, find's graph hits and referent corroboration SHALL read no edge whose origin is in `DERIVED_ORIGINS`.
The census SHALL count `name_mention` edges on their own, outside the authored and plain-link shares.
The `orphan_entity` audit SHALL count only body and frontmatter wikilinks as inbound links, and SHALL report Entities that are only mentioned as their own count.

#### Scenario: Inbound links show where a connection came from

- **WHEN** an agent reads the inbound links of an Entity that one note links and another note only names
- **THEN** both notes are listed, and the second carries origin `name_mention`

#### Scenario: A mention gives find no hit and a referent no corroboration

- **WHEN** a note that matches a query names an Entity in prose, and the Entity's own page matches nothing in the query
- **THEN** find returns no hit for the Entity
- **AND** a referential question that the note answers reads no corroboration for the Entity from the mention

### Requirement: Deriving mentions stays cheap

The derivation SHALL read the Entity names as one input built once per pass or commit, with no model call. Deriving a page SHALL read no other page; a name walk step SHALL read only the candidate pages it checks, within its bound.
A recall connections read SHALL fetch at most a bound of admitted derived edges per seed and direction: the first in neighbour order that the reader may see. A task lead whose derived edges pass that bound SHALL say that its omitted count is a floor.

#### Scenario: A page derives from its own bytes and the name index

- **WHEN** a page's graph rows derive
- **THEN** the derivation reads that page and the shared Entity name index, and no other page

#### Scenario: An Entity named in many pages costs its connections read a bounded share

- **WHEN** an Entity that thousands of pages name is a seed of a recall connections read
- **THEN** the read fetches no more of its derived edges than the bound, and serves from those
- **AND** a task lead that went past the bound carries `links_truncated: true` beside its omitted count

#### Scenario: Withheld mentions leave a restricted reader's share unchanged

- **WHEN** pages that a restricted reader may not see name an Entity, and they come first in neighbour order
- **THEN** the reader's connections read serves the same mentions of the Entity as before those pages existed, while the read finishes within its budget

### Requirement: A derived mention discloses no more than a shared name

A restricted reader SHALL see a `name_mention` edge only when edge admission admits both ends.
A wikilink SHALL count as linking every page it can resolve to for some reader, so a withheld page that shares the Entity's name changes no stored row.
A restricted reader MAY infer that another Entity shares the name from a page that names a visible Entity without an edge, and a lower bound on withheld mentions from a connections read cut short by its budget. It SHALL learn nothing more.

#### Scenario: A withheld homonym changes no stored row

- **WHEN** a note links `[[Flint Registry]]` and names it, and a withheld page has the file name `Flint Registry`
- **THEN** the graph holds no `name_mention` edge from the note to the Entity
- **AND** a restricted reader sees the same edges as before the withheld page existed

#### Scenario: A withheld Entity stays withheld

- **WHEN** a restricted reader reads the inbound links of a note that names an Entity the reader may not see
- **THEN** the reader sees no edge to that Entity

### Requirement: Withheld mentions cost a restricted reader a bounded seek

A recall connections read SHALL seek an Entity's derived edges until it has enough or its read budget runs out, and a read that stops SHALL serve the mentions it admitted. A task-links read for an unrestricted caller that stops SHALL mark the seed truncated. A restricted read that stops SHALL carry no mark, because a mark would disclose how many withheld mentions exist, so it MAY serve fewer mentions than the reader may see.

#### Scenario: A task-links read that runs out of budget reads as truncated

- **WHEN** an unrestricted caller's task-links read runs out of its read budget while it seeks an Entity's derived edges
- **THEN** the read serves the mentions it admitted
- **AND** a task lead for the Entity carries `links_truncated: true` beside its omitted count

#### Scenario: A restricted read that runs out of budget carries no mark

- **WHEN** a restricted reader's connections read runs out of its read budget while it seeks past withheld mentions
- **THEN** the read serves the mentions it admitted, with no mark that more exist
