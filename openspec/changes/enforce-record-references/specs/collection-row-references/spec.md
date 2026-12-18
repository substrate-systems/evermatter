## RENAMED Requirements

- FROM: `### Requirement: A write warns, under the writer's own view, and never refuses for an unresolved value`
- TO: `### Requirement: A write warns, under the writer's own view, for an unresolved value unless the reference is enforced`

## MODIFIED Requirements

### Requirement: A write warns, under the writer's own view, for an unresolved value unless the reference is enforced

A create, append, update or import that stores a value which does not resolve for the writer SHALL, unless the reference is enforced, commit and return a warning naming the field and value, computed under the writer's admission and field plan. An import SHALL report the count and a bounded list of distinct unresolved values.

#### Scenario: An entry written before its site exists

- **WHEN** an owner appends a diary row whose `site` names a site not yet recorded
- **THEN** the row commits, and the reply warns that `site` does not resolve

#### Scenario: Withheld and missing sites warn alike

- **WHEN** a writer who cannot read one site appends a row naming it, and its twin appends a row naming a site that does not exist
- **THEN** both rows commit with the same warning

## ADDED Requirements

### Requirement: A reference can refuse unresolved values

A reference SHALL accept `enforce: true`, and a reference without it SHALL keep committing with a warning. An insert, a revival or an update that changes a field the reference reads SHALL be refused with `REFERENCE_NOT_FOUND` when a value names no row that the writer may read. The refusal SHALL name the reference and the sent value, and SHALL read the same for a withheld and a missing target.

#### Scenario: A loan names a missing book

- **WHEN** Loans enforces its reference to Catalogue and a writer adds a loan whose library and shelfmark match no catalogue row
- **THEN** the write is refused with `REFERENCE_NOT_FOUND`, names `item_mark`, and stores nothing

#### Scenario: An unrelated edit of a row with a lost target

- **WHEN** a loan's catalogue row was retracted by a writer who cannot read Loans, and an owner corrects the loan's note
- **THEN** the edit commits

#### Scenario: A revived row is checked again

- **WHEN** a retracted loan is written again after its catalogue row was retracted
- **THEN** the write is refused with `REFERENCE_NOT_FOUND`

#### Scenario: A withheld target reads as missing

- **WHEN** one loan names a catalogue row that the writer cannot read and its twin names a row that does not exist
- **THEN** both refusals differ only in the value that the writer sent

### Requirement: Validation and commit give one answer on an enforced reference

Validation and preview of a single write SHALL refuse an unresolved enforced value with the code that commit uses. The commit SHALL check again inside its transaction, after its row writes, so that rows of one request may name each other. A target that left after preparation SHALL refuse the request as a moved basis.

#### Scenario: A row refers to itself

- **WHEN** a collection enforces a reference to itself and a writer adds a row that names its own key
- **THEN** the write commits

#### Scenario: The target leaves during the write

- **WHEN** another writer retracts the catalogue row after a loan was validated and before it commits
- **THEN** the loan is refused, and nothing is stored

### Requirement: Bulk writes and imports reject the unresolved rows

A bulk write and an import SHALL treat an unresolved enforced value as a rejected row with `REFERENCE_NOT_FOUND`, under their existing rejection rules. A row that names a rejected row of the same request SHALL be rejected too. Import preview SHALL count such rows in `would_reject`, within its stated coverage.

#### Scenario: An import skips bad rows

- **WHEN** an import of loans skips rejected rows and two of its rows name no catalogue row
- **THEN** the other rows commit, and the two are reported as rejected

### Requirement: A row that is still named cannot leave

A retract, or an update that changes a natural key, SHALL be refused with `RECORD_STILL_REFERENCED` when, after the request's writes, a row that the writer may read still names the old key through an enforced reference. The refusal SHALL list at most 20 referring rows and SHALL say when there are more. A key change SHALL NOT be refused for a reference held as a canonical row ref.

#### Scenario: A book that is on loan

- **WHEN** a writer retracts a catalogue row that two readable loans name through an enforced reference
- **THEN** the retract is refused and names both loans, and the row stays

#### Scenario: A row that names only itself

- **WHEN** a writer retracts a row whose only enforced referring row is itself
- **THEN** the retract commits

### Requirement: Hidden referring rows stay hidden

The check of referring rows SHALL consult only references whose collection, declaring field and mapped fields the writer may read. A referring row that the writer may not read SHALL NOT block the write, and no reply SHALL mention it. While the inverse index of a consulted reference builds, the write SHALL be refused with `REFERENCE_INDEX_WARMING`, which says to retry.

#### Scenario: The writer cannot read Loans

- **WHEN** a writer who cannot read Loans retracts a catalogue row that a loan names, while the inverse index of Loans is ready or is building
- **THEN** the retract commits in both cases, and its reply equals that of a row that nothing names

### Requirement: Turning enforcement on requires resolved rows

A revise that turns `enforce` on, or that changes the target or mapping of an enforced reference, SHALL be refused with `REFERENCE_NOT_FOUND` while stored values do not resolve for the author. The refusal SHALL give the number of rows and at most 20 values, and revise validation SHALL give the same answer. A revise that turns `enforce` off SHALL NOT check the target.

#### Scenario: Stored loans name missing books

- **WHEN** an owner turns enforcement on while three loans name no catalogue row
- **THEN** the revise is refused, counts three rows and shows their values

#### Scenario: The target is gone

- **WHEN** the author can no longer read Catalogue and turns enforcement off on Loans
- **THEN** the revise commits
