## ADDED Requirements

### Requirement: A vault has a single managed root
A vault SHALL have a single managed root: the folder that holds `_Schema/`. In `root` layout the managed root SHALL be the vault root. In `nested` layout it SHALL be a folder inside the vault. A record at `_Schema/vault-layout.yaml` in the managed root SHALL state the layout, `nested` or `root`, and in `root` the top-level entries that Exomem does not manage. `exomem init` and the relayout SHALL write the record, and in store mode it SHALL be a stored page. Exomem SHALL resolve the layout once per vault, and SHALL NOT infer `root` from where a folder sits. Resolution SHALL read the record in the vault root's `_Schema/` first and then the record in the wrapper's `_Schema/`, and in store mode it SHALL read the stored page when the file is absent. The first record found decides. Resolution has five cases:
- A record that says `root` SHALL give `root`.
- A record that says `nested` SHALL give `nested`.
- No record and `_Schema/` only in the wrapper folder, or nowhere, SHALL give `nested`, which covers every existing vault.
- No record and `_Schema/` at the vault root only SHALL refuse with an error that names the missing record.
- No record and `_Schema/` in both the vault root and a wrapper folder SHALL give `nested` and list the vault-root folder as a leftover, because a relayout that is still pending has its own marker refusal and a `root` vault always has its record, so the vault-root folder is a stray folder beside a `nested` vault.

Each `unmanaged` entry SHALL be a single top-level name: not empty, with no `/` and no leading dot. A record that lists any other value SHALL refuse resolution with an error that names the entry and the fix, because such an entry matches no top-level name and its folder would be managed with no word. `exomem init` SHALL NOT list a top-level folder or file that the product owns at the managed root as `unmanaged`: a collection layer, a machinery folder such as `_trash`, the access file, the area of a registered type or a name that `exomem init` creates. The product writes into such a name, so a listed entry would leave a folder outside the managed root that the product still writes into, or refuses its own feature in. `exomem init` SHALL refuse a folder that already holds such a name, naming the entry and both ways out: move it away, or start a `nested` vault. Resolution SHALL NOT refuse a record that lists such a name, because a later release can add a product name that an existing entry already holds and the vault would then not start. Status and doctor SHALL report such an entry and name the fix: remove it from `unmanaged` and move the owner's files out of it. A generic write into an `unmanaged` entry SHALL be refused with an error that names the record's `unmanaged` list as the place to change.

The refusal SHALL name the remedy: `_Schema/` only at the vault root means the vault was laid out as `root`, so the remedy is a `root` record there, because reading it as `nested` would hide every page and write a new wrapper. While a record exists, a leftover second `_Schema/` folder SHALL be reported by status and doctor and SHALL NOT be refused, because both folders exist during the relayout's projection window. While no record exists, the vault-root folder beside a wrapper folder SHALL be reported the same way, with a remedy that names both ways out: remove the stray folder after checking that it holds nothing the wrapper's lacks, or write a `root` record when the vault root is the managed root. A record that names the wrong layout hides every page. A requirement that names `Knowledge Base/<rest>` SHALL mean `<managed root>/<rest>`, except that in `root` layout `Knowledge Base/Notes/<Area>/<rest>` SHALL mean `<Area>/<rest>` for a compiled area `<Area>`, because the `Notes/` level drops. An existing vault SHALL keep its layout until a relayout moves it, and an upgrade SHALL NOT move any file.

#### Scenario: A governed write in a root vault has no wrapper segment
- **WHEN** a governed write creates a compiled note in a vault whose layout is `root`
- **THEN** the page path starts with the note type's area name
- **AND** no path segment is the wrapper folder

#### Scenario: A nested vault keeps its layout on upgrade
- **WHEN** Exomem upgrades a vault whose layout is `nested`
- **THEN** every page keeps its path
- **AND** the vault stays `nested`

#### Scenario: A new vault starts in root
- **WHEN** `exomem init` creates a vault
- **THEN** the vault's layout is `root` and `_Schema/` sits at the vault root
- **AND** `_Schema/vault-layout.yaml` records the layout

#### Scenario: A nested path maps to a root path
- **WHEN** a requirement names `Knowledge Base/Notes/Insights/<Name>.md` and the vault's layout is `root`
- **THEN** it means `Insights/<Name>.md`

#### Scenario: A record that says root decides
- **WHEN** `_Schema/vault-layout.yaml` at the vault root says `root`
- **THEN** the vault root is the managed root
- **AND** every path is read without a wrapper segment

#### Scenario: A record that says nested decides
- **WHEN** `_Schema/vault-layout.yaml` in the wrapper folder says `nested` and the vault root holds no record
- **THEN** the wrapper folder is the managed root
- **AND** every path keeps its wrapper segment

#### Scenario: A stored record decides when its file is absent
- **WHEN** a store-mode vault holds the layout record as a stored page and the projected file is absent
- **THEN** resolution reads the stored page and gives its layout

#### Scenario: A vault with only a wrapper folder is nested
- **WHEN** no layout record exists and only the wrapper folder holds `_Schema/`
- **THEN** the vault's layout is `nested`

#### Scenario: A folder with no schema folder is nested
- **WHEN** no layout record exists and no `_Schema/` folder exists in the vault root or in a wrapper folder
- **THEN** the vault's layout is `nested`

#### Scenario: A root-shaped vault without a record is refused
- **WHEN** no layout record exists and `_Schema/` sits at the vault root with no wrapper folder
- **THEN** resolution refuses and the error names the missing record
- **AND** the error names the remedy: write a `root` record in the vault root's `_Schema/`
- **AND** no file changes

#### Scenario: A record entry that is not a top-level name is refused
- **WHEN** a layout record lists `Reference/Old` under `unmanaged`
- **THEN** resolution refuses and the error names `Reference/Old`
- **AND** the error says to write a single top-level name or remove the entry

#### Scenario: A record entry that a later release owns does not stop the vault
- **WHEN** a layout record lists `Records` under `unmanaged`
- **THEN** resolution gives `root` with `Records` unmanaged
- **AND** status and doctor report `Records` with the fix: remove it from `unmanaged` and move the files out of it
- **AND** a generic file write under `Records/` is refused with an error that names the `unmanaged` list

#### Scenario: Init refuses a folder that holds a name the product owns
- **WHEN** `exomem init` creates a `root` vault in a folder that already holds `_trash/`
- **THEN** it refuses with an error that names `_trash`
- **AND** the error names both ways out: move the folder away, or run `init --layout nested`
- **AND** no file changes

#### Scenario: A recorded layout decides between two roots
- **WHEN** a layout record says `root` and both the vault root and a wrapper folder hold `_Schema/`, as during the relayout's projection window
- **THEN** the vault root is the managed root
- **AND** status and doctor report the leftover `_Schema/` folder, and nothing refuses

#### Scenario: A nested record decides while a root-level schema folder is left over
- **WHEN** the wrapper folder's layout record says `nested` and the vault root also holds `_Schema/` without a record
- **THEN** the wrapper folder is the managed root
- **AND** status and doctor report the leftover `_Schema/` folder, and nothing refuses

#### Scenario: Two schema folders with no record read as nested
- **WHEN** no layout record exists and both the vault root and a wrapper folder hold `_Schema/`
- **THEN** the vault reads as `nested` and the wrapper folder is the managed root
- **AND** status and doctor report the vault-root `_Schema/` folder as a leftover
- **AND** the remedy names both ways out: remove the stray folder, or write a `root` record when the vault root is the managed root
- **AND** no file changes

