# vault-file-naming Specification Delta

## ADDED Requirements

### Requirement: An existing name that NFKC makes unsafe stays reachable

When the NFKC form of an existing file name breaks the path rules without adding a separator, and its NFC form is a valid name, such as a full-width colon, Evermatter SHALL find the file by its NFC form. It SHALL read, find, edit and list the page by path, id and title in either vault mode, and a migration and the governed catalog SHALL carry it. Every writer that takes a path, except the evidence writer, SHALL refuse such a name for a new file or folder, a recovery to a chosen path included.

#### Scenario: An older page named with a full-width colon is reached by every route

- **GIVEN** a file vault that holds a page `Plan：notes.md` titled `Plan：notes`
- **WHEN** an agent reads it by its path, its id and its title, searches for its words, edits it and lists its folder
- **THEN** each read returns the page, the search finds it, the edit lands in `Plan：notes.md`, and the listing names it
- **AND** no file named `Plan notes.md` appears

#### Scenario: A folder whose name folds to a trailing dot is reached

- **GIVEN** a folder `Phase ⒈` that holds a page `brief.md`
- **WHEN** an agent lists the folder's parent and reads the page by its path
- **THEN** the listing names `Phase ⒈` and the read returns the page

#### Scenario: A migration carries the page into the store

- **GIVEN** a file vault that holds a page `Plan：notes.md`
- **WHEN** the vault migrates to a store vault
- **THEN** the store holds the page at `Plan：notes.md`
- **AND** a read and a listing in the store vault return it

#### Scenario: The governed catalog carries the page

- **GIVEN** a vault that holds a page `Plan：notes.md` under the managed folder
- **WHEN** the owner migrates its governance to the catalog, edits the page, and prepares a policy change
- **THEN** the migration catalogs the page, and the policy change reads it with no unhandled error

#### Scenario: A writer still refuses a new name with such a character

- **WHEN** a caller creates a file at a new path whose name holds a full-width colon, or creates a folder `Fold：x`
- **THEN** the write is refused, and the refusal names the safe name, such as `Fold x`
- **AND** no file or folder with that name or its NFKC form appears

#### Scenario: A recovery to a new name with such a character is refused

- **GIVEN** a page in the Trash
- **WHEN** a caller recovers it to `Launch：notes.md`, or into a new folder `Stage ⒉`
- **THEN** the recovery is refused with `UNSAFE_PATH`, naming `Launch notes.md` or the folder
- **AND** a recovery to the page's own former path restores it

### Requirement: Moving such a page onto its own path gives it a safe name

A move of such a page onto its own path SHALL rename it by the new-note name rule applied to its file name's stem, keeping the suffix. It SHALL number that name by the vault-wide rule, as `Plan notes (2).md`, when a bare link to it reaches another page by a file name or prior name anywhere, or a title the caller can see. It SHALL keep the page id, rewrite its links and report both names. Another move to such a name SHALL be refused, naming the safe name. Evermatter SHALL NOT rename a folder.

#### Scenario: The move renames the page and keeps its links

- **GIVEN** a page `Plan：notes.md` and a page that links to it with `[[Plan：notes]]`
- **WHEN** a caller moves `Plan：notes.md` onto its own path
- **THEN** the page is named `Plan notes.md` and keeps its id, its title and its body
- **AND** the reply reports `Plan：notes.md -> Plan notes.md`
- **AND** the link reads `[[Plan notes]]`

#### Scenario: A taken safe name gives the page a number

- **GIVEN** a page `Plan：notes.md` and another page `Plan notes.md`
- **WHEN** a caller moves `Plan：notes.md` onto its own path
- **THEN** the page is named `Plan notes (2).md`
- **AND** the other page keeps its bytes

#### Scenario: Another page's title holds the safe name

- **GIVEN** a title-style or a slug-style vault
- **AND** a page `Plan：notes.md` and a page `planning-guide.md` titled `Plan notes` that a link `[[Plan notes]]` reaches
- **WHEN** a caller moves `Plan：notes.md` onto its own path
- **THEN** the page is named `Plan notes (2).md`
- **AND** `[[Plan notes]]` still reaches `planning-guide.md`

