## ADDED Requirements

### Requirement: Skills are served through the MCP skills extension

To an unrestricted caller, the server SHALL declare the MCP skills extension and list each visible, live skill it can serve exactly, 50 per page, with its `skill://<name>/SKILL.md` URI, frontmatter and folder-file manifest, each digest over the bytes served.
The served `SKILL.md` SHALL be the page, its frontmatter written from the listed values as JSON, then a trailer rendering its `skill` block. A restricted caller SHALL get an empty list; an unlisted skill or file SHALL read as not found.

#### Scenario: A client lists an Evermatter skill
- **WHEN** the vault holds the visible, live skill `plan-a-trip` and a client that declared the extension sends `skills/list`
- **THEN** the list holds `skill://plan-a-trip/SKILL.md` with the skill's frontmatter and its folder files

#### Scenario: Every YAML reader reads the served frontmatter as the listed values
- **WHEN** a skill's frontmatter holds an unquoted timestamp such as `updated: 2026-03-14T08:30:00Z`, which YAML 1.1 and YAML 1.2 read differently
- **THEN** the served `SKILL.md` writes that field as the JSON string the list gives, so a YAML 1.1 and a YAML 1.2 reader both read the listed value

#### Scenario: A restricted caller keeps the catalogue route
- **WHEN** a caller whose view egress restricts sends `skills/list`
- **THEN** the list is empty, and `skills/get` and `resources/read` for any skill fail as not found

#### Scenario: A served skill carries its follow text and linked skills
- **WHEN** a client reads `skill://plan-a-trip/SKILL.md` and the skill links the skill `book-a-train`
- **THEN** the bytes are the page followed by the trailer holding the follow text and naming `book-a-train` as a skill from this server, and their digest equals the one listed

#### Scenario: Turning skills off removes them from the extension
- **WHEN** a deployment sets `EVERMATTER_ACTIVATION_SKILLS=off`
- **THEN** `skills/list` holds no skill

#### Scenario: A new skill is listed without an install
- **WHEN** an agent writes a new skill page and a client then sends `skills/list`
- **THEN** the list holds the new skill

### Requirement: A skills list sent while the catalogue warms is empty and uncached

While the context catalogue is not ready, such as before it finishes a fold under its current fold basis, the server SHALL answer an unrestricted caller's `skills/list` with an empty list that the client does not cache (`ttlMs` 0), so the client's next list after the fold holds the skills.

#### Scenario: A client that lists during warm-up sees the skills on its next list
- **WHEN** an unrestricted caller sends `skills/list` before the context catalogue has finished its first fold
- **THEN** the list is empty with `ttlMs` 0, and a list sent after the fold holds the visible, live skills

### Requirement: A skill the extension cannot serve exactly is withheld alone and reported

The skills extension SHALL withhold a skill with front matter it cannot serve or a released file it cannot read. It SHALL still list the caller's other eligible skills.
Inspection SHALL report a front-matter problem or a file it cannot open once per skill. The finding SHALL name the reason and fix without quoting the front matter.

#### Scenario: A skill whose front matter cannot be served exactly is withheld and reported
- **WHEN** a live skill's front matter holds a value with no JSON spelling, a key beyond the YAML implicit key limit as written, or a credential the scrubber detects
- **THEN** `skills/list` holds the owner's other skills but not that one, inspection reports it once with the reason and the fix, and the skill takes no place in the per-server count

#### Scenario: An expanded header exceeds its budget
- **WHEN** a skill's front matter exceeds the serving reader's input, nesting, or expansion budget, or has a cyclic alias
- **THEN** the reader stops before constructing the front matter, the extension still lists the other eligible skills, and inspection reports the affected skill's front matter limit

#### Scenario: An ordinary catalogue parse exceeds the merge budget
- **WHEN** a skill header's YAML merges exceed the common reader's merge budget
- **THEN** catalogue and lexical refresh continue with the other pages, the affected page is no skill, the extension still lists the other eligible skills, and inspection reports the affected skill's front matter limit

#### Scenario: A skill with a file the server cannot read is withheld and reported
- **WHEN** the vault's file layer refuses to read one file of a live skill's folder
- **THEN** `skills/list` holds the owner's other skills but not that one, and inspection reports it once, naming the file

