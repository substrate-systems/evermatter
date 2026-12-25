# note-type-registry Specification

## Purpose

The note-type registry declares the roles that pages may serve. Writers and relation checks use these roles to select eligible pages, including collection manifests.

## Requirements

### Requirement: A collection's manifest page has the pack-only collection role

The closed note-type role set SHALL include `collection`, and the shipped `collection` type SHALL declare it.
Only the shipped pack SHALL declare the `collection` role; a vault type that declares it SHALL be refused.
No role predicate for `compiled`, `entity`, `source` or `evidence` SHALL match a page with the `collection` role.
The `collection-summary` and `collection-saved-view` types SHALL keep no role.

#### Scenario: A manifest page fits a collection endpoint
- **WHEN** a relation's object endpoint is `role:collection` and the target is a collection's manifest page
- **THEN** the endpoint fits

#### Scenario: The new role changes no other page selection
- **WHEN** code selects compiled, entity, source or evidence pages
- **THEN** a collection's manifest page is selected exactly as before the change

#### Scenario: A vault type cannot claim the role
- **WHEN** an owner saves a vault note type with role `collection`
- **THEN** the save is refused with `INVALID_NOTE_TYPE_ROLE`

### Requirement: Promoted note types inherit their parent's attributes

A promotion SHALL name a registered parent.
The new type SHALL inherit every attribute of its parent except `folder`, `index_row` and `profile`.
It SHALL declare its own folder when its role is `compiled`, SHALL count in its own notes-index row, and SHALL never be a preference profile.
A restore SHALL remove a promoted type without changing page bytes.

#### Scenario: A promoted compiled type gets compiled behaviour
- **WHEN** an owner promotes `meeting-note` under `insight` with folder `Notes/Meetings`, then creates a page through `remember` in a `nested` vault
- **THEN** the page lands in `Notes/Meetings`, carries the compiled obligations of `insight`, and the notes index counts it
- **AND** after a restore, the page keeps its bytes and surfaces as unregistered note-type debt

#### Scenario: A promoted child keeps its own index row and is no profile
- **WHEN** an owner promotes `lab-note` under `research-note` with folder `Notes/Lab`, and `diet-profile` under `profile` with folder `Notes/Diet`
- **THEN** a `lab-note` page counts in the notes index's `lab-note` row, not in the `research` row
- **AND** `diet-profile` pages are not served as preference profiles

### Requirement: Typed creation follows the registry

Typed creation SHALL place a page of a registered compiled type in its declared folder.
It SHALL apply the type's required fields, statuses, sections and typed fields from the registry.
The notes index SHALL count each compiled folder, including a new one.
A promoted type that declares no typed fields of its own SHALL need no new tool parameter.

#### Scenario: A new compiled folder enters the notes index
- **WHEN** typed creation writes the first page of a vault-defined compiled type
- **THEN** the notes index gains an entry and a count for its folder

### Requirement: Every site normalises a note-type value the same way

Every site that reads a page's note type SHALL case-fold it and strip surrounding whitespace before the registry lookup.

#### Scenario: A mixed-case type resolves alike everywhere

- **WHEN** a page carries `type: Insight `
- **THEN** activation, ranking, bridges, curation, source closure and stable identity all treat it as `insight`

### Requirement: The claim store follows the registry digest

The claim store SHALL bind to the note-type registry's effective digest.
A committed note-type save or restore SHALL change claim scope at the next claim read, without a page write or a rebuild.

#### Scenario: A restore changes claim scope at once

- **WHEN** the owner restores a promoted compiled type away
- **THEN** the next claim read no longer scopes that type's pages as compiled, and no page was written

### Requirement: A typed creation with an entity type names the entity create

When a typed creation or its preview names an unregistered note type that the entity-type registry resolves, and that is no line category, the refusal SHALL name the operation that creates an entity page and its required arguments, with the resolved entity type. The entity types SHALL come from the registry that the caller may read.

#### Scenario: A note of type person

- **WHEN** an agent calls or previews `create_note` with `type: People`
- **THEN** the refusal names `connections.create_entity` with `entity_type` `person`, `name` and `summary`, and writes nothing
