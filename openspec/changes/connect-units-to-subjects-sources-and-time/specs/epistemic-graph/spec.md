## ADDED Requirements

### Requirement: A unit records the subjects it concerns

The graph SHALL identify page links in unit text, including unresolved names, and prose mentions of Entity names or aliases for each unit. Page-level mention exclusions SHALL NOT apply. The read SHALL include authored unit-to-page relations from Markdown and the store under the selected registry. It SHALL exclude embeds, links between units and relations with the `sources` behaviour. Each subject SHALL carry its origin.

#### Scenario: A link to a page that does not exist is kept by name

- **WHEN** a note about a shed rebuild holds a compact unit that links `[[Pell Ardent]]` and `[[Quill Harbour Trading]]`, and neither page exists
- **THEN** the graph holds two `wikilink` subject rows for that unit, each keyed by its name and holding no page
- **AND** the note's page-level `links_to` edges are unchanged

#### Scenario: A second unit that names an Entity gets its own row

- **WHEN** two units on one note name the Entity `Quill Harbour Trading` in prose, without a link
- **THEN** the graph holds one `name_mention` subject row for each unit
- **AND** the graph holds one `mentions` edge from the note to the Entity

#### Scenario: The page-level exclusions do not apply to a unit

- **WHEN** a note links `[[Quill Harbour Trading]]` in its body, and one of its units names that Entity in prose
- **AND** a unit on the Entity's own page names the Entity in prose
- **THEN** each of those units holds a `name_mention` subject row
- **AND** the page-level `mentions` edges are the same as before this requirement

#### Scenario: A citation is a source, not a subject

- **WHEN** a rich unit authors `derived_from` to a saved Source and `refines` to a page
- **THEN** the unit has a `relation:refines` subject for the page
- **AND** the unit holds no subject row for the Source

#### Scenario: A plain name that no Entity carries yields no row

- **WHEN** a unit names Pell Ardent in prose, without a link, and no Entity carries that title or alias
- **THEN** the unit holds no subject row for that name

#### Scenario: An embed and a link between units are no subjects

- **WHEN** a unit embeds `![[Floor plan]]` and links another unit by its reference
- **THEN** the unit holds no subject row for the embed or for the link between units
- **AND** the link between units stays among the unit links

### Requirement: Subject rows follow their page's graph rows

Text subject rows SHALL derive with the page's other graph rows, in both modes, from the same bytes and Entity names. An edit or a delete SHALL replace or remove them with those rows. A subject row SHALL carry no currency. The `links_to` and `mentions` edges of the page SHALL keep their meaning. A reader MAY count a `wikilink` or `relation:<kind>` subject as an authored link at unit grain. A reader SHALL label a `name_mention` subject as derived and never count it as a link.

#### Scenario: Both modes agree

- **WHEN** pages are written in store mode and a file-mode graph is rebuilt from the same bytes
- **THEN** the two graphs hold the same text subject rows

#### Scenario: A stored relation changes without a body edit

- **WHEN** a stored unit gains an authored relation to a page without a Markdown edit
- **THEN** the subject read includes the unit with a stored origin and no authored line
- **AND** retiring the relationship removes that origin

#### Scenario: An edit removes a subject that the text no longer holds

- **WHEN** an agent edits a unit so that it no longer links `[[Pell Ardent]]`, and the page derives again
- **THEN** the unit holds no subject row for `Pell Ardent`
- **AND** deleting the page removes every subject row that its units held

#### Scenario: Only an authored subject counts as a link

- **WHEN** a unit links `[[Pell Ardent]]` and names `Quill Harbour Trading` in prose
- **THEN** a reader that counts links counts the `wikilink` subject
- **AND** that reader labels the `name_mention` subject as derived and does not count it

#### Scenario: A change of status leaves the subject rows alone

- **WHEN** a page changes its status from live to archived
- **THEN** the subject rows of its units hold the same values as before

### Requirement: A subject lists the units that concern it

The graph SHALL list the units that concern a subject, from any note, as one entry for each unit. A page subject SHALL match by its path, title, file name stem and aliases. A plain name SHALL match as written. Each name SHALL match under both the link key and the mention key. A name that several pages carry SHALL match only rows resolved to the page asked for. A read of more than 32 keys SHALL use the first 32 and report `incomplete` with the reason.

#### Scenario: A page created later finds a link written before it

- **WHEN** a compact unit links `[[Quill Harbour Trading]]` while no such page exists, and an Entity with that title is created later
- **THEN** the subject read for the new page returns the unit with origin `wikilink`
- **AND** no row was rewritten

#### Scenario: An added alias finds a unit written with the alias

- **WHEN** a unit links `[[Pell]]` while no page carries that name, and the Entity `Pell Ardent` gains the alias `Pell`
- **THEN** the subject read for `Pell Ardent` returns the unit
- **AND** no row was rewritten

#### Scenario: A unit that links and names a subject is one entry

