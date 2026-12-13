## ADDED Requirements

### Requirement: A store-mode corpus read lists an owned folder only when its cached listing is stale

A corpus read is a read through `corpus_paths` or `corpus_sources`, or one of the two census walks that prove a cached corpus current. In store mode, while the listing cache is on for the vault, a corpus read SHALL NOT list a folder that the store owns by the ownership rule unless that folder's cached listing is stale. The read SHALL stat every owned folder that it reaches, and SHALL list every folder that the store does not own, the collection layers included.

#### Scenario: A repeated find lists no owned folder

- **WHEN** a caller runs find twice on an unchanged store-mode vault with the cache on
- **THEN** the second request lists no owned folder and stats each owned folder that it reaches once per corpus walk that it makes
- **AND** its results equal today's walk

#### Scenario: Vault size changes only the stats

- **WHEN** a caller runs a repeated find on store-mode vaults of two sizes that hold the same unowned files
- **THEN** both repeated requests make the same numbers of folder listings and listed entries

#### Scenario: A change in an owned folder shows at the next read

- **WHEN** a person creates, removes or renames an entry in one owned folder, or adds, removes or renames a subfolder there
- **THEN** the next corpus read lists that folder again and no other owned folder
- **AND** its results equal today's walk

#### Scenario: Two changes within one timestamp tick

- **WHEN** a folder changes twice within one tick of its filesystem's timestamp, the first change before a read lists it and the second after
- **THEN** the next corpus read lists the folder again and returns the second change

#### Scenario: A direct walker caller still sees page files

- **WHEN** a corpus read has filled the cache and a caller of `walk_vault_md` that is not a corpus read walks the same store-mode vault
- **THEN** that caller lists every folder as today and yields the page files

### Requirement: Only a server process takes the listing cache

Only a long-lived server process on the vault, the HTTP serving runtime or a stdio server, SHALL hand the listing cache to a corpus read. Each server process SHALL hold its own cache. A corpus read in a CLI process SHALL take no cache and SHALL list every folder as today.

#### Scenario: A CLI find walks as today

- **WHEN** a CLI process runs find on a store-mode vault while the service's cache is on
- **THEN** the CLI's read lists every folder as today
- **AND** its results equal today's walk

### Requirement: A cached listing is stale when its key moves or it is racy

A cached listing SHALL be stale when the folder's device, inode, modification time or change time differs from its key, or when the folder reports no inode. A cached listing SHALL also be stale when the folder's modification or change time lay within the racy window of the moment that it was listed. The racy window SHALL be one constant that covers the coarsest timestamp resolution of a filesystem that the service supports.

#### Scenario: A replaced folder is listed again

- **WHEN** a person replaces an owned folder with another folder at the same path
- **THEN** the next corpus read lists the new folder
- **AND** its results equal today's walk

### Requirement: A cached corpus listing is stale when the ownership configuration changes

A cached corpus listing SHALL be stale when the ownership configuration that the read classifies by, the layout that the server process has bound, differs from the one that it was filled under: the bound layout with its unmanaged names, the managed root's name, the collection profiles or the reserved registry.

#### Scenario: A layout edit makes every corpus listing stale

- **WHEN** a person adds a top-level folder or a top-level file to `unmanaged` in the vault layout record, no listed folder's time moves, and the server process rebinds the layout
- **THEN** the next corpus read lists the owned folders again and judges each entry by the new layout
- **AND** its results equal today's walk

### Requirement: The listing cache keeps every entry that a caller judges

For each owned folder the listing cache SHALL keep the name and listed kind of each folder, link (symlink or junction), entry of unknown kind and non-page Markdown file, and a digest of every listed name. Each caller's entry rule SHALL judge every cached entry as it judges a listed one, with a fresh `lstat` of each folder entry and of each file entry that its name rule admits. When the fresh `lstat` and the cached kind disagree, the `lstat` SHALL decide.

#### Scenario: Pages and plain files are not held

- **WHEN** a corpus read lists an owned folder that holds pages, a non-Markdown attachment and a dot-named Markdown file
- **THEN** the cache holds the dot-named Markdown file and the folder's name digest, and neither the pages nor the attachment

#### Scenario: Dot-named entries and part folders are read

- **WHEN** an owned folder holds a part folder with a surplus part, an orphan part folder, a dot-named Markdown file and a hand-made dot-named folder
- **THEN** a corpus read with a warm cache lists each of their Markdown files that today's walk lists

#### Scenario: A folder with a Markdown name is skipped

- **WHEN** an owned folder holds a subfolder named `X.md`
- **THEN** a corpus read with a warm cache skips it, as today's walk does, because every store-mode walk applies `skip` to a Markdown name before it checks the entry's kind

#### Scenario: A hard link made elsewhere is refused at once

- **WHEN** a Markdown file below an owned folder gains a second hard link in another folder after the cache holds its folder
- **THEN** the next corpus read applies the caller's link-count rule to it, as today's walk does

#### Scenario: A part folder follows its page's move

