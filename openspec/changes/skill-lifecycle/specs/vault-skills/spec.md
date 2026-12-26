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

### Requirement: A vault overlay can declare a skill type

The registry SHALL accept the `skill_folder` attribute from a vault overlay as it does from a pack. The refusal route that a note-writer refusal names, and the implied type of a typeless skill page, SHALL read the shipped types only.

#### Scenario: An overlay type that declares a skill folder

- **WHEN** a vault overlay declares a type with a `skill_folder` and no role
- **THEN** `create_note` with that type saves a skill page in that folder
- **AND** the refusal route that a note-writer refusal names is the shipped `skill` type, not the overlay type

### Requirement: A note-writer refusal of a skill's keys names how to save a skill

A refusal of a note-writing call that carries the Agent Skills format's own keys, `name` and `description` together, as arguments or as fields SHALL name the calls that save a skill: `create_note` with the skill type, and `files.create` of a `SKILL.md` page with `name` and `description` frontmatter. The calls SHALL be spelled for the serving surface. The decision SHALL rest on the call's argument names, never on its text.

#### Scenario: An agent sends a skill's keys to create_note

- **WHEN** an agent calls `create_note` with `name` and `description`
- **THEN** the refusal names `create_note` with type `skill` and `manage_memory` `files.create` at `Knowledge Base/Skills/<name>/SKILL.md`

#### Scenario: A description alone is not a skill

- **WHEN** an agent calls `create_note` with `description` and no `name`
- **THEN** the refusal names no skill route, because `description` alone is a common slip for a note's summary

### Requirement: Skill pages carry a stable id

`files.create` SHALL give a stable id to each `SKILL.md` page that the skill format recognises and to each markdown file in a skill's folder. A plain markdown reference SHALL get frontmatter that holds only its id, and its body SHALL be kept as written. A governed write to such a page that has no id SHALL give it one, and that first write SHALL record no history entry, because history needs an id before the write. No vault-wide backfill SHALL run.

#### Scenario: A skill and its reference get ids

- **WHEN** an agent creates a `SKILL.md` page and a markdown reference in its folder through `files.create`
- **THEN** both pages carry a stable id

#### Scenario: A skill written by hand gets an id on its first edit

- **WHEN** an agent edits a skill page that has no id
- **THEN** the edit succeeds and the page carries a stable id

#### Scenario: The first edit of a skill without an id cannot be reverted

- **WHEN** an agent edits a skill page that has no id, and then reads the page's history
- **THEN** the history holds no entry for that first edit, so no revision restores the page as it was before that edit
- **AND** every later edit of the page records history and can be reverted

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

A read of an explicit-only skill SHALL carry a line that the skill runs only when the person names it. A read of a disabled skill SHALL leave out its text and say that it is switched off, must not be followed, and opens for editing with `for_edit`. A `for_edit` read SHALL serve the text and say the same. A read of a deleted skill's copy in the trash SHALL do as for a disabled skill, and say that the skill was deleted.

#### Scenario: A disabled skill read by path

- **WHEN** an agent reads a skill that carries both keys
- **THEN** the result holds the switched-off block, which names the `for_edit` read option
- **AND** the result holds none of the skill's text and no follow text

#### Scenario: A disabled skill read for editing

- **WHEN** an agent reads a disabled skill with `for_edit: true`
- **THEN** the result holds the skill's body and the switched-off block, and no follow text

#### Scenario: A deleted skill read from the trash

- **WHEN** an agent deletes a skill and then reads its copy in the trash
- **THEN** the result says that the skill was deleted and must not be followed
- **AND** the result holds none of the skill's text, no follow text and no keys that change its mode

#### Scenario: A disabled skill is edited and reverted

- **WHEN** an agent replaces text in a disabled skill and then reverts that change
- **THEN** each write lands and the skill stays disabled

### Requirement: The mode gates stop at the agent's read of the page

The read gate of a disabled skill SHALL cover the agent's read of the page only. A search excerpt, an exact unit read (`unit_ref`), a graph context read (`inspect_memory` operation `connections.context`) and a skill's reference files MAY still serve its text. A search by `types: ['skill']` MAY find an explicit-only skill, which only the explicit-only line on a read guards. The server does not claim that a client enforces the keys for skills that the MCP skills extension serves.

#### Scenario: A search excerpt is not gated

- **WHEN** an agent searches for words in a disabled skill's body
- **THEN** the hit's excerpt may hold that text, because the read gate covers the page read only

