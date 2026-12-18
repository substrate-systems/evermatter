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

A reference SHALL accept `enforce: true`, and a reference without it SHALL keep committing with a warning. A write that adds a value to an enforced reference SHALL be refused with `REFERENCE_NOT_FOUND` when that value names no row that the writer may read. A value that the row already held SHALL NOT be checked. A revival SHALL add all its values.

#### Scenario: A loan names a missing book

- **WHEN** Loans enforces its reference to Catalogue and a writer adds a loan whose library and shelfmark match no catalogue row
- **THEN** the write is refused with `REFERENCE_NOT_FOUND`, names `item_mark` and the sent values, and stores nothing

#### Scenario: A row keeps a value whose target is gone

- **WHEN** one site in a diary row's enforced list was retracted by a writer who cannot read the diary, and an owner adds another, existing site to that list
- **THEN** the edit commits

#### Scenario: A revived row is checked again

- **WHEN** a retracted loan is written again after its catalogue row was retracted
- **THEN** the write is refused with `REFERENCE_NOT_FOUND`

### Requirement: An enforcement refusal reveals nothing withheld

A refusal SHALL read the same for a withheld and a missing target. When the writer cannot read the target collection or a field of its natural key, every added value SHALL be refused alike.

#### Scenario: A withheld row and a missing one

- **WHEN** one loan names a catalogue row that the writer cannot read and its twin names a row that does not exist
- **THEN** both refusals differ only in the values that the writer sent

#### Scenario: A withheld key field

- **WHEN** a writer who reads Catalogue but not `shelfmark` adds one loan with an existing shelfmark and one with a missing shelfmark
- **THEN** both are refused alike

### Requirement: A row that waits for its classes never causes a final answer

While a row of a target collection that the writer may read waits for the proof of its classes, an unresolved value SHALL get the retry answer of a write to such a collection, whether it names a waiting row or none. A write, a bulk write and a revise SHALL give it before any other refusal of the value, and an import SHALL keep the batch for a later attempt. A retract or key change SHALL give it while a row of a consulted referring collection waits.

#### Scenario: A book that was saved a moment ago

- **WHEN** an owner adds a catalogue row, and a writer whose access depends on classes adds a loan that names it before its classes are proven
- **THEN** the loan is answered with a retry, and the same write commits once the classes are proven

#### Scenario: A loan that was saved a moment ago

- **WHEN** such a writer retracts a catalogue row while a new loan that names it waits for its classes
- **THEN** the retract is answered with a retry, and is refused with `RECORD_STILL_REFERENCED` once the writer may read the loan

### Requirement: Validation and commit give one answer on an enforced reference

Validation and preview of a single write SHALL refuse an unresolved enforced value with the code that commit uses. The commit SHALL check again while it holds the write lock. A key that the request adds SHALL count as present, and a key that it removes as absent.

#### Scenario: A row refers to itself

- **WHEN** a collection enforces a reference to itself and a writer adds a row that names its own key
- **THEN** the write commits

#### Scenario: The target leaves during the write

- **WHEN** another writer retracts the catalogue row after a loan was validated and before it commits
- **THEN** the loan is refused with `REFERENCE_NOT_FOUND`, and nothing is stored

### Requirement: Bulk writes and imports reject the unresolved rows

A bulk write and an import SHALL reject a row that adds an unresolved enforced value, with `REFERENCE_NOT_FOUND` and under their existing rejection rules. In a bulk write a target SHALL be stored or stand anywhere in the request. In an import it SHALL be stored or stand on an earlier row of the file. A row whose only target was itself rejected SHALL be rejected. A rejected row SHALL NOT supersede an earlier row with its key. Import preview SHALL apply the same rules within its stated coverage.

#### Scenario: An import skips bad rows

- **WHEN** an import of loans skips rejected rows and two of its rows name no catalogue row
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

A retract, or an update that changes a natural key, SHALL be refused with `RECORD_STILL_REFERENCED` when, after the write, a row that the writer may read still names the old key through an enforced reference. The decision limit for hidden rows is the only exception. The refusal SHALL list at most 20 referring rows, SHALL say when there are more, and SHALL name the ways to proceed. A key change SHALL NOT be refused for a reference held as a canonical row ref.

#### Scenario: A book that is on loan

- **WHEN** a writer retracts a catalogue row that two readable loans name through an enforced reference
- **THEN** the retract is refused and names both loans, and the row stays

#### Scenario: A row that names only itself

- **WHEN** a writer retracts a row whose only enforced referring row is itself
- **THEN** the retract commits

### Requirement: Hidden referring rows stay hidden

The check of referring rows SHALL consult only references whose collection, declaring field and mapped fields the writer may read. A referring row that the writer may not read SHALL NOT block the write, and no reply SHALL mention it. The check MAY stop after a documented number of release decisions and SHALL then let the write pass when it found no readable row.

#### Scenario: The writer cannot read Loans

- **WHEN** a writer who cannot read Loans retracts a catalogue row that a loan names, while the inverse index of Loans is ready or is building
- **THEN** the retract commits in both cases, and its reply equals that of a row that nothing names

### Requirement: A building index refuses to let a row leave

While the inverse index of a consulted reference builds, a retract or a key change of its target SHALL be refused with `REFERENCE_INDEX_WARMING`, which names the reference and the share of rows that is built.

#### Scenario: A restored store

- **WHEN** a writer who reads Loans retracts a catalogue row before the index of Loans is rebuilt after a restore
- **THEN** the retract is refused with `REFERENCE_INDEX_WARMING`, and it is decided on the rows once the index is ready

### Requirement: Turning enforcement on requires resolved rows

A revise that turns `enforce` on, or that changes the target or mapping of an enforced reference, SHALL be refused with `REFERENCE_NOT_FOUND` while stored values do not resolve for the author and no target row waits for its classes. The refusal SHALL give the number of rows and at most 20 values, and revise validation SHALL give the same answer. A revise that turns `enforce` off SHALL NOT check the target.

#### Scenario: Stored loans name missing books

- **WHEN** an owner turns enforcement on while three loans name no catalogue row
- **THEN** the revise is refused, counts three rows and shows their values

#### Scenario: The target is gone

- **WHEN** the author can no longer read Catalogue and turns enforcement off on Loans
- **THEN** the revise commits
