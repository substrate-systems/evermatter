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
