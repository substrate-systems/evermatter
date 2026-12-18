## RENAMED Requirements

- FROM: `### Requirement: A write warns, under the writer's own view, and never refuses for an unresolved value`
- TO: `### Requirement: A write warns for an unresolved value unless the reference is enforced`

## MODIFIED Requirements

### Requirement: A collection field declares a reference to one target collection

A Records or Planning manifest SHALL let a string field, an array of strings, or a string property of objects in an array declare `references: {collection: <collection ref>}`. A scalar field SHALL be single-valued and an array SHALL be many-valued. Code SHALL NOT list relations or branch on a relation name.

The declaring field SHALL supply one field of the target's natural key, typed string, date or datetime.

#### Scenario: A diary field refers to a sites collection

- **WHEN** an owner revises a diary manifest so that `site` declares `references: {collection: <sites ref>}` and Sites has the natural key `site_id`
- **THEN** the revise commits, and a diary row whose `site` equals a released site's `site_id` reads that site as resolved

#### Scenario: Withheld and missing targets are refused alike

- **WHEN** one revise names a target collection the author cannot read and its twin names one that does not exist
- **THEN** both are refused with the same error, which names nothing about either target

### Requirement: A write warns for an unresolved value unless the reference is enforced

A create, append, update or import that stores a value which does not resolve for the writer SHALL commit and return a warning naming the field and value, computed under the writer's admission and field plan, unless the declaration sets `enforce: true`. An import SHALL report the count and a bounded list of distinct unresolved values.

#### Scenario: An entry written before its site exists

- **WHEN** an owner appends a diary row whose `site` names a site not yet recorded
- **THEN** the row commits, and the reply warns that `site` does not resolve

#### Scenario: Withheld and missing sites warn alike

- **WHEN** a writer who cannot read one site appends a row naming it, and its twin appends a row naming a site that does not exist
- **THEN** both rows commit with the same warning

## ADDED Requirements

### Requirement: Create and revise refuse a target that cannot be referenced

For a new or changed declaration, create and revise SHALL refuse a target that is missing, in another vault or not admitted to the author with one generic error, before naming anything about the target. They SHALL then refuse, naming what to change, a source field that is not a string, and a source or target collection that is not store-backed.

#### Scenario: The source field holds a number

- **WHEN** an owner declares `references` on an integer field of the diary
- **THEN** the revise is refused, and the refusal names the field and the type it needs

### Requirement: A reference to a composite key names a source for every key field

When the target's natural key has more than one field, a single-valued top-level field SHALL declare `with`, which maps each key field it does not supply to a top-level, single-valued source field of the same type. Create and revise SHALL refuse a missing, incomplete or mistyped `with`, and SHALL name the key fields that still need a source.

#### Scenario: Loans refer to a catalogue with a two-field key

- **WHEN** Catalogue has the natural key `library` and `shelfmark`, and Loans declares on `shelfmark` the reference `{collection: <catalogue ref>, with: {library: library}}`
- **THEN** a loan row reads the catalogue row with the same library and shelfmark as resolved, and no loan row was rewritten

#### Scenario: A key part has no source

- **WHEN** the same declaration omits `with`
- **THEN** the revise is refused, and the refusal names `library` as the key field that needs a source

### Requirement: A composite reference resolves by all its parts

The declaring field and the fields that `with` names SHALL together match the target's natural key. A declaring field that holds a value while another part holds none SHALL read `unresolved`. One function SHALL build the matched key for forward resolution and for the inverse index.

#### Scenario: One part of the key is missing

- **WHEN** a loan row holds a shelfmark and no library
- **THEN** its reference reads `unresolved` and counts in `unresolved_rows`

#### Scenario: The same shelfmark in two libraries

- **WHEN** two libraries hold a book under one shelfmark and a loan names the second library
- **THEN** the loan resolves to the second library's book only

### Requirement: A composite reference needs every part to be readable

A query that depends on a composite reference SHALL be refused with `QUERY_FIELD_UNAVAILABLE` when the caller cannot read a source field that `with` names or any field of the target's natural key.

#### Scenario: A withheld library field

- **WHEN** a caller who cannot read `library` on Loans asks for the title of each loan's book
- **THEN** the query is refused with `QUERY_FIELD_UNAVAILABLE`

### Requirement: An enforced reference refuses a write that leaves it unresolved

A declaration SHALL accept `enforce: true`. A write that would commit a row whose enforced reference does not resolve for the writer SHALL be refused with `REFERENCE_NOT_FOUND` and SHALL change nothing. The refusal SHALL name the field, the value and how to continue. The check SHALL see every row of the same transaction. A validation SHALL refuse what the commit refuses.

#### Scenario: A loan for a book that is not in the catalogue

- **WHEN** Loans enforces its catalogue reference and a writer appends a loan for an unknown shelfmark
- **THEN** the append is refused with `REFERENCE_NOT_FOUND`, names the shelfmark, and no row is stored

#### Scenario: A loan without a book

- **WHEN** a writer appends a loan whose shelfmark is empty
- **THEN** the row commits, because it makes no reference

#### Scenario: A row and its target in one bulk write

- **WHEN** one bulk write adds an entry and, after it, the entry that it refers to in the same collection
- **THEN** both rows commit

#### Scenario: Withheld and missing targets are refused alike

- **WHEN** a writer appends a loan for a book that the writer cannot read, and a twin for a book that does not exist
- **THEN** both are refused with the same error

### Requirement: Enforcement starts only over stored values that resolve

A revise that turns enforcement on SHALL be refused while a stored value does not resolve under the author's view, with the distinct count and a bounded list of the values.

#### Scenario: Enforcement is turned on over a gap

- **WHEN** three stored loans name a shelfmark that the catalogue lacks, and the owner revises the declaration to `enforce: true`
- **THEN** the revise is refused and lists that shelfmark with the count 3

### Requirement: An import checks enforced references before it starts

An import preview SHALL refuse to start while an enforced value resolves neither in the store nor to an earlier row of the same file. A batch that no longer resolves SHALL stop the import, keep the batches already committed and name the failing rows.

#### Scenario: A file with one unknown shelfmark

- **WHEN** a loans file holds one shelfmark that the catalogue lacks and Loans enforces the reference
- **THEN** the preview names that shelfmark, and no row is imported

### Requirement: A row that an enforced reference names keeps its identity

A retract of a target row, or an update that changes its natural key, SHALL be refused with `RECORD_STILL_REFERENCED` while a row that the writer can read refers to it through an enforced reference. The refusal SHALL give the count and a bounded list of those rows. Referring rows that the writer cannot read SHALL neither block the write nor be mentioned.

#### Scenario: A catalogue row with open loans

- **WHEN** two loans refer to a catalogue row through an enforced reference and the owner retracts that row
- **THEN** the retract is refused with `RECORD_STILL_REFERENCED` and names the two loans

#### Scenario: The referring rows are hidden from the writer

- **WHEN** a writer who cannot read Loans retracts that catalogue row
- **THEN** the retract commits, and the reply says nothing about loans

#### Scenario: An update that keeps the key

- **WHEN** the owner corrects the title of a catalogue row that loans refer to
- **THEN** the update commits

### Requirement: A protected change waits for a complete inverse index

While the inverse index of an enforced declaration is still building, a retract or key change of a target row SHALL be refused with `REFERENCE_INDEX_WARMING` and a retry hint, and SHALL change nothing.

#### Scenario: A retract right after enforcement is declared on a large collection

- **WHEN** the index has not yet covered every loan and the owner retracts a catalogue row
- **THEN** the retract is refused with a retry hint, and it is decided from the complete index once that is built
