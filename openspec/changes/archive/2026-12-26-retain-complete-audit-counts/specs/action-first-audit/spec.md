## ADDED Requirements

### Requirement: Distinguish an unfinished audit from a measured total

An incomplete audit SHALL identify incomplete coverage and preserve completed findings. Its action-first presentation SHALL use a null actionable total and distinguish the number of returned findings. The service SHALL keep the request deadline and SHALL NOT infer a zero for a skipped or interrupted check.

#### Scenario: No check completed
- **WHEN** corpus preparation exhausts the request allowance
- **THEN** the actionable total is unknown even if the returned list is empty

#### Scenario: Some checks completed
- **WHEN** a later check stops after a completed check found an issue
- **THEN** the caller receives the completed finding with incomplete coverage and no complete total

### Requirement: Last complete default audit counts

When no recent measurement (complete or partial) exists, an eligible default request SHALL trigger a bounded pass on the serving worker. The service SHALL retain across restarts the start, finish and count per default check from the last complete pass. Only an authorized unrestricted owner MAY receive these counts. An incomplete default response SHALL show the dated counts separately or state that none are available.

#### Scenario: A full pass finishes
- **WHEN** every default check completes with known counts including a check with no findings
- **THEN** a later incomplete default audit for that vault can show the dated counts including the measured zero

#### Scenario: A refresh falls short
- **WHEN** a refresh fails, stops or has unknown coverage, or the caller checks only a subset
- **THEN** the previous complete measurement remains intact and no historical finding is inserted in the current report

#### Scenario: Access changes
- **WHEN** the caller lacks unrestricted access at release or the retained measurement belongs to a different vault
- **THEN** no retained count is released

### Requirement: Check counts and inexpensive progress reads

Every requested check SHALL report its exact observed count or an explicit unknown. The default `detail=counts` read SHALL request a measurement when due and show progress and dated results without parsing the corpus on the request. The service SHALL keep the latest measured attempt distinct from the last complete pass. Background counting SHALL NOT submit model jobs.

#### Scenario: An input is unavailable
- **WHEN** a disabled or stale producer has unknown coverage
- **THEN** its count is unknown, the other measured counts remain available and the last complete result is preserved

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