#### Scenario: An explicit-only skill is found by type

- **WHEN** an agent searches with `types: ['skill']`
- **THEN** the hits include explicit-only skills
- **AND** only the explicit-only line on a read of the skill guards them

### Requirement: The listing serves when to use a skill

A skill's `when_to_use` text SHALL be served as the listing item's `when` field, cut to the summary length and counted in the listing's character bound.

#### Scenario: A skill with when_to_use

- **WHEN** a listed skill carries `when_to_use: The person writes a report.`
- **THEN** its listing item has `when` set to that text, and its listing line shows it

### Requirement: A write refuses an invocation key of the wrong type

A write that sets or changes `disable-model-invocation` or `user-invocable` on a skill page to anything but true or false, or `when_to_use` to anything but non-empty text, SHALL be refused, and the refusal SHALL name the key and the value it takes. This SHALL hold for `files.create` and for every governed edit. A write SHALL NOT be refused for a key that it leaves untouched, so a page that already holds a wrong value stays editable.

#### Scenario: A string where a boolean belongs

- **WHEN** an agent sets `user-invocable: "no"` on a skill page
- **THEN** the write is refused, the page is unchanged, and the refusal says that `user-invocable` must be true or false

#### Scenario: A key that the write leaves untouched

- **WHEN** a skill page already holds `user-invocable: "no"` and an agent edits its body without changing that key
- **THEN** the edit is not refused for that key

### Requirement: An edit can revert a page to a recorded revision

`edit_note` SHALL take a `revert` action with a `revision` from the page's `read_page` history. It SHALL restore the page's body and frontmatter to the version before that revision, through the governed write path, and SHALL record the revert as a revision of its own. A preview SHALL change nothing. A revision the page's history does not hold SHALL be refused, naming where to read the versions. A revert SHALL stamp `updated` again, and a revert that changes nothing SHALL be refused.

#### Scenario: An agent reverts a broken skill

- **WHEN** an agent changes a skill's description and body in two edits, then reverts to the first edit's revision
- **THEN** the skill has its first description and body again and its history lists three revisions

#### Scenario: A revert preview

- **WHEN** an agent previews a revert
- **THEN** the page is unchanged

#### Scenario: A revert that changes nothing

- **WHEN** an agent reverts a page to a revision whose restored page, with `updated` set to today, equals the current page
- **THEN** the revert is refused and says that the page already reads as that revision, because the stamped `updated` is part of the comparison

#### Scenario: A revert to the same content on a later day

- **WHEN** an agent reverts a page to a revision whose content equals the current page, and the page's `updated` holds an earlier day
- **THEN** the revert writes, and the page's `updated` holds today

### Requirement: A recall after a skill write lists it or says it may be behind

A recall that starts after a skill write that Evermatter committed in this process, on a page that the caller may see outside `excluded` folders, SHALL list it, or SHALL serve its skills block `behind` with a `note` naming the call that reads a skill's current text. A file-mode write SHALL fold its `SKILL.md` pages before its reply; a failed fold SHALL NOT fail the write. A recall SHALL NOT serve `ready` or `unchanged` while one of the signals below marks its rows.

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

- **WHEN** a store-mode recall stops waiting while the derivation of an earlier `SKILL.md` write is still queued
- **THEN** its skills block is in state `behind` with the note

#### Scenario: A cold start

- **WHEN** a recall abstains because the index is still warming
- **THEN** its packet carries a skills block in state `behind` with no items and the note

### Requirement: Three signals mark a skills listing behind

A recall SHALL serve its skills block in state `behind` on any of three signals: a process mark between a skill write's commit and its fold; a skill page on the context catalogue's pending list; or, in store mode, a request that stopped waiting for derivation while the queue holds a `SKILL.md` page. Lag on other pages SHALL NOT mark the listing, because a `behind` block is never `unchanged` and would resend the whole listing on every recall.

#### Scenario: A skill page on the pending list

- **WHEN** a skill page that the caller may see is on the context catalogue's pending list, for example after an upgrade's migration or a deferred fold
- **THEN** the skills block is in state `behind` with the note, and the listing leaves that page out until a fold covers it

#### Scenario: A page that the caller may not see gives no signal

- **WHEN** a waiting skill page is one that the caller may not see, or lies in an `excluded` folder
- **THEN** none of the three signals counts it, and the block is `ready` or `unchanged` as it would be without that page

