## ADDED Requirements

### Requirement: A page's projects are read item by item

One reader SHALL read a page's `project` and `projects` values for ownership review, `find` project filters and governance project selectors. It SHALL read a list, tuple or set item by item at any depth. A mapping, a boolean or another false value SHALL name no project. A store SHALL never use page-admission facts derived with an earlier reading.

#### Scenario: A page lists one project

- **WHEN** an agent creates a compiled page with `project: [project-alpha]`
- **THEN** its `ownership_review` item asks whether the page belongs in `project-alpha`
- **AND** the keep call that the item hands out decides it and closes only that item

#### Scenario: A page's project is an unquoted wikilink

- **WHEN** an agent creates a compiled page with `project: [[project-alpha]]`
- **THEN** the page names the project `project-alpha`
- **AND** the keep call that its `ownership_review` item hands out decides it

#### Scenario: A page says it has no project

- **WHEN** a compiled page carries `project: no`
- **THEN** the page names no project and no `ownership_review` item exists for it
