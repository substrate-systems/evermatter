## ADDED Requirements

### Requirement: One service feature serves four note operations

The service SHALL serve four door operations: `notes.read` through `inspect_memory`, and `notes.create`, `notes.supersede` and `notes.set_status` through `manage_memory`. Each SHALL be a service command that no agent listing names. Each SHALL declare the service feature `guarded_notes`, and discovery SHALL list it from those declarations. Each SHALL run the existing code for its effect and SHALL NOT write through a second path.

#### Scenario: Discovery advertises the feature

- **WHEN** a client requests discovery from a cell that serves the four operations
- **THEN** the service contract lists `guarded_notes`
- **AND** its limits list `guarded_note_text_bytes` and `guarded_note_history_page`

#### Scenario: An agent listing omits the operations

- **WHEN** an agent lists the tools and the door operations
- **THEN** no listing names `notes.read`, `notes.create`, `notes.supersede` or `notes.set_status`
- **AND** a call to `notes.read` through `inspect_memory` still answers

### Requirement: Each operation takes and returns closed fields

Each operation SHALL take only its closed list of request fields and SHALL return its closed list of reply fields. A request field outside the list SHALL refuse before any write. `notes.create`, `notes.supersede` and `notes.set_status` SHALL take the relation-review fields `relation_disposition`, `relation_review_hash` and `relation_review_reason`. The typed tools and their generated schemas SHALL NOT change.

#### Scenario: An unknown request field

- **WHEN** a caller sends `notes.create` with a field outside its list
- **THEN** the service refuses the call
- **AND** the vault holds no new note

#### Scenario: The typed supersede keeps its schema

- **WHEN** an agent lists the schema of the typed supersede tool
- **THEN** the schema has no `expected_hash` field

### Requirement: A write reply holds only its fields on every door

A write reply SHALL hold exactly its closed reply fields on MCP, REST and CLI. It SHALL NOT carry the writer's derived-graph or advice state. When the writer lost a commit's reply and kept only its portable receipt, a resend under the same key SHALL rebuild the reply with its fields and the hash of the file written, or SHALL refuse with `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` and say that the save is stored.

#### Scenario: A write reply on each door

- **WHEN** a caller commits `notes.create` and then `notes.set_status` through MCP, REST or CLI
- **THEN** the create reply holds exactly `path`, `ref`, `content_hash`, `already_committed` and `warnings`
- **AND** the status reply holds exactly `path`, `ref`, `content_hash`, `status` and `warnings`

#### Scenario: A resend after a lost reply

- **WHEN** a create, supersede or status commit lands, the writer loses its reply, and the caller resends it under the same key
- **THEN** the reply holds exactly its fields
- **AND** its `content_hash` is the hash of the file that the commit wrote

#### Scenario: A resend after a lost supersede reply and a later edit

- **WHEN** a supersede commit lands, the writer loses its reply, and another writer then edits the successor
- **AND** the caller resends the supersede under the same key
- **THEN** the reply carries `already_committed: true` and the hash of the file that the commit wrote
- **AND** its `current_content_hash` is the successor's hash after the edit

#### Scenario: A reply that the writer could not store

- **WHEN** a commit lands and the writer then fails to store its reply
- **THEN** the call answers `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN`
- **AND** the caller resends once with the same key and arguments, and the resend rebuilds the reply

#### Scenario: A lost reply that the vault no longer proves

- **WHEN** a caller resends a commit whose reply was lost, and the vault no longer proves that reply
- **THEN** the resend answers `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN`
- **AND** the caller reads the note with `notes.read` and does not resend again

### Requirement: The guarded read returns the state of one note

`notes.read` SHALL take a `path`. It SHALL return the note's path, ref, frontmatter, body text, `content_hash`, status and lifecycle class, and its `supersedes` and `superseded_by` links. It SHALL return one page of revision history, at most 50 entries, with a continuation for the next page.

#### Scenario: A read for a later supersede

- **WHEN** a caller reads a note with `notes.read`
- **THEN** the reply carries the body text and the `content_hash` of the stored file
- **AND** a `notes.supersede` with that hash as `expected_hash` passes the hash guard

#### Scenario: The history spans more than one page

- **WHEN** a note has more retained revisions than `history_limit`
- **THEN** the reply holds `history_limit` entries and a continuation
- **AND** a read with that continuation returns the next entries