#### Scenario: Lag on other pages does not mark the listing

- **WHEN** a store-mode recall stops waiting for the derivation of earlier writes, and the queue holds no `SKILL.md` page
- **THEN** the skills block is in state `ready` and may be `unchanged`

### Requirement: A write refuses a skill status that the registry does not know

A write that sets or changes a skill page's `status` to a label that the status registry does not know, or to a value that is not text, SHALL be refused, for `files.create` and for every governed edit. The refusal SHALL name the registered labels that switch the skill on and off and say to register a label of one's own first. A null status SHALL be allowed and SHALL leave the skill live. A write that leaves the status untouched SHALL NOT be refused.

#### Scenario: An unknown label is refused

- **WHEN** an agent sets a skill page's `status` to a label that the registry does not know
- **THEN** the write is refused and the page is unchanged
- **AND** the refusal names the registered off label and the registered on label

#### Scenario: A value that is not text is refused

- **WHEN** an agent sets a skill page's `status` to a list, a number or a boolean
- **THEN** the write is refused and the page is unchanged

#### Scenario: A registered off label switches the skill off

- **WHEN** an agent sets a skill page's `status` to the registered off label
- **THEN** the write lands, and a read of the skill says that it is switched off

#### Scenario: A null status leaves the skill live

- **WHEN** an agent sets a skill page's `status` to null
- **THEN** the write lands and the skill reads as live

#### Scenario: An existing unknown label still reads live

- **WHEN** a skill page already holds an unknown status label
- **THEN** the skill reads as live and the catalogue lists it, and an edit that leaves the status untouched is not refused

#### Scenario: A label that the caller cannot classify

- **WHEN** the registry or an overlay that classifies the label is unreadable to the caller
- **THEN** the write is not refused for that label, and the readers' own rule applies

### Requirement: A skill page is titled by its name

A skill page's display title SHALL follow this order: a frontmatter `title`, then the skill's `name`, then its first heading, then its file name. A link by the skill's `name` and a read by it SHALL find the page. A link by the skill page's first heading SHALL NOT resolve when that heading differs from the `name`.

#### Scenario: A skill is found by its name

- **WHEN** a skill page has the name `tasting-notes`, no frontmatter `title`, and a first heading that reads differently
- **THEN** a search lists it titled `tasting-notes`
- **AND** `[[tasting-notes]]` and a read by that name find the page

#### Scenario: A frontmatter title wins

- **WHEN** a skill page sets a frontmatter `title`
- **THEN** its display title is that `title`

### Requirement: A skill page that declares no type counts as the skill type

A `SKILL.md` page that the skill format recognises and that declares no `type` SHALL count as the shipped skill type in search and listing type filters.

#### Scenario: A search by the skill type finds a typeless skill page

- **WHEN** an agent searches with `types: ['skill']`
- **THEN** the hits include a `SKILL.md` page that declares no `type`
- **AND** a search with `types: ['procedure']` does not include it

### Requirement: Approval of a skill page says that it leaves the mode alone

A revoke or a quarantine of a skill page SHALL carry the skill's settings and SHALL say that approval does not switch a skill on or off, naming the field that says how to change its mode.

#### Scenario: A revoke of a skill page

- **WHEN** an owner revokes or quarantines the approval of a skill page
- **THEN** the outcome says that approval does not switch a skill on or off and gives the skill's current mode
- **AND** the result carries the `skill.mode_change` setting that names the keys and the status labels that do

### Requirement: The process mark covers writes made through Evermatter only

The process mark SHALL cover a skill write that Evermatter committed in the serving process. A file-mode change made outside Evermatter, such as an editor save, that no fold has seen and that is not on the pending list SHALL be served `ready` until the freshness reconcile folds it.

#### Scenario: An outside edit that no fold has seen

- **WHEN** an editor outside Evermatter changes a skill page in a file-mode vault, and no fold has seen the change
- **THEN** the next recall serves the stored listing in state `ready`
- **AND** the freshness reconcile folds the change afterwards

### Requirement: The skills extension lists no skill that is pending

The MCP skills extension SHALL leave a skill page on the context catalogue's pending list out of its list and SHALL carry no `behind` state. It SHALL list the skill again once a fold covers the page.

#### Scenario: The list after an upgrade

- **WHEN** an upgrade's migration puts every skill row on the catalogue's pending list
- **THEN** the recall listing reads `behind`, and the extension lists none of those skills until a fold covers them

### Requirement: A link to a skill connects a note

