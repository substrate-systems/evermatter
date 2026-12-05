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
`fields` SHALL accept the new kind's declared keys, refuse identity and lineage keys, and remove a key set to null.
An old-kind key the new kind does not declare SHALL be refused, by name, until `fields` removes it.
The page's relations SHALL be judged under the new kind. Inbound plain links that now join two entities SHALL be reported as debt.

#### Scenario: An unregistered entity type is refused
- **WHEN** the move sets an `entity_type` that the registry does not define
- **THEN** the preview and the commit refuse it alike and nothing moves

#### Scenario: A duplicate person is refused
- **WHEN** the move would create a person whose name already denotes another person entity
- **THEN** the move is refused with the same name check that entity creation applies

#### Scenario: A relation the new kind's scope refuses
- **WHEN** the moved page holds a relation whose scope excludes the new kind
- **THEN** the move is refused, the refusal names that relation, and nothing moves

#### Scenario: A field the new kind does not declare
- **WHEN** the moved page carries `topics` and the new kind does not declare it
- **THEN** the move is refused with a list that names `topics`, until `fields` sets it to null

### Requirement: A kind-changing move can be undone

The lineage entry SHALL record the prior path and the prior fields, so a move back with those fields restores the page.
A curation plan's move step and its inverse SHALL carry `fields`.
The move SHALL behave the same in file mode and store mode.

#### Scenario: A move back restores the page
- **WHEN** the moved page is moved back to its prior path with the prior fields from its lineage entry
- **THEN** the page is again a profile note at its prior path with its identity, and links follow it

#### Scenario: Store mode moves the same way
- **WHEN** a vault in store mode runs the profile-to-person move
- **THEN** the result matches the file-mode move: same path, identity, fields and rewritten links
