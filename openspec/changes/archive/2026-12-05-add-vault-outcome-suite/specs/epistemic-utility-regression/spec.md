## ADDED Requirements

### Requirement: The vault outcome suite selects by impact and reports the served group
The vault suite SHALL score an agent's answers on a frozen linked vault against the key's facts. Its selection SHALL keep the cases with a decisive reference that the configured captures did not serve. It SHALL report the other cases as a served group and SHALL NOT drop them silently. A comparative run SHALL also play the served group. A case whose key is ambiguous SHALL be undecided and SHALL NOT be played or scored.

#### Scenario: A case the captures already served is reported as a group
- **WHEN** every decisive reference of a case reached the agent through recall or search in the captures
- **THEN** the selection lists the case in the served group with its reason
- **AND** a comparative run plays it and reports it beside the selected cases

#### Scenario: An ambiguous key is never scored
- **WHEN** a case's key is marked ambiguous
- **THEN** the selection excludes it as undecided and no report scores it

### Requirement: Vault suite arms are data on the shipped surface
Each vault suite arm SHALL be a data row that names its inputs, its surface and its server's environment. A primary arm SHALL use the shipped surface: the plugin, its hooks, the published instruction block and the learning instruction. Arm `S` SHALL run the retrieve hook in MCP activation mode, not default mode. A bare-MCP arm SHALL be a labelled ablation. A later arm SHALL be undefined until a decision names it. The configuration, cases, captures and run output SHALL stay out of the repository.

#### Scenario: Arm S runs its retrieve hook in MCP activation mode
- **WHEN** a session of arm `S` starts
- **THEN** its environment sets `EXOMEM_RETRIEVE_INJECT=mcp`, which the default install does not set

#### Scenario: A shipped-surface session runs without its plugin
- **WHEN** a session on the shipped surface reports no plugin from the shipped plugin directory, or no prompt hook ran
- **THEN** the session is a harness fault and its case is unknown

### Requirement: Vault suite comparative runs wait for a released family
A vault suite run of two or more arms SHALL refuse before any session until the suite's scoring is registered as an operational family and released by its amendment receipt. Until then a run SHALL play one arm, and its report SHALL read as instrument evidence.

#### Scenario: An operator starts a two-arm run before the family exists
- **WHEN** an operator runs the vault suite with two arm codes and no released family
- **THEN** the run refuses before any preparation or session and says to play one arm

### Requirement: Every vault suite call starts from the arm's prepared copy
Each vault suite arm SHALL prepare one working copy of its frozen inputs once and serve its Records store as the personal service does. Preparation SHALL refuse a vault whose digest differs from the configured one. It SHALL migrate the Records copy to the checkout's schema and refuse it only when its schema still differs. Each call SHALL first put back every file that differs from the prepared baseline, and SHALL refuse when the copy still differs from it.

#### Scenario: An earlier call's writes do not reach the next call
- **WHEN** an earlier call edited a note, saved a new one and wrote the Records store
- **THEN** the next call starts from the vault, state and store that the arm prepared

#### Scenario: The prepared copy drifted after preparation
- **WHEN** a call must put back a prepared file that changed after the baseline was recorded
- **THEN** the restore refuses and names the file instead of adopting it

#### Scenario: A Records collection answers from the copy's store
- **WHEN** a session queries a collection that the frozen Records store holds
- **THEN** the arm's server answers with the copy's rows, not with an error that asks for a collection store

#### Scenario: A Records store of another schema is refused
- **WHEN** the configured Records store records a schema that the checkout cannot migrate to its own
- **THEN** preparation refuses before any session and names the schema

### Requirement: A vault suite case that changes the served copy is unknown
Each vault suite arm SHALL start one server per call and keep it across the call's cases, which start once search gives a full answer. The agent SHALL get only read-only tools. After each case the run SHALL put per-turn state back to its settled rows and compare the copy with its settled state, except files the server writes by itself that no read tool answers from. A case that changed any other file SHALL be unknown, and the call SHALL stop.

#### Scenario: A session writes to the served copy
- **WHEN** a case's session leaves a vault or state file different from the settled copy
- **THEN** the case is unknown with the changed files named
- **AND** no later case of the call plays on the changed copy

#### Scenario: A session only reads
- **WHEN** a case's reads add rows to the call ledger, the disclosure receipts and the recent-reads ring
- **THEN** the case is not unknown
- **AND** the next case starts with the recent-reads ring as the server settled it

### Requirement: The vault suite report names cases that saw a moved link graph
The vault suite SHALL record for each case whether its link graph files differ from the files the server settled with. The report SHALL name those cases and SHALL count sessions that recorded no signature.

