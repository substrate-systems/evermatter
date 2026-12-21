## ADDED Requirements

### Requirement: A unique reference holds each value on at most one row

A create or revise MAY declare `unique: true` on a single-valued, single-field reference. Covered writes (create, append, update, `bulk_upsert`, import, revival) SHALL then refuse a row whose value's canonical form another current row holds, naming that row. The canonical form SHALL be computed from the value alone: a parsed row ref's canonical text, else NFC text. A row with no value SHALL be exempt. Nothing of the target SHALL be read.

#### Scenario: A second row for one parent
- **WHEN** `batch` declares a unique reference and an agent appends a second row whose `batch` holds the value an existing row holds
- **THEN** the append is refused, naming the field, the value and the existing row

#### Scenario: Two children with no parent yet
- **WHEN** `batch` declares a unique reference and an agent appends two rows whose `batch` is empty
- **THEN** both appends commit

#### Scenario: Two spellings of one row ref
- **WHEN** one row holds a parent's row ref under one URI scheme and an agent appends a row holding the same ref under the other scheme
- **THEN** the append is refused

#### Scenario: A withheld or missing parent tells nothing
- **WHEN** a writer who cannot read the parents collection appends rows to a collection with a unique reference to it
- **THEN** every outcome is the same whether the parents collection, or any row of it, exists or not

### Requirement: Uniqueness is declared only where it can be checked

A many-valued, member or composite reference, or a collection without a published native projection, SHALL refuse `unique`, naming why. A revise that adds `unique` over current rows that repeat a value SHALL be refused with the count of repeated values. The automatic create path SHALL declare neither `unique` nor `on_retract`. Until the new index is built, covered writes SHALL be refused as retryable, naming the build.

#### Scenario: Adding uniqueness over duplicates
- **WHEN** an owner revises a reference to add `unique: true` and two current rows hold one value
- **THEN** the revise is refused with one repeated value counted

### Requirement: A reference can protect the rows it names from retraction

A create or revise MAY declare `on_retract: "refuse"`, only from a principal with write authority on the target collection. While it holds, a retract of a target row that a current row resolves to SHALL be refused, and so SHALL an update of that row's natural key while a referrer holds the old key as a string. While a protecting index warms, such a retract or key update SHALL be refused as retryable, naming no protector; it SHALL never fail open.

#### Scenario: Retracting a parent with children
- **WHEN** `batch` declares `on_retract: "refuse"` and an owner retracts a parent row that one batch names
- **THEN** the retract is refused, naming the batches collection with a count of 1

#### Scenario: Declaring protection without authority over the target
- **WHEN** a principal who can read but not write the target collection revises a reference to add `on_retract: "refuse"`
- **THEN** the revise is refused, naming write authority on the target

#### Scenario: A re-key that every referrer survives
- **WHEN** every referrer of a protected row holds its row ref and an owner changes the row's natural key
- **THEN** the change commits

### Requirement: A retraction refusal names only what the writer could read as an inverse

A refusal under `on_retract: "refuse"` SHALL name a referring collection and count its referring rows only where the writer can read that collection, every field the reference reads and the target's natural key, and SHALL count only rows the writer can read. Every other referrer SHALL fold into "others exist" with no name and no count, and the repair SHALL say that a principal who can write the referring collection can lift it.

#### Scenario: Readable and unreadable referrers together
- **WHEN** a writer retracts a parent row that one readable collection and one unreadable collection refer to with `on_retract: "refuse"`
- **THEN** the refusal names the readable collection with its count and says that others exist

#### Scenario: A readable collection with a withheld reference field
- **WHEN** the only referrer is a collection the writer can read whose reference field is withheld from the writer
- **THEN** the refusal says that others exist, with no name and no count

### Requirement: A row read names the collections that refer to it

A single-row read SHALL carry `referred_by`, with an entry for each referring collection whose reference the caller could expand as an inverse read: its title, ref, reference field and the count of its current rows the caller can read that resolve to the row. Anything else SHALL add nothing. A count past its visit bound SHALL say `at_least`; a warming index SHALL say `counting`. The list SHALL be bounded and carry `truncated` with the total.

#### Scenario: A parent read lists its children
- **WHEN** two batches name a parent row and an agent reads the parent
- **THEN** the reply's `referred_by` names the batches collection, its `batch` field and a count of 2

#### Scenario: A referrer the reader cannot see
- **WHEN** only a collection the reader cannot read, or a field of it the reader cannot read, refers to a row and the reader reads that row
- **THEN** the reply carries no `referred_by` entry, exactly as for a row nothing refers to

## MODIFIED Requirements

### Requirement: A row query expands references, filters through them and totals honestly

A row query SHALL accept `related`, naming declared references to expand into each returned row with the target's released fields, bounded per row with an exact count. A dotted path through a single-valued reference SHALL work in select, filter and grouping. Expansion SHALL NOT multiply base rows. Each target collection SHALL pass its own admission and field plan before any of its values are read, and a truncated expansion SHALL say so with its reason. One filter SHALL feed the row page and any aggregate on the same snapshot. The aggregate SHALL report `combined` with `count`, `unresolved_rows` (combined rows where a named reference did not resolve), `excluded_unresolved` (base rows a reference filter excluded only because their reference did not resolve, whatever the cause) and `unresolved_values` (a bounded list of distinct unresolved values with their counts, marked `truncated` with the total distinct count). Every bounded list of unresolved values, including import warnings and `inspect`, SHALL carry `truncated` and the total distinct count. An aggregate SHALL accept its own `where` over the same admitted rows. A filter through a path SHALL use three-valued logic: a row SHALL be excluded and counted in `excluded_unresolved` only when the whole filter is unknown because a reference did not resolve. The row page and its cursor SHALL name the combined rows. A cursor SHALL bind the release-qualified visible-state basis of the source and each target collection, and SHALL refuse once any of them changed; a change to rows hidden from the caller SHALL NOT invalidate it. Grouping by a path SHALL report `unresolved` as a typed state, distinct from any value and from a resolved null. On a two-hop path, a failure at either hop SHALL count as unresolved, and `unresolved_values` SHALL list the source row's own values. A grouped result SHALL report `combined` per group and for the whole result. A group's `combined` SHALL carry `count`, `unresolved_rows` and `unresolved_values` and no `excluded_unresolved`, because an excluded row belongs to no group; only the whole result's `combined` carries it. A time bucket on a path field SHALL be refused with `QUERY_UNSUPPORTED`. A path filter, select or order MAY run as one SQL join with the base-row path's rows, counts and visits; any aggregate SHALL NOT.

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
