## ADDED Requirements

### Requirement: A Records link value names its page by its path whenever the writer can see it

A Records or Planning `link` value that names an existing page by vault path SHALL resolve through the path and the page's own identity, without a vault index. The duplicate-identity check SHALL run over the borrowed corpus, or over a cold walk that reads the whole vault; only when the walk stops at its cap SHALL the page's own identity be accepted without it.

#### Scenario: A path resolves on a vault larger than the cold walk

- **WHEN** the corpus cannot be borrowed and the vault holds more pages than the cold walk reads
- **THEN** a `link` value naming an existing page by its vault path is stored as that page's memory reference

#### Scenario: A path to a page with a duplicated identity stays as written

- **WHEN** the cold walk reads the whole vault and another page holds the same identity as the page a path names
- **THEN** the value is stored as written with a warning

### Requirement: A link warning never calls an unchecked value missing

A write SHALL say that a `link` value names no page only when a complete index found no visible target. When no complete index could answer, the warning SHALL say that the value could not be checked now. A value naming a page without an identity SHALL be kept as written with a warning that says so.

#### Scenario: An unchecked value is not called missing

- **WHEN** no index can answer for a bare title at write time
- **THEN** the value is stored as written and the warning says it could not be checked now

### Requirement: The relation census reports link health

The relation census SHALL count link pairs in the caller's graph view. It counts resolved pairs by source and target page. For pairs without a resolved edge, it counts each source page and spelling once. A spelling that matches several pages is ambiguous. A spelling with no match is a forward reference, except that a Records or Planning path without a resolved edge is unresolved. A spelling can also be unresolved when it matches a page and the graph holds no edge.

The census SHALL report resolved links per page, including written and derived counts that can overlap. It SHALL also report orphan and isolated rates, entity pages and collection manifests with inbound links, and forward references by target with referrer counts.

#### Scenario: A repaired link moves the counts

- **WHEN** a link names no page, the page is then created, and the graph rebuilds
- **THEN** the next census reports one fewer forward-reference pair and one more resolved pair

### Requirement: Census counts name their source and show unknown

Each census count SHALL name the graph generation it read, and page classes SHALL come from registry attributes. A count that the census could not compute SHALL be reported as unknown with its reason, never as zero.

#### Scenario: An unreadable count is unknown

- **WHEN** stored edges do not record which resolution stage chose their targets
- **THEN** the census reports the count of links resolved by alias as unknown and gives the reason
