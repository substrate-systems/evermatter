## ADDED Requirements

### Requirement: The pages that saves use stay in place

A delete or a move of one of these pages SHALL be refused with `NEEDED_PAGE` on every storage, unless an older refusal answers first: `index.md`; `log.md`; the `index.md` of `Sources`, `Notes` and `Entities`; `_Schema/project-keys.yaml`; a shipped file where the vault reads it; a collection's `_collection.md`. An edit of its text SHALL stay possible.

#### Scenario: An app asks to delete the log

- **WHEN** a client calls `files.delete` on `log.md` with `confirm: true`, with or without every other flag
- **THEN** the call is refused with `NEEDED_PAGE`
- **AND** the page is unchanged

#### Scenario: An app moves a collection's page

- **WHEN** a client calls `files.move` on the `_collection.md` page of a collection on file storage
- **THEN** the call is refused with `NEEDED_PAGE`

### Requirement: Every other file in the schema folders can go

This rule SHALL NOT refuse any other file in `_Schema/` or below `.exomem/schema/`: a saved contract, a kept version, a stray or copied file, the owner's own file, or settings that have a shipped version to fall back on.

#### Scenario: The owner returns to the shipped settings

- **WHEN** a client calls `files.delete` on `_Schema/relation-registry.yaml` or on a saved contract
- **THEN** the file goes to Evermatter's trash
- **AND** later saves go on, with the shipped settings where the file has a shipped version

### Requirement: The refusal comes first and says what to do

Whether a page is one that saves use SHALL follow from the rule that already owns the page; a copy under another name SHALL NOT count. The refusal SHALL come before the checks that a caller's flag can answer, SHALL be the same in a preview, and no flag SHALL override it. Its message SHALL say in at most two sentences what the page is for and what to do instead, and SHALL NOT hold a disk path.

#### Scenario: A preview of a delete

- **WHEN** a client previews the delete of `index.md`
- **THEN** the preview is refused with `NEEDED_PAGE`, as the delete is

### Requirement: A folder that holds such a page stays

A delete of a folder SHALL be refused when it holds a shipped file, the list of projects, or the listing `index.md`, `log.md` or `Sources/index.md`. The code SHALL be `NEEDED_PAGE`, or that of an older refusal that no flag overrides.

A delete of a whole collection folder on file storage SHALL stay possible, and one recovery SHALL bring back the collection with its `_collection.md`. A delete of the `Notes` or `Entities` folder SHALL stay possible under the checks that it already has.

#### Scenario: The Sources folder

- **WHEN** a client calls `files.delete` on the `Sources` folder with `recursive: true`
- **THEN** the call is refused and the folder stays

#### Scenario: A whole collection

- **WHEN** a client deletes a collection's folder on file storage with the flags that such a delete needs
- **THEN** the folder goes to the trash with its `_collection.md`

### Requirement: A save builds a missing listing again and goes on

A save that needs `index.md`, `log.md` or `Sources/index.md` and finds it missing SHALL build the page again in its own write batch and commit. The page SHALL start from the newest readable copy of it in Evermatter's trash, else from the page of a new vault. The write SHALL be bound to the page's absence, so two saves that find it missing build one page and both are kept. When the page cannot be built, the save SHALL be refused with a code, and its input SHALL be kept.

#### Scenario: The owner removed the index in a file manager

- **WHEN** `index.md` is removed by hand while the service runs, and a client then calls `save_source`
- **THEN** the source is saved and `index.md` lists it
- **AND** the reply says that the page was missing and was built again

#### Scenario: The trash holds a copy

- **WHEN** a missing `index.md` has a copy in Evermatter's trash
- **THEN** the next save starts from that copy and the reply names its day

#### Scenario: Two saves at once

- **WHEN** two saves find the same page missing at the same time
- **THEN** both are saved, and the vault holds one such page with an entry for each

### Requirement: Nothing is built in a folder that lost its content

On file storage, a save SHALL build a missing page only while the folder holds the shipped file that marks a vault and one of `index.md`, `log.md` and `Sources/index.md`. Otherwise, a save that needs the page, and any save of something new in a folder without pages, SHALL be refused with `VAULT_NOT_CONNECTED`, write nothing there and keep its input. Settings files, the list of projects and a system's own files SHALL NOT count as pages.