### Requirement: Areas come from registries
Area folder names SHALL come from the note-type registry and the collection profiles, not from a list in code. A compiled type's `folder` SHALL be its area name. A note type with role `source`, `evidence` or `entity` SHALL declare its area through the same `folder` attribute. In `nested` layout a compiled area SHALL sit under the `Notes/` folder. In `root` layout no `Notes/` level SHALL sit above a compiled area. A `folder` value that starts with `Notes/` SHALL be read as the `nested` parent plus the area name.

#### Scenario: A vault-defined compiled type names its own area
- **WHEN** an owner saves a compiled note type with the folder `Playbooks`
- **THEN** a note of that type in a `root` vault is written to `Playbooks/<Name>.md`
- **AND** the same note in a `nested` vault is written to `Notes/Playbooks/<Name>.md`

#### Scenario: A folder value with the nested parent still names its area
- **WHEN** a `root` vault's note-type overlay holds a compiled type with the folder `Notes/Playbooks`
- **THEN** a note of that type is written to `Playbooks/<Name>.md`

#### Scenario: Initialisation creates a vault-defined area
- **WHEN** `exomem init` runs for a `root` vault that already defines a compiled type with the folder `Playbooks`
- **THEN** `Playbooks/` exists at the vault root

### Requirement: Path selectors are read through the layout
Every reader of a path selector SHALL read it through a single layout translation. The selectors are note-type and home `folder` values, governance `paths`, `exclude_paths` and `refs`, `_access.yaml` tiers, vocabulary instance bindings and folder topic carriers. In `root` layout the translation SHALL drop a leading wrapper segment and SHALL read `Notes/<Area>/...` as `<Area>/...` for a registered compiled area or home. An entry of an `_access.yaml` tier SHALL hold both places, whether or not `<Area>` is registered, as the `access-file` capability says. A governance scope SHALL also hold both places, as the next requirement says. The translation SHALL NOT rewrite any governance file, `_access.yaml` or overlay value. A path ref or filename glob that names a page that a relayout renames SHALL NOT be translated. While the registries that name the areas have never been read and cannot be read, the translation SHALL refuse the request with an error that names the unreadable registries, and SHALL NOT read the selectors against no areas, because a `Notes/<Area>/` scope would then select nothing and release its pages. After a successful read, an unreadable registry SHALL keep the areas of that read.

#### Scenario: A wrapper-form path scope still selects in a root vault
- **WHEN** a governance scope selects `Knowledge Base/Notes/Insights/**` and the vault's layout is `root`
- **THEN** the scope selects the pages under `Insights/`
- **AND** the governance file is unchanged

#### Scenario: A restricted caller does not see a page that a path scope withholds
- **WHEN** a governance scope selects `Insights/**` in a `root` vault and a caller lacks that scope
- **THEN** the caller does not see `Insights/<Name>.md`

#### Scenario: An access tier keeps its meaning
- **WHEN** an `_access.yaml` tier names the append-only trees by wrapper-relative prefix and the vault's layout is `root`
- **THEN** the tier covers the same trees without the wrapper

#### Scenario: An unreadable registry refuses instead of releasing
- **WHEN** a governance scope selects `Notes/Insights/**` in a `root` vault and the note-type registry cannot be read before any read has succeeded
- **THEN** the request is refused with an error that names the unreadable registry
- **AND** no page that the scope withholds is released

### Requirement: A governance scope holds both places of an area
In `root` layout a `paths` or `refs` value `Notes/<X>/...` of a governance scope SHALL select the items of `Notes/<X>/` and those of `<X>/`, whether or not a registry names `<X>`, except for a value that the next requirement gives one place. An item SHALL keep every scope that the single translation gives it, the residual scope included, and SHALL get in addition each scope that selects it at the other place. In `nested` layout each value SHALL keep its single reading.

#### Scenario: Both folders of a rule exist
- **WHEN** a governance scope selects `Notes/Diary/**` in a `root` vault that holds `Notes/Diary/today.md` and `Diary/today.md`
- **THEN** both pages are in the scope, while a home names `Diary` and while none does
- **AND** the page that the single translation leaves in the residual scope is in both scopes

#### Scenario: A home is removed
- **WHEN** a governance scope selects `Notes/Diary/**`, a caller lacks that scope, and the owner removes the home of `Diary/`
- **THEN** the caller does not see `Diary/today.md` before the removal or after it

#### Scenario: The residual scope denies
- **WHEN** a governance scope selects `Notes/Diary/**`, a caller has that scope and lacks the residual scope, and no registry names `Diary`
- **THEN** the caller does not see `Diary/today.md`
- **AND** the caller sees it while a home names `Diary`

### Requirement: A selector that opens an item keeps one place
An `exclude` value SHALL keep the one place that the single translation gives, and so SHALL a scope that serves a read view and the choice of a page's registry instance. An `exclude` that names an item at the other place SHALL only keep it out of the scopes that the other place adds. A value whose area segment is a glob, that names a folder of the product which is no area (`Records`), or that names a page of `Notes/` itself SHALL have one place too.

#### Scenario: An exclude of the same folder
- **WHEN** a scope selects `Notes/Diary/**` and excludes `Notes/Diary/public/**`
- **THEN** the pages of `Notes/Diary/public/` and of `Diary/public/` are not in the scope, while a home names `Diary` and while none does

#### Scenario: A read view keeps one place
- **WHEN** a scope that serves a read view selects `Notes/Diary/**` and no registry names `Diary`
- **THEN** the view holds `Notes/Diary/today.md`
- **AND** the view does not hold `Diary/today.md`

#### Scenario: A glob in the place of the area
- **WHEN** a governance scope selects `Notes/**` in a `root` vault
- **THEN** `Diary/today.md` is not in the scope

### Requirement: A registry change names each exclude that it moves
A save, proposal or restore of a registry with a tool that gives an `exclude` path of a scope another folder SHALL be accepted. When the owner makes it, its notices SHALL name the scope, the value and both folders. A restricted caller SHALL NOT get these notices. A domain pack and a change of the registry file on the disk MAY move an `exclude` without a notice. When another registry cannot be read, the change SHALL still be accepted, and a notice SHALL say that the excludes were not checked.

#### Scenario: An exclude moves with the registry
- **WHEN** a scope selects `**` and excludes `Notes/Diary/public/**`, and the owner adds a home for `Notes/Diary`
- **THEN** the save lands and its notice names the scope, the exclude, `Diary/public/**` and `Notes/Diary/public/**`
- **AND** the scope lets out the pages of `Diary/public/` and holds the pages of `Notes/Diary/public/`

### Requirement: A relayout counts the scopes that the served layout gives
The disclosure report of a relayout and the check after it SHALL give each item the scopes that the matcher of the served layout gives it, at both places of an area. When a registry gives an area the name of the folder that a relayout moved the vault out of, a page left in that folder SHALL be in each scope that holds its old place without the wrapper.

#### Scenario: A page joins a scope with the move
- **WHEN** a governance scope selects `Notes/Garden/**`, no registry names `Garden`, and a `nested` vault holds `Garden/Shed.md` outside the managed folder
- **THEN** the report of the move to `root` counts the page as one that enters the scope
- **AND** `--apply` refuses until the owner gives the folder `Garden` another name or excludes it from the scope

#### Scenario: A home takes the name of the former wrapper
- **WHEN** a scope selects `Knowledge Base/Notes/Insights/**`, a page stays at `Knowledge Base/Notes/Insights/Harbour.md` after the move, and a home gets the folder `Knowledge Base`
- **THEN** the page is in the scope
- **AND** a page of `Knowledge Base/` that no scope names has the membership of any page of a home

