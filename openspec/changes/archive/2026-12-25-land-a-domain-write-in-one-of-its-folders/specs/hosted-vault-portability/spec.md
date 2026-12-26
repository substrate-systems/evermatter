## MODIFIED Requirements

### Requirement: The vault holds no two siblings with one portable name

No vault folder SHALL hold two children whose names are equal after Unicode NFC normalisation and casefolding, on any host filesystem. The vault, not the host, owns path identity.

A writer that creates a path SHALL re-spell each missing component to an existing sibling with the same key before the destination binds, and an exact spelling SHALL win. `create_file`, `move_file` destinations, `create_directory`, note creation, evidence capture, client artifact destinations and project-key folder planning SHALL apply this rule.

A recorded identity SHALL keep the spelling that the host stores. Reads, deletes and index keys SHALL NOT be re-spelled, so each page of an existing split keeps its own identity.

The folder creator of the held filesystem SHALL refuse a new folder whose key matches an existing sibling with `PATH_VARIANT_EXISTS`, and the refusal SHALL name the existing spelling. A move whose re-spelled destination is its own source SHALL be refused with the same code, because only a move of the folder changes the folder's spelling.

A write into a folder that already has a variant sibling SHALL follow the requirement "A write into a split folder lands under its canonical spelling". Several folders of one domain SHALL NOT refuse a note or source write. It SHALL land in a folder that holds pages before one that holds none, then in the one that the registry labels, then in the one with the most entries, and where that folder is one side of a split, that same requirement SHALL choose between its spellings. Where the vault store holds the pages, its rows SHALL decide, and a folder on disk only lends its spelling to a domain that the store does not know.

#### Scenario: A capture names a differently-cased scope on a case-sensitive volume

- **WHEN** `Evidence/Food/` exists and a capture names the scope `food`
- **THEN** the artifact lands in `Evidence/Food/`
- **AND** no `Evidence/food/` folder is created

#### Scenario: An explicit path names a differently-cased folder

- **WHEN** `Notes/Garden/` exists and `create_file` names `Notes/garden/plan.md`, or `move_file` names it as the destination
- **THEN** the page lands at `Notes/Garden/plan.md`
- **AND** no `Notes/garden/` folder is created

#### Scenario: A move names a variant of its own folder

- **WHEN** only `Notes/food/` exists and a caller moves `Notes/food/trial.md` to `Notes/Food/trial.md`
- **THEN** the move is refused with `PATH_VARIANT_EXISTS` naming `Notes/food`
- **AND** the page stays where it is

#### Scenario: A folder creation would add a variant

- **WHEN** a write bypasses re-spelling and asks to create a folder whose name matches an existing sibling by NFC and casefold
- **THEN** it is refused with `PATH_VARIANT_EXISTS` naming the existing spelling

#### Scenario: A split already exists

- **WHEN** a write targets a folder that already has a variant sibling
- **THEN** the write lands under the split's canonical spelling
- **AND** the result warns about the split

#### Scenario: Deleting one side of a split keeps the other page's identity

- **WHEN** `Notes/Food/a.md` and `Notes/food/a.md` both exist and the second is deleted
- **THEN** the index removes only the deleted page's row
- **AND** `Notes/Food/a.md` keeps its row

#### Scenario: A project key reuses an existing folder

- **WHEN** a new project key derives a folder name that matches an existing research folder by NFC and casefold
- **THEN** the registration uses the existing spelling
- **AND** an explicit folder that collides with a different existing spelling is refused

#### Scenario: An empty folder stands beside a domain's folder

- **WHEN** `Notes/Experiments/Garden/` holds notes, `Notes/Experiments/garden/` is empty, and a note of the domain `garden` is saved
- **THEN** the note lands in `Notes/Experiments/Garden/`

#### Scenario: Two folders of one domain hold files

- **WHEN** the registry labels a domain `Garden` with the alias `plot`, and `Garden/` and `Plot/` both hold notes
- **THEN** a note of the domain lands in `Garden/`
- **AND** the save is not refused

#### Scenario: The disk shows a folder that the store does not hold

- **WHEN** the vault store holds pages in `Notes/Experiments/garden/`, and the disk also shows `Notes/Experiments/Garden/` without a stored page
- **THEN** the next note of the domain lands in `Notes/Experiments/garden/`
