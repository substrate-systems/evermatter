# structured-collections

## ADDED Requirements

### Requirement: Link values are canonicalised on write

A create, append, update, bulk upsert or import that stores a `link` value SHALL resolve it with the writer's visibility, through the projection that reads use. A value naming exactly one visible page SHALL be stored as that page's `exomem://memory/<uuid>`. A canonical memory, record or plan ref SHALL be kept as given, and so SHALL a link field that is part of the natural key. The write reply SHALL report each changed value as supplied and as stored; the row SHALL keep only the stored value.

#### Scenario: A title becomes a stable ref

- **WHEN** an agent appends a row whose `page` link names a visible page by its title
- **THEN** the row stores that page's memory ref, and the row still resolves after the page is renamed

### Requirement: An unresolved link value commits with a warning

A link value that names no visible page, or more than one, SHALL be stored unchanged, and the write SHALL commit with a warning naming the field, the value and at most three visible candidates. A withheld page SHALL produce the same result as a missing one. A value that names a heading or a block of a page SHALL also be stored unchanged with a warning, because a page ref names the whole page.

#### Scenario: An ambiguous title is kept and warned

- **WHEN** a link value matches two visible pages
- **THEN** the row commits with the value unchanged and a warning listing both candidates

#### Scenario: A link to a heading keeps its anchor

- **WHEN** an agent appends a row whose `page` link names a heading of a visible page
- **THEN** the row stores the value as written, the write warns, and the citation index holds no entry for it

### Requirement: A read resolves a bare link value as a wikilink