#### Scenario: A page in another folder holds the safe name

- **GIVEN** a page `Insights/Plan：notes.md` and a page `Plan notes.md` in another folder that a link `[[Plan notes]]` reaches
- **AND** that folder is in the managed folder, outside it, such as `Reference/`, or unmanaged in a `root` vault
- **WHEN** a caller moves `Plan：notes.md` onto its own path
- **THEN** the page is named `Insights/Plan notes (2).md`
- **AND** `[[Plan notes]]` still reaches the other page

#### Scenario: A page that left the safe name still answers to it

- **GIVEN** a page `Insights/Plan：notes.md`, and a page moved from `Patterns/Plan notes.md` that `[[Plan notes]]` still reaches
- **WHEN** a caller moves `Plan：notes.md` onto its own path
- **THEN** the page is named `Insights/Plan notes (2).md`
- **AND** `[[Plan notes]]` still reaches the moved page

#### Scenario: A move to a new name with such a character is refused

- **WHEN** a caller moves a page to `Rollout：plan.md`, in a file vault or a store vault
- **THEN** the move is refused with `INVALID_PATH`
- **AND** the refusal names `Rollout plan.md`

#### Scenario: A page in such a folder names the folder

- **GIVEN** a page `brief.md` in a folder `Phase ⒈`
- **WHEN** a caller moves the page onto its own path
- **THEN** the move is refused with `INVALID_PATH`
- **AND** the refusal names `Phase ⒈` and says to rename it on disk or move the page to another folder

### Requirement: A write on such a page names the rescue

An overwrite or a supersession of such a page SHALL be refused with `UNSAFE_PATH`, naming the move onto its own path, and so SHALL an append in a file vault. A delete SHALL be refused so only when the path rules refuse its Trash name, as for `Plan：notes.md` or a folder `Phase ⒈`; a folder's refusal says to rename it on disk. Source custody and the append-only trees SHALL refuse before the name does.

#### Scenario: A delete, an append and an overwrite name the rescue

- **GIVEN** a file vault that holds a page `Plan：notes.md`
- **WHEN** a caller deletes it, appends to it or overwrites it
- **THEN** each write is refused with `UNSAFE_PATH`
- **AND** the refusal says to move the page onto its own path
- **AND** the page keeps its bytes

#### Scenario: A supersession names the rescue

- **GIVEN** a file vault that holds a page `Plan：notes.md`
- **WHEN** a caller supersedes it
- **THEN** the supersession is refused with `UNSAFE_PATH`, saying to move the page onto its own path
- **AND** after that move, the supersession of `Plan notes.md` lands

#### Scenario: Custody answers before the name

- **GIVEN** a page `Draft：held.md` in `Sources/` that capture custody holds
- **WHEN** a caller moves it onto its own path or deletes it
- **THEN** each write is refused with `SOURCE_ERASE_REQUIRED`
- **AND** the page keeps its name and its bytes

#### Scenario: A delete in such a folder goes to the Trash

- **GIVEN** a page `brief.md` in a folder `Phase ⒈`
- **WHEN** a caller deletes the folder, and then the page
- **THEN** the folder's delete is refused with `UNSAFE_PATH`, saying to rename the folder on disk
- **AND** the page goes to the Trash

#### Scenario: A store vault appends to the page under its name

- **GIVEN** a store vault that holds a page `Plan：notes.md`
- **WHEN** a caller appends to it
- **THEN** the append lands in `Plan：notes.md`

#### Scenario: The tree rule answers before the name

- **GIVEN** a page `Receipt：scan.md` in `Evidence/` and a page `Draft：copy.md` in `Sources/`
- **WHEN** a caller deletes or overwrites either page, or appends to `Draft：copy.md`
- **THEN** each write is refused with `APPEND_ONLY`
- **AND** a move of another page to `Sources/Moved：copy.md` is refused with `APPEND_ONLY`
- **AND** an append to `Receipt：scan.md` names the move, which renames it `Receipt scan.md` within `Evidence/`

### Requirement: A listing and a migration count the names that no door opens

