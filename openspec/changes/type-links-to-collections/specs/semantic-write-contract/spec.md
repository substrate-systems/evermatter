## ADDED Requirements

### Requirement: A collection's manifest page is a target only for a relation that names collections

A typed relation edge to a live collection manifest page SHALL qualify when the relation's effective object endpoints, its own or inherited, name `role:collection`, and SHALL stay `ineligible_target` for any other relation.
The check SHALL read the relation's declared endpoints and the target's note-type role, and SHALL NOT compare a relation key.

#### Scenario: recorded_in to a manifest qualifies
- **WHEN** a note adds `- recorded_in [[Records/Car Service/_collection]]` in a file-mode vault and that path is a live manifest
- **THEN** the graph holds the qualified edge, with no `ineligible_target` reason

#### Scenario: Another relation to a manifest stays ineligible
- **WHEN** a note adds `- supports [[Records/Car Service/_collection]]`
- **THEN** the edge is marked `ineligible_target`, as before the change

### Requirement: A manifest page stays outside authoring, and only a typed edge to it connects a page

A manifest page SHALL never be a governed authoring page. A prose link to it SHALL NOT count for the rule that a new page connects to the vault; a qualified `recorded_in` edge to it SHALL count, like any typed relation.
A manifest the writer cannot see SHALL resolve like an absent page.

#### Scenario: A prose link to a collection does not connect a page
- **WHEN** a new compiled page's only link is a prose link to a collection's manifest
- **THEN** the page does not satisfy the connectivity rule, as before the change

#### Scenario: A withheld manifest reads as an absent page
- **WHEN** a restricted writer adds an edge to a manifest it cannot see
- **THEN** the write, the menu and the resolver result equal those for a page that does not exist
