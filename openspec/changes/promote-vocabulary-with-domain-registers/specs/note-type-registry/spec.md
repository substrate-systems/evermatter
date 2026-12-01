## ADDED Requirements

### Requirement: Promoted note types inherit their parent's role

A promotion SHALL name a registered parent.
The new type SHALL take its parent's note-type role, `time_bounded` and `sources`, and SHALL declare its own folder when its role is `compiled`.
A restore SHALL remove a promoted type without changing page bytes.

#### Scenario: A promoted compiled type gets compiled behaviour
- **WHEN** an owner promotes `meeting-note` under `insight` with folder `Notes/Meetings`, then creates a page through `remember` in a `nested` vault
- **THEN** the page lands in `Notes/Meetings`, carries the compiled obligations of `insight`, and the notes index counts it
- **AND** after a restore, the page keeps its bytes and surfaces as unregistered note-type debt

### Requirement: Typed creation follows the registry

Typed creation SHALL place a page of a registered compiled type in its declared folder.
It SHALL apply the type's required fields, statuses, sections and typed fields from the registry.
The notes index SHALL count each compiled folder, including a new one.
A promoted type that declares no typed fields of its own SHALL need no new tool parameter.

#### Scenario: A new compiled folder enters the notes index
- **WHEN** typed creation writes the first page of a vault-defined compiled type
- **THEN** the notes index gains an entry and a count for its folder
