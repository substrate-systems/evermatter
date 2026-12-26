## ADDED Requirements

### Requirement: Project filters use page membership

The filter `page.project` and the project shortcut SHALL use the project membership rule in `governance-kernel` for direct and indexed reads.
The existence operator SHALL test whether the page declares either field, even when the fields name no projects.
A filter operand for `page.project` SHALL be read by the trim rule that reads the page's names, so a padded operand matches a page that names the project.

#### Scenario: An indexed page declares several projects

- **WHEN** a page declares `project: [alpha, beta]` and `projects: [gamma]`
- **THEN** filtering for any of the three names finds the page in direct and indexed reads

#### Scenario: A padded operand

- **WHEN** a filter names `" alpha "` for `page.project` and a page declares `project: alpha`
- **THEN** the page matches

#### Scenario: An explicit empty declaration

- **WHEN** a page declares `project: []`
- **THEN** its project field exists and matches no project name
- **AND** a page with neither field fails the same existence test

### Requirement: A project filter refuses only while the membership rule is behind

A project-filtered search on a store-mode vault SHALL refuse as warming only while the stored page admission generation differs from the current one.
A parser pass alone SHALL leave it answering through the pass, with the same caveat as any other search.

#### Scenario: A refresh stops between matching pages

- **WHEN** a project-only search runs while the stored admission generation differs from the current one, with matching pages on both sides of the cursor
- **THEN** the search refuses as warming and returns no partial answer
- **AND** after the refresh the same search returns both pages

#### Scenario: A parser pass runs and the membership rule is unchanged

- **WHEN** a project-filtered search runs during a parser pass whose stored admission generation is current
- **THEN** the search answers and does not refuse as warming
