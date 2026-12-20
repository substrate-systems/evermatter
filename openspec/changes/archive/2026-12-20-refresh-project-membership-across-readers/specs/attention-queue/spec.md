## MODIFIED Requirements

### Requirement: A page's projects are read item by item

Ownership review SHALL use the project membership rule in `governance-kernel` to determine which projects a page names.

#### Scenario: A page lists one project

- **WHEN** an agent creates a compiled page with `projects: [project-alpha]`
- **THEN** its `ownership_review` item asks whether the page belongs in `project-alpha`
- **AND** the keep call that the item hands out decides it and closes only that item

#### Scenario: A page's project is an unquoted wikilink

- **WHEN** a compiled page's file carries `project: [[project-alpha]]` and the page is asked
- **THEN** its `ownership_review` item asks whether the page belongs in `project-alpha`
- **AND** the keep call that the item hands out decides it

#### Scenario: A page says it has no project

- **WHEN** a compiled page carries `project: no`
- **THEN** the page names no project and no `ownership_review` item exists for it
