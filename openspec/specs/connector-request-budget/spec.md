# connector-request-budget Specification

## Purpose
Define the request-scoped deadline, optional recall-stage reserves, and observable budget outcomes that keep connector work within the caller's waiting window while preserving canonical writes.

## Requirements

### Requirement: Every MCP Tool Call Carries A Request-Scoped Deadline
The system SHALL create a request-scoped deadline for every MCP tool call at the dispatch entry, defaulting to 50 seconds after entry so the response leaves the origin before the client's 60-second tool timeout and the edge's 100-second cap, and SHALL expose the remaining budget to every stage on the request. The default SHALL be overridable by the operator through `EXOMEM_MCP_REQUEST_BUDGET_SECONDS` and SHALL NOT be settable per call by the client. Calls that are not MCP tool calls (local CLI, in-process callers, tests) and reconcile-class maintenance commands SHALL carry no budget and behave as before.

#### Scenario: A connector call gets the default budget
- **WHEN** an MCP tool call enters the dispatch path with no operator override set
- **THEN** a budget with a 50-second deadline from entry is readable by every stage the call runs

#### Scenario: The operator overrides the default
- **WHEN** `EXOMEM_MCP_REQUEST_BUDGET_SECONDS` is set to a positive number
- **THEN** new MCP tool calls carry that budget
- **AND** a malformed value falls back to the default with one logged warning

#### Scenario: A client cannot loosen the budget
- **WHEN** a client passes any argument attempting to extend its budget
- **THEN** the tool schema does not accept it and the budget is unchanged

#### Scenario: Local and reconcile-class calls are exempt
- **WHEN** `find` runs from the CLI, or `reconcile` or `maintain_memory` in reconcile mode runs through MCP
- **THEN** no budget applies and no stage is skipped or truncated

### Requirement: Heavy Recall Stages Yield To The Remaining Budget
When a budget applies, the recall path SHALL check the remaining budget against a fixed reserve before starting each heavy stage (`rerank`, the `deep` context pack, `graph_enrich`) and SHALL skip a stage it cannot afford rather than exceed the deadline; the pack assembly SHALL stop adding items at the deadline. Yielding SHALL never reorder the hits that were produced: the ranking equals the unbudgeted call's ranking for the stages that ran. One exception: a budgeted projected search reranks only the ordinary search's capped candidate prefix, so a candidate outside that prefix cannot rise into the returned page, and the returned page itself can differ from an unbudgeted search's, even when every stage fits.

#### Scenario: Rerank is skipped under a tight budget
- **WHEN** `ask_memory` is called with `rerank=true` and the remaining budget is below the rerank reserve
- **THEN** the response is returned without reranking, in the same order the unreranked call produces
- **AND** the response names `rerank` as skipped

#### Scenario: The deep pack is truncated at the deadline
- **WHEN** `ask_memory` is called with `deep=true` and the deadline arrives while the pack is being assembled
- **THEN** the pack returned is a prefix of the pack the unbudgeted call assembles
- **AND** the response names `pack` as truncated

#### Scenario: A call that fits the budget is unchanged
- **WHEN** every requested stage fits inside the remaining budget
- **THEN** the response is identical to the unbudgeted response and carries no budget block, except that a projected search ranks only its capped candidate prefix

### Requirement: A Budgeted Response Names What It Skipped
When a budget applied and a stage was skipped or truncated, the recall response SHALL carry a `budget` block with `applied`, `seconds`, `remaining_ms_at_return`, `skipped` and `truncated`, in compact detail as well as full. When nothing was skipped or truncated the block SHALL be omitted. The block SHALL be advisory: the call is a success, and the agent may re-ask with a narrower option set. One exception: a search stopped inside a needed read ends with `SEARCH_DEADLINE_REACHED`.

#### Scenario: The block appears only when something was left out
- **WHEN** a budgeted call skipped `graph_enrich`
- **THEN** the compact response carries `budget.skipped == ["graph_enrich"]` and `budget.applied == true`
- **AND** an otherwise identical call that skipped nothing carries no `budget` key

#### Scenario: A search stopped inside a needed read is a refusal
- **WHEN** the deadline stops a search inside the ranking that its answer needs
- **THEN** the call ends with the refusal `SEARCH_DEADLINE_REACHED` and no response block
- **AND** the refusal's `site` names the gate and the call's budget, which the call ledger records, names the stage as truncated

