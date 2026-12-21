## ADDED Requirements

### Requirement: A unique reference holds each value on at most one row

A reference declaration MAY set `unique: true`. A create, append, update or import SHALL then refuse a row whose normalised value another current row of the collection already holds. Normalisation SHALL turn a canonical row ref into the target row's natural key, resolved over all rows whatever the writer can read, and a composite key into the tuple of its parts. Any other value SHALL stay as stored, so the check does not depend on resolution.

#### Scenario: A second row for one parent
- **WHEN** `batch` declares a unique reference and an agent appends a second row whose `batch` names a parent that an existing row already names
- **THEN** the append is refused, and the refusal names the field and the value

#### Scenario: A row ref and a key name one parent
- **WHEN** one row holds a parent's natural key and a second append holds that parent's canonical row ref
- **THEN** the second append is refused

#### Scenario: Two rows with the same unresolved value
- **WHEN** an agent appends two rows whose `batch` holds the same value that names no parent yet
- **THEN** the second append is refused

### Requirement: Uniqueness is checked over every row and names none that the writer cannot read

The uniqueness check SHALL read every current row, including rows that the writer cannot read, and SHALL scan the collection while the reference index is not ready. A refusal caused by a row the writer cannot read SHALL equal the refusal caused by a readable row, and SHALL name no row. A revise that adds `unique` to a reference whose current rows repeat a value SHALL be refused with the count of repeated values.

#### Scenario: A hidden conflicting row
- **WHEN** a writer who cannot read the existing row with a value appends a row with the same value
- **THEN** the append is refused with the same refusal that a readable conflict gives, and it names no row

#### Scenario: Adding uniqueness over duplicates
- **WHEN** an owner revises a reference to add `unique: true` and two current rows hold one value
- **THEN** the revise is refused with one repeated value counted

### Requirement: A reference can protect the rows it names from retraction

A reference declaration MAY set `on_retract: "refuse"`. Create and revise SHALL accept it only from a principal with write authority on the target collection. While it holds, a retract of a target row that a current row of the declaring collection resolves to SHALL be refused, and so SHALL an update that changes that target row's natural-key value.

#### Scenario: Retracting a parent with children
- **WHEN** `batch` declares `on_retract: "refuse"` and an owner retracts a parent row that one batch names
- **THEN** the retract is refused, naming the batches collection with a count of 1

#### Scenario: Declaring protection without authority over the target
- **WHEN** a principal who can read but not write the target collection revises a reference to add `on_retract: "refuse"`
- **THEN** the revise is refused, naming write authority on the target

#### Scenario: Only unreadable referrers remain
- **WHEN** a writer retracts a parent row that only a collection the writer cannot read refers to with `on_retract: "refuse"`
- **THEN** the retract is refused, saying that other referrers exist, with no collection name and no count

### Requirement: Protection covers every way a protected row leaves

Under `on_retract: "refuse"`, a retire of the target collection SHALL be refused while a current row of the declaring collection resolves into it, and an import that would retract or re-key such a row SHALL be refused whole, each with the row retract's refusal. The automatic create path SHALL refuse `on_retract` and name a revise as the way to add it.

#### Scenario: Retiring a protected collection
- **WHEN** `batch` declares `on_retract: "refuse"` and an owner retires the parents collection while one batch resolves to a parent
- **THEN** the retire is refused with the same refusal as a row retract

#### Scenario: An automatic create asks for protection
- **WHEN** an agent's automatic create declares a reference with `on_retract: "refuse"`
- **THEN** the create is refused and names a revise as the way to add it

### Requirement: A retraction refusal names only what the writer can read

A refusal under `on_retract: "refuse"` SHALL name the referring collections that the writer can read and the count of their referring rows. When unreadable referrers exist, it SHALL say that others exist, with no name and no count.

#### Scenario: Readable and unreadable referrers together
- **WHEN** a writer retracts a parent row that one readable collection and one unreadable collection refer to with `on_retract: "refuse"`
- **THEN** the refusal names the readable collection with its count and says that others exist

### Requirement: A row read names the collections that refer to it