#### Scenario: A file changes during manifest construction
- **WHEN** a released file moves or disappears while the extension reads it
- **THEN** the extension tries that skill's folder again once, and inspection does not report a changed path as unreadable

### Requirement: The skills extension serves only what reaches full disclosure

A caller is unrestricted when egress does not restrict its view and its connector has no ceiling; any other caller is restricted.
The skills extension SHALL list a skill only when its `SKILL.md` release reaches full disclosure for the caller, and its manifest SHALL list only files whose release does.
`resources/read` of a `skill://` URI SHALL take the receipted download decision again and SHALL fail as not found when the release no longer reaches full disclosure.

#### Scenario: A skill page capped below full disclosure is not served
- **WHEN** a release rule caps the owner's view of the skill page `plan-a-trip` at an excerpt, and the owner's client sends `skills/list`
- **THEN** the list holds the owner's other skills but not `plan-a-trip`, and `resources/read` of `skill://plan-a-trip/SKILL.md` fails as not found

#### Scenario: A capped file is left out of the manifest and refused at the read
- **WHEN** a release rule caps the owner's view of `plan-a-trip/scripts/book.py` at an excerpt
- **THEN** the manifest of `plan-a-trip` holds its other files but not `scripts/book.py`, and a read of that file fails as not found

### Requirement: A skill name outside the Agent Skills format is an owner finding

Inspection SHALL report a visible skill whose `name` is outside the Agent Skills name format as an owner finding that says clients cannot list it.
It SHALL also report, each as an owner finding naming the limit and the fix, a description past 1,024 characters, saying that recall offers only its first 1,024 characters, and a folder past the extension's 512 files and 16 MiB, saying that recall and `read_page` still offer the skill.

#### Scenario: A badly named skill is reported

- **WHEN** a visible skill is named `Plan A Trip`
- **THEN** inspection reports that its name is outside the format and that clients cannot list it

### Requirement: A skill over a Claude client's limits is an owner finding

Inspection SHALL warn when its estimate exceeds the client's limit of 100 skills per server. It SHALL exclude skills it finds unlistable by name, front matter, folder limits, or unreadable files.
It SHALL report a skill over a scanned connector's limits — 100 KB a text file, 400 KB a skill, a refused file type — as owner information, naming the limit, that a server added with `claude mcp add` loads the skill, that recall and `read_page` still offer it, and the fix.

#### Scenario: An estimated lock file exemption leaves no size finding

- **WHEN** a skill has an otherwise oversized file whose name matches the audit's list of dependency lock files
- **THEN** inspection excludes the file from both size limits and raises no size finding for it
- **AND** the report metadata explains that inspection estimates which lock filenames qualify

#### Scenario: A skill over a scanned connector's limit is reported

- **WHEN** a visible skill's folder holds a text file of more than 100 KB, over the limit a scanned connector sets per text file
- **THEN** inspection reports that limit for the skill as information and says recall and `read_page` still offer it

### Requirement: The skill block lists the skill's folder files

The `skill` block SHALL carry `files`: the files in the skill's folder other than `SKILL.md`, each by its path relative to the folder with the ref that the read tool opens.
It SHALL list at most 50 in path order and give the count left out. A file that egress withholds SHALL NOT appear or be counted.
A file in a folder below that holds its own `SKILL.md` SHALL NOT appear. A file that is no UTF-8 text SHALL be marked `binary` and carry no ref.
When the files cannot be listed, the block SHALL keep its other fields and SHALL say so in `files_unchecked` in place of the files.

#### Scenario: An image in a skill's folder is marked binary

- **WHEN** an agent reads a skill whose folder holds `assets/map.png`
- **THEN** the `skill` block's `files` names `assets/map.png` as `binary`, with no ref

#### Scenario: A skill's reference file is listed

- **WHEN** an agent reads a skill whose folder holds `references/checklist.md`
- **THEN** the `skill` block's `files` names `references/checklist.md` with a ref that the read tool opens

#### Scenario: The files cannot be listed yet

- **WHEN** an agent reads a skill while the service still prepares the private path check after a start
- **THEN** the `skill` block carries the follow text, the linked skills and the mode, and `files_unchecked` in place of `files`
