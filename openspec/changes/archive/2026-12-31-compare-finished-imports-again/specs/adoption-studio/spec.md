## ADDED Requirements

### Requirement: A Finished Import Compares Its Left-Out Texts Once More

A finished page SHALL compare each staged copy that it left as `source_differs` once more, unless the outcome records a comparison with the committed Source page. A copy whose text the committed page holds SHALL go and count as filed, also when the store moved the page. Any other copy SHALL stay `source_differs`. The page SHALL stay finished.

#### Scenario: A finished import left out saved texts

- **WHEN** a finished import lists three texts as `source_differs`, and the committed pages hold two of them
- **THEN** the comparison removes the two staged copies, counts both texts as filed and leaves one text as `source_differs`
- **AND** a repeat of the call changes nothing

### Requirement: A Finished Page Reports The Counts As They Are Now

For a page that ended with a text as `source_differs`, a status read and a repeated `finish` SHALL show the residual and the consumed count that the stage and the outcomes give at that time. This SHALL hold for each page of a paged scan and for each caller, also when the comparison was of another page or by another caller.

#### Scenario: The last page counted the copies of the earlier pages

- **WHEN** a comparison settles the left-out texts of each page of a paged scan
- **THEN** the status of the last page lists none of them, and names no review and no discard

#### Scenario: A restricted caller settled the copies

- **WHEN** the `file` call of a restricted caller settles the copies of a page that the owner finished
- **THEN** the owner's status of that page counts them as filed

### Requirement: The Comparison Starts Without A Person

On start, the filer SHALL compare for each `done` filing record that lists `source_differs`, records no comparison and has a stage folder. A `file` call on the folder SHALL compare before it answers `done` again. A status read SHALL NOT compare. The record SHALL stay `done`, with its report, until the comparison ends, unless the stage holds new files to file. A call that cannot compare SHALL add no stop and no need to the record.

#### Scenario: A server starts with a finished import that owes a comparison

- **WHEN** a cell starts with such a record, and the login that registered the import is valid
- **THEN** the filing view lists only the texts that their pages do not hold
- **AND** the next start makes no call for that import

#### Scenario: A login has ended

- **WHEN** the login that registered such an import has ended, before the comparison or between two of its calls
- **THEN** the filing view stays `done` and names no need

### Requirement: A Stopped Comparison Loses Nothing

A comparison SHALL go on over as many calls as the hold needs. A copy that is already gone SHALL be settled through the Source page that holds its text. A store that cannot be read SHALL fail the call and remove no copy. A restricted caller SHALL compare only the copies that it sees, and the others SHALL stay owed.

#### Scenario: A comparison stops before it is recorded

- **WHEN** a call stops after it removed a staged copy and before it saved the page
- **THEN** the next `file` call counts that text as filed

## MODIFIED Requirements

### Requirement: A Step That Moves Shows Its Progress In The Page Position

The page position of a `file` reply SHALL change while a step makes progress with no count changing: `sources_read` while the plan or the apply reads the Sources over several calls, `copies_settled` while a `finish` removes staged copies, `copies_to_compare` while finished pages compare the staged copies that they left out, and `set_aside` while a read of an app export leaves items out by the entry's own rule. A field SHALL be present only while its step runs.

#### Scenario: A cold read of the Sources spans more than the stall limit

- **WHEN** a read of the Sources takes more calls than the stall limit under a waiting writer
- **THEN** each reply's page position carries a larger `sources_read`, and the filer counts no stall

#### Scenario: An export read that sets messages aside spans more than the stall limit

- **WHEN** a read of a mailbox leaves out each message that it meets, so it derives no file and changes no count, for more calls than the stall limit
- **THEN** each reply's page position carries a larger `set_aside`, and the filer counts no stall

#### Scenario: A comparison of a finished import spans more than the stall limit

- **WHEN** a comparison of the copies that a finished import left out takes more calls than the stall limit under a waiting writer
- **THEN** each reply's page position carries a smaller `copies_to_compare`, and the filer counts no stall
