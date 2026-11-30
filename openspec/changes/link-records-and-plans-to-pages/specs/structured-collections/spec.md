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

A Records or Planning read SHALL resolve a link value that is neither a ref, a path nor a wikilink as the wikilink `[[value]]`, as a write resolves it, under the same visibility. A title saved before its page existed, or while two visible pages shared it, SHALL then link once exactly one page the reader may see matches it.

#### Scenario: A title saved before its page exists links once the page exists

- **WHEN** the owner saves a row whose `page` link is a title that names no page, and a page with that title is written later
- **THEN** a read returns the saved title as a working link

#### Scenario: An ambiguous title links once one twin is removed

- **WHEN** a row's `page` link is a title that two visible pages share, and one of them is deleted
- **THEN** a read returns the saved title as a working link

### Requirement: An unrestricted reader sees a link value that names no page

A Records or Planning read SHALL return a top-level link value that names no page the reader can open as saved when `egress.caller_restricted` is false for that reader. An `_access.yaml` exclusion SHALL NOT make the owner restricted. A filter on that field SHALL match the saved text, and a saved view whose link filter value names no page SHALL be admitted. A value left out for want of the link index SHALL stay left out. The read SHALL decide the reader once.

#### Scenario: The owner reads a saved value that names no page

- **WHEN** the owner reads a row whose `page` link names a page that does not exist
- **THEN** the row returns the value as saved

### Requirement: The reply names the link fields it shows as text

A read that returns such a value SHALL name each returned field that holds one in `links_without_page`, with a note that an agent can repeat. The note SHALL say that a title or a path links once exactly one page the reader can open matches it, and that a ref to a deleted page stays text. A related row's fields SHALL count in the reply that returns it.

#### Scenario: The owner is told which fields hold text

- **WHEN** the owner reads a row whose `page` link names a page that does not exist
- **THEN** `links_without_page` names `page`, and a reply whose link values all name pages carries no `links_without_page`

### Requirement: A restricted reader sees no link value that names no page

A reader for whom `egress.caller_restricted` is true, including the owner on a connection that the connector boundary limits, SHALL get no link value that names no page it can open. A child-table link column SHALL show no such value to any reader. A page withheld from a reader SHALL read exactly like a missing one.

#### Scenario: A restricted reader cannot tell a withheld page from a missing one

- **WHEN** a restricted reader reads one row that links a page withheld from that reader and one that links a missing page
- **THEN** both rows leave out the field alike, and the reply carries no `links_without_page`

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
