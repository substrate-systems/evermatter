## Why

Dense interlinking adds links between notes and records so that one recall or search reaches the notes that a question needs. The reach captures measure what recall and search return. Earlier captures have not shown that links or subject pages change what recall returns.

The answer can still move where the captures do not. An agent follows the links it finds, opens the notes they name and combines facts from several notes and rows. A capture that scores what one call returns cannot see that. The question is the agent's answer: does a densely linked vault help an agent answer questions that need several notes or rows?

No outcome suite asks it. The epistemic suite builds its memory during the run, and the planted suite tests one stale note. Neither serves a large frozen vault with its Records store and semantic index, and neither scores an answer against facts drawn from several notes. The new suite is a diagnostic: none of its results decides a switch until a shipped-surface arm runs on held-out cases.

## What Changes

- Add the **vault suite**, `membench outcome vault`. One headless agent session per case and arm answers a question from a frozen vault on the shipped surface: the plugin with its hooks, the instruction block and the learning instruction. Bare MCP stays as a labelled ablation.
- Arms are data in `vault/arms.json`: the inputs, the surface and the server's environment. A later arm is undefined until a decision names it. A comparative run waits for the suite's operational family to be registered and released.
- A selector keeps the cases that links could change: those with a decisive reference that earlier captures did not serve. The other captured cases form a reported group. A case whose key is ambiguous is undecided and never runs.
- Each arm gets one working copy, prepared once and restored to its prepared baseline at the start of each call. One server per arm serves the call's cases, with read-only tools only. A case that changes the copy is unknown.
- Agent sessions run on API credits through the operator's credit launcher, with a cap per session and a total cap per run id. A replay keeps the earlier attempt. The judge stays on the subscription.
- Each session keeps its transcript and a trace. A reader prints one case's trace so that a person can mark the first step that went wrong.
- A blind judge grades each answer fact by fact against the key it read. The report leads with the cases that need two or more references. It gives the share of key facts stated and the contradicted facts per case, with 95% intervals, and names the judge's model family.
- A seed builder rebuilds an arm's semantic-index seed for its vault.
- Sealed case files listed as held out are read only by a decision run.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `epistemic-utility-regression`: registers the vault suite as an outcome suite with its own state, selection, billing and scoring rules, and adds its commands to the outcome command group.

## Impact

- `benchmarks/membench/outcome/vault/`: the new suite.
- `benchmarks/membench/outcome/command.py`: mounts the suite as `membench outcome vault`.
- `benchmarks/membench/outcome/billing.py`: the credit launcher's command line and its declaration, shared with the import-guidance sessions.
- `benchmarks/epistemic/journeys/f27_replay.py`: the shipped-surface flags, shared with the import-guidance sessions and this suite.
- `benchmarks/recall_parity/reach.py`: the stale-passage check, shared by the seed check and the seed builder.
- `benchmarks/membench/outcome/clbench/run.py`: the session runner waits for its output reader before it closes the transcript, so the launcher's closing summary line is kept.
- The suite's configuration, cases, captures and run output stay outside the repository.
