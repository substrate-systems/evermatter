## ADDED Requirements

### Requirement: Arm W serves agent-written subject pages
Arm `W` SHALL have arm `S`'s surface and environment and SHALL serve a copy of the frozen vault with subject pages that a builder agent added before any case ran, leaving the frozen vault and arm `S`'s copy unchanged. The build SHALL run a choosing pass, batched build passes and a final check pass, and SHALL record the subject count, batch size and cap per pass as run settings.

#### Scenario: Building leaves arm S's copy as it was
- **WHEN** the build has written its pages
- **THEN** the frozen vault and arm `S`'s prepared copy are byte-identical to what they were before the build

### Requirement: Vault suite subject pages are built blind to the cases
The builder SHALL be a Claude session on the suite's session machinery and billing declaration, reaching the copy only through the server's read-only and non-destructive write tools, with no built-in tool. Its prompts, environment and working directory SHALL hold no case, question, key, decisive reference or case-file path. Subjects SHALL come from the vault's entity-recurrence findings, its entity registry and the builder's own listing and search.

#### Scenario: The builder never sees a case
- **WHEN** the run builds subject pages
- **THEN** no builder prompt, argument, environment value or working directory contains a case id, question, answer fact, decisive reference or case-file path

### Requirement: Vault suite subject pages stay within their notes' size
A subject page SHALL be at most the total size of the existing notes it links to. The final pass SHALL be given each page over that cap, to trim or remove. A page still over the cap after the final pass SHALL refuse the build, and the build record SHALL name every trimmed and refused page. A page's note type SHALL be one the vault's note-type registry declares with the compiled role.

#### Scenario: An oversized page survives the final pass
- **WHEN** a page is still larger than the notes it links to after the final pass
- **THEN** the build is refused, its record names the page, and arm `W` plays no case

### Requirement: Vault suite subject pages are built once per run
The build SHALL run once per run id and SHALL be reused by every later call of that run. The build record SHALL hold its sessions, their cost as the CLI reported it, the chosen subjects, the pages written, the trims and the refusals, and its cost SHALL count against the run's total cap. A resumed call with other build settings SHALL refuse. A build that never finished SHALL be built again.

#### Scenario: A resumed run reuses its build
- **WHEN** a later call of the same run plays arm `W`
- **THEN** it prepares arm `W` from the finished build without starting a builder session

#### Scenario: A resumed run changes the build settings
- **WHEN** a later call of the same run names other build settings
- **THEN** the call refuses before any session

### Requirement: The vault suite report states the detectable effect before comparing a built arm
When a run holds arm `W` and arm `S`, the report SHALL state the minimum detectable effect for its paired cases and draws per case before any result, SHALL compare `W` with `S` case by case, and SHALL read a difference whose interval includes zero as not shown, never as no effect.

#### Scenario: A null comparison
- **WHEN** the paired `W`-`S` difference has a 95% interval that includes zero
- **THEN** the report says the effect is not shown