### Requirement: The Budget Bounds Waits, Never Canonical Commits
The request budget SHALL bound only waiting and optional work. A canonical mutation that has begun SHALL complete and persist its terminal regardless of the deadline; the writer lease's derived acknowledgement deadline SHALL be the earlier of its entry-based value and the request deadline minus a fixed delivery reserve, so that a committed write is reported before the client stops listening, with `derived_sync` stating what is still behind.

#### Scenario: A commit under way is never interrupted
- **WHEN** the request deadline arrives while a canonical commit is executing
- **THEN** the commit completes, its terminal is persisted, and the response reports it as committed

#### Scenario: The acknowledgement deadline follows the request deadline
- **WHEN** a mutation enters the writer lease with 20 seconds of request budget remaining
- **THEN** the derived acknowledgement wait ends no later than 15 seconds later and the terminal reports `derived_sync` pending for anything not yet proven

### Requirement: Audits Consume Their Request Budget

Budgeted audits SHALL check their remaining allowance before expensive preparation and checks, and between bounded units of work. They SHALL reserve time for final release and delivery. Deadline exhaustion SHALL stop further audit work without an abandoned background scan. Existing local and reconcile exemptions SHALL remain unchanged.

#### Scenario: Corpus preparation exhausts its allowance
- **WHEN** the request allowance expires during corpus preparation
- **THEN** preparation stops at its next bounded checkpoint
- **AND** no incomplete shared corpus or cache is published
- **AND** the report marks corpus-dependent coverage incomplete

#### Scenario: A category exceeds its allowance
- **WHEN** a category exhausts the audit allowance
- **THEN** the audit discards that category's incomplete findings
- **AND** the budget names the interrupted stage and the stages that never started
- **AND** earlier completed checks remain eligible for release

#### Scenario: A local audit has no request budget
- **WHEN** the same audit runs through an existing unbudgeted local or reconcile path
- **THEN** its complete findings, counts and ordering retain their existing meaning

#### Scenario: Interruption crosses a dependency boundary
- **WHEN** an audit expires during a resolver proof or accepted store read batch
- **THEN** the dependency stops cooperatively under the same allowance
- **AND** interruption does not become a cache miss, fallback scan or empty successful check

#### Scenario: A caller expires while sharing a corpus build
- **WHEN** an audit waiter exhausts its allowance during another caller's corpus build
- **THEN** the waiter stops without cancelling the owner's build
- **AND** an expired owner's abandoned build does not pass its request-specific failure to other callers

### Requirement: Audited Result Release Preserves Fresh Authorization

A budgeted audit SHALL obtain fresh authorization for its final report and check its allowance throughout release and accepted read batches. If release cannot complete, it SHALL discard the report and return a fixed `AUDIT_BUDGET_EXHAUSTED` terminal in the existing error shape. This terminal SHALL finalize without corpus enumeration, contain no findings, paths or counts, and recommend narrower categories.

#### Scenario: Final filtering cannot finish
- **WHEN** the delivery allowance expires while the final report is being authorized
- **THEN** no part of that report is released
- **AND** the caller receives the content-free audit budget error

#### Scenario: Authorization changes during an audit
- **WHEN** a page becomes withheld after audit preparation
- **THEN** final release uses the current authorization decision
- **AND** an earlier proof never permits the withheld content to escape

#### Scenario: Other read operations use their existing filter
- **WHEN** a request performs ordinary attention or another read operation
- **THEN** this audit-specific release deadline does not change its existing behavior

#### Scenario: Error delivery has no warm artifact census
- **WHEN** audit release expires while governance is active and the artifact census is cold
- **THEN** the fixed budget terminal finishes without walking the vault or constructing that census
- **AND** a caller-supplied message cannot select this internal terminal path

### Requirement: A Search Ends Its Catalogue Reads At The Request Deadline

As the one exception to bounding only waiting and optional work, the request budget SHALL bound these reads of a search: its catalogue queries (the lexical ranking, the keyword match and the recall projection), its catalogue row fills with the waits for another request's fill, the dataset value lane between cards, and the statement vector lane. A lane that has not started at the deadline SHALL be skipped and named. Before the deadline every read SHALL answer as it does without a budget.

#### Scenario: An optional lane is skipped at the deadline

- **WHEN** the deadline has passed before an optional lane starts
- **AND** the search can still answer
- **THEN** the response leaves out that lane's candidates and names the lane as skipped

#### Scenario: A read that began before the deadline runs whole