#### Scenario: The drive goes away while the service runs

- **WHEN** the vault's content is gone and only an empty `Knowledge Base` folder is left, and a client calls `save_source`
- **THEN** the save is refused with `VAULT_NOT_CONNECTED`, and the reply says that the folder looks empty or not connected
- **AND** the folder stays empty
- **AND** a redeem of the kept save saves it once the content is back

#### Scenario: Only the shipped files are there

- **WHEN** the folder holds the shipped files and an empty `Knowledge Base` folder, and a client calls `save_source`
- **THEN** the save is refused with `VAULT_NOT_CONNECTED` and no listing is built

### Requirement: A save that can do without a listing goes on

In a folder that holds pages but that is not known to be the whole vault, a save that does not need the missing listing SHALL go on, SHALL NOT build it, and SHALL say that it has no entry on it. A move, a delete or a recovery of a file SHALL go on likewise in any folder. A change of the vocabulary in `_Schema/` SHALL go on in a folder without pages too, and SHALL NOT make a later save go on there.

#### Scenario: A sync has brought some pages

- **WHEN** the folder holds pages but neither the shipped files nor `index.md`, and a client saves a note
- **THEN** the note is saved, no `index.md` is built, and the reply says that the save has no entry on it

### Requirement: The reply says that a listing was built again

The reply of a write that builds a listing again SHALL say that the listing was missing and what is not on it:

- With a copy from Evermatter's trash: the entries after the copy's day.
- Without one: older entries and the owner's text; a page removed in another app may still be in that app's or the computer's trash.

#### Scenario: The page of a new vault

- **WHEN** a save builds `log.md` again and Evermatter's trash holds no copy
- **THEN** the reply says that its older entries and the owner's text are not there
- **AND** it names the trash of the other app and of the computer

#### Scenario: An operation that keeps an audit entry

- **WHEN** a merge of tags or folders, a saved workflow contract or an added observation finds `log.md` missing
- **THEN** it goes on with a new log and its reply says so

#### Scenario: An operation that saves in steps and answers in its own words

- **WHEN** a step of an import run, of the save of a link or of an account refresh that a caller asked for builds a listing or the list of projects again
- **THEN** the reply of the operation says so, and each later reply of the import run says it too

### Requirement: A save with no reply of its own goes on without the remark

The receipt of a file sent without a tool call, the install of a pack, the progress view of a background import, and work that runs with no caller, such as a scheduled refresh, MAY leave out that a list was built again. The save behind each of them SHALL go on.

#### Scenario: A scheduled refresh

- **WHEN** a scheduled refresh files a page and finds `log.md` missing
- **THEN** the page is filed and the log is built again

### Requirement: A missing list of projects is not replaced in silence

A save that names a project and finds `_Schema/project-keys.yaml` missing SHALL put back the newest readable copy from Evermatter's trash, with the project's folder as that copy names it. Without such a copy it SHALL start a new list. In a folder that is known to be a vault the save SHALL go on in both cases, and the reply SHALL ask the owner to check the folder names in the list.

#### Scenario: No copy in the trash

- **WHEN** a client saves a note for a project, and the list of projects is missing with no copy in Evermatter's trash
- **THEN** the note is saved and a new list holds the project
- **AND** the reply says that the list was missing

#### Scenario: The folder is not known to be the whole vault

- **WHEN** pages are there but `index.md`, `log.md`, `Sources/index.md` and the list of projects are not, and a client saves a note for a new project or sets one on a page
- **THEN** the save goes on, no list is built, and the reply names the project that it did not add
- **AND** a relocation to a new project is refused with `VAULT_NOT_CONNECTED`

#### Scenario: A save without a project

- **WHEN** the list of projects is missing and a client saves a note that names no project
- **THEN** the save does not read the trash

### Requirement: A missing collection page names the way back

A refusal with `COLLECTION_NOT_FOUND` SHALL say how to find a deleted `_collection.md` page in Evermatter's trash and put it back. The words SHALL be the same for a collection that is absent and for one that the caller may not see.

#### Scenario: The page was removed

- **WHEN** a client adds a record to a collection whose `_collection.md` page is gone
- **THEN** the refusal has the code `COLLECTION_NOT_FOUND` and names Evermatter's trash and the recovery
