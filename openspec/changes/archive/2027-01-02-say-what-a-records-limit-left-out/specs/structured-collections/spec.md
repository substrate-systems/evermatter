## ADDED Requirements

### Requirement: A cut list of drifted item pages continues to its end

A cut list of drifted item pages SHALL say in `omitted` how many it left out and SHALL carry in `next` the inspect call that lists the next ones, from a place in the order of the findings. A continuation of another form SHALL be refused.

#### Scenario: Every drifted page is reached

- **WHEN** more pages drifted than one inspection lists and the caller sends each `next` call
- **THEN** the lists together hold each drifted page once, and the last one carries neither `omitted` nor `next`

#### Scenario: A page repaired on the way hides no other page

- **WHEN** a listed page is repaired before the caller sends the `next` call
- **THEN** the next list still starts with the first page that was not listed

### Requirement: A file collection at its bound names the way to more rows

A collection that keeps one file for each row SHALL be refused past the bound on its files with a message that holds that number and the steps by which the vault's owner moves the collection into the collection store. That move SHALL read a collection past the file bound, up to the raw bound of the same folder walk, and a folder past the raw bound SHALL be refused with that number.

#### Scenario: A collection past the file bound moves into the store

- **WHEN** the owner moves a collection whose folder holds more files than the file mode reads and no more than the raw bound
- **THEN** every row is in the store and the collection takes new rows

## MODIFIED Requirements

### Requirement: Link projection decides from the reader's visible pages

Record and planning link projection SHALL decide each bare title link and each memory reference over the pages that the reader may see. The projector SHALL remove every page that the reader may not see before it tests an index entry for emptiness, uniqueness or ambiguity. A stem, a title, a vault-root name or a memory id that matches a withheld page SHALL give the same result as a vault without that page.

The projector SHALL resolve these values from the last published corpus generation when one can be borrowed, and SHALL NOT build, refresh or wait for a corpus generation on the request thread. Without one, it SHALL run the bounded walk unless a generation is coming. The cap of that walk bounds its cost and SHALL NOT decide disclosure: a vault over the cap with a published corpus SHALL keep the links that the reader may see.

A memory reference whose owner an unpublished outside edit may have changed SHALL be resolved only from owners that still hold the id on a live re-read.

#### Scenario: A withheld page does not change a link

- **WHEN** a withheld page shares a stem, a title, a vault-root file name or a memory id with a page the reader may see
- **THEN** the link to the visible page resolves exactly as in a vault without the withheld page
- **AND** the result does not reveal that the withheld page exists

#### Scenario: Two visible pages keep a memory id ambiguous

- **WHEN** two pages that the reader may see hold the same memory id
- **THEN** the projector withholds the memory reference

#### Scenario: Links resolve from the published corpus with per-request visibility

- **WHEN** a published corpus generation exists and a query carries a bare title or a memory reference
- **THEN** the projector resolves the value from that generation without walking the vault
- **AND** it applies the visibility of that request, so two readers of one generation can receive different results

#### Scenario: A vault over the walk cap keeps its links

- **WHEN** a vault holds more Markdown files than the walk cap and a corpus generation is published
- **THEN** bare titles and memory references to pages the reader may see resolve
- **AND** no vault walk runs

#### Scenario: Without a published generation the bounded walk runs

- **WHEN** no corpus generation can be borrowed and none is coming, as with the corpus cache off, background warms off, or vault change events that are not live
- **THEN** the projector runs the bounded synchronous walk with its existing caps
- **AND** a vault over the cap withholds the bare titles and memory references that the walk could not index
- **AND** a query names each returned link field that lost a value in `unresolved_links`, and refuses a selection on such a field instead of answering without those values
- **AND** a link field whose values all name a page by path loses no value, so a selection on it answers

#### Scenario: A walk over the cap asks for the published index

- **WHEN** a flat query's walk stops at its cap in a process that can publish a corpus generation, and the query selects on a link field that lost a value
- **THEN** the process starts one background build of that generation or joins the one that runs, whoever the caller is
- **AND** the query is refused with the retryable code `LINK_INDEX_WARMING`, and the same query answers once the generation is published

#### Scenario: No process publishes the index

- **WHEN** the walk stops at its cap and no generation can be published, as in a one-shot process or with background warms off
- **THEN** a selection on a link field that lost a value is refused with the code `LINK_INDEX_INCOMPLETE`, which says how many pages one walk reads and what to do instead

#### Scenario: A stale memory reference is withheld

- **WHEN** the watcher has seen an outside edit that moved a memory id off a visible page and has not published it
- **THEN** the projector withholds the reference to that id
- **AND** after publication, the id resolves to the page that now holds it
- **AND** the projector does not scan the vault to recover
