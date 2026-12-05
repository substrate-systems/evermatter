## Context

The outcome harness already has the parts this suite needs: the headless session runner and its fault checks, the billing declaration, the shipped-surface flags and hook environment of the replay journeys, the loopback MCP server and lease coordinator of the incident replays, the reach helpers that copy a Records store and a semantic index, and the blind judge with its judge-family naming. The new parts are the working-copy restore and state check, the impact selection, the fact-by-fact rubric, the seed builder and the trace reader.

## Decisions

### The agent gets the shipped surface

A user reaches a vault through the installed plugin, its hooks (including the automatic recall hook), the published instruction block and the learning instruction. The primary arm, `S`, gets that surface from the same builders the replay journeys use (`actor_surface_flags`, `PLUGIN_DIR`, `lay_instruction_block`, `hook_env`), with one setting that a default install does not have: its retrieve hook runs in MCP activation mode (`EXOMEM_RETRIEVE_INJECT=mcp`), the incident suite's mode. The hook then routes recall through the agent's tools and calls no service of its own. A default install leaves that switch unset, and its retrieve hook only reminds the agent to recall. Arm `S` therefore measures the plugin on the MCP activation route, and its results say nothing about the default install's hook. A session that did not load the plugin, or ran no prompt hook, is a harness fault. Bare MCP stays as arm `B`, a labelled ablation, as the shared surface requirement states.

### One working copy per arm, restored per call

A fresh copy per case would cost more disk and time than the sessions when the frozen inputs are large. Each arm gets one working copy. `prepare` copies the vault, seeds both stores through the product's own code, warms the derived state once, admits the Records store (below) and keeps the prepared vault and state apart with a snapshot of their files as the baseline. Each call first puts back the files that differ from that baseline. It then compares the copy with the baseline and refuses on any difference. That also catches a prepared file that drifted after preparation, so a restore never adopts new files.

The Records store and the vault come back from the prepared copy, not from their frozen sources. Admission changes both: it publishes the store's replica into the vault and moves the store to the coordinator's head. A restore from the frozen sources would undo the admission.

### One warm server per arm, read-only tools, a check after every case

Starting a full vault's server costs far more than a session, so each arm's call starts one server under its lease coordinator and keeps both across its cases, as a person's running service does. The first case starts once recall answers and search gives a full answer.

The agent gets only the tools whose `readOnlyHint` the server sets; every other server tool is disallowed. After each case the run compares the copy's files with the snapshot it took once the server settled. A case that changed a file is unknown, and the call stops, because a later case on a changed copy would measure the earlier session. The check compares with the settled snapshot, not the prepared baseline, because the server's own start writes derived state; the call records those files as `start_changed`. The next call restores before it starts.

A served copy is never byte-still. An idle server keeps converging its derived indexes from the vault and the Records store, its background workers keep their own records, and it writes its lease bookkeeping and log. Every read call appends to the call ledger, the disclosure receipt chain and the served-context record. No read tool answers from these but one: the activity section of `read_instructions` reports the call ledger's counts and times, never what a call asked or answered. So the check skips them by the product's file names (`SERVER_OWN`), and each session records how many of each kind changed. A file the product renames shows up as a change, so the check fails closed. The vault and the Records store stay compared, and the derived indexes follow from them. The list grows only with evidence: a file that a case changed and the product writes by itself.

Two stores are per-turn state that a read writes and a later read answers from: the recent-reads ring, which also holds each session's thread and the learning step's misses, and the topic-brief watermarks. Disabling them would change the surface under test, so after each case the run puts their rows back to the rows the server settled with, and the case is unknown if they still differ. The ring's cache token is one of those rows, so the server reloads it. In-process state that no file records is not covered.

The server also keeps rebuilding its derived link graph after search first answers, and the product exposes no cheap signal that the rebuild finished. So each case records the graph database's files with their sizes and modification times, and says whether they differ from the files the server settled with. The report names those cases, because they did not all see one graph, and counts sessions that recorded no signature as unknown.

### Serve the Records store under the arm's own lease coordinator

The product serves a collection store only under a writer lease, and its simplest supported route is the single-host loopback coordinator. The suite reuses the incident harness's store unit: one coordinator per arm on loopback, with its lease settings in the environment of every process that reads or serves the copy. `prepare` records the store's enrolment in the copy's state and runs the owner's `exomem collections adopt-local`, preview then apply, until the store is in sync. The coordinator stops at the end of each call, so the next restore copies its database back after a clean stop.

### Select by impact, and report the served group

A case whose decisive references the earlier captures already served shows less of what links add. The selector keeps a case when at least one decisive reference stayed unserved. It reports the other captured cases as a served group, never as an exclusion: a single-arm run plays the selected cases, and a comparative run also plays the served group and reports it beside them. A case is excluded as unknown when no capture holds it, when the capture's references differ from the case's, or when a reference was never mapped.

### Comparative runs wait for a released family

The shared governance requirement holds comparative execution until the scoring is registered as an operational family and released. The suite follows it: no family is registered, so a run of two or more arms refuses before any preparation, and a run plays one arm. This change does not register the family, because the comparison it would release is not yet defined: a later arm is undefined until a decision names it, and pairing across runs is open.

### The command lives in the outcome group as `vault`

`membench outcome vault` holds the suite's `select`, `run`, `report`, `trace` and `seed` commands. The shared `run <suite>` and `report <suite>` do not fit: their split, upstream and receipt steps assume public cases in the run root. This suite reads private cases named by a configuration file, takes a total budget per run id and has no family receipt yet. The modified requirement names the subgroup.

### Credits for agents, subscription for the judge, a cap on the run

Agent sessions run through the operator's credit launcher with a cap each, and `billing.py` declares that source so every session's reported credential source is checked against it. The report process refuses any other declaration than the subscription, because the judge runs there. `--total-budget-usd` caps a run id across its calls: no session starts when its own cap could take the committed spend past the total, and a session that reported no cost counts as its full cap. A session cut short leaves a transcript and no record, so it counts as its full cap too, and the report marks the totals that include it as partial.

### A harness fault plays again on the next call, and the attempt stays

A session that the harness failed to run is unknown and replays on the next call with the same run id. The suite does not retry within a call, so one fault never spends a second paid session without the operator seeing it. A replay moves the earlier attempt's files into `attempt-<n>`, and the report's totals include their cost.

### The judge names its family, and a verdict belongs to its key

The judge defaults to the subscription's strongest Claude model. The actor is a Claude model too, so the report names the judge as the actor's family, as the shared outcome report does. `--judge` selects another backend, and `--rejudge-sample` has the other backend re-judge a seeded sample for agreement only. An item's opaque id hashes the text the judge reads, so a key that changes gives a new item, and the report judges that answer again.

### The headline is the cases that need two or more references

Links can only change an answer that combines facts from several notes or rows. The report groups cases by decisive-reference count and leads with the group of 2 or more; the 1-reference group and the served group sit beside it. Each group gives its share of key facts stated and its contradicted facts per case.

### The seed builder is part of the suite

An arm's semantic-index seed goes stale when its vault, the chunker or the embedding model changes. `membench outcome vault seed` rebuilds it from the configured vault in a scratch root: it lays the earlier seed when given, embeds again every stale passage, tops the index up with the indexer's incremental pass and checks it as preparation will.

### Held-out case files need a decision run

The configuration lists sealed case files under `heldout`. Every command refuses to read one unless the call passes `--decision-run`. The flag only lifts that refusal; decision evidence still needs the family's receipt.
