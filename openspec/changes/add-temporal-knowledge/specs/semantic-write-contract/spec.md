## ADDED Requirements

### Requirement: A page can answer what held on a date

`read_page` with `valid_at` SHALL report today's evidence for the given calendar day. It SHALL distinguish interval coverage, lifecycle and the author's assessment. It SHALL preserve the requested date, references and stated precision. It SHALL distinguish applicable, outside and indeterminate intervals. It SHALL NOT infer when a claim held from a write, event or observation date. Page and unit release rules SHALL apply before output.

#### Scenario: An end date is inclusive

- **WHEN** a live unit runs from 2026-03-01 through 2026-05-01 at day precision
- **THEN** it applies on both dates and falls outside on the next day
- **AND** an edge whose validity comes from the unit uses those same bounds

#### Scenario: A coarse end leaves a day uncertain

- **WHEN** a unit started in January and ended sometime in April
- **THEN** a query for 12 April reports indeterminate applicability
- **AND** a query for May reports outside

#### Scenario: Missing evidence and intentions

- **WHEN** a page has an undated unit and a planned unit with a target date
- **THEN** neither reads as applicable simply because the target date has passed

#### Scenario: A correction is separate from a real change

- **WHEN** a later assertion corrects an earlier one without dating a real change
- **THEN** the earlier assertion remains marked superseded and the reader infers no period when it was true

#### Scenario: An assessment disputes a live interval

- **WHEN** a refuted assertion remains active and its interval covers the requested day
- **THEN** the reader reports the interval and the refutation separately
- **AND** it does not report the assertion as true

#### Scenario: The author knows a change occurred but cannot date it

- **WHEN** a successor records the change without a last day for the old assertion
- **THEN** the predecessor reads as historical and its open end proves no continuing fact

#### Scenario: A future day is refused

- **WHEN** a caller asks about a day that has not begun in any time zone
- **THEN** the reader refuses with an error that asks for a day up to today
- **AND** an open-ended assertion never reads as applicable on a future day

#### Scenario: Questions and decisions get no interval

- **WHEN** a page holds a question or a decision, which the registry marks as asking or choosing rather than asserting
- **THEN** the reader lists it with the interval `not_an_assertion`
- **AND** a dated fact or constraint keeps its interval, whatever kind carries it

#### Scenario: Nothing the caller may see is dropped silently

- **WHEN** a visible unit of the requested page has authoring errors, or an authored link names a page that does not resolve
- **THEN** the reader reports the answer as incomplete with a reason, or lists the link with `target: unresolved` and no name
- **AND** a withheld unit or page stays absent without a count

#### Scenario: An answer that is not available says why and what to do

- **WHEN** a temporal read answers unavailable, pending or incomplete to an unrestricted caller
- **THEN** it gives one next action and a reason code in its diagnostics
- **AND** a page that does not exist gets the same not-found error as a plain read
- **AND** a restricted caller gets the same unavailable answer for a missing and a withheld page

### Requirement: A page can answer what the store recorded by a cutoff

`read_page` with `known_at` SHALL select a committed version by its recorded UTC audit second, inclusive through the requested second or day. It SHALL refuse a cutoff later than now. It SHALL state the cutoff, revision, coverage and clock limitation. Each image SHALL pass independent release and revision checks.

#### Scenario: A late correction changes only the effective answer

- **WHEN** a stored page changes on 10 May to correct a fact effective since March
- **THEN** the recorded view through April returns the proven earlier interpretation
- **AND** the effective view for April uses the corrected evidence

#### Scenario: Preview and write occur on different days

- **WHEN** an agent previews an edit before the cutoff and starts the write transaction later
- **THEN** the edit is absent from the interpretation at the cutoff

#### Scenario: A transaction crosses midnight

- **WHEN** the store stamps a revision before midnight UTC and commits it after midnight
- **THEN** the previous day's recorded view includes that revision only once committed
- **AND** the response identifies the audit clock and disclaims any proof of visibility at midnight

#### Scenario: An anonymous unit survives a separate edit

- **WHEN** two retained versions share the same anonymous unit text
- **THEN** the reader keeps anonymous references local to each version
- **AND** it matches only stable anchors within the same proved page life

#### Scenario: The historical version cannot be served

- **WHEN** a version is missing, withheld, outside the current path life or unsupported in the active storage mode
- **THEN** the reader reports unavailable without supplying later content or revealing withheld details

#### Scenario: A read reaches its bound

- **WHEN** the history examination bound stops the reader before it can establish a version
- **THEN** the reader reports incomplete and gives no guessed version

#### Scenario: A request mixes clocks

- **WHEN** a caller supplies both `known_at` and `valid_at`
- **THEN** the reader explains how to ask each question separately

### Requirement: A capture can date the observation independently

Observation creation and editing SHALL accept the observation date with its precision. Preview and commit SHALL validate both fields alike. An edit that omits both SHALL retain them. Structured unit reads SHALL return observation dates with their precision.

#### Scenario: A retrospective report survives another edit

- **WHEN** an agent records a later observation of an earlier event and then edits the unit's categories
- **THEN** reading the unit returns the observation and event dates separately
- **AND** the category edit keeps the observation's precision and the anchored reference
