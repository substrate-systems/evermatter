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

### Requirement: A retraction refusal names only what the writer can read

A refusal under `on_retract: "refuse"` SHALL name the referring collections that the writer can read and the count of their referring rows. When unreadable referrers exist, it SHALL say that others exist, with no name and no count.

#### Scenario: Readable and unreadable referrers together
- **WHEN** a writer retracts a parent row that one readable collection and one unreadable collection refer to with `on_retract: "refuse"`
- **THEN** the refusal names the readable collection with its count and says that others exist
