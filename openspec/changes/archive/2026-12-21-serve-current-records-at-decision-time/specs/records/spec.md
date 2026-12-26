## ADDED Requirements

### Requirement: Records rows state when they last changed

Each row of the queried store collection under a `query_records` reply's `rows`, and the row of a `latest` aggregate, SHALL carry `changed`, the commit time of its last record write. A row that the legacy import carried in, and that no write changed since, SHALL carry the import checkpoint as `changed` with `changed_basis: "at_or_before"`. The store path SHALL read the times with one statement per page, over primary-key or unique-index lookups.

#### Scenario: A legacy row reports an upper bound

- **WHEN** a row came in through the legacy import and was never written since
- **THEN** it carries the import checkpoint as `changed` with `changed_basis: "at_or_before"`

#### Scenario: A latest aggregate returns a row

- **WHEN** a query asks for `latest:<field>`, so its one row comes back outside the page
- **THEN** that row carries `changed` as a page row does, or the reply says once that a file collection's ages are unknown

#### Scenario: A query follows a reference

- **WHEN** a `query_records` call selects a field of a referenced row, or totals rows filtered through a reference
- **THEN** each returned row of the queried collection carries `changed`, and the related row does not

### Requirement: Other replies promise no row age

Outside recall's `records` block, any other reply that shows row values promises no row age and no date-passed note. Examples are a related row that a reference brings in, a Planning row, an exact-title match, the `subject_records` block, a SQL result and a timeline. An exact-title reply with matches SHALL say in its summary that they show no age, and that a query of the row by its key does.

#### Scenario: An exact-title match shows no age

- **WHEN** `query_records` finds a row by its exact title
- **THEN** the match carries no `changed` and no date-passed note, and the summary says that a query of the row by its key shows its age

### Requirement: Row age is withheld where it cannot be honest

A caller whose field plan withholds any field of the collection SHALL get no `changed`, and the reply SHALL say that ages are shown to readers of whole rows. A caller from whom egress can hold back a link SHALL get `changed: "withheld"`, with no basis and no date-passed note, on each row that does not show a single link value in every field that can hold a link.

#### Scenario: A field-limited reader learns nothing from ages

- **WHEN** a caller whose field plan withholds one field queries a collection, and a twin collection differs only by writes to that field
- **THEN** both replies carry no `changed` and are equal
- **AND** a caller from whom egress holds back one row's link gets `changed: "withheld"` and no date-passed note on that row and on a row with no link, and a row whose link it can follow keeps its age

### Requirement: A file collection states once that row ages are unknown

A reply with rows of a file collection SHALL state once that their ages are unknown, and no such row SHALL carry a file modification time.

#### Scenario: A file collection

- **WHEN** a caller queries a file collection
- **THEN** the reply states once that the rows' ages are unknown, and no row carries an age or a basis

### Requirement: A date that passed since a row last changed is stated

A row under a `query_records` reply's `rows`, and a `latest` row, that carries `changed` SHALL carry a note for each field typed `date` that it shows, when the value is later than the row's last change and earlier than the owner's local today. The note SHALL read "<field> <value> has passed since this row last changed (<last change>)". The rule SHALL read field types and times only, never a field name or a word, and SHALL need no declaration.

#### Scenario: A renewal date passes with no change

- **WHEN** a row's `renews_on` date field holds yesterday's date and the row last changed last month
- **THEN** the row carries "renews_on <yesterday> has passed since this row last changed (<last month's date>)"

#### Scenario: A date already past when the row was written

- **WHEN** a row's `bought_on` date field holds a date before the row's last change
- **THEN** the row carries no note for that field

### Requirement: A date-passed note decides nothing

A date-passed note SHALL NOT state that a row renewed, ended or is overdue. A legacy row whose import checkpoint is earlier than the date value SHALL get the note plainly. A legacy row whose checkpoint is not earlier than the value SHALL say that its last change is at or before the checkpoint, and SHALL NOT say whether the date passed since. A collection that declares `dated` SHALL keep the agenda unchanged.

#### Scenario: A legacy row with a proven note

- **WHEN** a legacy row's import checkpoint is earlier than its date value, and that value has passed
- **THEN** the row carries the date-passed note with no "at or before" qualifier

#### Scenario: A legacy row without proof

- **WHEN** a legacy row's import checkpoint is later than its date value, and that value has passed
- **THEN** the row says its last change is at or before the checkpoint, and carries no date-passed note

### Requirement: A Records query can repeat the last-write order of recall

A version 1 row query with `order_by: "last_change"` SHALL list store Records by last write transaction descending, then by item key ascending. This order SHALL require uniform release of rows and full access to fields and links. The query SHALL accept a selection and pagination. A change to the order SHALL invalidate the continuation.

#### Scenario: The caller asks for the next page after an edit

- **WHEN** a write to an unselected field moves a row across a page boundary
- **THEN** the query refuses the old continuation

#### Scenario: The order could disclose a hidden edit

- **WHEN** the caller cannot see every field or a link can be withheld
- **THEN** the query refuses last-write order and recall does not order rows by last write

### Requirement: Row metadata preserves declared fields

The query SHALL prefix each of `changed`, `changed_basis` and `date_passed` with `row_` until the name is free of declared fields and returned values.

#### Scenario: Two names belong to the collection

- **WHEN** a row with a known age declares both `changed` and `row_changed`
- **THEN** the query keeps both values and puts the age in `row_row_changed`
