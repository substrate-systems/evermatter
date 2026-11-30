## ADDED Requirements

### Requirement: A Records link value names its page whenever the writer can see it

A Records or Planning `link` value that names an existing page by vault path SHALL resolve through the path and the page's own identity, without a vault index. When the published corpus cannot be borrowed, a bare title SHALL resolve through the persisted activation name table under the writer's visibility, when exactly one visible page matches it by path, stem or title under the warm resolver's rules. An alias or a folded spelling SHALL NOT resolve it.

#### Scenario: A path resolves on a vault larger than the cold walk

- **WHEN** the corpus cannot be borrowed and the vault holds more pages than the cold walk reads
- **THEN** a `link` value naming an existing page by its vault path is stored as that page's memory reference

#### Scenario: A title resolves while the corpus is unavailable

- **WHEN** the corpus cannot be borrowed and exactly one visible page carries the value as its title
- **THEN** the value is stored as that page's memory reference

#### Scenario: The cold path decides as the warm resolver does

- **WHEN** the corpus cannot be borrowed and the value is only a page's alias
- **THEN** the value is not resolved to that page, as the warm resolver would not resolve it

### Requirement: A link warning never calls an unchecked value missing

A write SHALL say that a `link` value names no page only when a complete index found no visible target. When no complete index could answer, the warning SHALL say that the value could not be checked now. A value naming a page without an identity SHALL be kept as written with a warning that says so.

#### Scenario: An unchecked value is not called missing

- **WHEN** no index can answer for a bare title at write time
- **THEN** the value is stored as written and the warning says it could not be checked now

### Requirement: The relation census reports link health

The relation census SHALL report link pairs (distinct source page and target) from the graph sidecar by state: resolved; ambiguous; forward reference, naming no page; unresolved, naming a page with no edge. It SHALL also report resolved links per page split into written and derived, orphan and isolated rates, entity pages with an inbound edge, forward references by target with referrer counts, collection manifests with inbound links, and the duplicate-fact candidate count.

#### Scenario: A repaired link moves the counts

- **WHEN** a link names no page, the page is then created, and the graph rebuilds
- **THEN** the next census reports one fewer forward-reference pair and one more resolved pair

### Requirement: Census counts name their source and show unknown

Each census count SHALL name the graph generation it read, and page classes SHALL come from registry attributes. A count that the census could not compute SHALL be reported as unknown with its reason, never as zero.

#### Scenario: An unreadable count is unknown

- **WHEN** the duplicate-fact detector cannot read the collection store
- **THEN** the census reports the duplicate-fact candidate count as unknown with the reason
