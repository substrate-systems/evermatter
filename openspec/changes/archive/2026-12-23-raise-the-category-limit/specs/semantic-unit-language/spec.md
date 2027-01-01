## ADDED Requirements

### Requirement: A Statement Carries At Most 32 Categories
A unit SHALL carry at most 32 categories. The parser and the save SHALL use the same fixed limit: a line over it SHALL stay plain Markdown when read, and a save that writes one SHALL be refused with `too_many_categories`, naming the first extra element and the limit. The limit SHALL NOT be a setting.

#### Scenario: A long list of categories saves
- **WHEN** an agent saves a statement with 12 categories
- **THEN** the save commits and the unit carries the 12 categories in order

#### Scenario: A runaway list is refused
- **WHEN** an agent saves a statement with 33 categories
- **THEN** the save is refused with `too_many_categories`, naming element 33 and the limit 32

### Requirement: Raising The Limit Derives Only Pages With A Longer List
A store whose rows were derived under a lower limit SHALL derive again the pages it derives, stored or not owned by the store, whose text holds a category list longer than that limit, found by a text pre-scan, and SHALL NOT derive any other page for this reason. The store SHALL record the limit its rows reflect in the `store_meta` key `vault_store_category_limit`, and SHALL keep serving reads while the pages derive.

#### Scenario: A stored 9-category line becomes a unit
- **WHEN** a store derived under 8 holds a hand-written page with a 9-category line and starts under 32
- **THEN** that page derives again and the line is a unit with all 9 categories, and pages with no longer list do not derive again

#### Scenario: A file the store does not own is derived again
- **WHEN** a store derived under 8 derives a hand-written file outside the managed root with a 9-category line and starts under 32
- **THEN** that file derives again and the line is a unit with all 9 categories

#### Scenario: A full pass resumed from an older build's cursor
- **WHEN** this build resumes a full pass whose cursor an older build under 8 wrote
- **THEN** the pass records the limit 8 when it ends, and the limit batches then derive the pages with a longer list that the older build passed

### Requirement: The Category Limit Enters No Identity
The category limit SHALL NOT enter a page's generation, the registry identity, the catalogue reconcile's generation check or the embedding publication's identity. A page whose bytes do not change SHALL keep its generation and its vectors across a change of the limit.

#### Scenario: Embeddings stay current
- **WHEN** a store starts under 32 after being derived under 8
- **THEN** the registry identity is unchanged and no embedding publication of an unaffected page goes stale

### Requirement: Python And Rust Read The Same Category Limit
The Rust side SHALL read the category limit only from the read engine's unit state, which carries `semantic_units.MAX_CATEGORIES`, and SHALL move to 32 in the same release as Python. A parity case SHALL cover a 9-category line and a 33-category save.

#### Scenario: Both engines agree on a 9-category line
- **WHEN** Python and Rust read the same page with a 9-category line under the limit of 32
- **THEN** both derive one unit with the same 9 categories in the same order
