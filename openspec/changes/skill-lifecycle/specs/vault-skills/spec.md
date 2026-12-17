## ADDED Requirements

### Requirement: The note writer saves a skill for a type that declares a skill folder

`create_note` with a note type that declares a `skill_folder` SHALL write an Agent Skills page at `<managed root>/<skill_folder>/<name>/SKILL.md` and SHALL NOT write a compiled note. Its `name` SHALL be the slug or the title's slug, its `description` the summary and its body the content as written. The write SHALL go through the same file writer as `files.create`, and its reply SHALL say that a skill was created and name the call that adds a reference file to its folder.

#### Scenario: An agent saves a skill through create_note

- **WHEN** an agent calls `create_note` with type `skill`, the title `Tasting notes`, steps as content and a summary
- **THEN** the vault holds `Knowledge Base/Skills/tasting-notes/SKILL.md` with that name, the summary as its description, the steps as its body and a stable id, the reply says that a skill was created, and the next recall lists the skill

#### Scenario: A skill without a description is refused

- **WHEN** an agent calls `create_note` with type `skill` and no summary
- **THEN** nothing is written and the refusal names the summary field

#### Scenario: A skill refuses the fields of a compiled note

- **WHEN** an agent calls `create_note` with type `skill` and a project or sources
- **THEN** nothing is written and the refusal names the fields that do not apply

### Requirement: The skill note type is registry data

The writer SHALL branch on the declared `skill_folder` attribute and never on a type key. The core pack SHALL ship one such type, `skill`, whose guidance says how a skill differs from a procedure: a skill is offered to every assistant, and a procedure keeps its approval mechanics. The attribute SHALL NOT be set on a type that has a note-type role.

#### Scenario: A type with a role and a skill folder

- **WHEN** a pack declares a type with both a role and a `skill_folder`
- **THEN** the registry refuses the pack

### Requirement: A note-writer refusal of a skill's keys names how to save a skill

A refusal of a note-writing call that carries the Agent Skills format's own keys, `name` or `description`, as arguments or as fields SHALL name the calls that save a skill: `create_note` with the skill type, and `files.create` of a `SKILL.md` page with `name` and `description` frontmatter. The calls SHALL be spelled for the serving surface. The decision SHALL rest on the call's argument names, never on its text.

#### Scenario: An agent sends a skill's keys to create_note

- **WHEN** an agent calls `create_note` with `name` and `description`
- **THEN** the refusal names `create_note` with type `skill` and `manage_memory` `files.create` at `Knowledge Base/Skills/<name>/SKILL.md`

### Requirement: Skill pages carry a stable id

`files.create` SHALL give a stable id to each `SKILL.md` page that the skill format recognises and to each markdown file in a skill's folder. A plain markdown reference SHALL get frontmatter that holds only its id, and its body SHALL be kept as written. A governed write to such a page that has no id SHALL give it one. No vault-wide backfill SHALL run.

#### Scenario: A skill and its reference get ids

- **WHEN** an agent creates a `SKILL.md` page and a markdown reference in its folder through `files.create`
- **THEN** both pages carry a stable id

#### Scenario: A skill written by hand gets an id on its first edit

- **WHEN** an agent edits a skill page that has no id
- **THEN** the edit succeeds and the page carries a stable id

### Requirement: Invocation keys set a skill's mode

A skill's `disable-model-invocation` and `user-invocable` keys SHALL set its mode: explicit-only for `disable-model-invocation: true`, agent-only for `user-invocable: false`, disabled for both, and default for neither. A status class other than `live` SHALL also make a skill disabled. The recall listing and the method selection SHALL leave out explicit-only and disabled skills. The MCP skills extension SHALL serve every skill except a disabled one, with its keys passed through.

#### Scenario: An explicit-only skill

- **WHEN** a skill carries `disable-model-invocation: true`
- **THEN** the recall listing leaves it out and the skills extension serves it with the key

#### Scenario: An agent-only skill

- **WHEN** a skill carries `user-invocable: false`
- **THEN** the recall listing offers it and the skills extension serves it with the key

#### Scenario: A skill switched off by its keys

- **WHEN** a skill carries both keys
- **THEN** neither the recall listing nor the skills extension serves it

### Requirement: A read says how a skill's mode applies

