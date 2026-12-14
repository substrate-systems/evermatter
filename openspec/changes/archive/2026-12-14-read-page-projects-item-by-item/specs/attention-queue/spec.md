## ADDED Requirements

### Requirement: A page's projects are read item by item

The ownership review family and governance page membership SHALL read a page's `project` and `projects` values item by item when a value is a list, tuple or set, at any depth. A mapping, a boolean or another false value SHALL name no project. A release decision SHALL never use page-admission facts derived with an earlier reading.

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
