## ADDED Requirements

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
