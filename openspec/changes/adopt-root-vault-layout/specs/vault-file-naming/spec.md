## MODIFIED Requirements

### Requirement: Case-Insensitive Collision Detection

Evermatter SHALL detect a collision within a folder by case folding and NFKC normalisation before writing. A `nested` vault SHALL number the new file through the mechanism the `slug` style uses. A `title` name in a `root` vault follows the `vault-layout` requirement "Derived names are unique across the vault" and its numbering rule. Entity creation follows "Entity Creation Refuses A Filename Clash" for a filename already held in the destination folder.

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

#### Scenario: A root vault numbers a colliding title name with a suffix in brackets

- **GIVEN** a `root` vault whose `Insights/` folder holds `Garden Plan.md`
- **WHEN** a writer with full visibility writes a note titled `garden plan` to another area
- **THEN** the existing file's content is unchanged
- **AND** the new note is named `garden plan (2).md`

### Requirement: No Existing File Is Renamed

This capability SHALL govern the derivation of new filenames only, in both
layouts. Changing a vault's filename style SHALL NOT rename, move or rewrite any
file already on disk, and SHALL NOT alter a wikilink already written. A retitle
SHALL NOT rename a file or repoint a link. This requirement is the single
statement of the retitle rule. The one exception is the relayout of the
`vault-layout` capability, which moves a vault to the `root` layout.

#### Scenario: Switching style leaves the vault untouched

- **GIVEN** a vault of existing notes written under `slug` style
- **WHEN** the vault is reconfigured to `title` style
- **THEN** no existing file is renamed and no existing link target is rewritten
- **AND** subsequently written notes use the new style

#### Scenario: A mixed vault resolves links under both styles

- **GIVEN** a vault containing notes named under both styles
- **WHEN** a wikilink is resolved by frontmatter title
- **THEN** it resolves regardless of which style named the target file

#### Scenario: A retitle keeps the file name

- **WHEN** a governed write changes the title of a page with a derived name, in a `root` vault or a `nested` vault
- **THEN** the page keeps its path
- **AND** no link is repointed

#### Scenario: An outside edit to a title keeps the file name

- **WHEN** a person edits a page's title in an editor and the outside-edit import records the edit as a governed write
- **THEN** the page keeps its path

#### Scenario: A style change renames nothing in either layout

- **WHEN** the filename style of a vault of either layout changes and a governed write then edits a page whose name was derived under the earlier style
- **THEN** the page keeps its path
- **AND** no link is repointed

#### Scenario: The relayout renames a derived name to its title name

- **GIVEN** a `nested` vault whose compiled note titled `Churn rose in Q3` is named `churn-rose-in-q3.md`
- **WHEN** the relayout moves the vault to the `root` layout
- **THEN** the note is named `Churn rose in Q3.md` in its area
- **AND** every link that resolved to the note before the relayout resolves to it after