### Requirement: The former managed folder proves no scope
In a `root` vault that holds a relayout record, a file under the former wrapper SHALL be served to the unrestricted owner only. Every other caller SHALL get no read, hit, title or count from it. Its access tier SHALL be the strictest of its places with and without the wrapper. An unreadable record SHALL count as one. The wrapper's case and Unicode form SHALL NOT count. Without a record, in `nested`, or while the product or a registry uses the wrapper's name, its membership SHALL be ordinary.

#### Scenario: A device brings a page back at its old place
- **WHEN** a device that was offline adds `Knowledge Base/Notes/Insights/Harbour.md` to a vault that a relayout moved to `root`
- **THEN** the owner reads the page
- **AND** a restricted caller does not see it, also when a rule releases the residual scope to that caller

#### Scenario: A tier reaches the old place
- **WHEN** `_access.yaml` excludes `Personal/Journal` and a device adds `Knowledge Base/Personal/Journal/Day.md` to a vault that a relayout moved to `root`
- **THEN** the page has the excluded tier, so no index holds it
- **AND** in a vault without a relayout record the page has the tier of its own path only

#### Scenario: A vault that never moved keeps its own folder
- **WHEN** a `root` vault has no relayout record and the owner makes a folder `Knowledge Base/`
- **THEN** a page there holds the scopes that the policy gives to its path, or the residual scope
- **AND** each caller who may read those scopes reads the page

#### Scenario: A move back ends the rule and the next move starts it
- **WHEN** `--revert` ends, so that the vault is `nested` and still holds a relayout record
- **THEN** the pages in the wrapper have their ordinary membership
- **AND** after the next `--apply`, a page that comes back under the wrapper is served to the unrestricted owner only

### Requirement: Status and doctor name the files in the former managed folder
Status and doctor SHALL count the pages and binaries under the former wrapper and name the first ones with a repair each. The repair SHALL say to move a file to its new place only when no file is there and nothing shows that the page was deleted or moved again after the relayout. It SHALL say to move an unwanted copy out and how to remove its page. Status SHALL say when the rule is off, because the root also uses the wrapper's name or the managed folder's name changed after the move.

#### Scenario: A page that was not deleted
- **WHEN** a page comes back under the former wrapper and its new place is free
- **THEN** doctor warns and names the page and the place to move it to

#### Scenario: A page that was deleted after the move
- **WHEN** a page was deleted at its new place after the relayout and comes back under the former wrapper
- **THEN** the report says that it was deleted and leaves the decision to the owner
- **AND** the report does not say to move it to the new place

### Requirement: A move back refuses a page that a removal marker names
`--revert` SHALL refuse before the marker while a file under the former wrapper is a page that has a removal marker at its new place or for its identity. The error SHALL name each such file and SHALL say to move it out of the vault and to answer its held deletion with `keep-mine`. `--revert` SHALL also refuse when a removal marker names the place that a page returns to, and SHALL name that place and the repair. Every other file under the former wrapper SHALL keep its place.

#### Scenario: A deleted page came back to its old place
- **WHEN** a page under a restricting scope is deleted after the relayout, a device brings it back under the former wrapper, and `--revert` runs
- **THEN** the command refuses, names the file, and writes no marker
- **AND** `--revert` succeeds once that file and the page's copy in the trash are out of the vault and the owner answered both held deletions with `keep-mine`

#### Scenario: A returned copy was deleted while the page stands
- **WHEN** a device brings a page back under the former wrapper, the owner deletes that copy with the product, and `--revert` runs
- **THEN** the command refuses, names the old place, and says to recover the copy, to end the recovery and to move the copy out of the vault
- **AND** `--revert` succeeds after that repair

### Requirement: A move never parts a deleted page from its removal marker
`--apply` and `--revert` SHALL refuse before the marker while a removal marker names a file at its place now and not at its place after the move. Such a file is most often the copy in the trash of a page that some caller may not read. The error SHALL name up to 20 such files and their number, and SHALL say to recover the page or to move the file out of the vault and to answer its held deletion with `keep-mine`.

#### Scenario: A deleted page lies in the trash
- **WHEN** the product deleted a page under a restricting scope, its copy lies in the trash, and `--apply` or `--revert` runs
- **THEN** the command refuses, names the copy, and writes no marker
- **AND** the command succeeds once the copy is out of the vault and the owner answered its held deletion with `keep-mine`

#### Scenario: A deletion was interrupted
- **WHEN** a deletion stopped before the page left its place, and `--apply` or `--revert` runs
- **THEN** the command refuses, names the page, and says which operation ends the interrupted deletion

### Requirement: A move refuses a managed folder whose name the root needs
`--apply` SHALL refuse before the marker when the managed folder has the name of a folder that the product or a moved page needs at the vault root. The error SHALL name the folder, and what to rename when a folder inside the managed folder causes it.

#### Scenario: The managed folder is named like an area
- **WHEN** the managed folder of a `nested` vault is `Sources/` and `--apply` runs
- **THEN** the command refuses and names `Sources`
- **AND** no file changes and no marker stands

### Requirement: Pages sit flat inside areas
In `root` layout, a page path SHALL hold an area, the group folders that the page's role or collection profile declares, and the name. A page of role `source` SHALL group by kind, of role `entity` by entity type, and of role `evidence` by scope and then category. A collection's pages SHALL sit in its profile's area, grouped by collection. A page of any other role SHALL have no group folder. These group folders SHALL be the only levels below an area. A writer SHALL NOT add a project, domain or medium folder or any other taxonomy level, and the relayout SHALL flatten the partition folders that an existing vault holds below an area.

#### Scenario: A partitioned type is written flat
- **WHEN** a note of a type that `nested` layout partitions by project is written to a `root` vault
- **THEN** the page path is `<Area>/<Name>.md`
- **AND** no project folder appears

#### Scenario: A source keeps its kind folder
- **WHEN** a classified source is written to a `root` vault
- **THEN** the page path is `Sources/<Kind>/<Name>.md`
- **AND** the domain is recorded in the page's metadata, not in a folder

#### Scenario: Evidence keeps its scope and category folders
- **WHEN** an artifact is preserved to a `root` vault
- **THEN** its path is `Evidence/<scope>/<category>/<original filename>`

#### Scenario: A domain-only reclassification moves no file
- **WHEN** a source in a `root` vault is reclassified to another domain and keeps its kind
- **THEN** the source's path does not change
- **AND** its metadata records the new domain

### Requirement: Derived names are unique across the vault
A page name derived under `title` style in a `root` vault SHALL be unique among owned Markdown pages across the vault, compared after NFC normalisation and casefolding. In a `root` vault, a restricted writer SHALL use a suffix from the page's identity on every derived name it chooses: in a create, a restore and a relocation. A restricted caller's import plan SHALL use that suffix in either layout. On a collision the writer SHALL append ` (2)`, ` (3)` and so on, taking the lowest number that no page holds. Suffixes SHALL count toward the filename length cap. A derived name SHALL yield to fixed names whatever the path order. A relayout SHALL resolve collisions among derived names in ascending order of the pages' current paths, so that the same plan input gives the same names. A slug name, and a `title` name in a `nested` vault, SHALL otherwise keep the collision contract of the `vault-file-naming` requirement "Case-Insensitive Collision Detection".

#### Scenario: Two pages with the same title get distinct names
- **WHEN** an unrestricted writer creates a second page with the same derived name in a `root` vault
- **THEN** the new page is named `<Name> (2).md`
- **AND** the existing page keeps its name