In addition to the connectable set that the semantic write contract defines, a resolved body link to a skill whose status is live SHALL connect a note, as a link to a governed page does. The invocation keys SHALL NOT change that. A skill page itself SHALL need no relation, and being linkable SHALL put no relation or status rule on its own saves.

#### Scenario: A note links the skill it follows

- **WHEN** an agent saves a note whose only link names a live skill
- **THEN** the note is saved and no reason for standing alone is asked

#### Scenario: A page that is no skill

- **WHEN** a note links only a `SKILL.md` page without a name or a description
- **THEN** the link does not connect the note

## MODIFIED Requirements

### Requirement: Status switches a skill off

A skill whose page's status class is declared by the vocabulary registry and is not `live` SHALL count as switched off, and no catalogue, task-context candidate, method-fit candidate or task-context method item SHALL serve it. Task discovery SHALL NOT admit it as a candidate, not even as a plain lead without a skill marker. The page stays readable by its path, but a read SHALL return a switched-off block without its text unless the read passes `for_edit: true`.

#### Scenario: A switched-off skill read by path

- **WHEN** an agent reads a switched-off skill page by its path
- **THEN** the result's `skill` block says that the skill is switched off, in place of the `follow` text, and lists no linked skills
- **AND** the result holds none of the skill's text

#### Scenario: A switched-off skill read for editing

- **WHEN** an agent reads a switched-off skill page with `for_edit: true`
- **THEN** the result serves the page's text and its `skill` block still says that the skill is switched off

#### Scenario: An archived skill leaves every serving path

- **WHEN** the owner sets a skill page's status to one whose class is not `live`
- **THEN** the next catalogue leaves the skill out, task discovery that reaches the page admits no candidate and serves no method item for it, and setting a live status brings it back

### Requirement: The catalogue is session context with vault-owned bounds

The catalogue SHALL count against its own bound, `skills_max_chars`, and SHALL NOT reduce the response's `max_chars`.
`skills_max_chars` and `skill_summary_max_chars` SHALL be vault-owned `budgets`, defaults 8000 and 200, whole numbers in 0..8000 and 40..1000.
State SHALL be `ready` with items, `empty` without, `unchanged` when the caller holds the generation, `behind` when a propagation signal marks the rows, `unavailable` when compilation fails; map, stance and turn context stay available.

#### Scenario: A vault sets its own catalogue bounds

- **WHEN** a vault's activation-conventions override sets `budgets.skills_max_chars` and `budgets.skill_summary_max_chars`
- **THEN** the catalogue fits within that size and cuts each summary at that length, and a vault with no override keeps 8000 and 200

#### Scenario: A vault's skills are all listed under the shipped bound

- **WHEN** a vault with no override holds 25 visible, live skills, each with a 200-character summary and none with a `when_to_use` line, and two collections
- **THEN** the catalogue lists all 25 skills with their summaries before any collection

#### Scenario: A when_to_use line counts in the same bound

- **WHEN** a vault with no override holds live skills whose lines each carry a `when_to_use` of the summary's length
- **THEN** the catalogue fits fewer skills with their summaries than it does without that line, and names the rest

#### Scenario: An invalid bound keeps the shipped value

- **WHEN** an override sets a bound that is not a whole number inside its range
- **THEN** the shipped value applies and `generation.conventions_findings` names the rejected bound

#### Scenario: The first turn of a conversation receives the catalogue

- **WHEN** a caller with no continuity token activates context in a vault with three visible skills
- **THEN** `skills.state` is `ready` and the block lists three items in name order

#### Scenario: A later turn does not repeat an unchanged catalogue

- **WHEN** the caller's continuity token records the current catalogue generation
- **THEN** `skills.state` is `unchanged`, the block carries the generation and no items, and it spends no catalogue allowance

#### Scenario: A listing that may miss a skill write is behind

- **WHEN** the stored rows may not show a skill write that Evermatter committed before the request, because its fold failed or waits, a skill page is still owed to the catalogue, or a store-mode request stopped waiting for a queued `SKILL.md` derivation, and the caller may see that page outside the `excluded` folders
- **THEN** `skills.state` is `behind`, the block lists the stored rows with a `note`, and it is never `unchanged`

#### Scenario: An edited skill reaches the next turn

- **WHEN** a skill's description changes through Evermatter after the caller received the catalogue, and the change's fold has completed
- **THEN** the next response carries a new generation and the full current catalogue