### Requirement: The guarded read binds and pads as `read_memory` does

`notes.read` SHALL omit the revision history when the note has no stable ref, as `read_memory` does. It is a direct read by path: a restricted caller's refusal SHALL complete no sooner than the restricted direct-read refusal floor of `read_memory`.

#### Scenario: A note without a stable ref

- **WHEN** a caller reads a note that has no stable ref
- **THEN** the reply carries the note's other read fields
- **AND** it carries no `revision_history`

#### Scenario: A restricted caller reads a withheld note

- **WHEN** a restricted caller sends `notes.read` for a note that the release gate withholds, and for a path that does not exist
- **THEN** the two refusals are the same `NOT_FOUND` refusal
- **AND** both complete no sooner than the restricted refusal floor

### Requirement: Guarded writes refuse a stale content hash

`notes.supersede` and `notes.set_status` SHALL require `expected_hash`, the `content_hash` of the version that the caller holds. When the note's current `content_hash` differs, the service SHALL refuse with `STALE_EDIT` and SHALL write nothing. This SHALL hold for a change before the call and for a change during the write. A caller SHALL learn of another writer's later write through this refusal.

#### Scenario: The note changed after the read

- **WHEN** a caller reads a note, another writer edits it, and the caller sends `notes.set_status` with the first hash
- **THEN** the service refuses with `STALE_EDIT`
- **AND** the note keeps the other writer's version

#### Scenario: A supersede on a changed predecessor

- **WHEN** a caller sends `notes.supersede` with an `expected_hash` that the predecessor no longer holds
- **THEN** the service refuses with `STALE_EDIT`
- **AND** no successor note exists

#### Scenario: A queued agent edit lands after the read

- **WHEN** a caller reads a note while an agent's edit of it waits in the intake
- **AND** the edit applies before the caller's `notes.set_status`
- **THEN** the service refuses the caller's write with `STALE_EDIT`

### Requirement: Each write reply carries the hash for the next write

A create or supersede reply SHALL carry `content_hash`, the hash of the draft's own output from the frozen draft bytes. A draft replay SHALL also carry `current_content_hash` when the note's current hash differs. A `notes.set_status` reply SHALL carry the hash of the file that its edit wrote. A caller SHALL bind its next write to `content_hash`, not to a read-back. Under a view in store mode, the note operations SHALL admit a note from its path and bytes, also before its derivation runs.

#### Scenario: A create and then a status transition

- **WHEN** a caller commits `notes.create` and then sends `notes.set_status` with the reply's `content_hash`
- **THEN** the status transition passes the hash guard

#### Scenario: A read under a view before the derivation runs

- **WHEN** in store mode a note in the view scope and a note outside it commit, and their derivations are still pending
- **THEN** `notes.read` of the inside note under `owner_memory` returns its `content_hash`
- **AND** `notes.read` of the outside note under `owner_memory` refuses as for a path that does not exist

#### Scenario: A draft replay after another writer's edit

- **WHEN** a caller's `notes.create` commits, another writer edits the note, and the caller resends the same draft identity
- **THEN** the reply's `content_hash` is the hash of the draft's own output
- **AND** the reply carries the edited note's hash as `current_content_hash`
- **AND** a `notes.set_status` bound to `content_hash` refuses with `STALE_EDIT`

### Requirement: A preview runs the commit's checks and writes nothing

`notes.create` and `notes.supersede` SHALL take `validate_only`. A preview SHALL run every check of the commit: fields, note type and status, relation review, vocabulary, the read-view write checks and, for a supersede, the hash guard. A preview SHALL write nothing to the vault or the idempotency store. It SHALL return the draft fields, the destination path and the relation-review state.

#### Scenario: A preview of a create

- **WHEN** a caller sends `notes.create` with `validate_only` set
- **THEN** the reply carries `draft_id`, `draft_hash`, `draft_token`, the destination path and `reviewed_none_required`
- **AND** the vault holds no new note

#### Scenario: A preview with a stale hash

- **WHEN** a caller previews `notes.supersede` with a stale `expected_hash`
- **THEN** the service refuses with `STALE_EDIT`, as the commit would

#### Scenario: A preview does not take the commit's key

- **WHEN** a caller previews with an idempotency key and then commits with the same key
- **THEN** the commit runs and does not return the preview

### Requirement: A create or supersede commits its previewed draft