A listing that leaves out an entry whose name the path rules refuse as written, such as a literal colon or a trailing dot or space, SHALL say how many it left out and why, beside its other omissions, without naming them. A paged listing SHALL count each on one page. It SHALL NOT count a name that may spell a protected path as Windows reads it. A migration to a store vault SHALL count each such file or folder as an `unsafe-name` skip.

#### Scenario: A listing counts the names it leaves out

- **GIVEN** a folder that holds a file `Ratio:draft.md`, a folder `Old drafts.` and a file `Split＼name.md`
- **WHEN** an agent lists the folder
- **THEN** the outcome says that the listing leaves out 2 entries whose names break the file-name rules
- **AND** the outcome also says that 1 entry could not be opened
- **AND** neither `Ratio:draft.md` nor `Old drafts.` appears in the reply

#### Scenario: A paged listing counts a name once

- **GIVEN** a folder that holds a file `b:draft.md` among other pages
- **WHEN** an agent lists the folder page by page with a cursor
- **THEN** exactly one page says that the listing leaves out 1 entry

#### Scenario: A listing does not count an alias of a protected folder

- **GIVEN** a folder `_Governance.` beside the protected `_Governance` folder
- **WHEN** an agent lists their parent folder
- **THEN** the reply has no outcome about left-out entries

#### Scenario: A migration reports the file it leaves out

- **GIVEN** a file vault that holds a file `Ratio:draft.md`
- **WHEN** the vault migrates to a store vault
- **THEN** the migration report counts 1 `unsafe-name` skip

## MODIFIED Requirements

### Requirement: Existing note paths keep their identity

File reads, edits, and deletes SHALL resolve one NFKC filename match within the requested folder. When a name's NFKC form breaks the path rules without adding a path separator and its NFC form is a valid name, they SHALL resolve its NFC match instead; a delete whose Trash name the path rules refuse SHALL refuse that match, naming the move that renames it. They SHALL refuse ambiguous matches. An in-place rename SHALL fold the new filename and retain the existing folder's spelling.

#### Scenario: An existing note in a compatibility-spelled folder is trashed

- **GIVEN** two folders whose names have the same NFKC form
- **WHEN** a caller trashes a note from one of those folders
- **THEN** the note travels to the Trash path in the preview and receipt
- **AND** recovery puts the note back at the original path
- **AND** the other folder and its files stay intact

#### Scenario: A filename gains a path separator when it folds

- **WHEN** a permitted listing encounters a filename whose NFKC form adds a path separator
- **THEN** the listing gives a partial outcome
- **AND** it reports the skipped name in `diagnostics.skipped_entries` when it can disclose that name
- **AND** overview reports that such omissions made its counts partial
- **AND** attempts to read or edit the name ask the caller to rename it on disk

#### Scenario: A name that NFKC makes unsafe resolves by its NFC form

- **GIVEN** a page `Plan：notes.md`, whose NFKC form holds a colon
- **WHEN** a caller reads, edits or deletes `Plan：notes.md`
- **THEN** the read and the edit resolve `Plan：notes.md`
- **AND** the delete is refused with `UNSAFE_PATH`, naming the move onto its own path

### Requirement: No Existing File Is Renamed

This capability SHALL govern the derivation of new filenames, and of the safe name that a caller's move of a page onto its own path gives a name that NFKC makes unsafe. Changing a vault's filename style SHALL NOT rename, move, or rewrite any file already on disk, and SHALL NOT alter any wikilink already written, so no link that resolves before the change stops resolving after it. This capability SHALL rename an existing file only when a caller moves the page onto its own path.

#### Scenario: Switching style leaves the vault untouched

- **GIVEN** a vault of existing notes written under `slug` style
- **WHEN** the vault is reconfigured to `title` style
- **THEN** no existing file is renamed and no existing link target is rewritten
- **AND** subsequently written notes use the new style

#### Scenario: A mixed vault resolves links under both styles

- **GIVEN** a vault containing notes named under both styles
- **WHEN** a wikilink is resolved by frontmatter title
- **THEN** it resolves regardless of which style named the target file
