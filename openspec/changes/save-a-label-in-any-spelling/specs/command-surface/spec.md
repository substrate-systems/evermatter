## REMOVED Requirements

### Requirement: Source kind is an open, extensible vocabulary

**Reason**: It refused a source for a kind that is merely close to a known one.

**Migration**: "A source kind needs no release and no registration" keeps the open vocabulary, and "A source kind near a known one is filed and said" replaces the refusal.

## ADDED Requirements

### Requirement: A source kind needs no release and no registration

Source capture SHALL accept any source kind that normalizes to a safe canonical key, and SHALL refuse only one that does not. Acceptance SHALL NOT depend on a code release, a schema migration or an earlier registration.

A registered alias SHALL resolve to its canonical key. A new key SHALL enter the vault's source-taxonomy registry in the atomic write that captures the source. Built-in kinds SHALL be generic and free of any user-specific identifier.

#### Scenario: A previously unseen meaningful kind is accepted

- **WHEN** a source is captured with a source kind the product has never seen, which normalizes to a valid canonical key
- **THEN** the capture succeeds
- **AND** the stored kind is the canonical form of the supplied value, not a fallback
- **AND** no code change, schema migration, or separate registration call was required
- **AND** the vault's source-taxonomy registry now carries that key

#### Scenario: A registered alias resolves to its canonical key

- **WHEN** a source is captured with a value registered as an alias of a canonical kind
- **THEN** the stored kind is the canonical key
- **AND** the destination is the one the canonical key projects to

### Requirement: A source kind near a known one is filed and said

A kind that can only be a slip of one shipped kind SHALL be filed as that kind. Any other kind close to a known one SHALL be filed as the new kind it names. The reply's summary SHALL say which kind the source got and name the call that changes it.

A new kind close to a known kind with a default sensitivity SHALL take that sensitivity, for the capture and in the registry.

#### Scenario: A slip of a known kind is filed as that kind

- **WHEN** a source is captured with `artcile`, which is `article` with two neighbouring letters swapped
- **THEN** the capture succeeds with the kind `article`
- **AND** the reply's summary says that the kind was read from `artcile` and names the call that changes it

#### Scenario: Another word near a known kind is a new kind

- **WHEN** a source is captured with `recipe`, which is close to `receipt`, an alias of a known kind
- **THEN** the capture succeeds with the new kind `recipe`
- **AND** the reply's summary names the known kind and the call that files the source under it

#### Scenario: A new kind near a private one stays private

- **WHEN** a source is captured with a kind that misses a known kind by one letter, and the known kind carries a default sensitivity
- **THEN** the source and the new kind carry that sensitivity, unless the capture names its own

### Requirement: A label in another spelling is the same label

A word that differs from one entry of its vocabulary only in case, spaces, hyphens, underscores or a regular plural SHALL be read as that entry, without a remark. This covers source kind, subject, document form, sensitivity class, note type, status, and the kind, relation and verdict of a line.

In a project key and an option of a record field, only case and the kind of separator SHALL be read so. No sign and no digit SHALL be dropped or changed in any list.

#### Scenario: A plural in every label saves at the first call

- **WHEN** a source is saved with the kind `Research Reports`, the document form `abstracts` and the sensitivity `Financial`
- **THEN** it is saved as `research-report`, `abstract` and `financial`
- **AND** the reply makes no remark on these words

#### Scenario: Two options that differ in a sign

- **WHEN** a row is saved with `<10` for a field whose options are `5-10` and `>10`
- **THEN** the row is refused with the list of options, and no option is stored for it

#### Scenario: Two projects that differ in a last letter

- **WHEN** a note is saved for the project `williams` and the vault has the project `william`
- **THEN** it is saved for the new project `williams`
- **AND** the reply's summary names the known project

### Requirement: A slip in a label is read and said

A word that can only be a slip of one shipped entry SHALL be read as that entry: in one part of the word, two neighbouring letters swapped, one doubled, or one too few or too many where that part is long enough. A changed letter SHALL NOT count as a slip. The reply's summary, and the receipt of a save that waited, SHALL name each word read from a slip.

#### Scenario: A slip of a shipped word is read and said

- **WHEN** a note is saved with the status `atcive`
- **THEN** it is saved as `active`
- **AND** the reply's summary says that the status was read from `atcive`

### Requirement: Another word is never read as a slip

A word SHALL NOT be read as an entry that the vault added, as an entry with another first letter or another digit, or as either of two entries that are equally possible. A sensitivity class, a project key and an option of a record field SHALL NOT be read from a slip.

#### Scenario: A neighbour does not make a short word long

- **WHEN** a source is saved with the kind `contact-list` and the vault has the kind `contract-list`
- **THEN** it is saved with the new kind `contact-list`
- **AND** the reply's summary names the known kind

#### Scenario: A word between two meanings is not guessed

- **WHEN** a project key `atlas-3` is sent and the vault has `atlas-1` and `atlas-2`
- **THEN** it becomes the new project `atlas-3`

#### Scenario: Another word close to an entry is not read as it

- **WHEN** a note is saved with the type `report`, which is two letters from `record`
- **THEN** it is not saved as a `record`

### Requirement: A label that matches nothing does not lose the save

An observation with a category and a kind that matches no kind of claim SHALL be saved without a kind. A new note with a status that its type does not list SHALL be saved with the first status of its type. A new line with a word that is no verdict SHALL be saved without a verdict. In each case the reply's summary, and the receipt of a save that waited, SHALL say so.

#### Scenario: An unknown kind of claim

- **WHEN** an observation is added with the category `fact` and the kind `panorama`
- **THEN** the line is saved with its category and no kind
- **AND** the reply's summary says that `panorama` is no kind of claim

#### Scenario: A verdict that nobody has given yet

- **WHEN** a hypothesis is added with the verdict `unconfirmed`
- **THEN** it is saved without a verdict
- **AND** the reply's summary names the word and the verdicts

#### Scenario: An unknown status of a new note

- **WHEN** a new insight is saved with the status `finished`
- **THEN** it is saved as `active`
- **AND** the reply's summary names the statuses that an insight has

### Requirement: A word that chooses an action is never guessed

The name of an operation, a setting or a fixed option of a tool SHALL be read in another spelling, and SHALL NOT be read from a near word. A date, a horizon or a verdict that the caller did not send SHALL NOT be filled in.

#### Scenario: A near operation name is refused

- **WHEN** a call names the operation `records.descibe`
- **THEN** nothing is read or changed, and the refusal names the operations