- **WHEN** a Source page moves and the writer renames its part folder, or a kill leaves the part folder at the old path, or the new name is taken
- **THEN** the next corpus read lists the parts where the disk holds them, as today's walk does

### Requirement: A store-mode corpus read applies the caller's entry rule at every level

A store-mode corpus read SHALL reach a folder only from its parent's entries, judged by the caller's entry rule as a directory, at every level. When the anchor is the vault root, the managed root SHALL pass the caller's entry rule before the read uses its cached listing. The anchor SHALL be listed with no entry test, as today, and keyed by a stat that follows a link as its listing does.

#### Scenario: A refused folder refuses what lies below it

- **WHEN** a folder at any level is a symlink or a junction, or on Windows a reparse point, including one that became so in place
- **THEN** the corpus read does not use its cached listing or list it, as the caller's walk would not

#### Scenario: A symlinked managed root is refused

- **WHEN** the managed root of a nested vault is a symlink, or on Windows a reparse point, and the anchor is the vault root
- **THEN** the corpus read lists nothing below it, as `walk_vault_md` would not

#### Scenario: A letter-case rename lists each file once

- **WHEN** a person renames a folder below the managed root by letter case on a case-folding filesystem
- **THEN** the next corpus read lists each of its files once, under the disk's spelling

### Requirement: The cache's memory is bounded

Each vault's corpus listings SHALL hold at most `EVERMATTER_LISTING_CACHE_MAX_ENTRIES` folders and kept entries, 50,000 by default. At the cap the cache SHALL admit no new folder and SHALL NOT evict a folder within the vault; a folder that it does not hold SHALL be listed at every read. The cache SHALL hold the corpus listings of at most eight vaults per process, keyed by vault alone, and evict the least recently used vault whole.

#### Scenario: The cap costs listings, not a wrong answer

- **WHEN** a vault's owned folders and kept entries pass the cap
- **THEN** the cache keeps serving the folders that it holds and lists every other folder at each read
- **AND** its results equal today's walk

### Requirement: Without the cache a corpus read walks as today

When the listing cache is not on for the vault, its lease has lapsed, or the rollback setting `EVERMATTER_DISABLE_LISTING_CACHE` turns it off, a store-mode corpus read SHALL list every folder as it does today. A file-mode corpus read SHALL walk as it does today.

#### Scenario: The rollback setting restores the walk

- **WHEN** the rollback setting turns the cache off and a caller runs find on a store-mode vault
- **THEN** the request lists every folder as it does today
- **AND** its results equal today's walk

#### Scenario: File mode keeps its walk

- **WHEN** a caller runs find on a file-mode vault
- **THEN** the request walks the tree as it does today
- **AND** its results equal the results before this change

### Requirement: The corpus census mirrors the store-mode read

The census walks that prove a cached corpus current SHALL take the same walker and listing cache as the store-mode read, each with its own entry rule. The identity census SHALL still read hard-linked files, fail closed on a file that it cannot read or decode, and refuse the census on an alias at every level, judged by a fresh `lstat`.

#### Scenario: The census sees what the read sees

- **WHEN** a person creates a dot-named Markdown file in an owned folder
- **THEN** the census no longer matches the cached corpus at the next proof, and the next build reads the file

### Requirement: Every corpus walk applies the shared entry rule

Every corpus walk SHALL refuse a symlinked or junction folder, a symlinked file, a file with another hard link, a conflict copy and a reserved path, at every level. Every walk SHALL detect a junction on every supported Python version, from the entry's reparse attributes.

#### Scenario: The working-set walk does not follow a symlinked folder

- **WHEN** the managed root holds a symlinked folder, a hard-linked Markdown file and a conflict copy
- **THEN** the activation index and the context catalogue list none of them, in file mode and in store mode

#### Scenario: A junction is refused on every Python version

- **WHEN** a folder below the managed root is a junction on Windows
- **THEN** every corpus walk refuses it, on each supported Python version

#### Scenario: The sweep keeps stored pages below a junction

- **WHEN** a folder below the managed root of a store-mode vault becomes a junction on Windows, on each supported Python version
- **THEN** the sweep's owned walk and the relayout inventory skip it and report it as a junction
- **AND** the sweep keeps the stored pages below it

### Requirement: Each corpus walk keeps its own name rule

Each corpus walk SHALL keep its own name rule: the managed-root walk keeps its excluded folders, and the working-set walk skips dot-named entries and the convention's skip folders. A stored page SHALL be listed by each walk's path rule as its file would be. Each corpus walk SHALL keep its own walk order, whether a folder's entries come from a listing or from the cache.

#### Scenario: Excluded folders stay excluded

- **WHEN** the managed root holds an excluded folder with Markdown files
- **THEN** no corpus walk lists them, in file mode and in store mode

#### Scenario: The working-set walk keeps its order

- **WHEN** the working-set walk reads a store-mode vault with a warm cache
- **THEN** it yields the same paths in the same order as today's walk, so the activation index keeps the same links under its per-anchor cap