A read of an explicit-only skill SHALL carry a line that the skill runs only when the person names it. A read of a disabled skill SHALL leave out its text and say that it is switched off, must not be followed, and opens for editing with `for_edit`. A `for_edit` read SHALL serve the text and say the same.

#### Scenario: A disabled skill read by path

- **WHEN** an agent reads a skill that carries both keys
- **THEN** the result holds the switched-off block, which names the `for_edit` read option
- **AND** the result holds none of the skill's text and no follow text

#### Scenario: A disabled skill read for editing

- **WHEN** an agent reads a disabled skill with `for_edit: true`
- **THEN** the result holds the skill's body and the switched-off block, and no follow text

#### Scenario: A disabled skill is edited and reverted

- **WHEN** an agent replaces text in a disabled skill and then reverts that change
- **THEN** each write lands and the skill stays disabled

### Requirement: The listing serves when to use a skill

A skill's `when_to_use` text SHALL be served as the listing item's `when` field, cut to the summary length and counted in the listing's character bound.

#### Scenario: A skill with when_to_use

- **WHEN** a listed skill carries `when_to_use: The person writes a report.`
- **THEN** its listing item has `when` set to that text, and its listing line shows it

### Requirement: A write refuses an invocation key of the wrong type

A write that leaves a skill page with `disable-model-invocation` or `user-invocable` set to anything but true or false, or `when_to_use` set to anything but non-empty text, SHALL be refused, and the refusal SHALL name the key and the value it takes. This SHALL hold for `files.create` and for every governed edit.

#### Scenario: A string where a boolean belongs

- **WHEN** an agent sets `user-invocable: "no"` on a skill page
- **THEN** the write is refused, the page is unchanged, and the refusal says that `user-invocable` must be true or false

### Requirement: An edit can revert a page to a recorded revision

`edit_note` SHALL take a `revert` action with a `revision` from the page's `read_page` history. It SHALL restore the page's body and frontmatter to the version before that revision, through the governed write path, and SHALL record the revert as a revision of its own. A preview SHALL change nothing. A revision the page's history does not hold SHALL be refused, naming where to read the versions. A revert that changes nothing SHALL be refused.

#### Scenario: An agent reverts a broken skill

- **WHEN** an agent changes a skill's description and body in two edits, then reverts to the first edit's revision
- **THEN** the skill has its first description and body again and its history lists three revisions

#### Scenario: A revert preview

- **WHEN** an agent previews a revert
- **THEN** the page is unchanged

### Requirement: A recall after a skill write lists it or says it may be behind

A recall that starts after a skill write commits SHALL list that write, or SHALL serve its skills block in state `behind` with a `note` that names the call that reads a skill's current text. A file-mode write SHALL fold its `SKILL.md` pages after it commits and before its reply, and a failed fold SHALL NOT fail the write. A recall SHALL NOT fold them, and SHALL NOT serve `ready` or `unchanged` while it cannot confirm its skill rows.

#### Scenario: A created skill is listed on the next recall

- **WHEN** an agent creates `Knowledge Base/Skills/fern-watering/SKILL.md` in a file-mode vault that the managed runtime serves, and no background fold runs afterwards
- **THEN** the next recall lists `fern-watering` with its description, in state `ready`

#### Scenario: A changed key or description is listed on the next recall

- **WHEN** an agent sets a skill's description, or sets `disable-model-invocation: true`, with `edit_note` `set_fields`
- **THEN** the next recall lists the new description, or no longer lists the skill

#### Scenario: A moved or deleted skill

- **WHEN** an agent moves a skill page and then deletes it
- **THEN** after the move the next recall lists the skill once, at its new path, and after the delete it does not list the skill

#### Scenario: A fold that fails

- **WHEN** the catalogue cannot commit the fold of a skill write
- **THEN** the write is saved, and the next recall serves the stored listing in state `behind` with the note until a fold covers the page

#### Scenario: A store-mode recall that stops waiting

- **WHEN** a store-mode recall answers while the rows of earlier writes are still being derived
- **THEN** its skills block is in state `behind` with the note

#### Scenario: A cold start

- **WHEN** a recall abstains because the index is still warming
- **THEN** its packet carries a skills block in state `behind` with no items and the note
