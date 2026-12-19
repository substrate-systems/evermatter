## ADDED Requirements

### Requirement: A capture note claims the path its Markdown original left

A move of a captured Markdown original SHALL keep the original's bytes. The note's lineage entry for that move SHALL name the path the original left as `original_path`, and the note SHALL claim that path as a prior path. The original's current path, which the note's binding names, SHALL claim nothing. A restricted undo's entry for the path it vacates SHALL also name the original's vacated path. A metered move of the original SHALL charge the pages that link to a claimed path to the upload floor.

#### Scenario: A kept link to a moved Markdown original resolves to its capture

- **WHEN** a move of a captured Markdown original keeps the links that name the original's old path
- **THEN** the original keeps its bytes and the note's new lineage entry names the original's old path as `original_path`
- **AND** a link to that old path resolves to the note at its new path
- **AND** a later move of the original reserves upload-floor room for the pages that link to that old path
- **AND** a move of the original back to that old path makes the link resolve to the original again
- **AND** an undo of the move removes the entry and its claim

#### Scenario: A restricted undo of a capture move keeps the original's vacated path

- **WHEN** a restricted caller undoes the move of a captured Markdown original while a page links the original's moved path
- **THEN** the note's new entry names the note's vacated path and, as `original_path`, the original's vacated path
- **AND** the link resolves to the note

### Requirement: A moved Markdown original's destination is checked as a page's

A move of a captured Markdown original SHALL check the original's destination as it checks the note's: a taken path, a reserved path and a path that another live page claims as a prior path each refuse the move. A path that the note or the original itself claims SHALL count as the move's own.

#### Scenario: A moved Markdown original refuses a path another page claims

- **WHEN** another page moved from a path and the links to that path were kept
- **AND** a move of a captured Markdown original names that path as the original's destination
- **THEN** the move refuses with `DEST_EXISTS`, and the original keeps its path and bytes

### Requirement: A moved page appends one lineage entry

Each move of a Markdown page that has a frontmatter block SHALL append one entry naming the old path to the page's `moved_from` list, oldest first, in the same commit as the move. A page without a frontmatter block SHALL move without lineage, and so SHALL a captured Markdown original, whose note records the move. Prior paths SHALL come only from the entries' paths, their `original_path` values and the relayout record.

#### Scenario: A note moves twice

- **WHEN** a note moves from path A to path B and then to path C
- **THEN** the note at C lists A and then B in `moved_from`
- **AND** links to A and to B resolve to the note at C

### Requirement: A legacy reclassification lineage reads before later moves

A reclassification entry SHALL also carry the prior classification keys. A legacy `reclassified_from` value SHALL read as lineage entries older than every `moved_from` entry, and no writer SHALL rewrite it to rename the key.

#### Scenario: A reclassified Source moves again

- **WHEN** a Source that records a legacy `reclassified_from` entry moves
- **THEN** its `reclassified_from` value keeps its bytes and the new entry goes
  to `moved_from`

### Requirement: An undoable move's entry names its operation and not its repoints

The entry of an undoable move, such as a reclassification, SHALL name the move's operation id, whether or not the move repointed a page, and SHALL name no pointer-write record. Owner-only state SHALL map the operation id to the pointer-write record of each page the move repointed, and the undo SHALL find the records through that map. A reader of the page therefore learns nothing about how many pages the move repointed. Prior paths SHALL never come from that map.

#### Scenario: A lineage entry does not count repoints

- **WHEN** a reclassification repoints two `Evidence/` pages that link the
  Source by path
- **THEN** the Source's new lineage entry holds the same keys as the entry of a
  reclassification that repointed none, and its operation id is the only value
  that differs
- **AND** a revert finds both records through the operation id and restores
  each page's exact bytes

### Requirement: An undo removes the entry of its forward move

An undo SHALL remove the lineage entry that its forward move appended. A reclassification revert and a curation compensation are undos. An undo whose caller is not restricted SHALL append no entry, and it SHALL restore every page that its forward move repointed to that page's exact before bytes. A plain move back to an old path is a move and appends an entry.

#### Scenario: A revert removes its own entry

- **WHEN** the owner reverts a reclassification
- **THEN** the Source no longer lists the path it returned from, and no entry
  names the path it left

### Requirement: A restricted undo records the path it vacates

An undo whose caller is restricted SHALL also append an entry naming the path that it vacates, whatever pages link that path. It SHALL restore from their records only the pages that the caller may see and write. Its answer and the moved page's bytes then do not depend on any page withheld from the caller. A withheld page that still links the vacated path resolves through the lineage, and its pointer-write record stays valid.

#### Scenario: A restricted revert leaves a withheld referrer resolving

- **WHEN** the owner's reclassification repointed an `Evidence/` page that is
  withheld from a restricted caller, and that caller reverts the
  reclassification
- **THEN** the Source returns to its earlier path and its lineage names the path
  it vacated
- **AND** the withheld page keeps the link that its pointer-write record holds,
  and that link resolves to the Source
- **AND** the caller's answer and the Source's bytes are the same as in a vault
  without the withheld page

### Requirement: Only a move, its undo and a reclassification write lineage

Only a move, its undo and a reclassification SHALL write `moved_from` or `reclassified_from`. Every other writer SHALL refuse a caller-supplied change to either key with `LINEAGE_PROTECTED`, as it refuses one to `updated`. This covers creates, frontmatter patches, full rewrites, supersede successors and a curation `create-note` step. A forged entry would otherwise claim another page's old path and take its links.

#### Scenario: A writer supplies a lineage entry

- **WHEN** a restricted caller creates a note whose `moved_from` names a page
  withheld from it
- **THEN** the create refuses with `LINEAGE_PROTECTED`
- **AND** links to the withheld page's old path still resolve to that page

### Requirement: A move appends its entry after the list's earlier bytes

A move SHALL append its entry after every earlier byte of the `moved_from` list, so the list's entries, comments and blank lines keep their bytes. When the moved page is in `Sources/` or `Evidence/`, the move SHALL prove that its lineage entry is the only change it makes beyond the caller's declared change, and SHALL record that pointer write under the move's operation.

#### Scenario: A moved Source keeps its list's comments

- **WHEN** a Source whose `moved_from` list is followed by a comment and a
  blank line moves, and a curation plan then corrects its `project`
- **THEN** the comment and the blank line keep their bytes after each write
- **AND** the move's pointer-write record holds only the appended entry

## REMOVED Requirements

### Requirement: A moved page records its prior paths
**Reason**: Its text exceeded the requirement length limit, and a captured Markdown original now moves without lineage while its note records the move.
**Migration**: Replaced, with its wording and scenarios kept, by "A moved page appends one lineage entry", "A legacy reclassification lineage reads before later moves", "An undoable move's entry names its operation and not its repoints", "An undo removes the entry of its forward move", "A restricted undo records the path it vacates", "Only a move, its undo and a reclassification write lineage" and "A move appends its entry after the list's earlier bytes".
