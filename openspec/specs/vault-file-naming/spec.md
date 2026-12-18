# vault-file-naming Specification

## Purpose
A new page is named by its title unless the vault opts out with the `slug` style. Names stay safe for every filesystem and every wikilink, stay unique across case and Unicode form, and never change for an existing file. A Source keeps its dated slug name unless the vault chose a style; a dated note follows the style and keeps its date prefix. The doctor reports the style, and public replies lead with the title.

## Requirements

### Requirement: Vault-Level Filename Style

Exomem SHALL resolve a single filename style per vault rather than per call. The
style SHALL be one of `slug` (lowercase ASCII kebab-case, today's behaviour) or
`title` (the human title preserved, corrected for filesystem and link safety).
The default SHALL be `title` for a new compiled note and a new entity, and `slug`
SHALL remain available as the opt-out. A Source, whose name follows its capture
date, SHALL keep its dated slug name in a vault that sets no style. A note whose
name starts with a month, such as an experiment or a production log, SHALL follow
the default and keep its date prefix. An entity
follows the requirement "Entity Filenames Follow The Vault Naming Path".

Resolution order SHALL be: an explicit per-call `slug` argument, then
`EXOMEM_FILENAME_STYLE`, then the vault's `_Schema/project-keys.yaml` key, then
the built-in default. An explicit per-call `slug` SHALL keep its current strict
contract — lowercase ASCII kebab-case — under every style, because it is how a
caller pins a name it intends to link to.

A configured style that Exomem cannot use SHALL refuse the write with
`INVALID_SLUG`, naming the source, and SHALL NOT fall back to the default,
because the default would silently name pages in a style that the vault did not
choose. A style value that is not one of the known styles, is not a string, or is
empty, and a `project-keys.yaml` that cannot be opened or is not a mapping of keys,
all refuse. A `project-keys.yaml` whose text cannot be parsed SHALL NOT refuse a
write, because capturing a note or a Source matters more than a name in the vault's
own style: the write names the page in the default style and SHALL carry one
`FILENAME_STYLE_UNPARSEABLE` warning that names the file and the parse error. Only a
missing file, or a file with no style key, means "no style set". The environment
value, when set, applies without reading the file.

#### Scenario: A vault with no configuration names a new note by its title

- **WHEN** a note titled `Brûlerie Ötzberg` is written to a vault that sets no filename style anywhere
- **THEN** the file is named `Brûlerie Ötzberg.md`
- **AND** the stored title is `Brûlerie Ötzberg`

#### Scenario: A vault that chooses slug keeps today's names

- **GIVEN** a vault whose `project-keys.yaml` sets filename style `slug`
- **WHEN** a note is written with no explicit `slug`
- **THEN** the derived filename is the lowercase kebab slug of the title
- **AND** it is byte-identical to the name the same call produced before the default changed

#### Scenario: A Source keeps its dated slug name

- **WHEN** a Source is captured in a vault that sets no filename style
- **THEN** the file is named `<date>-<kebab slug of the title>.md`

#### Scenario: An experiment is named by its title after its date prefix

- **WHEN** an experiment started in May 2026 and titled `Brûlée Soak Trial` is written to a vault that sets no filename style
- **THEN** the file is named `2026-05-Brûlée Soak Trial.md`
- **AND** the stored title is `Brûlée Soak Trial`

#### Scenario: An experiment in a slug vault keeps its dated slug name

- **GIVEN** a vault whose `project-keys.yaml` sets filename style `slug`
- **WHEN** an experiment started in May 2026 and titled `Brûlée Soak Trial` is written
- **THEN** the file is named `2026-05-brulee-soak-trial.md`

#### Scenario: Title style preserves the title on disk

- **GIVEN** a vault configured with filename style `title`, or one that sets none
- **WHEN** a note titled `Exomem first-run defect inventory — issues 477 to 485` is written
- **THEN** the file is named `Exomem first-run defect inventory — issues 477 to 485.md`
- **AND** capitals, spaces, and the em dash are preserved

#### Scenario: An explicit slug still wins under title style

- **GIVEN** a vault configured with filename style `title`
- **WHEN** a caller passes `slug="quarterly-review"` alongside a different title
- **THEN** the file is named `quarterly-review.md`
- **AND** a non-kebab explicit slug is still rejected as invalid

#### Scenario: A style key that is no valid style refuses instead of taking the default

- **GIVEN** a vault whose `project-keys.yaml` sets `filename_style` to a list, a number or an empty value, or holds a document that is no mapping
- **WHEN** a note is written with no explicit `slug`
- **THEN** the write is refused with `INVALID_SLUG`
- **AND** the reason names `project-keys.yaml` and the value
- **AND** a vault with no `project-keys.yaml`, or one without the key, still takes the default

#### Scenario: A project-keys file that cannot be parsed names the page in the default style and says so

- **GIVEN** a vault whose `project-keys.yaml` is not valid YAML
- **WHEN** a note is written, or a Source is captured, with no explicit `slug`
- **THEN** the write succeeds and names the page in the default style
- **AND** the write carries one `FILENAME_STYLE_UNPARSEABLE` warning that names `project-keys.yaml` and the parse error
- **AND** the `vault.filename_style` doctor check fails

#### Scenario: Environment overrides the vault key

- **GIVEN** a vault whose `project-keys.yaml` sets filename style `title`
- **WHEN** `EXOMEM_FILENAME_STYLE=slug` is set in the environment
- **THEN** the derived filename is the kebab slug

### Requirement: Filesystem-Safe Title Names

Under `title` style, a derived filename SHALL be safe on Windows, macOS and Linux alike, and safe as a wikilink target, by applying the union of their restrictions everywhere. Exomem SHALL remove the characters `< > : " / \ | ? *`, control characters and trailing dots or spaces, replace each of `# [ ] ^ |` with a space, fall back to the slug style for a title with no usable name, cut the name under the filename byte cap, and normalise the result to NFKC.

#### Scenario: Reserved characters are removed, not transliterated

- **GIVEN** a vault configured with filename style `title`
- **WHEN** a note titled `Q3: revenue / margin — what "held"?` is written
- **THEN** the filename contains no `:`, `/`, `"` or `?` character
- **AND** the words, spaces and em dash that surrounded them are preserved

#### Scenario: A reserved device name falls back to the slug style

- **GIVEN** a vault configured with filename style `title`
- **WHEN** a note titled `NUL` is written
- **THEN** the filename is the slug `nul.md`, not `NUL.md`
- **AND** the note is created successfully

#### Scenario: A title that sanitises away still produces a file

- **GIVEN** a vault configured with filename style `title`
- **WHEN** a note whose title consists only of reserved characters is written
- **THEN** the filename falls back to the slug style
- **AND** the write succeeds rather than failing

#### Scenario: Link-breaking characters are replaced and edge characters dropped

- **GIVEN** a vault configured with filename style `title`
- **WHEN** a note titled `.Plan [v2] #3 ^a|b. ` is written
- **THEN** each of `# [ ] ^ |` is replaced with a space and the leading dot is dropped
- **AND** a trailing dot or space and every control character are removed

#### Scenario: A reserved device name has no usable name

- **GIVEN** a title that resolves to `CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9` or `LPT1`-`LPT9`
- **THEN** the note falls back to the slug style
- **AND** the slug `nul.md` stays reserved on Windows, which this capability does not rename

#### Scenario: A name authored on one platform opens on another

- **WHEN** any note is written under `title` style on any supported platform
- **THEN** the resulting filename is representable on Windows, macOS and Linux

#### Scenario: Full-width punctuation becomes its plain form in the filename

- **GIVEN** a vault configured with filename style `title`
- **WHEN** a note titled `検索の失敗：再現（２回目）！` is written
- **THEN** the filename is `検索の失敗 再現(2回目)!.md`, a name that NFKC leaves unchanged
- **AND** the stored title is `検索の失敗：再現（２回目）！`

### Requirement: A Changed Filename Is Reported

Exomem SHALL store the title exactly as given. When the file name that a write
finally uses differs from the title (in NFC), the write SHALL carry one
`FILENAME_ADJUSTED` warning. The warning SHALL be built where the final name is
known, after any collision number is added, and SHALL name that name: it is the
stem that a link resolves by. It SHALL say whether characters were changed, a
trailing dot or space was removed, the name was cut, or a number was added. The
name counts as cut only when the length cap shortened it. It SHALL name the file
by its name, never by a storage path.

#### Scenario: A link character is replaced and the write says so

- **GIVEN** a vault that sets no filename style
- **WHEN** a note titled `Plan #3 [draft]` is written
- **THEN** the file is named `Plan 3 draft.md`
- **AND** the stored title is `Plan #3 [draft]`
- **AND** exactly one `FILENAME_ADJUSTED` warning names `Plan 3 draft` and says that characters were changed
- **AND** a wikilink to `Plan 3 draft` resolves to the page

#### Scenario: A character that the file-name rules remove is reported

- **WHEN** a note titled `Plan | B` is written
- **THEN** the file is named `Plan B.md`
- **AND** one `FILENAME_ADJUSTED` warning names `Plan B`

#### Scenario: A second page with the same name is reported by its own name

- **GIVEN** a note titled `Plan #3 [draft]` is stored as `Plan 3 draft.md`
- **WHEN** a second note with that title is written
- **THEN** the file is named `Plan 3 draft-2.md`
- **AND** its `FILENAME_ADJUSTED` warning names `Plan 3 draft-2` and says that a number was added
- **AND** a wikilink to `Plan 3 draft-2` resolves to the second page

#### Scenario: A removed trailing dot is not reported as a cut

- **WHEN** a note titled `Quarterly plan.` is written
- **THEN** the file is named `Quarterly plan.md`
- **AND** the `FILENAME_ADJUSTED` warning says that a trailing dot or space was removed
- **AND** the warning does not say that the name was shortened

#### Scenario: A very long title is cut under the byte cap

- **WHEN** a note whose title is longer than the byte cap allows is written
- **THEN** the filename is at most 200 bytes
- **AND** the warning says the name was shortened

#### Scenario: A collision number counts toward the byte cap

- **GIVEN** a note whose title makes a file name of 197 bytes exists
- **WHEN** a second note with the same title is written
- **THEN** the title part is cut at a character so that the name, the number and `.md` are at most 200 bytes
- **AND** the warning says that the name was shortened and a number was added

#### Scenario: A date prefix counts toward the byte cap

- **WHEN** an experiment is written whose title fits the byte cap alone but not beside its `YYYY-MM-` prefix
- **THEN** the title part is cut so that the whole filename is at most 200 bytes
- **AND** the warning says the name was shortened

#### Scenario: A clean name carries no warning

- **WHEN** a note titled `Brûlerie Ötzberg` is written
- **THEN** the write carries no `FILENAME_ADJUSTED` warning

### Requirement: Doctor Reports The Filename Style

`exomem doctor` SHALL report the filename style in force and its source: the
environment, the vault's `project-keys.yaml`, or the default. A configured value
that Exomem cannot use, and a `project-keys.yaml` that cannot be parsed, SHALL
appear as a failed check that names the source, not as an error from the command.

#### Scenario: The report names the style and where it came from

- **GIVEN** a vault that sets no filename style
- **WHEN** `exomem doctor` runs
- **THEN** the report says new pages are named in the `title` style, from the default

#### Scenario: A malformed style key is a failed check

- **GIVEN** a vault whose `project-keys.yaml` sets `filename_style` to a list
- **WHEN** `exomem doctor` runs
- **THEN** the `vault.filename_style` check fails and says that the value in `project-keys.yaml` is not one of the styles

### Requirement: Case-Insensitive Collision Detection

Because `title` style preserves capitals, two titles can differ only by case, and two names can differ only by a compatibility character such as a full-width bracket. Exomem SHALL detect a collision with an existing file, by case folding and NFKC normalisation, before writing, and SHALL disambiguate through the mechanism the `slug` style uses. A write never overwrites an unrelated note and never leaves two notes that one path cannot tell apart.

#### Scenario: Titles differing only by case do not overwrite each other

- **GIVEN** a vault configured with filename style `title` containing `Budget Review.md`
- **WHEN** a note titled `budget review` is written
- **THEN** the existing file's content is unchanged
- **AND** the new note is written under a disambiguated name

#### Scenario: A title that NFKC folds onto an existing name is numbered

- **GIVEN** a `nested` vault configured with filename style `title` containing `検索の失敗（再現）.md`
- **WHEN** a note titled `検索の失敗（再現）` is written
- **THEN** the new note is written as `検索の失敗(再現)-2.md`
- **AND** both notes stay readable by their paths, because no folder holds two names with one NFKC form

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

### Requirement: A New Name Does Not Take A Live Page's Title

A stem match beats a title match when a bare wikilink resolves. In `title` style,
a page whose file is named by its old slug still holds its title, so a new page
named by the same title would take over every bare link to that title. When a new
page's name is chosen, Exomem SHALL count a live page's title (in NFC, stripped and
lower-cased) as taking that stem, and the new page SHALL take the collision number, so
that a bare link finds no stem match and reaches the title step, which reports the
duplicate as ambiguous. The lookup SHALL NOT add a vault scan to a write. It
SHALL read the writer snapshot that the write builds for its own links, when it
builds one, and otherwise the title index that a running process already holds.
A write that finds neither names the page from its folder alone, and SHALL carry
one `title_check_unavailable` warning that says the title check could not run and
the name came from its folder alone. A managed service that finds no resident
index SHALL start one background rebuild, so the next write is checked; a
one-shot command SHALL NOT. An entity SHALL follow the same rule, answered from
the writer snapshot that it builds after its refusals: a name that is free as a
file but is another page's title takes the collision number, and an entity file
that already exists still refuses with `ENTITY_EXISTS`. An explicit per-call
`slug`, a vault in the `slug` style, and a note whose name a draft token or an
adoption plan froze SHALL NOT be moved by a live title and SHALL NOT carry the
warning. A title SHALL count only when the page that holds it is visible to the
writer, by the filter that the writer's own links resolve over, so a restricted
writer names its page as if the withheld pages were absent. In a mixed vault, a
restricted writer's new page can therefore take the stem of a withheld, slug-named
page's title, and the owner's bare title link to that page then moves.

#### Scenario: A new page does not take over a link to an older page with its title

- **GIVEN** a page titled `Brûlerie Ötzberg` stored under its old slug `brulerie-otzberg.md`, and a running process that holds the title index
- **WHEN** a second note titled `Brûlerie Ötzberg` is written in `title` style
- **THEN** the second file is named `Brûlerie Ötzberg-2.md`
- **AND** its `FILENAME_ADJUSTED` warning names `Brûlerie Ötzberg-2` and says that a number was added
- **AND** a bare link to `Brûlerie Ötzberg` is reported as matching two files by title, and is not moved to the second page

#### Scenario: A process without a title index names the page from its folder and says so

- **GIVEN** a page titled `Brûlerie Ötzberg` stored under its old slug, and a one-shot process that holds no title index
- **WHEN** a second note with that title and no links is written
- **THEN** the write builds no title index and scans no vault
- **AND** the file is named `Brûlerie Ötzberg.md`
- **AND** the write carries a `title_check_unavailable` warning that says the name came from its folder alone
- **AND** no background rebuild starts

#### Scenario: A managed service that finds no index starts the rebuild

- **GIVEN** a managed service whose title index was dropped
- **WHEN** a note with no links is written
- **THEN** the write carries the `title_check_unavailable` warning
- **AND** one background rebuild starts, so the next write is checked

#### Scenario: A note with links is checked by the snapshot that its links need

- **GIVEN** a page titled `Brûlerie Ötzberg` stored under its old slug, and a process that holds no title index
- **WHEN** a second note with that title is written with a link in its body
- **THEN** the file is named `Brûlerie Ötzberg-2.md`
- **AND** the write carries no `title_check_unavailable` warning
- **AND** the write builds one writer snapshot, which serves both the link and the title check

#### Scenario: A write that names nothing by a title carries no title check warning

- **GIVEN** a process that holds no title index
- **WHEN** a note is written with an explicit `slug`, or in a vault in the `slug` style
- **THEN** the write carries no `title_check_unavailable` warning

#### Scenario: An entity does not take the stem of an older page with its title

- **GIVEN** a page titled `Brûlerie Ötzberg` stored under its old slug, with or without a resident title index
- **WHEN** an entity named `Brûlerie Ötzberg` is created
- **THEN** the entity file is named `Brûlerie Ötzberg-2.md`
- **AND** the write carries no `title_check_unavailable` warning
- **AND** a bare link to `Brûlerie Ötzberg` is reported as matching two files by title

#### Scenario: A restricted writer names its page as if a withheld title were absent

- **GIVEN** a page titled `Hidden Plan` that a policy withholds from the writer
- **WHEN** the restricted writer writes a note with a link, or creates an entity, named `Hidden Plan`
- **THEN** the file is named `Hidden Plan.md`, with the same warnings as in a vault without the withheld page
- **AND** the owner who writes the same name gets `Hidden Plan-2.md`

#### Scenario: A refused entity write builds no writer snapshot

- **GIVEN** an entity named `Brûlerie Ötzberg` exists
- **WHEN** an entity named `brûlerie ötzberg` is created
- **THEN** the write is refused with `ENTITY_EXISTS`
- **AND** the write builds no writer snapshot

### Requirement: Derived-Name Length Is Capped

Two fixed caps SHALL bound a derived file name, and no vault setting SHALL change
either. A name derived from a title SHALL be cut to 100 characters, on a word
boundary. The whole file name, with its date prefix, collision number and
extension, SHALL be at most 200 bytes; the title part is the only part that
shrinks, and it is cut at a character. A cut name cannot be re-derived from the
title, so it is the name a caller must link to. Under `title` style the
`FILENAME_ADJUSTED` warning above reports it.

#### Scenario: A long title is cut on a word boundary

- **WHEN** a note whose title is longer than 100 characters is written
- **THEN** the derived name is at most 100 characters and ends on a whole word
- **AND** the response carries a warning naming the resulting name

#### Scenario: No vault key moves the cap

- **WHEN** a vault's `project-keys.yaml` carries any length setting
- **THEN** derived names are still capped at 100 characters and 200 bytes

### Requirement: An Adoption Plan Keeps The Vault Style On A Taken Name

A note that an adoption plan names, where its target is already taken or already
planned, SHALL be named through the same path as a live write: the vault's style
and then the collision number. The plan SHALL freeze that number with the target,
and applying the plan SHALL land the note at the frozen target.

#### Scenario: Three files with one title are planned as a numbered family

- **GIVEN** a vault that sets no filename style
- **WHEN** an adoption plan covers three files whose title is `Entry`
- **THEN** the planned notes are `Entry.md`, `Entry-2.md` and `Entry-3.md`
- **AND** applying the plan creates those three files
- **AND** each numbered note carries the `FILENAME_ADJUSTED` warning that a live write would carry

#### Scenario: A slug vault plans the slug family

- **GIVEN** a vault configured with filename style `slug`
- **WHEN** an adoption plan covers three files whose title is `Entry`
- **THEN** the planned notes are `entry.md`, `entry-2.md` and `entry-3.md`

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

### Requirement: Entity Filenames Follow The Vault Naming Path

Exomem SHALL derive an entity page's filename through the same vault naming path
as a compiled note. The filename SHALL keep the name as written, including
diacritics, case and punctuation, after the removals under "Filesystem-Safe Title
Names". The entity's title SHALL be stored as given. An entity SHALL follow the vault's
filename style, which is `title` unless the environment or the vault configures
`slug`. An explicit `slug` argument SHALL name the file under every style.

#### Scenario: A name keeps its diacritics and case on disk

- **WHEN** an entity named `Brûlerie Ötzberg` is created in a vault that sets no style
- **THEN** the file is named `Brûlerie Ötzberg.md`
- **AND** the entity's title is `Brûlerie Ötzberg`

#### Scenario: Reserved characters are removed from an entity filename

- **WHEN** an entity named `Draft: A/B plan? <v2>` is created
- **THEN** the filename contains none of `:`, `/`, `?`, `<` or `>`
- **AND** the entity's title is stored as given

#### Scenario: An NFD name is written as NFC

- **WHEN** an entity name arrives in decomposed Unicode form
- **THEN** the filename is the NFC form of that name

### Requirement: Entity Creation Refuses A Filename Clash

Entity creation SHALL refuse a name when the destination folder already holds a
leaf that equals the derived name after case folding and NFKC normalisation. The
refusal SHALL be `ENTITY_EXISTS`, SHALL name the page that holds the name, and
SHALL leave that page unchanged. A refusal because another entity holds the title
or an alias SHALL name that entity too. An agent on the public tool shape SHALL see
each such page named by its title and `id`, never by its storage path.

#### Scenario: Two titles that map to one file do not overwrite each other

- **GIVEN** an entity named `Orbit Lab` exists
- **WHEN** an entity named `orbit lab?` is created in the same folder
- **THEN** the call is refused with `ENTITY_EXISTS`
- **AND** the existing page's bytes are unchanged

#### Scenario: An existing compatibility spelling holds the entity filename

- **GIVEN** an entity file named `Orbit （Lab）.md` exists
- **WHEN** an entity named `Orbit (Lab)` is created in the same folder
- **THEN** the call is refused with `ENTITY_EXISTS`
- **AND** the existing page's bytes are unchanged

#### Scenario: A refused alias names the page that holds it

- **GIVEN** an entity answers to the alias `Vexa`
- **WHEN** another entity is created with that alias through the public tool shape
- **THEN** the call is refused with `ENTITY_EXISTS`
- **AND** the refusal names the holder by its title and an `id` that opens it, with no storage path

### Requirement: A Public Page Read And An Entity Candidate Lead With The Title

On the public tool shape, a page read and each resolve-entity candidate SHALL
lead with the page title and carry the handles that every tool accepts (`id`, and
`ref` where the page has one). The storage path SHALL stay at the top level, where
clients read it. A page whose bytes cannot be read, so that it has no handle,
SHALL be returned as it was.

#### Scenario: A page read leads with the title and its id opens the page

- **WHEN** an agent reads a page through `read_page`
- **THEN** the reply starts with the page title and carries `id`
- **AND** the path stays at the top level
- **AND** passing that `id` or `ref` to `read_page` returns the same page

#### Scenario: A resolve-entity candidate leads with the title

- **WHEN** an agent resolves an entity name through `connect_memory`
- **THEN** each candidate starts with the entity title and carries `id` and `ref`
- **AND** the candidate keeps its `path`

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