A Records or Planning read SHALL resolve a link value that is neither a ref, a path nor a wikilink, and that holds none of the marks `[`, `]`, `/`, `\` and `|`, as the wikilink `[[value]]`, under the visibility a write uses. A title saved before its page existed, or while two visible pages shared it, SHALL then link once exactly one page the reader may see matches it.

#### Scenario: A title saved before its page exists links once the page exists

- **WHEN** the owner saves a row whose `page` link is a title that names no page, and a page with that title is written later
- **THEN** a read returns the saved title as a working link

#### Scenario: A title with wikilink syntax stays text

- **WHEN** a row's `page` link is a bare title that holds `[`, `]`, `\` or `|`, and a page with that title is written later
- **THEN** a read does not read the title as a wikilink, so it stays text
- **AND** a value that holds `/` is read as a path instead, which links once its page exists

#### Scenario: An ambiguous title links once one twin is removed

- **WHEN** a row's `page` link is a title that two visible pages share, and one of them is deleted
- **THEN** a read returns the saved title as a working link

### Requirement: An unrestricted reader sees a link value that names no page

A Records or Planning read SHALL return a top-level link value that names no page the reader can open as saved when `egress.caller_restricted` is false for that reader. An `_access.yaml` exclusion SHALL NOT make the owner restricted. A filter on that field SHALL match the saved text, and a saved view whose top-level link filter value names no page SHALL be admitted. A value left out for want of the link index SHALL stay left out. The read SHALL decide the reader once.

#### Scenario: A flat-grammar query checks the row refs of a page together

- **WHEN** a flat-grammar Records or Planning query on a store returns links that hold row refs
- **THEN** each reader gets back the ref of each row that it may read, and the query looks up the rows of each collection those refs name in one batch, however many refs the page holds
- **AND** a ref to a row that the reader may not read, or that does not exist, reads like a value that names no page: an unrestricted reader gets it back as saved text, listed in `links_without_page`, and a restricted reader gets no value for it

#### Scenario: The owner reads a saved value that names no page

- **WHEN** the owner reads a row whose `page` link names a page that does not exist
- **THEN** the row returns the value as saved

### Requirement: The reply lists the saved link values it shows as text

`links_without_page` SHALL name each string that a reply returns anywhere and that equals a saved link value the read showed as text: at most the first 20, sorted, their true `count`, and a note that an agent can repeat. The note SHALL say that these values did not resolve to a page or row in this read, that a title or path links once exactly one page the reader can open matches it, and that a ref to a deleted page stays text.

#### Scenario: The owner is told which values are text

- **WHEN** the owner reads a row whose `page` link names a page that does not exist
- **THEN** `links_without_page` lists that value with a count of 1, and a reply whose link values all name pages carries no `links_without_page`

#### Scenario: An aggregate returns a saved text

- **WHEN** the owner groups by, takes the distinct values of, or aggregates a link field that holds a value naming no page
- **THEN** `links_without_page` lists that value

#### Scenario: A full page leaves room for the list

- **WHEN** the owner's flat-grammar query returns a page that fills the response bound and lists saved link values
- **THEN** the page ends sooner, so the page and `links_without_page` together stay within the bound

#### Scenario: A long saved text is listed cut

- **WHEN** a reply returns a saved link text longer than 120 characters
- **THEN** `links_without_page` lists its first 120 characters followed by "…", the listed values together take at most 2 KiB, and `count` counts every value

#### Scenario: An equal string in another field is listed

- **WHEN** a read shows a saved link value as text in a row it scanned, and the reply returns an equal string in another field or row
- **THEN** `links_without_page` lists that string, even though the returned copy is not a link value

### Requirement: A restricted reader sees no link value that names no page

A reader for whom `egress.caller_restricted` is true, including the owner on a connection that the connector boundary limits, SHALL get no link value that names no page it can open. A child-table link column SHALL show no such value to any reader. A page withheld from a reader SHALL read exactly like a missing one.

#### Scenario: A restricted reader cannot tell a withheld page from a missing one

- **WHEN** a restricted reader reads one row that links a page withheld from that reader and one that links a missing page
- **THEN** both rows leave out the field alike, and the reply carries no `links_without_page`

#### Scenario: A plan's hierarchy node reads as its row does

- **WHEN** a restricted reader expands a Planning query's hierarchy, and a plan above the selected row links a page withheld from that reader
- **THEN** that plan's node leaves out the link exactly as the plan's row does, and the reply carries no ref of the withheld page

### Requirement: Collection creation suggests extending an overlapping collection

Records and Planning collection creation SHALL compare the new manifest with the admitted collections of the same profile, by field-name overlap and by title and description similarity. It SHALL return `similar_collections`: at most three collections passing both configured thresholds, each with the existing reshape route and `merge_into` as its step.

#### Scenario: A near copy is pointed at the original

- **WHEN** an agent creates a collection whose fields and title match an existing visible collection
- **THEN** the create commits, and its reply names the existing collection with a merge route

### Requirement: The overlap check never refuses and never reveals

The overlap comparison SHALL NOT refuse a create. Collections that the creator may not read SHALL NOT be compared or named.

#### Scenario: A hidden overlapping collection stays hidden

- **WHEN** the only overlapping collection is one that the creator may not read
- **THEN** the create commits, and its reply carries no `similar_collections` entry

### Requirement: A field retype to link is lossless

A restructure step that retypes a field to `link` SHALL canonicalise every stored value as a link write does. It SHALL refuse, naming the unresolved values, unless every value resolves to exactly one visible target. Its inverse SHALL restore the prior stored values. It SHALL keep the restructure bounds.

#### Scenario: One unresolved value refuses the retype

- **WHEN** an owner retypes a ten-row `page` field to `link` and one value names no page
- **THEN** the step refuses, names that value and changes no row

#### Scenario: Undo restores the titles

- **WHEN** an owner undoes a committed retype to `link`
- **THEN** each row holds the title it held before the retype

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
- **THEN** the projector withholds the memory reference from a restricted reader
- **AND** a reader that nothing could be withheld from reads it as saved text, listed in `links_without_page`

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
- **THEN** the projector withholds the reference to that id from a restricted reader, and a reader that nothing could be withheld from reads it as saved text
- **AND** after publication, the id resolves to the page that now holds it
- **AND** the projector does not scan the vault to recover