#### Scenario: Names that differ only by case collide
- **WHEN** an unrestricted writer creates a page in a `root` vault whose derived name differs only by case or Unicode form
- **THEN** the new page gets a numbered suffix
- **AND** no existing page's bytes change

#### Scenario: A restricted create uses its new page identity
- **WHEN** a restricted writer previews or creates a page with a title-derived name in a `root` vault
- **THEN** the destination has a suffix based on the new page identity regardless of existing titles

#### Scenario: A restore into a held name takes a suffix
- **WHEN** a page is restored from the trash and another page now holds its former name
- **THEN** the restored page takes a suffix by the collision rule above
- **AND** the page that holds the name keeps it

#### Scenario: A restricted restore uses the restored page's identity
- **WHEN** a restricted caller restores a page from the trash in a `root` vault
- **THEN** the restored page takes the suffix from its own identity
- **AND** its name is the same whether or not a page withheld from the caller holds its former name

#### Scenario: A restricted relocation uses the page's identity
- **WHEN** a restricted caller relocates a page with a title-derived name in a `root` vault, or a write suggests a new name for it
- **THEN** the planned name takes the suffix from the page's own identity
- **AND** the name is the same whether or not a page withheld from the caller holds the title
- **AND** a page that has no identity keeps its current name

#### Scenario: A relocation in a root vault checks names across the vault
- **WHEN** an unrestricted writer relocates a page with a title-derived name in a `root` vault, and an owned page in another folder holds that name
- **THEN** the relocated page takes the lowest free numbered suffix

#### Scenario: A restricted import plan names its note from the note's identity
- **WHEN** a restricted caller plans the import of a note with a title-derived name in a `root` or a `nested` vault
- **THEN** the plan names the note with the suffix from an identity that the plan mints and records
- **AND** the name is the same whether or not a page withheld from the caller holds the title
- **AND** the apply writes the note under the planned name with that identity
- **AND** the name is the same when another caller, such as the owner, applies the plan

#### Scenario: A derived name yields to an original
- **WHEN** a relayout plans a derived name that an Evidence original already holds, and the derived page's path sorts before the original's
- **THEN** the derived page takes the suffix
- **AND** the Evidence original keeps its filename

#### Scenario: A relayout plan is repeatable
- **WHEN** `exomem store-mode relayout --plan` runs twice over the same pages
- **THEN** both runs assign the same name and suffix to every page

#### Scenario: A slug name in a nested vault keeps its contract
- **WHEN** a page with a colliding slug name is created in a `nested` vault
- **THEN** the writer disambiguates it as the `vault-file-naming` capability defines

### Requirement: A page name is derived or fixed
A name SHALL be derived when the page's note type names its files from the page's frontmatter `title`, as a title stem with or without a date prefix. `title` means the frontmatter value only: an H1 or a filename stem SHALL NOT stand in for it, and a page with no frontmatter title SHALL keep its name. Every other name SHALL be fixed: an Evidence original, a Records or Planning recipe name, a generated navigation page (`index.md`, `log.md`, `hub.md`), a page named after the file it describes, and any page whose type has no title rule or that sits outside every registry area. The class SHALL follow the page's note type. A fixed name SHALL never be renamed after creation, and a new write whose fixed name collides inside a single folder SHALL keep today's disambiguation.

Whether a retitle or a style change renames a file is stated once, in the `vault-file-naming` requirement "No Existing File Is Renamed": neither does, and only the relayout gives an existing derived name the form of the vault's resolved filename style. No record tells a name that a caller chose from a derived name, so the relayout treats every title-named page as derived.

#### Scenario: A name is fixed when the type has no title rule
- **WHEN** a governed write creates an Evidence page or a generated navigation page
- **THEN** its name is fixed
- **AND** no later governed write and no relayout renames it

#### Scenario: A page without a frontmatter title keeps its name
- **WHEN** a relayout plans a page whose frontmatter has no `title`, though its body starts with a heading
- **THEN** the page keeps its filename

### Requirement: Links use the shortest trailing path that resolves to a single file
In a `root` vault, a writer with full visibility SHALL emit the shortest trailing path of the target page that both Exomem and Obsidian resolve to a single file. Cut the path at a folder boundary. That path SHALL be `[[Name]]` when no other file that Obsidian sees has that name. When no trailing path singles the target out, the writer SHALL emit the target's full vault path. A restricted writer SHALL emit the full vault-relative path to each released target. Graph rows SHALL keep the resolved vault path of the target. A link repoint SHALL change only the link's target text, and the repointed link SHALL resolve to the page it resolved to before. A writer in a `nested` vault SHALL keep today's link form.

In both layouts, Exomem SHALL resolve a link the way Obsidian does. After the steps that resolve links today, it SHALL compare the link text with the basename and the trailing path of each file in the link index, under the NFC-casefold key, and SHALL resolve the link only when exactly a single file matches. A link text that two files satisfy SHALL stay unresolved. A link that resolves today SHALL keep its result. Machinery folders, such as `_Schema/`, SHALL stay out of the link index, so a link into them stays unresolved in Exomem, although a writer SHALL still count the files in them when it picks a short form.

#### Scenario: A unique name gives a bare link
- **WHEN** a governed write in a `root` vault links to a page whose name no other file holds
- **THEN** the body carries `[[Name]]`
- **AND** the graph edge ends at the target's vault path

#### Scenario: A homonym outside the owned pages forces a longer path
- **WHEN** a governed write in a `root` vault links to `Insights/<Name>.md` and a file in `_trash` has the same name
- **THEN** the body carries `[[Insights/<Name>]]`

#### Scenario: A grouped page keeps a real path suffix
- **WHEN** a governed write in a `root` vault links to `Evidence/alpha/receipts/Scan.md` and `Evidence/beta/receipts/Scan.md` also exists
- **THEN** the body carries `[[alpha/receipts/Scan]]`
- **AND** the body does not carry `[[Evidence/Scan]]`, which is not a path suffix of either page

#### Scenario: A page that no trailing path singles out keeps its full path
- **WHEN** a governed write in a `root` vault links to `Evidence/Scan.md` and `Archive/Evidence/Scan.md` also exists
- **THEN** the body carries `[[Evidence/Scan]]`, the full vault path of the target
- **AND** a link to `Archive/Evidence/Scan.md` carries `[[Archive/Evidence/Scan]]`

#### Scenario: A nested vault keeps today's link form
- **WHEN** a governed write links to a page in a `nested` vault
- **THEN** the body carries the link form that the writer emits today
- **AND** no link takes the trailing-path form

#### Scenario: A link that differs only in letter case resolves
- **WHEN** a page in either layout links `[[budget]]` and a single file is named `Budget.md`
- **THEN** the link resolves to `Budget.md`
- **AND** the graph edge ends at that page's vault path

#### Scenario: A partial path resolves in a nested vault
- **WHEN** a page in a `nested` vault links `[[receipts/Scan]]` and a single page's path ends in `receipts/Scan.md`
- **THEN** the link resolves to that page

#### Scenario: A link text that two files satisfy stays unresolved
- **WHEN** a page links `[[receipts/Scan]]` and two pages' paths end in `receipts/Scan.md`
- **THEN** the link stays unresolved

#### Scenario: A link into a machinery folder stays unresolved
- **WHEN** a page links `[[_Schema/Guide]]`, a file that Obsidian opens
- **THEN** the link stays unresolved in Exomem
- **AND** the graph holds no edge for it

#### Scenario: A link that resolves today keeps its result
- **WHEN** a link resolves through today's steps and a second file matches it only by letter case
- **THEN** the link still resolves to the same page