A commit of `notes.create` or `notes.supersede` SHALL require the draft fields that its preview returned. A commit without all three SHALL refuse with `INVALID_DRAFT_TOKEN` before the leaf runs. A note that needs a reviewed-none decision SHALL commit only with the review fields. Neither operation SHALL take `vocabulary_decision`.

#### Scenario: A commit without its draft identity

- **WHEN** a caller sends `notes.create` without `validate_only` and without `draft_token`
- **THEN** the service refuses with `INVALID_DRAFT_TOKEN`
- **AND** the vault holds no new note

#### Scenario: A note without a qualifying relation

- **WHEN** a preview of `notes.create` reports `reviewed_none_required`
- **AND** the caller commits with its draft fields and no review fields
- **THEN** the service refuses with `INVALID_RELATION_REVIEW`
- **AND** a commit with `relation_disposition` set to `reviewed_none`, a reason and the preview's `relation_review_hash` creates the note

### Requirement: A note that needs a vocabulary decision refuses with its preparation

When the leaf returns a vocabulary preparation, `notes.create` and `notes.supersede` SHALL refuse with `VOCABULARY_DECISION_REQUIRED`. The refusal SHALL carry the preparation in its `diagnostics`. The service SHALL write nothing.

#### Scenario: A create that needs a new term

- **WHEN** a caller previews `notes.create` for a note whose fields need a term that the vocabulary lacks
- **THEN** the service refuses with `VOCABULARY_DECISION_REQUIRED`
- **AND** the refusal carries the vocabulary preparation

### Requirement: A replay returns the first result

A write sent again with the same idempotency key and the same arguments within the key's retention SHALL return the first result. A `notes.create` or `notes.supersede` whose draft identity already committed SHALL return the note that the draft made. The reply SHALL carry `already_committed: true` and the commit reply fields. This SHALL hold with any key or none.

#### Scenario: A create replayed after a lost reply

- **WHEN** a caller's `notes.create` commits and the reply is lost
- **AND** the caller sends the same draft identity again under a new idempotency key
- **THEN** the reply carries `already_committed: true`, the note's path and ref, and the draft's `content_hash`
- **AND** the vault holds one note for that draft

#### Scenario: A supersede replayed after it landed

- **WHEN** a caller's `notes.supersede` commits and the caller resends it with the same draft identity and the old `expected_hash`
- **THEN** the reply carries `already_committed: true`, the successor's path and ref, and the draft's `content_hash`
- **AND** the service does not refuse with `STALE_EDIT` or `ALREADY_SUPERSEDED`

#### Scenario: A status transition replayed with its key

- **WHEN** a caller resends `notes.set_status` with the same key and arguments within the key's retention
- **THEN** the reply equals the first reply

### Requirement: A supersede admits its predecessor as a write target

`notes.supersede` SHALL run the typed supersede's predecessor check before it reads or writes the predecessor. A predecessor that the caller may not write SHALL refuse with `WRITE_REFUSED`. A predecessor that the caller may not see SHALL refuse as a missing predecessor. This SHALL hold with and without a view.

#### Scenario: A restricted connector without a view

- **WHEN** a connector whose write boundary excludes a page sends `notes.supersede` for that page without a view
- **THEN** the service refuses with `WRITE_REFUSED`
- **AND** no successor note exists, and the page does not change

### Requirement: Writes run their checks in a fixed order

After its field checks, each write SHALL run target admission first: the predecessor check for `notes.supersede`, and view admission under a view. The idempotency or draft replay SHALL follow, then the stale-hash check. `notes.set_status` SHALL then apply the equal-status no-op. A replay SHALL NOT return a result about a note that the caller may not write or see.

#### Scenario: A key replay under a view

- **WHEN** a caller commits a write without a view, and then sends the same key and arguments under `owner_memory`
- **AND** the target is outside the view
- **THEN** `notes.set_status` refuses with `NOT_FOUND`, `notes.supersede` with `OLD_NOT_FOUND`, and `notes.create` with `WRITE_REFUSED`
- **AND** the reply carries nothing from the first result

#### Scenario: A supersede key replay whose successor is outside the view

- **WHEN** a caller commits `notes.supersede` of an inside note, and its successor lies outside the view
- **AND** the caller sends the same key and arguments under `owner_memory`
- **THEN** view admission covers the successor that the draft token names, by the `read-views` rules for a resend
- **AND** the service refuses with `WRITE_REFUSED`
- **AND** the reply carries nothing from the first result