#### Scenario: The link graph rebuilds after search answers
- **WHEN** a case's link graph files differ from the settled server's
- **THEN** the case's record says so
- **AND** the report names the case and says its cases did not all see one graph

### Requirement: Vault suite sessions run on credits under a total cap
Vault suite agent sessions SHALL run on API credits through the declared credit launcher, with a cap per session and a total cap per run id. No session SHALL start when its cap could take the run's committed spend past the total. A session that reported no cost, or was cut short and left no record, SHALL count as its full cap and make its totals partial. A replay SHALL keep the earlier attempt's files, and the run's totals SHALL include its cost. The judge SHALL run on the subscription.

#### Scenario: The next session could pass the total
- **WHEN** the run's committed spend plus one session's cap exceeds the total cap
- **THEN** the run stops before that session and says why

#### Scenario: A session is cut short
- **WHEN** an interrupt or a killed process leaves a session's transcript without its record
- **THEN** the run's budget and the report count that session at its full cap
- **AND** the report marks the totals partial

#### Scenario: A case plays again after a harness fault
- **WHEN** a case replays on the next call with the same run id
- **THEN** the earlier attempt's transcript and record stay beside the new one
- **AND** the run's total cost includes both attempts

### Requirement: Vault suite traces mark references from the full transcript
Each vault suite session SHALL keep its full transcript and a trace of every tool call with its arguments, each result's display excerpt and full length, and the answer. A person SHALL be able to print one case's trace. The trace SHALL mark where each decisive reference first appears from the full transcript, matching the reference by its path or memory id, never by its title.

#### Scenario: A reference appears past the display excerpt
- **WHEN** a tool result names a decisive reference after the excerpt's end
- **THEN** the trace still marks that step as the first that named the reference

### Requirement: The vault suite judge grades each fact blind to the arm
The vault suite judge SHALL grade each key fact as stated, missing or contradicted. It SHALL see an opaque id, the question, its date, the key's facts and the answer, and SHALL NOT see the arm or the case id. A verdict SHALL hold only for the key it graded. The report SHALL name the actor's and the judge's model family. A judge of another backend MAY re-judge a seeded sample, reported as agreement only.

#### Scenario: The judge cannot tell the arms apart
- **WHEN** two arms answer the same case
- **THEN** the judge's items carry opaque ids and no arm code
- **AND** the map from item to case and arm lives apart from the judge's directory

#### Scenario: A case's key changes after judging
- **WHEN** a case's key facts change after its answer was judged
- **THEN** the report judges that answer again before it scores it
- **AND** the report names the case files that changed since the run

### Requirement: The vault suite report leads with multi-reference cases
The vault suite report SHALL group cases by decisive-reference count, with the cases of 2 or more references as the headline and the served group reported beside them. It SHALL give each group's mean share of key facts stated and contradicted facts per case with 95% intervals, and paired rows once a second arm exists. It SHALL count selected cases that never played. An unanswered session SHALL score 0, and a harness fault SHALL be unknown.

#### Scenario: A one-reference case answers well
- **WHEN** an arm answers every one-reference case and few multi-reference cases
- **THEN** the headline reports the multi-reference group alone
- **AND** the one-reference group appears beside it as its own row

### Requirement: Vault suite held-out case files need a decision run
The vault suite configuration SHALL list sealed case files under `heldout`. Every vault suite command SHALL refuse to read a listed case file unless the call is a decision run.

#### Scenario: A development call names a sealed case file
- **WHEN** the configuration lists a case file both as a case file and as held out
- **THEN** a call without the decision-run flag refuses before it reads that file

## MODIFIED Requirements

### Requirement: Outcome evaluation has one command

Outcome evaluation SHALL expose one command group: `membench outcome fetch` prepares the pinned upstreams, `run <suite>` runs a suite end to end, `report <suite>` judges where the suite needs a judge and writes per-case results with paired intervals, `panel` records release-panel evidence, and `vault` holds the vault suite's own commands. A run SHALL default to the development split. All run data SHALL live under one run root outside the repository, set by `EXOMEM_OUTCOME_ROOT`.

#### Scenario: An operator runs a development round

- **WHEN** an operator runs `membench outcome run planted --run-id r2`
- **THEN** the suite builds both vaults and answers every development case
- **AND** `membench outcome report planted --run-id r2` writes the blind judgement and the paired table

#### Scenario: An operator plays the vault suite

- **WHEN** an operator runs `membench outcome vault run --run-id r1 --arms S --total-budget-usd 10`
- **THEN** the vault suite plays its selected cases under that run root
- **AND** `membench outcome vault report --run-id r1` writes the blind judgement and the grouped report
