## MODIFIED Requirements

### Requirement: Vault suite held-out case files need a decision run
The vault suite configuration SHALL list sealed case files under `heldout`. Every vault suite command SHALL refuse a sealed case file outside a decision run. A decision command SHALL verify the released family's fixture receipt before parsing case, key or impact bytes. Until the family and its fixture set are registered and released, commands SHALL refuse sealed decision draws.

#### Scenario: A development call names a sealed case file
- **WHEN** the configuration lists a case file both as a case file and as held out
- **THEN** a call without the decision-run flag refuses before it reads that file

#### Scenario: A decision fixture changed
- **WHEN** a configured case or impact file differs from its released receipt
- **THEN** the decision command refuses before it parses the changed bytes

## ADDED Requirements

### Requirement: Arm W serves a checked frozen subject-page input
Arm `W` SHALL use arm `S`'s surface and environment. The build identifier SHALL bind the build record and the vault and tracked state paths and bytes. Preparation SHALL verify the build identifier, source vault, Records and seed bytes, product revision and arm environment before serving. Arm `W` SHALL restore work from golden at the build's original vault path to preserve store identity. It SHALL refuse a concurrent draw for the same build and keep each draw's run evidence under its run id.

#### Scenario: Preparing arm W twice
- **WHEN** two run ids name arm `W` and the configuration names a checked build
- **THEN** each run in turn restores the same golden copy without starting a builder session

#### Scenario: A tampered input
- **WHEN** a source file, build record or golden file differs from its recorded bytes, or the input contains a symlink
- **THEN** verification refuses the input before the arm serves cases

### Requirement: The builder works blind to cases
The builder SHALL choose subjects through read-only tools and return them under a structured response schema. It SHALL write through `create_note` with a registered compiled note type. It SHALL run outside repositories, with no case files, impact data, inherited session identifiers, outcome-suite environment variables or built-in tools in the builder process.

#### Scenario: Building from a configuration that names sealed cases
- **WHEN** the configuration names an input and a separate sealed case file
- **THEN** the builder uses the input without opening the case file or passing its name to the builder process

### Requirement: The builder accounts for every pass
Subject-page preparation SHALL require an explicit subscription for the builder alone. Case actor and judge billing rules remain unchanged. Before each pass, the builder SHALL reserve its full allowance or refuse launch if the build budget cannot cover it. After each pass, it SHALL check the CLI's subscription estimate against both limits. It SHALL record missing or invalid estimates as unknown and keep the reservation separate from measured usage.

#### Scenario: The builder cannot verify a pass or the final turn exceeds its budget
- **WHEN** a pass fails, lacks verified cost or exceeds the pass or build budget
- **THEN** the builder records the reported estimate or retains the whole pass reservation when the estimate is unknown
- **AND** the builder starts no further pass and publishes no build

### Requirement: Subject-page checks use the prepared copy after convergence
The harness SHALL compare the converged vault with the prepared copy. It SHALL refuse changes to existing serving files, including schema configuration, and unaccounted additions. Governed writes MAY update indexes, logs and the Records replica. Their bytes SHALL remain in the golden digest.

#### Scenario: An existing serving file changed
- **WHEN** an existing note or serving configuration differs after the copy converges
- **THEN** the build refuses publication and identifies the changed file

### Requirement: The harness enforces the subject-page size cap
A new page SHALL be at most the bytes of its distinct linked existing notes. A link to another new page SHALL add no cap bytes. Zero cap SHALL count as over cap. The harness SHALL identify new pages from committed create receipts and remove over-cap pages only from that set through the governed store operation. The harness SHALL reconverge and check the remaining pages before publication.

#### Scenario: One page of four is over cap
- **WHEN** one of four committed subject pages exceeds its cap after convergence
- **THEN** the harness retires it from the active vault and store and records the removal before publishing

#### Scenario: More than a quarter of pages are over cap
- **WHEN** strictly more than a quarter of committed subject pages exceed their caps
- **THEN** the harness refuses publication and records the over-cap pages

### Requirement: Single-arm development draws are paired after the family is released
Each comparison draw SHALL name one arm, `S` or `W`, and the same frozen build. Before any actor session, the suite SHALL verify that build and the frozen inputs on one clean revision. A comparison draw SHALL play selected and served development cases and omit ambiguous cases. Explicit case selection MAY include served development cases without a subject-page build. The comparison SHALL give instrument evidence.

#### Scenario: Runs use different semantic seeds
- **WHEN** the semantic seed digests differ between two otherwise matched runs
- **THEN** `compare` refuses before reporting an effect

#### Scenario: A reported draw is incomplete
- **WHEN** a reported draw omits or duplicates a selected case or leaves it unscored
- **THEN** `compare` refuses before reporting an effect

### Requirement: Paired development draws report scores and contradictions by case group
The comparison SHALL require complete draws with unique ids and matched settings and bytes. It SHALL pair each case's draw means for score and contradicted facts. It SHALL show each measure's paired interval, lead with selected multi-reference cases, and show the served group separately. An interval that contains zero SHALL be inconclusive.

#### Scenario: The served group gains and the headline is inconclusive
- **WHEN** the served group's score improves and the headline's interval contains zero
- **THEN** the report shows the served-group change and reports the headline as inconclusive

### Requirement: Detectability planning uses paired sensitivity
The operator SHALL plan a comparison over the intended number of cases and draws before execution. The budget SHALL account for all build passes, actor sessions, judge calls and retries. `mde` SHALL show sensitivity under hypothetical paired case spreads. Without paired evidence, actual detectability SHALL remain unknown. Repeats contribute to each case's mean and SHALL NOT increase the number of cases in the calculation. A gain of 0.10 means ten percentage points more key facts stated.

#### Scenario: Planning more draws on the same cases
- **WHEN** the operator changes the number of draws while holding the case count and assumed paired spread fixed
- **THEN** the detectable differences in the sensitivity table stay the same

### Requirement: The report shows subject-page coverage without revealing cases to the builder
For each case played on arm `W`, the report SHALL show whether a subject page links a decisive reference and whether a trace records a successful opening of a subject page. The fields SHALL be independent diagnostics. Opening coverage SHALL remain unknown when the trace cannot establish it.

#### Scenario: Coverage in an arm W report
- **WHEN** a built page links a decisive reference and a case successfully reads that page
- **THEN** the report marks both coverage fields for that case and counts them in the summary

### Requirement: The subject-page workflow budgets disk and reports setup separately
The suite SHALL size disk admission from the measured input trees or golden copy and the copies it will create. Arm `W` SHALL settle search and recall on the restored working copy before the first case. Reports SHALL keep restoration and server readiness time separate from measured sessions.

#### Scenario: A draw restores a frozen subject-page build
- **WHEN** a comparison draw restores its working copy
- **THEN** the report shows restoration and readiness beside the case timings
