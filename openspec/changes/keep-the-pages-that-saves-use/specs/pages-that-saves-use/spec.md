## ADDED Requirements

### Requirement: The pages that saves use stay in place

A delete or a move of one of these pages SHALL be refused with the code `NEEDED_PAGE`, on file storage, in the single store and on Cloud: the managed root's `index.md` and `log.md`; the `index.md` of `Sources`, `Notes` and `Entities`; a file in `_Schema/`; a file below `.exomem/schema/`; the `_collection.md` page of a collection. An older refusal that already protects a page MAY answer with its own code. An edit of the page's text SHALL NOT be refused by this rule.

#### Scenario: An app asks to delete the log

- **WHEN** a client calls `files.delete` on `log.md` with `confirm: true`, with or without every other flag
- **THEN** the call is refused with `NEEDED_PAGE`
- **AND** the page is unchanged

#### Scenario: An app moves a collection's page

- **WHEN** a client calls `files.move` on the `_collection.md` page of a collection on file storage
- **THEN** the call is refused with `NEEDED_PAGE`

#### Scenario: The owner returns to the shipped settings

- **WHEN** the owner replaces the text of a file in `_Schema/` with the one line `schema_version: 1`
- **THEN** the edit is accepted
- **AND** the shipped settings of that file apply

### Requirement: The refusal comes first and says what to do

Whether a page is one that saves use SHALL follow from the rule that already owns the page; a sync conflict copy SHALL NOT count. The refusal SHALL come before the checks that a caller's flag can answer, SHALL be the same in a preview, and no flag SHALL override it. Its message SHALL say in at most two sentences what the page is for and what to do instead, and SHALL NOT hold a disk path.

#### Scenario: A preview of a delete

- **WHEN** a client previews the delete of `index.md`
- **THEN** the preview is refused with `NEEDED_PAGE`, as the delete is

### Requirement: A folder that holds such a page stays

A delete of a folder SHALL be refused when the folder holds the shipped schema, the schema overlay, or the listing `index.md`, `log.md` or `Sources/index.md`. The code SHALL be `NEEDED_PAGE`, or that of an older refusal that no flag overrides.

A delete of a whole collection folder on file storage SHALL stay possible, and one recovery SHALL bring back the collection with its `_collection.md`. A delete of the `Notes` or `Entities` folder SHALL stay possible under the checks that it already has.

#### Scenario: The Sources folder

- **WHEN** a client calls `files.delete` on the `Sources` folder with `recursive: true`
- **THEN** the call is refused and the folder stays

#### Scenario: A whole collection

- **WHEN** a client deletes a collection's folder on file storage with the flags that such a delete needs
- **THEN** the folder goes to the trash with its `_collection.md`

### Requirement: A save builds a missing listing again and goes on

A save that needs `index.md`, `log.md` or `Sources/index.md` and finds it missing SHALL build the page again in its own write batch and commit. The page SHALL start from the newest readable copy of it in the trash, else from the page of a new vault. The write SHALL be bound to the page's absence, so two saves that find it missing build one page and both are kept. When the page cannot be built, the save SHALL be refused with a code, and its input SHALL be kept.

#### Scenario: The owner removed the index in a file manager

- **WHEN** `index.md` is removed by hand while the service runs, and a client then calls `save_source`
- **THEN** the source is saved and `index.md` lists it
- **AND** the reply says that the page was missing and was built again

#### Scenario: The trash holds a copy

- **WHEN** a missing `index.md` has a copy in the trash
- **THEN** the next save starts from that copy and the reply names its day

#### Scenario: Two saves at once

- **WHEN** two saves find the same page missing at the same time
- **THEN** both are saved, and the vault holds one such page with an entry for each

### Requirement: The reply says that a listing was built again

The reply of a save that carries warnings SHALL say that the listing was missing, and either that its copy from the trash was put back, with the day, or that older entries and the owner's own text are not on it.

#### Scenario: The page of a new vault

- **WHEN** a save builds `log.md` again and the trash holds no copy
- **THEN** the reply says that its older entries and the owner's text are not there

### Requirement: A missing list of projects is not replaced in silence

A save that names a project and finds `_Schema/project-keys.yaml` missing SHALL put back the newest readable copy from the trash, with the project's folder as that copy names it. Without such a copy it SHALL start a new list. The save SHALL go on in both cases, and the reply SHALL ask the owner to check the folder names in the list.

#### Scenario: No copy in the trash

- **WHEN** a client saves a note for a project, and the list of projects is missing with no copy in the trash
- **THEN** the note is saved and a new list holds the project
- **AND** the reply says that the list was missing

### Requirement: A missing collection page names the way back

A refusal with `COLLECTION_NOT_FOUND` SHALL say how to find a deleted `_collection.md` page in the trash and put it back. The words SHALL be the same for a collection that is absent and for one that the caller may not see.

#### Scenario: The page was removed

- **WHEN** a client adds a record to a collection whose `_collection.md` page is gone
- **THEN** the refusal has the code `COLLECTION_NOT_FOUND` and names the trash and the recovery