### Requirement: Old paths keep resolving
The relayout SHALL write a durable record in the vault with a row for each moved file: its identity (or none), its old path and its new path. The record SHALL be `_Schema/relayout-record.yaml` under the managed root, with `schema_version: 1` and a `relayouts` mapping from a relayout id to `reverted` (true for an entry that a revert undid) and `rows`, a list of `exomem_id` (an id or null), `old_path` and `new_path`. In store mode the record SHALL be a stored page. The revert SHALL write its own entry in the record. The relayout SHALL NOT write `moved_from` into any page. The prior-path index of `add-curation-relocation-protocol` SHALL read the relayout record as it reads a page's `moved_from`. It SHALL apply resolution, visibility, reserved paths and its guard against a new page at a prior path to a relayout row exactly as to a `moved_from` row. Read commands and wikilinks SHALL use the same lineage resolution. Write targets SHALL stay literal under the same rules as `moved_from`. A prior path to a page that the caller may not see SHALL answer exactly as a missing page. `store_pages.path` SHALL remain the store key, and the page's `exomem_id` and the store's identities table SHALL carry its move-safe identity.

#### Scenario: An old path still resolves after the relayout
- **WHEN** the relayout moves a page and a link or call names its old path
- **THEN** the link or call resolves to the page at its current path

#### Scenario: The relayout records moves in a record and not in pages
- **WHEN** the relayout moves a page
- **THEN** `_Schema/relayout-record.yaml` holds a row with the page's `exomem_id`, old path and new path
- **AND** the page's frontmatter gains no `moved_from` field

#### Scenario: A page without an identity still has a row
- **WHEN** the relayout moves a file that has no `exomem_id`
- **THEN** its row holds a null `exomem_id`, its old path and its new path

#### Scenario: A reference survives a move
- **WHEN** a page moves or is retitled in a store-mode vault
- **THEN** its `exomem://memory/<uuid>` reference still names the same page

#### Scenario: A read follows an old path while a write keeps it literal
- **WHEN** a caller uses a relaid-out page's old path in a read, a wikilink, and an edit preview
- **THEN** the read and wikilink resolve to the same current page
- **AND** the edit preview checks the old path as written

#### Scenario: An old path to a page the caller may not see answers as missing
- **WHEN** a restricted caller names the old path of a relaid-out page that the caller may not see
- **THEN** the answer equals the answer for a path that never existed
- **AND** the answer names neither the current path nor the page

#### Scenario: A revert keeps root-layout paths resolving
- **WHEN** `--revert` returns a page to its nested path
- **THEN** the revert's own entry in the relayout record holds a row from the page's root-layout path to its nested path
- **AND** a link or call that names the page's root-layout path resolves to the page at its nested path

### Requirement: Relayout is a single verified governed move
`exomem store-mode relayout` SHALL move a store-mode vault from `nested` to `root` in a single store change that holds the page moves, the repointed pages, the relayout record and the layout record. It SHALL rewrite no governance file, no `_access.yaml` and no note-type overlay `folder` value, because those are read through the layout translation.

`--plan` toward `root` SHALL work in file mode and in store mode, and `--plan --target nested` SHALL require a move to `root` recorded in the store. The plan SHALL compute every move, name, suffix, truncation, wikilink repoint and pointer-field repoint, and SHALL write nothing. It SHALL plan no edit in a history page that the store renders for a collection, because the store renders that page again with each link at its new path. The relayout SHALL repoint every pointer field that names a moved page or file, including `evidence_file`, `data_file`, `parent_media`, `governance_companion.artifact_path`, `raw_protection.artifact_path` and the `parent_path`, `parent_page` and `artifact_path` of a document container member's binding. An entry of a relation field that writes the path of a page or file without brackets SHALL be repointed too. A frontmatter wikilink written as a path SHALL be repointed to the target's new full vault path, not to a shorter text, because a read that has no index of page names at hand takes a frontmatter link as the path that it writes. A body link or embed whose target has no unique name after the move SHALL be repointed to the full vault path too, because a full path needs no resolution by position. In an append-only `Sources/` or `Evidence/` page, the relayout SHALL use the governed pointer write of `add-curation-relocation-protocol`. The preview SHALL give the digest when repointing the append-only page requires approval. Apply and revert SHALL check it before any such write. Each changed wikilink target of an append-only page SHALL keep its unique `exomem_id`. For each scope, tier and instance binding, `--plan` SHALL compare affected and unchanged members by identity, including unmanaged files that the vault can serve. This comparison SHALL leave out a class scope, which selects by class and not by path; the comparison of classes covers it. The plan SHALL list each path ref and filename glob that names a page the relayout renames, which an operator converts to an id ref.

`--apply` SHALL refuse unless store mode is active, the service is stopped, no item is held, the projection and derivation queues are empty, the owner supplies a reason and a store backup taken at the current store revision, store id and collection head and kept outside the vault and the store directory, and free disk space is at least the size of the store. It SHALL also refuse while any page cannot map to a single new path, while any member set differs, while a path ref to a renamed page stays unconverted, and while a top-level entry outside the old wrapper has the name of an area, `index.md` or `log.md`, until the owner renames or removes that entry. Before the marker, `--apply` and `--revert` SHALL refuse while a page file, a relations file or a collection view differs from the one that the store last wrote or took in. They SHALL also refuse while a binary is missing or has another size, and while a page does not derive. Each of these errors SHALL name the file or page, and SHALL say that the running service takes the change in or lets the owner repair it. The apply SHALL write a `relayout_pending` marker first, then commit the store change, then project every queued intent offline, then move the disk-canonical files (`_Governance/`, `_access.yaml` and the collection replica), then recheck disclosure membership under the installed policy, derive the rows of every page again and compare sensitivity classes, then publish the collection replica, then remove each folder that the move emptied, and only then clear the marker. A move out of `nested` SHALL leave no empty folder in the wrapper, apart from dot-named folders other than part folders, which belong to other tools. While the marker stands, the service start and every CLI read SHALL refuse with an error that names `--apply` to resume and `--revert`. Governance root resolution SHALL refuse when the root-layout `_Governance/` is missing and the wrapper `_Governance/` exists. A copy of the collection replica and of the collection marker SHALL stay at the old path, so that a build from before the layout record refuses with `VAULT_STORE_ELSEWHERE`. Doctor SHALL report that copy and, on request, SHALL remove both once their bytes match the relayout's record, with each folder that their removal empties. A completed revert SHALL remove its own copy at the vault root, or SHALL name the folder that stays, so that nothing it leaves blocks the next move unseen.

Before the marker clears, apply and revert SHALL compare the sensitivity classes of every page, file and record with those from before the move. The store change SHALL record those classes, so a resumed run makes the same comparison. A revert of a move that admitted no reader SHALL compare with the classes from before that forward move. A move to `root` SHALL refuse when an item lost a class. The error SHALL name an item, count the losses and name `--revert`. A revert SHALL give an item each class that it lost, SHALL report those classes, and SHALL refuse only for an item that the store no longer holds. That refusal SHALL name the vault tree and the store from before the move. An added class SHALL NOT refuse, and the result SHALL give the number of added classes with a sample. A class that the owner released after the move SHALL NOT count as lost.

