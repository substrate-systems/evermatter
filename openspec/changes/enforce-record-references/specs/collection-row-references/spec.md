## RENAMED Requirements

- FROM: `### Requirement: A write warns, under the writer's own view, and never refuses for an unresolved value`
- TO: `### Requirement: A write warns, under the writer's own view, for an unresolved value that enforcement does not refuse`

## MODIFIED Requirements

### Requirement: A write warns, under the writer's own view, for an unresolved value that enforcement does not refuse

A create, append, update or import that stores a value which does not resolve for the writer SHALL, unless enforcement refuses it, commit and return a warning naming the field and value, computed under the writer's admission and field plan. An import SHALL report the count and a bounded list of distinct unresolved values.

#### Scenario: An entry written before its site exists

- **WHEN** an owner appends a diary row whose `site` names a site not yet recorded
- **THEN** the row commits, and the reply warns that `site` does not resolve

#### Scenario: Withheld and missing sites warn alike

- **WHEN** a writer who cannot read one site appends a row naming it, and its twin appends a row naming a site that does not exist
- **THEN** both rows commit with the same warning

## ADDED Requirements

### Requirement: A reference can refuse unresolved values

A reference SHALL accept `enforce: true`, and a reference without it SHALL keep committing with a warning. A write by a bound writer that adds a value to an enforced reference SHALL be refused with `REFERENCE_NOT_FOUND` when that value names no stored row. A value that the row already held SHALL NOT be checked. A revival SHALL add all its values.

#### Scenario: A loan names a missing book

- **WHEN** Loans enforces its reference to Catalogue and an owner adds a loan whose library and shelfmark match no catalogue row
- **THEN** the write is refused with `REFERENCE_NOT_FOUND`, names `item_mark` and the sent values, and stores nothing

#### Scenario: A row keeps a value whose target is gone

- **WHEN** one site in a diary row's enforced list is no longer stored, and an owner adds another, existing site to that list
- **THEN** the edit commits

#### Scenario: A revived row is checked again

- **WHEN** an owner writes a retracted loan again after its catalogue row was retracted
- **THEN** the write is refused with `REFERENCE_NOT_FOUND`

### Requirement: Enforcement binds only a writer from whom nothing can be withheld

Enforcement SHALL bind a writer from whom nothing can be withheld, and SHALL change nothing for any other: an unresolved value commits with the warning, and a retract passes. When an owner's authority cannot be read, a write that touches an enforced reference SHALL be refused as retryable. The manifest description, and the reply to a revise that turns `enforce` on, SHALL say that other writers are only warned. An unbound author SHALL NOT turn `enforce` on, or change its target or mapping.

#### Scenario: A limited client adds a loan

- **WHEN** a client with denied scopes adds one loan that names a withheld book and one that names a missing book
- **THEN** both commit with the same warning

#### Scenario: A limited client retracts a book

- **WHEN** such a client retracts a catalogue row that a loan names through an enforced reference
- **THEN** the retract commits, and its reply equals that of a row that nothing names

#### Scenario: The session store cannot be read

- **WHEN** an owner retracts a book that is on loan while the store that proves their authority cannot be read
- **THEN** the retract is refused as retryable, and the row stays

#### Scenario: A limited client turns enforcement on

- **WHEN** a client with denied scopes creates or revises Loans with `enforce: true` on a reference that did not have it
- **THEN** the write is refused with `ENFORCE_NEEDS_FULL_ACCESS`

### Requirement: Validation and commit give one answer on an enforced reference

Validation and preview of a single write SHALL refuse an unresolved enforced value with the code that commit uses. The commit SHALL check again while it holds the write lock. A key that the request adds SHALL count as present, and a key that it removes as absent.

#### Scenario: A row refers to itself

- **WHEN** a collection enforces a reference to itself and an owner adds a row that names its own key
- **THEN** the write commits

#### Scenario: The target leaves during the write

- **WHEN** the catalogue row is retracted after a loan was validated and before it commits
- **THEN** the loan is refused with `REFERENCE_NOT_FOUND`, and nothing is stored

### Requirement: A bulk write rejects the unresolved rows

A bulk write SHALL reject a row whose added value enforcement refuses, under its existing rejection rules. A target SHALL be stored, be the row itself or stand on an earlier accepted row of the request. A rejected row SHALL NOT claim its key.

#### Scenario: The target comes first

- **WHEN** a bulk write into a collection that enforces a reference to itself holds a parent row and then its child
- **THEN** both commit, and in the opposite order the child is rejected with a refusal that says to put the target first

#### Scenario: The target's own update is rejected

- **WHEN** a bulk write that skips rejected rows holds a rejected update of a stored row and a new row that names it
- **THEN** the new row commits, because its target is still stored

#### Scenario: The request removes the target's key

- **WHEN** one row of a bulk write changes the key that another row of the request names
- **THEN** the request is refused with `REFERENCE_NOT_FOUND`, and not as a write to send again

### Requirement: An import does not run into an enforced reference

Import preview and start SHALL refuse a collection with an enforced reference with `IMPORT_ENFORCED_REFERENCE`, for every caller. The refusal SHALL name the reference and the steps: turn `enforce` off, import, wait until its status reads `complete`, and turn it on. No batch of a job SHALL commit after `enforce` turns on.

#### Scenario: An owner loads old loans

- **WHEN** an owner turns enforcement off, imports loans of which two name no catalogue row, and turns it on again
- **THEN** the import commits with its warning report, and the revise is refused until those two rows are corrected

### Requirement: A row that is still named cannot leave

A retract, or an update that changes a natural key, by a bound writer SHALL be refused with `RECORD_STILL_REFERENCED` when, after the write, a stored row still names the old key through an enforced reference. The refusal SHALL list at most 20 referring rows, SHALL say when there are more, and SHALL name the ways to proceed. A key change SHALL NOT be refused for a reference held as a canonical row ref.

#### Scenario: A book that is on loan

- **WHEN** an owner retracts a catalogue row that two loans name through an enforced reference
- **THEN** the retract is refused and names both loans, and the row stays

#### Scenario: A row that names only itself

- **WHEN** an owner retracts a row whose only enforced referring row is itself
- **THEN** the retract commits

### Requirement: A building index refuses to let a row leave

While the inverse index of an enforced reference builds, a retract or key change of its target by a bound writer SHALL be refused with `REFERENCE_INDEX_WARMING`, which names the reference.

#### Scenario: A restored store

- **WHEN** an owner retracts a catalogue row before the index of Loans is rebuilt after a restore
- **THEN** the retract is refused with `REFERENCE_INDEX_WARMING`, and it is decided on the rows once the index is ready

### Requirement: Turning enforcement on requires resolved rows

A revise that turns `enforce` on, or that changes the target or mapping of an enforced reference, SHALL be refused with `REFERENCE_NOT_FOUND` while stored values name no stored row. The refusal SHALL give the number of rows and at most 20 values, and revise validation SHALL give the same answer. A revise that turns `enforce` off SHALL NOT check the target.

#### Scenario: Stored loans name missing books

- **WHEN** an owner turns enforcement on while three loans name no catalogue row
- **THEN** the revise is refused, counts three rows and shows their values

#### Scenario: The target is gone

- **WHEN** Catalogue can no longer be read and an author turns enforcement off on Loans
- **THEN** the revise commits