#### Scenario: A stale hash and an equal status

- **WHEN** a caller sends `notes.set_status` with a stale `expected_hash` and the note's current status
- **THEN** the service refuses with `STALE_EDIT`

#### Scenario: A current hash and an equal status

- **WHEN** a caller sends `notes.set_status` with the current `expected_hash` and the note's current status
- **THEN** the service writes nothing
- **AND** the reply carries the current `content_hash`

### Requirement: A status transition sets a declared status

`notes.set_status` SHALL take `path`, `expected_hash`, `status`, `why` and the review fields. The service command SHALL refuse a status that the note's type does not declare with `INVALID_NOTE`, naming `status`. It SHALL refuse a status of the `superseded` lifecycle class with `INVALID_NOTE`. It SHALL refuse a note that is already superseded with `ALREADY_SUPERSEDED`. The edit leaf SHALL NOT change.

#### Scenario: A declared status

- **WHEN** a caller sets a note of a type that declares `active` and `draft` from `active` to `draft`
- **THEN** the note's status is `draft`
- **AND** the reply carries the note's new `content_hash`

#### Scenario: A status outside the type's list

- **WHEN** a caller sets a status that the note's type does not declare
- **THEN** the service refuses with `INVALID_NOTE` and names `status`

#### Scenario: A superseded status set directly

- **WHEN** a caller sets a status whose lifecycle class is `superseded`
- **THEN** the service refuses with `INVALID_NOTE`
- **AND** the note does not change

### Requirement: A restore runs the relation review

A status transition that moves a retired or draft note back to a live status SHALL run the relation review of the leaf. When the note needs a review, the transition SHALL commit only with the review fields.

#### Scenario: A restore that needs no review

- **WHEN** a caller sets a `draft` note with a qualifying relation back to `active`
- **THEN** the note's status is `active`

#### Scenario: A restore that needs a review

- **WHEN** a caller sets a retired note with no qualifying relation back to `active` without review fields
- **THEN** the service refuses with `INVALID_RELATION_REVIEW`
- **AND** the same transition with `relation_disposition` set to `reviewed_none` and a reason sets the status to `active`

### Requirement: Guarded writes never queue and keep no input

`notes.create`, `notes.supersede` and `notes.set_status` SHALL NOT queue in the write intake and SHALL keep no input for redeem. A busy cell SHALL refuse with `MUTATION_BUSY` or `MUTATION_WARMING`. A write whose outcome is unknown SHALL answer `MUTATION_OUTCOME_UNKNOWN`. A write that committed and lost its reply SHALL answer `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN`.

#### Scenario: A busy cell

- **WHEN** a caller sends `notes.set_status` while the writer boundary stays busy
- **THEN** the service refuses with `MUTATION_BUSY`
- **AND** the intake store holds no row for the call

### Requirement: Each note operation accepts a read view

Each of the four operations SHALL declare `read_views`, apply the `read-views` rules and have a sample in its differential run. Under a view, `notes.read` SHALL refuse an outside note as a missing note. A write or preview SHALL pass only when the caller could make it without the view and the resulting note lies in the view scope.

#### Scenario: A create outside the view scope

- **WHEN** a caller sends `notes.create` under `owner_memory` for a note that the view scope does not select
- **THEN** the service refuses with `READ_VIEW_WRITE_OUTSIDE`
- **AND** the vault holds no new note

#### Scenario: A read of an outside note

- **WHEN** a caller sends `notes.read` under `owner_memory` for a note outside the view
- **THEN** the refusal equals the refusal for a path that does not exist

#### Scenario: A status transition keeps its note in the view

- **WHEN** a caller sends `notes.set_status` under `owner_memory` for a note inside the view
- **THEN** the transition commits and its reply echoes the view
- **AND** the note stays in the view, because no scope selector reads `status`

### Requirement: Each note operation has a fixed bound

`notes.read` SHALL make two bounded reads of the page and read one history page of at most 50 entries. `notes.create` and `notes.supersede` SHALL refuse a note text over `guarded_note_text_bytes` with `CONTENT_TOO_LARGE` before the leaf runs.

#### Scenario: A text over the bound

- **WHEN** a caller previews `notes.create` with a body one byte over `guarded_note_text_bytes`
- **THEN** the service refuses with `CONTENT_TOO_LARGE`