From every state of the marker, `--apply` or `--revert` SHALL lead to a readable vault, unless only the full restore helps. The full restore is the vault tree and the store from before the move, together. Every refusal behind a marker SHALL name a repair that needs no running service. It SHALL name the full restore only when it can name no file to repair. A marker whose store change never committed SHALL give way at any store revision: a run toward the marker's old layout SHALL remove it and leave that layout, and a run toward its new layout SHALL start a new move. When such a marker belongs to a revert of an unfinished move, that move's marker SHALL stand again. Before it removes a marker, the command SHALL refuse if a disk entry that the marker names is no longer at its old place, or if a layout record stands at the new place. The command SHALL settle owed derivation only when no marker stands. Either command SHALL finish a committed revert.

Behind the marker, a command SHALL drop a hold on a page file once that file is gone or the projector would no longer hold it. It SHALL then write the stored version. While a hold stays, the error SHALL name the file and SHALL say to move it out of the vault. A command SHALL recognise a disk entry by its kind and, for a file, by its size and digest, and not by its inode. `--revert` SHALL pass over a page that does not derive when it takes back an unfinished move to `root` that recorded the classes from before it. Without such a record, and in a move back, the error SHALL name the full restore.

Apply and revert SHALL preserve RAW and lifecycle protection. They SHALL refuse before writing a marker when a move would change either protection or invalidate an exact release that still matches its approved bytes. They SHALL also refuse if the move changes the path used to remove a collection field release, even when the projected manifest is absent. A RAW marker on a folder or filename SHALL remain present in each protected file's new path. Apply and revert SHALL use the canonical store's governance catalog admission rule.

`--verify` SHALL check that each continuing owned page maps to a single path with its identity unchanged. Each proved wikilink between continuing pages SHALL keep its target. The bytes of the retired or restored Notes hub SHALL match the audit. Graph edges between continuing pages SHALL remain equal by identity. The hub's retirement or restoration SHALL preserve scope, protected access tier, binding, and path protection membership. The projected files SHALL match the manifest for the verified stored bytes. Page and binary bytes SHALL equal the old bytes apart from the planned wikilink and pointer-field edits. Every page, file and record SHALL have proven lineage and SHALL hold each sensitivity class that it held before the move. The rows that no page states SHALL equal those of the backup under the new paths: what a file derives from, the reviews of detached links, and the earlier references to units. A fresh derivation SHALL equal the stored rows at the same store revision. When a revert passed over a page that does not derive, its backup holds no complete graph. The result SHALL then say that graph edges were not compared with the backup.

`--revert` SHALL plan back to `nested` with the same planner. The relayout record SHALL hold each page's old path, and the relayout SHALL record each link span's old text in its audit. The revert SHALL return continuing pages to their recorded paths and restore the retired Notes hub from its audited bytes. It SHALL restore each audited link span it can prove is unchanged. An unlocatable or ambiguous span SHALL block the revert. A page created after the relayout SHALL take nested placement by rule and today's link form, and so SHALL a page that is in `_trash` now and was not at the move, or the reverse. In the same store change it SHALL write a `nested` layout record in the wrapper's `_Schema/`, remove the record in the vault root and write a relayout record of its own moves. The managed upgrade migrator SHALL NOT run a relayout.

#### Scenario: The plan writes nothing
- **WHEN** `--plan` runs on a store-mode vault
- **THEN** it reports counts of moves, suffixes, truncations and link repoints
- **AND** the store and the vault files are byte-identical before and after

#### Scenario: A resolved wikilink in a managed page keeps its target
- **WHEN** `--verify` runs after `--apply`
- **THEN** it proves that each resolved wikilink between continuing managed pages still names its target
- **AND** each page carries exactly the planned link text, which the plan checked against Obsidian's basename-or-path rule

#### Scenario: The move leaves no empty folder behind
- **WHEN** `--apply` completes a move out of `nested`
- **THEN** no empty folder remains in the old wrapper, apart from dot-named folders of other tools
- **AND** apart from those folders, the wrapper holds only the replica and marker kept for older builds, until doctor removes them on request

#### Scenario: Only link spans and pointer fields change in page bytes
- **WHEN** `--verify` compares each page after the relayout with its bytes before
- **THEN** the two differ only in the planned link spans and pointer-field edits
- **AND** every binary file keeps its content hash

#### Scenario: A rewritten frontmatter value reads back as planned
- **WHEN** the plan rewrites a link or a pointer inside a frontmatter value, in any quoting
- **THEN** the page's frontmatter reads back with exactly the planned value, including characters outside ASCII and quotes in a new name
- **AND** a value that cannot be written to read back as planned fails the plan with `RELAYOUT_FRONTMATTER`, naming the page and the field

#### Scenario: A relation field names a file by its plain path

- **GIVEN** a page whose `sources` or `evidence` entry is the path of a page or an attachment, with no brackets
- **WHEN** the relayout moves the vault, and a revert moves it back
- **THEN** the entry names the same file after each move
- **AND** the revert gives the page its earlier bytes

#### Scenario: A relation names a page that does not exist

- **GIVEN** a relation whose link writes the path of a page that the vault does not hold
- **WHEN** `--verify` compares the graph after the move
- **THEN** the relation counts as unchanged, with or without the managed folder in its text

#### Scenario: An append-only page changes only in its pointers
- **WHEN** the relayout moves a note that an `Evidence/` page links from its body
- **AND** the owner passes the preview digest for those edits
- **THEN** the page's bytes differ from before only in that link's target text
- **AND** the governed pointer write records the edit in the audit trail

#### Scenario: A stale pointer preview leaves the layout in place
- **WHEN** an append-only page has changed since the owner reviewed its planned pointer edits
- **AND** the owner applies the move with the previous preview digest
- **THEN** apply refuses before it writes the marker
- **AND** the outcome directs the owner to preview again

#### Scenario: A collection with a history moves
- **WHEN** a collection's rendered history page links to its items by path, and the vault moves
- **THEN** the links in that page do not stop the move
- **AND** after the move each of them names a page that exists

#### Scenario: A link whose name is not unique gets the full path
- **WHEN** a body link names a page whose filename another file shares after the move
- **THEN** the relayout writes the page's full vault path in the link
- **AND** it does not write a trailing part of that path

#### Scenario: A renamed page keeps the class of a removed page that its link named
- **WHEN** a page cites the path of a removed page that held a class, and the move rewrites that link with a new name
- **THEN** the citing page keeps the class after the move
- **AND** a class scope that is added later withholds the page

#### Scenario: A scope that would gain or lose a member refuses the relayout
- **WHEN** a governance scope selects a page by path before the relayout and would not select it after
- **THEN** `--plan` reports the scope with its counts and sample ids
- **AND** `--apply` refuses and no page moves

#### Scenario: An existing path protection or exact release would change
- **WHEN** a move would change RAW or lifecycle protection, or change a path or bytes that an active release binds
- **THEN** `--plan` reports the affected file and approval where applicable
- **AND** `--apply` refuses before writing the pending marker

#### Scenario: An offline move refuses an enrolled governance catalog
- **WHEN** an owner applies a relayout to a store-mode vault that has an enrolled governance catalog
- **THEN** the command reports the canonical store's catalog refusal
- **AND** it leaves the layout and the store revision unchanged

#### Scenario: Verification spans one store revision
- **WHEN** a write advances the store between the backup comparison and fresh derivation
- **THEN** `--verify` refuses and directs the owner to run verification again

#### Scenario: A path ref to a renamed page must become an id ref
- **WHEN** a governance scope names a page by path ref and the relayout renames that page
- **THEN** `--plan` lists the ref as needing an id ref
- **AND** `--apply` refuses until the operator converts it

