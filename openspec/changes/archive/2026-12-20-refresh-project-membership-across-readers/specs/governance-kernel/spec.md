## ADDED Requirements

### Requirement: Project membership follows the current declaration

Readers SHALL combine the names in `project` and `projects`, reading lists, tuples and sets item by item at any depth.
They SHALL ignore cycles, mappings, booleans and false values, and read a number or a date as its text.
They SHALL trim each name, ignore blanks and duplicates, and keep its case.
Access decisions SHALL compare names without regard to case, and a collection manifest SHALL record its names in lower case.

#### Scenario: An author pads a project name

- **WHEN** a page declares `project: " alpha "` and `projects: [" ", alpha]`
- **THEN** ownership review, filters and access checks use the single project `alpha`

#### Scenario: A declaration contains a nested list

- **WHEN** a page declares `project: [[alpha]]` and `projects: [alpha, beta, false]`
- **THEN** the page names only `alpha` and `beta`

### Requirement: A page has one home project when its declaration names one

A reader that needs one project for scoping SHALL use the page's home project.
A `project` key that names one project SHALL give the home project, whatever `projects` also lists.
A `project` key that names several projects SHALL give no home project, and a `projects` list SHALL NOT replace it.
Without a non-blank `project` key, a `projects` list that names exactly one project SHALL give it; otherwise the page SHALL have no home project.
Membership SHALL stay the union of both keys.

#### Scenario: A projects list does not take the home project away

- **WHEN** a page declares `project: alpha` and `projects: [beta]`
- **THEN** the page names `alpha` and `beta`
- **AND** its home project for graph, activation and relation scoping is `alpha`

### Requirement: Project comparisons read names by one rule

Every value that a reader compares with a page's project names SHALL be read by the same trim rule.
That covers a policy scope's `projects` and `exclude.projects`, a filter operand for `page.project`, and a memory contract's `scope.project`.

#### Scenario: A restriction names a padded project

- **WHEN** a restriction scope lists `" harbour "` and a page declares `project: " harbour "`
- **THEN** the restriction selects the page and withholds it from a caller it restricts

### Requirement: Page admission uses current facts

A decision to release a page SHALL never use admission facts that an earlier rule produced.
A change to admission rules SHALL cause the store to refresh those facts even when the parser stays the same.

#### Scenario: An earlier admission rule missed a project

- **WHEN** a caller cannot see a project and an earlier admission rule omitted that project from a page's stored facts
- **THEN** the caller cannot see the page, including while the store refreshes the facts

#### Scenario: A refresh resumes after the rule changes

- **WHEN** an upgrade changes only the admission rules during a refresh
- **THEN** the store refreshes even the pages it processed under the earlier rules

### Requirement: Collections inherit current project membership

A collection and its records SHALL inherit the projects of the current manifest under the page membership rule.
This SHALL preserve the recorded history and all other access checks.

#### Scenario: A restriction applies to an existing collection

- **WHEN** the current manifest lists a restricted project that older metadata missed
- **THEN** the restriction covers the manifest and its records before any further edit
- **AND** the stored manifest and its history keep their original bytes

#### Scenario: A grant applies to an existing collection

- **WHEN** the current manifest lists a caller's only permitted project and every other check permits the read
- **THEN** that caller can read the collection even if older metadata omitted the project
