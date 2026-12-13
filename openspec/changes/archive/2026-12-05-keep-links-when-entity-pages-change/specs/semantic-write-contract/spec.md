## ADDED Requirements

### Requirement: A page changes kind in one move

`files.move` SHALL accept `fields`, the frontmatter values that change with the move.
The new kind SHALL decide the destination folder, and a `new_path` in another folder SHALL be refused.
The page SHALL keep its identity and body, and stored links to it SHALL be rewritten as in any move.
A preview SHALL refuse what its commit refuses. A kind-folder refusal SHALL name `files.move` with `fields`.

#### Scenario: A profile note becomes a person entity
- **WHEN** a profile note is moved to the people folder with `fields` `type: entity` and `entity_type: person`
- **THEN** the page is at the new path as a person entity with its old identity and body
- **AND** a stored link to it from another page now names the new path

#### Scenario: The kind picks the folder
- **WHEN** the same note is moved to the organisations folder with `entity_type: person`
- **THEN** the preview and the commit refuse it alike and nothing moves

#### Scenario: A move without the new kind is refused
- **WHEN** a profile note is moved to the people folder without `fields`
- **THEN** the preview and the commit refuse it alike, and the refusal names `files.move` with `fields`

### Requirement: A kind-changing move passes the new kind's checks

The move SHALL run the new kind's writer checks on the moved page.
`fields` SHALL set or, with null, remove frontmatter keys. Each key SHALL pass the checks `edit_note` applies to it, so a value `edit_note` refuses is refused.
A key the new kind does not declare SHALL be kept and named in the response.
The page's relations SHALL be judged under the new kind. An inbound relation that the new kind makes debt SHALL be reported with its page, not refused.

#### Scenario: An unregistered entity type is refused
- **WHEN** the move sets an `entity_type` that the registry does not define
- **THEN** the preview and the commit refuse it alike and nothing moves

#### Scenario: A duplicate person is refused
- **WHEN** the move would create a person whose name already denotes another person entity
- **THEN** the move is refused with the same name check that entity creation applies

#### Scenario: Topics are left to edit_note
- **WHEN** the move's `fields` sets `topics`
- **THEN** the preview and the commit refuse it with `FIELD_PROTECTED` and name `edit_note`, which registers new topic keys

#### Scenario: A value edit_note refuses is refused
- **WHEN** the move's `fields` sets `exomem_id`, a schema-excluded key, or an alias that another page claims
- **THEN** the preview and the commit refuse it with the code `edit_note` gives, and nothing moves

#### Scenario: A relation the new kind's scope refuses
- **WHEN** the moved page holds a relation whose scope excludes the new kind
- **THEN** the move is refused, the refusal names that relation, and nothing moves

#### Scenario: A field the new kind does not declare
- **WHEN** the moved page carries `topics` and the new kind does not declare it
- **THEN** the page moves with `topics` kept, and the response names `topics`

#### Scenario: An inbound link becomes debt
- **WHEN** another page links to the moved page with a plain link or a relation whose scope excludes entities
- **THEN** the move commits, and the response names that page and its relation as debt

### Requirement: A kind-changing move can be undone

A curation plan's move step and its inverse SHALL carry `fields`, and a move preview's digest SHALL cover them.
The move SHALL behave the same in file mode and store mode.

#### Scenario: A commit with other fields is unpreviewed
- **WHEN** a move commits with the digest of a preview whose `fields` differ from the commit's
- **THEN** the commit is refused as unpreviewed

#### Scenario: Store mode moves the same way
- **WHEN** a vault in store mode runs the profile-to-person move
- **THEN** the result matches the file-mode move: same path, identity, fields and rewritten links

### Requirement: An edit that changes a page's kind leads to the move
`edit_note` SHALL refuse a `type` or `entity_type` change whose new kind belongs in another folder, with `KIND_CHANGE_NEEDS_MOVE`, in preview and commit alike and with no review token. The refusal SHALL give the `files.move` call with `fields` for that page. A `type` change within the same folder family SHALL be unchanged.

#### Scenario: A profile note set to an entity type
- **WHEN** an agent sets `type: entity` or `entity_type: person` on a profile note with `edit_note`
- **THEN** the preview and the commit refuse it with `KIND_CHANGE_NEEDS_MOVE`, the page is unchanged, and the message gives the move call with `fields`

#### Scenario: One compiled type to another
- **WHEN** an agent sets `type: insight` on a profile note
- **THEN** the edit previews and commits as before