#### Scenario: A moved video keeps its frames' scopes
- **WHEN** the relayout moves a video and its scene frames, and each frame's `parent_media` names the video
- **THEN** each frame's `parent_media` names the moved video
- **AND** each frame still inherits the video's scopes

#### Scenario: A top-level name collision refuses the relayout
- **WHEN** a foreign top-level folder outside the old wrapper has the name of an area and `--apply` runs
- **THEN** the relayout refuses and names the folder
- **AND** the error says that renaming or removing that entry lifts the refusal
- **AND** no page moves

#### Scenario: Renaming the clashing entry lifts the refusal
- **WHEN** the owner renames or removes the clashing top-level entry and `--apply` runs again
- **THEN** the relayout no longer refuses for that entry

#### Scenario: A crash leaves a vault that resumes or reverts
- **WHEN** the process stops after the store change commits and before the marker clears
- **THEN** the service start and every CLI read refuse and name `--apply` and `--revert`
- **AND** `--apply` completes the remaining steps and clears the marker

#### Scenario: A lost class keeps readers out
- **WHEN** a page inherited a sensitivity class before the move and does not hold it after the derivation
- **THEN** `--apply` refuses, names the page and names `--revert`
- **AND** a later `--apply` on the same build repeats the refusal
- **AND** the service start and every CLI read refuse until `--revert` finishes

#### Scenario: A lost class on a file keeps readers out
- **WHEN** an image or a video held a sensitivity class through a page before the move and does not hold it after the derivation
- **THEN** `--apply` refuses and names the file

#### Scenario: An added class does not stop the move
- **WHEN** a page holds a sensitivity class after the derivation that it did not hold before the move
- **THEN** the move completes
- **AND** the result gives the number of added classes and names the page

#### Scenario: The revert of an interrupted move compares with the classes from before it
- **WHEN** an interrupted move to `root` lost a class and the owner runs `--revert`
- **THEN** the revert compares with the classes from before the forward move
- **AND** the page holds the class again, and the result names it
- **AND** the vault is readable in `nested`

#### Scenario: A stop before the commit locks no vault
- **WHEN** a move stops after it wrote the marker and before its store change committed, and the store revision has changed since
- **THEN** the service start refuses while the marker stands
- **AND** the command toward the old layout removes the marker and leaves the vault readable there
- **AND** the command toward the new layout starts a new move

#### Scenario: A stopped revert of an unfinished move gives that move back
- **WHEN** the revert of an unfinished move to `root` stops before its own store change committed
- **THEN** `--apply` finishes the move to `root`
- **AND** `--revert` moves the vault back to `nested`

#### Scenario: An edit after the service stopped refuses the move
- **WHEN** another program changes a page file after the service stopped, and `--apply` or `--revert` runs with no marker
- **THEN** the command refuses before it writes a marker, and the error names the file
- **AND** the service can start and take the edit in

#### Scenario: A policy file that changed behind the marker is named
- **WHEN** another program changes a policy file in `_Governance/` behind the marker
- **THEN** the error names that file and says to put it back from the copy of the vault tree

#### Scenario: A file that the projector cannot write is named
- **WHEN** the file system refuses the write of a moved page behind the marker
- **THEN** the error names that file and a repair that needs no running service
- **AND** the same command completes the move once the write succeeds

#### Scenario: An edit behind the marker locks no vault
- **WHEN** another program changes a page file that a committed move did not write yet
- **THEN** the next run refuses, and the error names the file and says to move it out of the vault
- **AND** after that the same command writes the stored version and finishes

#### Scenario: A policy file saved by rename is still the same entry
- **WHEN** another program replaces `_access.yaml` behind the marker with a file of the same content
- **THEN** the same command goes on
- **AND** when the content differs, the error names the file and says to put it back from the copy of the vault tree

#### Scenario: A page that does not derive locks no vault
- **WHEN** a page does not derive and no marker stands
- **THEN** `--apply` refuses before it writes a marker, and the error names the page
- **WHEN** a page does not derive after the commit of a move to `root`
- **THEN** `--apply` refuses and names `--revert`, and `--revert` returns the vault to `nested` with every class from before the move

#### Scenario: A move follows a revert
- **WHEN** a revert completed and the owner runs `--apply` again
- **THEN** no collection replica or marker of the reverted layout blocks the move

#### Scenario: Verification refuses a lost row that no page states
- **WHEN** the store lost an earlier reference to a unit, the review of a detached link or the record of what a file derives from
- **THEN** `--verify` refuses and names that row

#### Scenario: A missing root-layout governance folder refuses
- **WHEN** governance root resolution finds no root-layout `_Governance/` while the wrapper `_Governance/` exists
- **THEN** resolution refuses
- **AND** no page is treated as covered by an empty policy

#### Scenario: A build from before the layout record refuses the vault
- **WHEN** a build from before the layout record opens a relaid-out vault
- **THEN** it finds the replica copy at the old path and refuses with `VAULT_STORE_ELSEWHERE`
- **AND** it does not start in file mode

#### Scenario: A revert restores old paths and old link text
- **WHEN** `--revert` runs after a relayout
- **THEN** each continuing page returns to its recorded path
- **AND** each audited link span that the plan can prove is unchanged has its old text again

#### Scenario: A revert records the nested layout
- **WHEN** `--revert` runs after a relayout
- **THEN** the wrapper's `_Schema/vault-layout.yaml` says `nested` and the vault root's record is removed in the same store change
- **AND** resolution gives `nested`

#### Scenario: A revert keeps a link that a person edited
- **WHEN** a person edited a recorded link span after the relayout and `--revert` runs
- **THEN** that span keeps its current text

#### Scenario: A revert restores a link that names its page by title
- **WHEN** the relayout rewrote a link that named its page by title and `--revert` runs
- **THEN** the link gets its recorded text back when that title still names the same page
- **AND** otherwise it gets a new text that names the same page, and the revert does not refuse
- **AND** a link whose page was removed since stays as it is

#### Scenario: A revert places a later page by rule
- **WHEN** a page was created after the relayout and `--revert` runs
- **THEN** the page takes nested placement by rule
- **AND** its links take today's link form

#### Scenario: A held item refuses the relayout
- **WHEN** a held correction or held deletion exists and `--apply` runs
- **THEN** the relayout refuses, names the first held item, and says how to answer it
- **AND** for a page whose file is gone, the error says which answer removes the page
- **AND** no page moves

#### Scenario: A busy projection queue refuses the relayout
- **WHEN** projection intents are still queued and `--apply` runs
- **THEN** the relayout refuses
- **AND** no page moves

#### Scenario: A running service refuses the relayout
- **WHEN** the service is running and `--apply` runs
- **THEN** the relayout refuses
- **AND** no page moves

#### Scenario: Inactive store mode refuses the relayout
- **WHEN** the vault is in file mode and `--apply` runs
- **THEN** the relayout refuses
- **AND** no page moves

#### Scenario: A missing backup refuses the relayout
- **WHEN** no store backup exists and `--apply` runs
- **THEN** the relayout refuses
- **AND** no page moves

#### Scenario: Too little free disk refuses the relayout
- **WHEN** free disk space is smaller than the size of the store and `--apply` runs
- **THEN** the relayout refuses
- **AND** no page moves

### Requirement: A relayout names each file that the store does not hold
Before the marker, `--apply` and `--revert` SHALL refuse while the managed folder holds a page or binary that the store does not hold, and SHALL name up to 20 such files, their number and the repair. Behind the marker, a file that the plan did not read SHALL NOT stop the move, which SHALL report it and leave it as it is. A file that stands where the move took it from SHALL stop the command, which SHALL say where it goes: out of the vault, or to its new place when it can be the only good copy.