- **WHEN** one unit links `[[Pell Ardent]]` in one sentence and names Pell Ardent in prose in another
- **THEN** the subject read for that page returns one entry for the unit
- **AND** the entry lists the origins `wikilink` and `name_mention`

#### Scenario: A page's own units are entries like any other

- **WHEN** a unit on the Entity `Quill Harbour Trading` names that Entity in prose
- **THEN** the subject read for the Entity returns that unit

#### Scenario: An ambiguous name matches no single page

- **WHEN** two pages carry the alias `Marin` and a unit links `[[Marin]]`
- **THEN** the subject read for neither page returns that unit
- **AND** the read by the plain name `Marin` returns it as unresolved

#### Scenario: A key set above the bound is cut and says so

- **WHEN** a page's title, file name stem and aliases give 33 keys
- **THEN** the read uses the first 32 keys and reports `incomplete` with the reason

### Requirement: A subject read returns each unit's currency from the working set

The read SHALL use the working set's annotated lifecycle, history, review date and resolved successor pairs for the page before filtering. It SHALL include stored supersessions. Missing currency on some pages SHALL leave those entries without currency and mark the result `incomplete`. When currency fails on every matching page, the read SHALL report `unavailable`. Missing history SHALL NOT default to false.

#### Scenario: A unit on a planned page is pending, not live

- **WHEN** a unit on a planned page concerns a subject
- **THEN** its entry reads `lifecycle` `pending` with `history` false
- **AND** the entry never reads `live`

#### Scenario: A superseded unit names its successor

- **WHEN** unit B on a page supersedes unit A on the same page, and both concern a subject
- **THEN** the entry of A reads `lifecycle` `superseded` with `history` true and `superseded_by` holding B's reference
- **AND** each currency field equals what the working set reports for A

#### Scenario: A qualified replacement drops the subject

- **WHEN** a successor names the predecessor by its page title and anchor but no longer mentions the subject
- **THEN** the first page of one match still marks that predecessor as superseded and gives the successor reference

#### Scenario: A successor saved by the store is named by its own reference

- **WHEN** in store mode a successor that the store saved supersedes a unit
- **THEN** the entry of that unit holds `superseded_by` with the successor unit's own reference

#### Scenario: A passed expiry reads as history

- **WHEN** a unit carries `until: 2027-03-01` and the read runs on 2027-02-01
- **THEN** its entry reads `history` false
- **AND** the same read on 2027-03-02 reads `history` true

#### Scenario: A page whose currency cannot be read is incomplete

- **WHEN** the working set cannot read the currency of one page that holds entries
- **THEN** the entries of that page carry no currency and the read reports `incomplete` with the reason
- **AND** the entries of the other pages carry their currency

#### Scenario: Unavailable means no page could be read

- **WHEN** the working set cannot read the currency of any page that holds entries
- **THEN** the read reports `unavailable`
- **AND** no entry reads `history` false by default

### Requirement: A subject read pages in index order and withholds without a trace

The reader SHALL merge all keys in note and unit order. Each seek SHALL return at most `limit` distinct unit keys. The reader MAY repeat seeks within the read budget. It SHALL apply egress before paging and advance only over a complete prefix. Withheld units SHALL leave no count, gap or cursor trace. The reader SHALL flag pending, incomplete and unavailable results. Budget exhaustion SHALL report `incomplete`.

#### Scenario: Order says nothing about currency

- **WHEN** a superseded unit and a live unit concern one subject, and the superseded unit's note path sorts first
- **THEN** the superseded unit's entry comes first
- **AND** each entry carries its own `lifecycle` and `history`

#### Scenario: The reader bounds each index seek

- **WHEN** a subject has three keys and the read asks for a page of 20
- **THEN** each seek returns at most 20 distinct unit keys
- **AND** the cursor names the note and unit of the last entry returned

#### Scenario: A unit does not repeat across aliases

- **WHEN** a caller pages one entry at a time through two notes whose units concern the same page
- **AND** the first note links its alias and names the page in prose
- **THEN** the first entry lists both origins and the second page returns the other note's unit

#### Scenario: A withheld unit leaves no trace

- **WHEN** a restricted caller reads a subject that a unit on a withheld note concerns
- **THEN** the reader returns the same unavailable unit listing as it would without the withheld note
- **AND** no count or gap shows that a unit is missing

#### Scenario: A successor that the caller may not see has no reference

- **WHEN** a visible unit has an admitted supersession but the successor reference is withheld
- **THEN** the entry reads `superseded` with no successor reference

#### Scenario: A bounded read stops at an established prefix

- **WHEN** the read budget runs out before all matching streams have advanced
- **THEN** the read returns only the complete visible prefix and reports `incomplete`

#### Scenario: A rebuild reads as pending

- **WHEN** the graph rows are still rebuilding after an upgrade
- **THEN** the read reports `pending` and includes a remaining count only if proven and fully visible
- **AND** no missing or unverified table passes as a complete empty result