- **WHEN** the deadline passes while the page vector lane reads, while a snapshot is opened or pinned, or during the readiness proof
- **THEN** that step finishes
- **AND** a lane that starts after the deadline is skipped

### Requirement: A Needed Read Cut By The Deadline Ends The Call With A Retry

A needed read is one whose incomplete answer already refuses a search whose catalogue is not ready: the lexical ranking, the keyword match and the recall projection. A stopped needed read SHALL end the call with the retryable refusal `SEARCH_DEADLINE_REACHED`. Its fixed text SHALL say that time ran out and advise narrowing the search or retrying, with a retry wait that does not invite an immediate repeat. Its `site` SHALL name the gate, and the call's budget SHALL name the stage as truncated.

#### Scenario: A needed read stops at the deadline

- **WHEN** the deadline arrives while a search reads the ranking that its answer needs
- **THEN** the call ends with the refusal `SEARCH_DEADLINE_REACHED`, which tells the caller to narrow the search or retry after the wait
- **AND** the call's budget names the stopped stage, and no other stage, as truncated

#### Scenario: A governed vault returns the refusal whole

- **WHEN** governance is active and a needed read stops at the deadline
- **THEN** the caller receives the refusal with its code and its advice
- **AND** the refusal's text is fixed, so the reply filter does not scan it against a census of the vault's files

### Requirement: An Optional Lane Cut By The Deadline Is Named

Every lane that is not a needed read is optional. When the deadline stops an optional lane that has started, the search SHALL leave out that lane's candidates and keep the other lanes' results. The response SHALL say that it is partial, and the call's budget SHALL name the lane as truncated.

#### Scenario: An optional lane that started is cut at the deadline

- **WHEN** the deadline arrives while an optional lane reads, such as the dataset value lane between cards or the widening outside the knowledge base, for a managed and an unmanaged reader alike
- **THEN** the response keeps the results of the other lanes and says that it is partial
- **AND** the call's budget names the cut lane as truncated

#### Scenario: A cut search tells the agent that time ran out

- **WHEN** an optional lane was cut at the deadline
- **AND** the search also reports a fallback to another method as a failure, or that a component is still warming
- **THEN** the response's notice says that part of the search was skipped to stay within its time limit
- **AND** it does not say that a search method failed
- **AND** a notice that saved pages cannot be read, or that recent saves may be missing, still comes before it

### Requirement: A Cut Search Result Is Never Cached

A search result whose budget names a skipped or truncated stage SHALL NOT be stored in the result cache. A later search with time for every stage SHALL run every stage.

#### Scenario: A later search does not receive the cut result

- **WHEN** a search returns a result whose budget names a skipped or truncated stage
- **AND** the same search runs again with time for every stage
- **THEN** the second search runs every stage and returns the full result
- **AND** its response carries no `budget` block

### Requirement: A budgeted search admits a rerank it can pay for

Ordinary and projected searches SHALL admit a budgeted rerank only when the remaining time covers the rerank and delivery reserves.
A budgeted search SHALL NOT load the reranker inside the request.

#### Scenario: The reranker is not resident

- **WHEN** a budgeted search would rerank and the reranker is not loaded
- **THEN** the search starts one background load, keeps the fused order, reports the rerank as deferred for model loading and does not cache the result

#### Scenario: The background load failed

- **WHEN** the last background load failed less than 60 seconds ago
- **THEN** a budgeted search marks the response degraded for rerank, names the failure's reason in a timing-enabled response and starts no new load

### Requirement: A budgeted search bounds the wait for reranking

A budgeted search SHALL bound its scoring wait by the remaining time less the delivery reserve, and apply only complete, timely results.
It SHALL stop scoring for a caller that stopped waiting. A budgeted projected search SHALL score the ordinary search's capped prefix.

#### Scenario: Scoring outlasts the wait

- **WHEN** an admitted scorer has not returned complete scores before the wait ends, in either search path
- **THEN** the search keeps the fused order and reports rerank as truncated
- **AND** scoring stops within one batch, and no later score changes the result or enters the result cache

#### Scenario: The scoring slot is busy

- **WHEN** a budgeted search cannot obtain the scoring slot within its remaining time less the reserves
- **THEN** the search keeps the fused order, marks the response degraded for rerank and does not cache the result
- **AND** neither the budget nor the warming state reports the rerank
- **AND** a timing-enabled response names the reason as busy, with the seconds the slot has been held

#### Scenario: A rerank finishes on time

