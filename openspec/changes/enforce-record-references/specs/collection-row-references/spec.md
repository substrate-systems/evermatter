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

A reference SHALL accept `enforce: true`, and a reference without it SHALL keep committing with a warning. A write by an unrestricted writer that adds a value to an enforced reference SHALL be refused with `REFERENCE_NOT_FOUND` when that value names no stored row. A value that the row already held SHALL NOT be checked. A revival SHALL add all its values.

#### Scenario: A loan names a missing book

- **WHEN** Loans enforces its reference to Catalogue and an owner adds a loan whose library and shelfmark match no catalogue row
- **THEN** the write is refused with `REFERENCE_NOT_FOUND`, names `item_mark` and the sent values, and stores nothing

#### Scenario: A row keeps a value whose target is gone

- **WHEN** one site in a diary row's enforced list is no longer stored, and an owner adds another, existing site to that list
- **THEN** the edit commits

#### Scenario: A revived row is checked again

- **WHEN** an owner writes a retracted loan again after its catalogue row was retracted
- **THEN** the write is refused with `REFERENCE_NOT_FOUND`

### Requirement: A restricted writer is warned and never refused

For a writer from whom anything could be withheld, `enforce` SHALL change nothing: an unresolved value commits with the warning, and a retract passes. No reply SHALL tell such a writer whether a reference that it cannot read is enforced. A revise by such an author that turns `enforce` on, or that changes the target or mapping of an enforced reference, SHALL be refused with `ENFORCE_NEEDS_FULL_ACCESS`.

#### Scenario: A restricted writer adds a loan

- **WHEN** a restricted writer adds one loan that names a withheld book and one that names a missing book
- **THEN** both commit with the same warning

#### Scenario: A restricted writer retracts a book

- **WHEN** a restricted writer retracts a catalogue row that a loan names through an enforced reference
- **THEN** the retract commits, and its reply equals that of a row that nothing names

### Requirement: Validation and commit give one answer on an enforced reference

Validation and preview of a single write SHALL refuse an unresolved enforced value with the code that commit uses. The commit SHALL check again while it holds the write lock. A key that the request adds SHALL count as present, and a key that it removes as absent.

#### Scenario: A row refers to itself

- **WHEN** a collection enforces a reference to itself and an owner adds a row that names its own key
- **THEN** the write commits

#### Scenario: The target leaves during the write

- **WHEN** the catalogue row is retracted after a loan was validated and before it commits
- **THEN** the loan is refused with `REFERENCE_NOT_FOUND`, and nothing is stored

### Requirement: Bulk writes and imports reject the unresolved rows

A bulk write and an import SHALL reject a row whose added value enforcement refuses, under their existing rejection rules. In a bulk write a target SHALL be stored or stand anywhere in the request. In an import it SHALL be stored or stand on an earlier row of the file. A row whose only target was itself rejected SHALL be rejected. A rejected row SHALL NOT supersede an earlier row with its key. Import preview SHALL apply the same rules within its stated coverage.

#### Scenario: An import skips bad rows

- **WHEN** an owner's import of loans skips rejected rows and two of its rows name no catalogue row
- **THEN** the other rows commit, and the two are reported as rejected

#### Scenario: The target's own update is rejected

- **WHEN** a bulk write that skips rejected rows holds a rejected update of a stored row and a new row that names it
- **THEN** the new row commits, because its target is still stored

#### Scenario: A bad restatement of a good row

- **WHEN** an import that skips rejected rows holds a loan with a good book and later the same loan with a missing book
- **THEN** the first is stored and the second is reported as rejected, in preview and in commit, whatever the batch limits are

#### Scenario: A child before its parent in a file

- **WHEN** an import into a collection that enforces a reference to itself holds a child row before its parent
- **THEN** the child is rejected, whatever the batch limits are

### Requirement: A row that is still named cannot leave

A retract, or an update that changes a natural key, by an unrestricted writer SHALL be refused with `RECORD_STILL_REFERENCED` when, after the write, a stored row still names the old key through an enforced reference. The refusal SHALL list at most 20 referring rows, SHALL say when there are more, and SHALL name the ways to proceed. A key change SHALL NOT be refused for a reference held as a canonical row ref.

#### Scenario: A book that is on loan

- **WHEN** an owner retracts a catalogue row that two loans name through an enforced reference
- **THEN** the retract is refused and names both loans, and the row stays

#### Scenario: A row that names only itself

- **WHEN** an owner retracts a row whose only enforced referring row is itself
- **THEN** the retract commits

### Requirement: A building index refuses to let a row leave

While the inverse index of an enforced reference builds, a retract or key change of its target by an unrestricted writer SHALL be refused with `REFERENCE_INDEX_WARMING`, which names the reference and the share of rows that is built.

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