#### Scenario: A note that came after the service stopped is named
- **WHEN** another program adds a page or a binary to the managed folder after the service stopped, and `--apply` or `--revert` runs with no marker
- **THEN** the command refuses before it writes a marker, and the error names the file
- **AND** the error says to start the service so that it takes the file in, or to move the file out of the vault

#### Scenario: A file that comes behind the marker locks nothing
- **WHEN** another program adds a file to the managed folder, to the former wrapper or to a folder outside both behind the marker
- **THEN** the command completes the move, and the result names the file
- **AND** the file keeps its place and its bytes

#### Scenario: A file outside the managed folder goes behind the marker
- **WHEN** another program removes a file outside the managed folder behind the marker
- **THEN** the command completes the move, and the result names the file

#### Scenario: A file stands again at its place from before the move
- **WHEN** a file appears behind the marker at a path that the move took a file from
- **THEN** the error names that file and says to move it out of the vault
- **AND** the same command completes the move once the file is out

#### Scenario: A binary at its old place is the only good copy
- **WHEN** a binary stands at a path that the move took it from, and its new place does not hold the recorded bytes
- **THEN** the error says not to delete the binary and to move it to its new place

#### Scenario: A page that nobody has read yet is named by the verification
- **WHEN** another program added a page to the vault behind the marker, and `--verify` runs before the service starts
- **THEN** the error names that page and says to move it out of the vault

#### Scenario: A folder that blocks the next move is named
- **WHEN** a completed revert leaves a file in an area folder at the vault root
- **THEN** the result names that folder and says that the next `--apply` refuses until the owner moves it

### Requirement: Relayout places every page by rule
The relayout SHALL keep a page in an exempt or unregistered folder at its path relative to the managed root, so that only the wrapper segment drops. A `Notes/<X>` folder whose `<X>` names no registered area SHALL count as unregistered, so it keeps its `Notes/` level, and `--plan` SHALL list each such folder. A page directly in `Notes/` SHALL move to the managed root. The plan SHALL list the nested Notes hub under `retired_pages` when the vault has no sensitivity class scopes and the hub holds no class. Otherwise the hub SHALL keep `Notes/index.md` with its identity and inbound links. Every other generated navigation page directly in `Notes/` SHALL keep its folder too, and the plan SHALL list them under `kept_in_notes`. The relayout SHALL flatten each partition folder below the group level into the group folder, or into the area when the area has no group folder. It SHALL keep every fixed name, and SHALL give every existing derived name the form of the vault's resolved filename style, which is `title` by default in `root`, with the date prefix taken from the page's recorded date, unique across the vault. A page named after the file it describes SHALL keep its name: the page `<file name>.md` of any file, and the page `<stem>-notes.md` of an unprotected Markdown original. A Markdown original that carries its own type and title SHALL keep its name together with its `<file name>.md` page. `--plan` SHALL report two fixed names that would take a single path. `--apply` SHALL refuse and name any page that the plan cannot map to exactly a single new path, including those pages.

Content outside the old wrapper SHALL stay at its path and stay unmanaged: Exomem SHALL index it for search where it indexes it today and SHALL NOT write it. The layout record SHALL list each such top-level entry under `unmanaged`. `--plan` SHALL list each of them with its links into the managed tree, which the relayout cannot repoint. A top-level entry whose name is an area's, `index.md` or `log.md` SHALL refuse `--apply` until the owner renames or removes it.

#### Scenario: The plan lists outside content as unmanaged
- **WHEN** `--plan` runs on a vault with files and folders at the vault root outside the old wrapper
- **THEN** the plan lists each of them as unmanaged, with its links into the managed tree
- **AND** each keeps its path
- **AND** the plan writes nothing

#### Scenario: Outside content is never written
- **WHEN** a relayout applies and a Markdown file outside the old wrapper links to a page that moved
- **THEN** that file's bytes are unchanged
- **AND** the layout record lists its top-level entry under `unmanaged`

#### Scenario: A relayout flattens a partition folder
- **WHEN** a relayout plans the page `Notes/Research/Alpha/Churn drivers.md` below the wrapper, and `Research` is a registered compiled area
- **THEN** the page moves to `Research/Churn drivers.md`
- **AND** no project folder remains

#### Scenario: A relayout keeps a fixed name and renames a derived name
- **WHEN** a relayout plans an Evidence original and a page whose slug name is derived
- **THEN** the Evidence original keeps its filename
- **AND** the derived page takes the form of the resolved filename style, which is `title` by default

#### Scenario: A page directly in Notes moves to the vault root
- **WHEN** a relayout plans a page `Notes/<Name>.md` directly in the wrapper's `Notes/` folder
- **THEN** the page moves to `<Name>.md` at the vault root

#### Scenario: The relayout retires the Notes hub
- **WHEN** a relayout moves a `nested` vault with no sensitivity class scopes whose `Notes/index.md` hub holds no class, holds text that the owner wrote and has links from other pages
- **THEN** the store change removes the hub and keeps its exact bytes in the relayout's audit
- **AND** each link to the hub becomes plain text: its alias, or the link's target as written when it has no alias
- **AND** `--verify` accepts the removal and the new text as planned edits
- **AND** `--revert` restores the hub and each provably unchanged link, byte for byte

#### Scenario: The relayout refuses to retire a hub that belongs to a scope
- **WHEN** a scope includes the nested Notes hub
- **THEN** the plan reports the lost member
- **AND** apply refuses before writing the marker

#### Scenario: A vault with sensitivity class scopes keeps the hub in Notes
- **WHEN** a `nested` vault has sensitivity class scopes
- **THEN** the plan lists its Notes hub under `kept_in_notes` at `Notes/index.md`
- **AND** the kept hub keeps its identity and inbound links
- **AND** restricted reads still omit hand-written text and frontmatter from the listing
- **AND** restricted search does not return the hub's text

#### Scenario: An unregistered Notes folder keeps its path
- **WHEN** a relayout plans a page in `Notes/Scratch/` and no compiled type has the area `Scratch`
- **THEN** the page keeps the path `Notes/Scratch/<Name>.md` relative to the managed root
- **AND** `--plan` lists the `Notes/Scratch/` folder

#### Scenario: Pages outside the placement rules keep their folder
- **WHEN** a relayout plans a page in an exempt folder and a page with a partition folder below its group
- **THEN** the exempt page keeps its path relative to the managed root
- **AND** the partitioned page moves into its group folder

#### Scenario: A sidecar page keeps the name that binds it to its file
- **WHEN** the relayout plans a page named `<file name>.md` beside the file it describes, such as the page of a video or of a scene frame
- **THEN** the page keeps its name even when its title would rename it
- **AND** the file, the page, the folder `<file name>.frames/` and the frame pages keep their names, and only the managed folder prefix drops

#### Scenario: A companion page keeps the name that binds it to its original
- **WHEN** the relayout plans the page `<stem>-notes.md` beside an unprotected Markdown original `<stem>.md`
- **THEN** both keep their names, and only the managed folder prefix drops

#### Scenario: A Markdown original with its own title keeps its pair
- **WHEN** the relayout plans a Markdown original that carries its own type and title, beside its page `<file name>.md.md`
- **THEN** the original keeps its name and the page keeps `<file name>.md.md`

#### Scenario: A page the plan cannot map refuses the relayout
- **WHEN** the plan holds a page that it cannot map to exactly a single new path, such as two fixed names that would meet at a single path
- **THEN** `--plan` reports that page
- **AND** `--apply` refuses and names it, and no page moves