- **WHEN** the scorer returns valid scores before the wait ends
- **THEN** the scored candidates take the order an unbudgeted rerank gives them

### Requirement: A rerank that was due but did not run marks the response degraded

A search, ordinary or projected, SHALL mark its response degraded for rerank when a due rerank did not run because the scorer was busy, failed or could not load. It SHALL NOT cache that result.

#### Scenario: The scorer fails in a projected search

- **WHEN** the projected reranker raises an error that is not a budget outcome
- **THEN** the response is marked degraded for rerank, not warming

### Requirement: Budget reports name the stage that stopped

A deadline stop at a catalogue gate SHALL note the lane whose gate stopped as the truncated stage. The refusal's shape SHALL stay unchanged.
A bootstrap due list lost to an error other than a budget stop SHALL be reported as unavailable, distinct from an empty due list.

#### Scenario: A lane's gate reaches the deadline

- **WHEN** a budgeted search stops at a catalogue gate whose call site reports `search` today, because its deadline passed
- **THEN** the budget's truncated stages name that gate's lane, not search

#### Scenario: The due list fails

- **WHEN** reading the due list raises an error that is not a budget stop, before or after the deadline
- **THEN** the bootstrap answer reports the due list as unavailable

### Requirement: A writer under a request budget waits only briefly on the resolver cache lock

A writer under a request budget SHALL wait at most 100 ms for the shared resolver lock to peek the cache. When the lock stays held, it SHALL take its next route.
A writer without a request budget SHALL wait for the lock and then read the cache, so it does not build a second whole-vault resolver while another build holds the lock.

#### Scenario: A whole-vault build holds the resolver lock

- **WHEN** a budgeted write needs a resolver snapshot while another thread holds the resolver lock
- **THEN** the write resolves through the store or corpus route after at most 100 ms, and its span records that the lock was busy

### Requirement: A recall cut by the budget keeps the context it already checked

When the call deadline stops the final egress guard's recheck of task context, recall SHALL serve the items whose check already passed, checking selected methods before leads in rank order, and SHALL withhold only the rest with a budget reason. A deadline SHALL NOT set a method reset on any path. A version change, missing record or failed admission SHALL still withhold the whole block.

#### Scenario: The deadline arrives during the guard

- **WHEN** the guard has checked the selected method and two of four leads when the call deadline arrives
- **THEN** the reply serves the method and those two leads, reports the rest as cut by the budget, and does not reset held methods

#### Scenario: A source changed under the guard

- **WHEN** the guard finds a lead's source version changed
- **THEN** the whole task-context block is withheld as before

### Requirement: A cut recall names its follow-up call

When the request budget cut task context, positions or topic profiles, `next_action` SHALL be `task_refresh` unless a warming index or a method reset outranks it, or the recall found no lead and kept nothing earlier: then it SHALL point at `search_memory`. A `task_refresh` SHALL name the cut blocks and up to three resolved subjects and give a `trigger: task_refresh` call focused on them. A cut refresh SHALL point at `search_memory`, and a character-allowance cut SHALL NOT give `task_refresh`.

#### Scenario: Task context was cut

- **WHEN** the budget skipped task context on a turn that resolved one person
- **THEN** `next_action.state` is `task_refresh`, it names task context and that person, and its arguments repeat the turn with that person as the focus

#### Scenario: A refresh is cut again

- **WHEN** a `trigger: task_refresh` call is itself cut by the budget
- **THEN** `next_action` points at `search_memory`, not at another refresh

#### Scenario: A reset outranks the refresh

- **WHEN** the budget cut task context and a held method changed
- **THEN** `next_action.state` is `method_reset`

### Requirement: Positions follow task context

On a turn with words or a focus, recall SHALL build positions directly after task context and before topic profiles and the turn's part of the skills catalogue. On an empty turn without a focus no task page is reached, and the profiles SHALL come first.

#### Scenario: Profiles run out of time

- **WHEN** topic profiles exhaust the request budget
- **THEN** positions were already built and are served

### Requirement: The Statement Vector Lane Ends At The Request Deadline

The statement vector lane SHALL ask for the deadline while it waits for its matrix, between its release decisions, after scoring and while it reads the metadata of its hits or the members that serve only this lane. A cell that keeps no matrix SHALL ask between the blocks of its scan. At the deadline the lane SHALL give no candidates, those of decided pages included. The budget SHALL name `vector` as truncated, and no other check SHALL replace that reason or report the lane as failed.