A row read SHALL carry `referred_by`: for each collection that declares a reference to the row's collection and that the caller can read, its title, ref, reference field and the count of its current rows that the caller can read and that resolve to the row. A collection or row the caller cannot read SHALL add nothing. While the reference index warms, an entry SHALL say `counting` with no number. The list SHALL be bounded and carry `truncated` with the total.

#### Scenario: A parent read lists its children
- **WHEN** two batches name a parent row and an agent reads the parent
- **THEN** the reply's `referred_by` names the batches collection, its `batch` field and a count of 2

#### Scenario: A referrer the reader cannot see
- **WHEN** only a collection the reader cannot read refers to a row and the reader reads that row
- **THEN** the reply carries no `referred_by` entry, exactly as for a row nothing refers to

## MODIFIED Requirements

### Requirement: A row query expands references, filters through them and totals honestly

A row query SHALL accept `related`, naming declared references to expand into each returned row with the target's released fields, bounded per row with an exact count. A dotted path through a single-valued reference SHALL work in select, filter and grouping. Expansion SHALL NOT multiply base rows. Each target collection SHALL pass its own admission and field plan before any of its values are read, and a truncated expansion SHALL say so with its reason. One filter SHALL feed the row page and any aggregate on the same snapshot. The aggregate SHALL report `combined` with `count`, `unresolved_rows` (combined rows where a named reference did not resolve), `excluded_unresolved` (base rows a reference filter excluded only because their reference did not resolve, whatever the cause) and `unresolved_values` (a bounded list of distinct unresolved values with their counts, marked `truncated` with the total distinct count). Every bounded list of unresolved values, including import warnings and `inspect`, SHALL carry `truncated` and the total distinct count. An aggregate SHALL accept its own `where` over the same admitted rows. A filter through a path SHALL use three-valued logic: a row SHALL be excluded and counted in `excluded_unresolved` only when the whole filter is unknown because a reference did not resolve. The row page and its cursor SHALL name the combined rows. A cursor SHALL bind the release-qualified visible-state basis of the source and each target collection, and SHALL refuse once any of them changed; a change to rows hidden from the caller SHALL NOT invalidate it. Grouping by a path SHALL report `unresolved` as a typed state, distinct from any value and from a resolved null. On a two-hop path, a failure at either hop SHALL count as unresolved, and `unresolved_values` SHALL list the source row's own values. A grouped result SHALL report `combined` per group and for the whole result. A group's `combined` SHALL carry `count`, `unresolved_rows` and `unresolved_values` and no `excluded_unresolved`, because an excluded row belongs to no group; only the whole result's `combined` carries it. A time bucket on a path field SHALL be refused with `QUERY_UNSUPPORTED`. A path filter, select or order MAY run as one SQL join giving the base-row path's rows and counts; grouping and expansion SHALL NOT.

#### Scenario: One call answers a question across three collections

- **WHEN** an agent queries the diary with a filter on `site.name`, `related: [site, skills.skill_id]`, a sum of `hours`, and a count whose own `where` keeps entries whose leave-day field is true
- **THEN** the reply lists each matching entry with its site and skills expanded, and the totals combine exactly those entries

#### Scenario: A row with an unresolved site still matches another branch

- **WHEN** an agent filters the diary on `any: [site.name = X, hours > 5]`, and one row with 6 hours names a site that does not exist
- **THEN** that row matches, and it is not counted in `excluded_unresolved`

#### Scenario: A renamed site is not a silent zero

- **WHEN** a site's key was renamed so that three diary rows still hold the old key, no other diary row holds an unresolved site, and an agent totals hours filtered on that site's name
- **THEN** `combined.count` counts only the rows that resolve, `excluded_unresolved` is 3, and `unresolved_values` lists the old key with count 3

#### Scenario: A combined row with an unresolved skill

- **WHEN** an agent totals hours over diary rows filtered on a site, expands `skills.skill_id`, and one matching row names a skill that does not exist
- **THEN** that row is combined, and `unresolved_rows` is 1

#### Scenario: A path filter through a reference answers the same as one join
- **WHEN** an agent filters the diary on `site.name` and the query runs as one SQL join
- **THEN** the rows, `combined` counts and `excluded_unresolved` equal those of the base-row path for the same snapshot
