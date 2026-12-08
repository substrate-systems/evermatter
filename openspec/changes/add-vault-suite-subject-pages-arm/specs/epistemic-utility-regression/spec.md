## ADDED Requirements

### Requirement: Arm W serves a checked frozen subject-page input
Arm `W` SHALL have arm `S`'s surface and environment and SHALL serve a copy prepared from a digest-addressed subject-pages build held outside the run. Preparation SHALL validate the configured digest, build record and golden copy, copy golden once as work, use golden as the restore source, and treat every run id as a separate draw.

#### Scenario: Preparing arm W twice
- **WHEN** two run ids name arm `W` and the configuration names a checked digest
- **THEN** both prepare their working copies from the same golden pages and neither starts a builder session

#### Scenario: A tampered golden copy
- **WHEN** a file under the named golden copy changed after the build
- **THEN** arm `W` refuses to prepare and names the digest mismatch

### Requirement: Vault suite subject pages are built blind to the cases
The builder SHALL use the suite's session machinery and billing declaration. It SHALL have only the server's read-only tools plus `create_note`, no built-in tool, and no case material or outcome-suite environment variable. A server without `create_note` SHALL refuse the build. Subjects SHALL come from vault signals and the builder's search.

#### Scenario: The builder never sees a case
- **WHEN** subject pages are built
- **THEN** no builder prompt, argument, environment key or value, MCP configuration or working-directory entry contains case material or an outcome-suite environment variable

### Requirement: Vault suite subject-page checks use the prepared copy after convergence
The build SHALL snapshot the prepared copy before the builder starts. Files preparation itself added SHALL count as existing notes, not subject pages. After the final convergence the build SHALL compare the built copy with that prepared snapshot and SHALL refuse when any existing note changed. The page list, cap checks and existing-note check SHALL all use that post-convergence copy.

#### Scenario: The builder changes an existing note
- **WHEN** any note present in the prepared copy differs after the final convergence
- **THEN** the build is refused and the record names the changed note

### Requirement: The harness enforces the subject-page size cap
A subject page SHALL be at most the bytes of the existing notes it links; page-to-page links add nothing and are not broken, and cap zero is over cap. After final convergence the harness SHALL remove over-cap pages through a store-consistent owner-side mechanism and record them. Removal of strictly more than a quarter refuses the build. The final pass SHALL only request repairs `create_note` can make and skip when none remain.

#### Scenario: One page of four is over cap
- **WHEN** one of four subject pages remains over cap after the final convergence
- **THEN** the harness removes and records it, it is absent from the active vault and store, a further convergence is a no-op, and the build finishes

#### Scenario: More than a quarter over cap
- **WHEN** strictly more than a quarter of the subject pages remain over cap
- **THEN** the build is refused and nothing is published under a digest

### Requirement: Single-arm vault runs are paired after the fact
Measurement runs SHALL stay single-arm until the suite's operational family is released. `compare` SHALL pair only finished reports sharing frozen inputs, product revision and selected cases. Runs are draws; case scores are draw means. Output SHALL state instrument evidence, detectable and worthwhile effects, per-case and paired intervals, and "not shown" when zero is inside.

#### Scenario: Runs from different inputs
- **WHEN** two sides do not share the same frozen input digest, product revision or selected case ids
- **THEN** `compare` refuses before printing a comparison

### Requirement: The detectable effect is stated before a comparison run
The `mde` command SHALL use the baseline reports' scored per-case sample SD and the stated independent-equal-spread assumption to print the detectable effect for requested cases and draws beside the recorded smallest worthwhile effect. It SHALL refuse a missing report or fewer than two scores. Each run SHALL record its worthwhile effect.

#### Scenario: Planning a paired comparison
- **WHEN** the operator names baseline runs, a case count and a draw count
- **THEN** `mde` prints the detectable effect, its independence assumption and the smallest worthwhile effect before any comparison run starts

### Requirement: The report shows subject-page coverage without unblinding the builder
For a run whose arm used a subject-pages build, each case row SHALL state whether any page in the build links one of the case's decisive references and whether the case trace opened a subject page. The markdown report SHALL show both fields per case and their counts. The builder itself SHALL never read cases.

#### Scenario: Coverage in a built-arm report
- **WHEN** a case on arm `W` has a decisive reference linked from a subject page and its trace reads that page
- **THEN** the report marks both coverage fields for that case and counts them in the summary