#### Scenario: The deadline passes inside a hybrid search

- **WHEN** the deadline passes in the statement vector lane of a hybrid search at statement level whose word matches are ready
- **THEN** the word matches answer, each under its own release decision, for a managed and an unmanaged reader alike
- **AND** the search starts no wider rerun
- **AND** a mixed search ends with `SEARCH_DEADLINE_REACHED` when its page half still needs a needed read

#### Scenario: The deadline passes inside a search by vectors alone

- **WHEN** the deadline passes in the statement vector lane of a search in vector mode
- **THEN** for an unmanaged reader the word matches that the search already ranked answer in its place, read from no more parent pages than the reply can show
- **AND** a managed reader with word matches to read gets `SEARCH_DEADLINE_REACHED`

#### Scenario: A page that the caller may not read

- **WHEN** the deadline passes before the release of a page was decided
- **THEN** no statement of that page reaches the reply through this lane

#### Scenario: A load outlives the search that asked for it

- **WHEN** a search stops waiting for a matrix load at its deadline, in a cell that keeps its matrix
- **THEN** the load goes on, once for all searches that want it, and catches up with the changes that it can before it ends
- **AND** a later search uses it without a new full load, unless more has changed since than a catch-up covers

### Requirement: The Fallback After A Cut Metadata Read Is Bounded

When the deadline ends the read of statement metadata for a reader that then answers from the pages themselves, the search SHALL read, in the order of its ranking, no more parent pages than the caller's result limit, and never for the vector lane's own hits. This holds for a mixed search too, by the limit of the caller. A refusal for another reason SHALL keep its present fallback.

#### Scenario: A category with many statements

- **WHEN** a search by category, or a mixed search, selects more statements than the caller's limit and the deadline ends the read of their metadata
- **THEN** the search reads at most that many pages
- **AND** a search by category answers from them
- **AND** a mixed search answers from them, or ends with `SEARCH_DEADLINE_REACHED` when its page half still needs a needed read
- **AND** `budget` names the stage that was cut

### Requirement: An MCP recall answers at its deadline

An MCP recall SHALL answer at most five seconds after its deadline, also when a stage never looks at the clock. The late reply SHALL be an abstained recall that says that memory was not checked in time, returns the caller's continuity token and, when the turn has words, names a next step other than the same recall. It SHALL NOT suggest that memory holds nothing, or that a part of it was checked. Other recalls and tools SHALL answer as without this rule.

#### Scenario: A stage waits for a lock that stays held

- **WHEN** a stage of a recall waits for a lock past the deadline
- **THEN** the caller receives a recall reply that says that memory was not checked in time
- **AND** its next step is a search and not the same recall

#### Scenario: The stages stop by themselves

- **WHEN** the deadline cuts optional stages and the recall ends within the grace after it
- **THEN** the caller receives that recall, with what it found and what it skipped

#### Scenario: A save runs past the deadline

- **WHEN** a tool that writes is still committing at the deadline
- **THEN** its caller waits for the outcome as before

### Requirement: A recall that its caller left gives out nothing that is given once

An MCP recall SHALL give out once-only notices and record its packet as served only after its release is proved and its disclosure receipt is written. When its caller was answered before that, the remaining work SHALL stop and do neither. When it has begun to, the caller SHALL receive that recall if it ends within the five seconds. A failure of the remaining work SHALL reach no other request.

#### Scenario: A notice was due

- **WHEN** an upkeep notice is due and the recall that would carry it is answered late
- **THEN** the next recall carries the notice

#### Scenario: The reply has no room for a notice

- **WHEN** a recall ends in time and its reply leaves a notice out for want of room
- **THEN** the notice is still owed

#### Scenario: The remaining work fails

- **WHEN** the work goes on after the answer and raises an error
- **THEN** the error is logged once and other requests go on

### Requirement: An overrun recall leaves a local record of its threads

In a managed service, a recall on any door that still runs five seconds after its deadline SHALL leave a dump of the process's threads in the local log directory, and one more when it runs ten seconds longer. The dumps SHALL hold no argument, stored text or vault path, and SHALL be bounded in number and in how often they are written. A failure to write one SHALL NOT change the recall.

#### Scenario: A recall is stuck

- **WHEN** a recall waits inside one function long after its deadline
- **THEN** the dump names that function for the recall's thread

#### Scenario: Many recalls are late together

- **WHEN** ten recalls overrun within one minute
- **THEN** one pair of dumps is written
