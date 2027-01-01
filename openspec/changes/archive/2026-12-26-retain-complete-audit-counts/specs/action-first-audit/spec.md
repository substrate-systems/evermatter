## ADDED Requirements

### Requirement: Distinguish an unfinished audit from a measured total

An incomplete audit SHALL identify incomplete coverage and preserve completed findings. Its action-first presentation SHALL use a null actionable total and distinguish the number of returned findings. The service SHALL keep the request deadline and SHALL NOT infer a zero for a skipped or interrupted check.

#### Scenario: No check completed
- **WHEN** corpus preparation exhausts the request allowance
- **THEN** the actionable total is unknown even if the returned list is empty

#### Scenario: Some checks completed
- **WHEN** a later check stops after a completed check found an issue
- **THEN** the caller receives the completed finding with incomplete coverage and no complete total

### Requirement: Last full pass of the default audit

When no recent measurement exists, an eligible default request SHALL trigger a bounded pass on the serving worker. The service SHALL retain across restarts the start, finish and count per default check from the last full pass, in which every check ran to its end. Only an authorized unrestricted owner MAY receive these counts. An incomplete default response SHALL show the dated counts separately or state that none are available.

#### Scenario: A full pass finishes
- **WHEN** every default check runs to its end, one of them with no findings and one without a count because its index is off
- **THEN** a later incomplete default audit for that vault can show the dated counts, with the measured zero as zero and the check without a count as unknown

#### Scenario: A refresh falls short
- **WHEN** a refresh fails or stops before every check ran, or the caller checks only a subset
- **THEN** the previous full pass remains intact and no historical finding is inserted in the current report

#### Scenario: Access changes
- **WHEN** the caller lacks unrestricted access at release or the retained measurement belongs to a different vault
- **THEN** no retained count is released

### Requirement: Inputs that no check could read are reported once

An audit SHALL find the folders, pages and schema files that it cannot open or decode, and SHALL report their number and example paths in `unreadable_inputs`. While that number is above zero, no check SHALL be reported as complete, the actionable total SHALL be unknown, and a count SHALL be marked as covering only what could be read. A retained measurement SHALL carry the number.

#### Scenario: A page cannot be decoded
- **WHEN** a check would report one finding on a page and that page becomes unreadable
- **THEN** its lower count is marked as covering only readable inputs, and the report names the page

#### Scenario: A schema file has a syntax error
- **WHEN** a registry file in the schema folder does not parse
- **THEN** the report names that file and no check that ran is reported as complete

#### Scenario: A closed folder holds a page that cannot be decoded
- **WHEN** the access rules exclude the folder of that page
- **THEN** the page is not an input, so the report neither names nor counts it

#### Scenario: The access rules cannot be read
- **WHEN** no earlier rules are known, so every page stays hidden
- **THEN** the rules file is an unreadable input and no check that ran is reported as complete

### Requirement: Check counts and inexpensive progress reads

Every requested check SHALL report its exact observed count or an explicit unknown. The default `detail=counts` read SHALL request a measurement when due and show progress and dated results without parsing the corpus on the request. The service SHALL keep the latest measured attempt distinct from the last full pass. Background counting SHALL NOT submit model jobs.

#### Scenario: An input is unavailable
- **WHEN** a disabled or stale producer has unknown coverage
- **THEN** its count is unknown, and the other measured counts remain available

#### Scenario: A producer limits display
- **WHEN** a check reports an exact total and a shorter list with an omission marker
- **THEN** its count equals the total and excludes the marker

#### Scenario: A recent pass has an unavailable input
- **WHEN** an owner asks for counts again before a partial measurement expires
- **THEN** the service shows it without queuing a fresh scan

#### Scenario: An owner checks progress
- **WHEN** an owner asks for counts while a pass runs
- **THEN** the request reports progress without a second scan or a second queued pass

#### Scenario: A complete foreground scan finishes
- **WHEN** an eligible foreground default audit on a serving instance finishes with exact counts
- **THEN** the worker retains that measurement unless a newer complete one is already available
