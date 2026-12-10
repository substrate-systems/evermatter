## MODIFIED Requirements

### Requirement: Filesystem-Safe Title Names

Under `title` style, a derived filename SHALL be safe on Windows, macOS and Linux alike, and safe as a wikilink target, by applying the union of their restrictions everywhere. Exomem SHALL remove or replace each character that those restrictions forbid, fall back to the slug style for a title with no usable name, cut the name under the filename byte cap, and normalise the result to NFKC.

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

### Requirement: Case-Insensitive Collision Detection

Because `title` style preserves capitals, two titles can differ only by case, and two names can differ only by a compatibility character such as a full-width bracket. Exomem SHALL detect a collision with an existing file, by case folding and NFKC normalisation, before writing, and SHALL disambiguate through the mechanism the `slug` style uses. A write never overwrites an unrelated note and never leaves two notes that one path cannot tell apart.

#### Scenario: Titles differing only by case do not overwrite each other

- **GIVEN** a vault configured with filename style `title` containing `Budget Review.md`
- **WHEN** a note titled `budget review` is written
- **THEN** the existing file's content is unchanged
- **AND** the new note is written under a disambiguated name

#### Scenario: A title that NFKC folds onto an existing name is numbered

- **GIVEN** a vault configured with filename style `title` containing `検索の失敗（再現）.md`
- **WHEN** a note titled `検索の失敗（再現）` is written
- **THEN** the new note is written as `検索の失敗(再現)-2.md`
- **AND** both notes stay readable by their paths, because a path that matches two names by NFKC is refused

## ADDED Requirements

### Requirement: Existing note paths keep their identity

File reads, edits, and deletes SHALL resolve one NFKC filename match within the requested folder. They SHALL refuse ambiguous matches. An in-place rename SHALL fold the new filename and retain the existing folder's spelling.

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
