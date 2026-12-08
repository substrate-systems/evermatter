## ADDED Requirements

### Requirement: Arm W serves a checked frozen subject-page input
Arm `W` SHALL have arm `S`'s surface and environment and SHALL serve a copy prepared from a subject-pages build held outside the run as a reusable frozen input. The build SHALL live under a digest of its golden copy. The suite configuration SHALL name that digest for the build, and preparation SHALL refuse when the configuration names none, the build record is missing, the record's digest differs, or the golden copy recomputes to another digest. Preparation SHALL copy the checked golden copy once into the arm's working copy and SHALL use that golden copy as the restore source. Every run id prepared from the same digest SHALL be a separate draw of the same input.

#### Scenario: Preparing arm W twice
- **WHEN** two run ids name arm `W` and the configuration names a checked digest
- **THEN** both prepare their working copies from the same golden pages and neither starts a builder session

#### Scenario: A tampered golden copy
- **WHEN** a file under the named golden copy changed after the build
- **THEN** arm `W` refuses to prepare and names the digest mismatch

### Requirement: Vault suite subject pages are built blind to the cases
The builder SHALL be a Claude session on the suite's session machinery and billing declaration, reaching the copy only through tools the server marks read-only plus `create_note`, with every other server tool disallowed and no built-in tool. A server offering no `create_note` SHALL refuse the build. Its prompts, arguments, environment and working directory SHALL hold no case, question, key, decisive reference, case-file path or outcome-suite environment variable. Subjects SHALL come from the vault's entity-recurrence findings, its entity registry and the builder's own listing and search.

#### Scenario: The builder never sees a case
- **WHEN** subject pages are built
- **THEN** no builder prompt, argument, environment key or value, MCP configuration or working-directory entry contains case material or an outcome-suite environment variable

### Requirement: Vault suite subject-page checks use the prepared copy after convergence
The build SHALL snapshot the prepared copy before the builder starts. Files preparation itself added SHALL count as existing notes, not subject pages. After the final convergence the build SHALL compare the built copy with that prepared snapshot and SHALL refuse when any existing note changed. The page list, cap checks and existing-note check SHALL all use that post-convergence copy.

#### Scenario: The builder changes an existing note
- **WHEN** any note present in the prepared copy differs after the final convergence
- **THEN** the build is refused and the record names the changed note

### Requirement: The harness enforces the subject-page size cap
A subject page SHALL be at most the total byte size of the existing notes its wikilinks resolve to. A link to another subject page SHALL add nothing to the cap and SHALL not count as broken; cap zero SHALL be over cap. After the final pass and final convergence the harness SHALL remove every page still over cap through a store-consistent owner-side mechanism, record each removal, and prove that a further convergence changes nothing. The build SHALL be refused only when strictly more than a quarter of the pages are removed. When `create_note` cannot write a new version of an existing page, the final pass SHALL ask only for link repair and the harness SHALL enforce size. The final pass SHALL be skipped when nothing it can repair remains.

#### Scenario: One page of four is over cap
- **WHEN** one of four subject pages remains over cap after the final convergence
- **THEN** the harness removes and records it, it is absent from the active vault and store, a further convergence is a no-op, and the build finishes

#### Scenario: More than a quarter over cap
- **WHEN** strictly more than a quarter of the subject pages remain over cap
- **THEN** the build is refused and nothing is published under a digest

### Requirement: Single-arm vault runs are paired after the fact
Vault-suite measurement runs SHALL remain single-arm until the suite's operational family is released. The `compare` command SHALL pair only finished reports whose runs share the frozen input digests, product revision and selected case ids. Each run SHALL count as one draw, a case's side score SHALL be the mean of its scored draws, and only cases scored on both sides SHALL pair. The output SHALL lead with instrument evidence, state the paired detectable effect and smallest worthwhile effect, show the per-case differences and the paired mean difference with its percentile bootstrap interval, and say an effect is not shown when the interval contains zero.

#### Scenario: Runs from different inputs
- **WHEN** two sides do not share the same frozen input digest, product revision or selected case ids
- **THEN** `compare` refuses before printing a comparison

### Requirement: The detectable effect is stated before a comparison run
The `mde` command SHALL read scored per-case values from finished baseline reports, compute the sample standard deviation, assume the paired standard deviation is √2 times it for independent arms of equal spread, and state the detectable effect for the requested cases and draws beside the smallest worthwhile effect recorded for the comparison. It SHALL refuse when a baseline report is missing or fewer than two scored values exist. A run SHALL record its smallest worthwhile effect, defaulting to the suite's declared default when the option is absent.

#### Scenario: Planning a paired comparison
- **WHEN** the operator names baseline runs, a case count and a draw count
- **THEN** `mde` prints the detectable effect, its independence assumption and the smallest worthwhile effect before any comparison run starts

### Requirement: The report shows subject-page coverage without unblinding the builder
For a run whose arm used a subject-pages build, each case row SHALL state whether any page in the build links one of the case's decisive references and whether the case trace opened a subject page. The markdown report SHALL show both fields per case and their counts. The builder itself SHALL never read cases.

#### Scenario: Coverage in a built-arm report
- **WHEN** a case on arm `W` has a decisive reference linked from a subject page and its trace reads that page
- **THEN** the report marks both coverage fields for that case and counts them in the summary
