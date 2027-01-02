<!-- authority:non-specification -->

# Observability

Structured logs, metrics, and correlation across Evermatter's MCP, REST, hosted,
and CLI surfaces. Everything here is stdlib-only, default-on, and soft-fails
independently — a bug in logging or metrics can never break a tool call, an
HTTP request, or a mutation.

## Files

All under the resolved log directory (`logging_config.resolve_log_dir()`):
`$EVERMATTER_LOG_DIR` when set (the Docker image sets it to `/data/logs`), else
`<checkout>/logs` when running from a genuine source checkout, else a
per-platform location for a packaged (wheel) install with no override:
`%ProgramData%\evermatter\logs` on Windows (`%ProgramData%\exomem\logs` on an
install that has not moved; machine-wide, since the service commonly runs as
`LocalSystem` while the `evermatter` CLI runs as the logged-in user),
`~/Library/Logs/Exomem` on macOS (`~/Library/Logs/Evermatter` when only that
folder exists), `$XDG_STATE_HOME/evermatter/logs`
(falling back to `~/.local/state/evermatter/logs`) on Linux, or the same path under
`exomem` on a machine set up before the rename, until `evermatter move-state` renames
it (the move runs on Linux, macOS and Windows and re-pins every service that uses
the state). `evermatter doctor`
reports the resolved path under the `observability` check's `log_dir` detail
(`--json`), so a misresolved directory is never silent. Every file below
resolves through this SAME function — none of them may compute their own
directory independently.

| File                     | Contents                                                     |
| ------------------------ | -------------------------------------------------------------- |
| `exomem.log`             | Server-process structured JSONL log (one line per record).     |
| `exomem-cli.log`         | One-shot CLI invocations (`doctor`, `status`, product ops, …).  |
| `exomem-media.log`       | The media worker child process.                                |
| `queries.jsonl`          | One record per `find()`/`search_memory` call.                      |
| `writes.jsonl`           | One record per note/add/replace write.                          |
| `reads.jsonl`            | One record per `get()` read.                                     |
| `mutations.jsonl`        | One record per mutation attempt or refusal a caller saw (the mutation journal). |
| `ledger.jsonl`           | One record per **MCP tool call** and per recall over REST — the call ledger (below). |
| `ledger-archive/`        | The call ledger's rotated segments, content-addressed.           |
| `ledger.gap`             | Empty; its mtime marks the latest call whose row failed to append. |
| `latency-judge.json`     | The latency judge's counters and the last ledger sequence it read. |
| `latency-judge-closed.json` | The items that the owner closed by name; the judge reads it each minute. |
| `archive/exomem-*.log`   | Prior sessions' `exomem.log`, archived (not deleted) on restart.  |

Each JSONL file rotates at a size cap (`EVERMATTER_JSONL_MAX_MB`, default 64MB),
keeping exactly one prior generation (`<file>.1`). `usage.py` and `evermatter
trace`/`evermatter logs` read both the live file and that generation. `ledger.jsonl`
rotates differently — see below.
`exomem.log`/`exomem-cli.log`/`exomem-media.log` use Python's standard
`RotatingFileHandler` (`EVERMATTER_LOG_MAX_MB` default 5MB, `EVERMATTER_LOG_BACKUPS`
default 5).

Windows cannot share a single `RotatingFileHandler` across processes, which is
why the server, CLI, and media worker each get their own file instead of one
shared `exomem.log`.

`queries.jsonl`, `writes.jsonl` and `reads.jsonl` hold the words of each search and
the paths of the pages that were found, saved or read, and never the text of a page.
They stay in the log directory on this machine. Every personal install keeps them,
also one without embeddings (`EVERMATTER_DISABLE_EMBEDDINGS`).
`EVERMATTER_DISABLE_QUERY_LOG=1` turns all three off, together with
`activations.jsonl`. A hosted cell or a cloud cell never writes them.

## Derived graph recovery

Graph status is typed: `current`, `recovery_required`, or `unavailable`.
Relation-queue reads project that state as `available`, `warming`, `pending`, or
`unavailable`, rather than serving an old graph as current. A registry-only
change may complete by rebinding the existing sidecar when its source proof
remains valid; if that proof is absent, the same durable recovery path uses a
rebuild. The public write terminal reports successful convergence as
`graph_sync="completed"`; graph status reports whether the derived graph is
current.

Readiness and coordination status add a fourth state, `unproven`: the sidecar
passed every cheap check, but it was inherited from an earlier process and
nothing has yet run the source-bytes proof for its current identity. Status
probes never run that proof themselves. The first reader that needs it -- the
graph drain or a graph recall -- runs it once and remembers the verdict; only
one proof runs at a time. A recall that arrives while another reader's proof is
running serves without the graph lane for that request and reports `graph` as
degraded.

Use `maintain_memory(mode="reconcile", rebuild_graph=true)` for an unavailable
derived graph lineage. This recovery concerns rebuildable sidecar state only;
it neither changes Markdown nor selects, promotes, deprecates, or authors a
relation.

### Which repair a write chose, and why

A committed write that leaves graph work behind reports it as `graph_sync`
`pending` with a code: `GRAPH_SYNC_REPAIR_QUEUED` when the affected pages are on
the durable queue and a drain will converge them, or `GRAPH_SYNC_REBUILD_IN_PROGRESS`
when a whole-vault pass is running. `GRAPH_SYNC_UNAVAILABLE` means that the graph
has withdrawn availability even though its acknowledgement covers the write.
These outcomes leave the canonical write successful. Pending graph work alone
requires neither rereading the written note nor running maintenance.

Behind that terminal the dispatch chose one of six repairs, and the log says
which:

- `graph dispatch routed an unreadable predecessor to incremental repair` — the
  sidecar could not be read at that instant but proved nothing against itself.
  The write takes the incremental path, and the affected pages go to the durable
  queue if it cannot finish; the dispatch outcome is
  `graph_repair_unreadable_predecessor`. No whole-vault pass runs.
- `graph incremental refresh fell back reason=resolver_snapshot_unavailable` —
  this process holds no resident recall resolver for the checkpoint, which is a
  cold cache rather than evidence about the graph. The recall delta was already
  proven complete, so the pass queues it and a later drain re-runs the same
  repair with a resolver resident; the dispatch outcome is
  `graph_repair_cold_resolver`. No whole-vault pass runs. A run of these means
  start-up never primed the resolver — check for the `graph snapshot adoption`
  line in the warm-up.
- `graph incremental refresh deferred reason=external_event_covers_these_paths` —
  an unattributed edit covers the very paths this write touched, so the write
  cannot trust its own view of them. It defers, queues exactly those paths as
  durable graph repair, and the dispatch outcome is
  `graph_repair_external_pending`. No whole-vault pass runs, and the drain
  converges the paths whether or not the watcher's own repair lands first. The
  same line with `unscoped=True` is the watcher's fail-closed default, which
  names no affected set at all; that one still rebuilds, and the rebuild line
  below says so.
- `graph dispatch routed a receipt-covered lineage gap to incremental repair` —
  the sidecar's acknowledgement is behind this write's checkpoint, and every
  generation it skipped is already on the durable repair queue (the preceding
  `graph lineage gap is covered by durable receipts` line says how many). The
  gap is real; the claim that nothing is converging it is not. The write takes
  the incremental path and queues its own paths; the dispatch outcome is
  `graph_repair_covered_gap`, and the acknowledgement is never advanced on a
  promise. No whole-vault pass runs.
- `graph dispatch routed a covering acknowledgement to incremental repair` — the
  sidecar already acknowledges this exact checkpoint, and only its availability
  marker is withdrawn. The watcher's echo of a write that a drain already
  repaired is the usual source. A background caller, such as the watcher, queues
  the paths and reports `graph_repair_queued`. No whole-vault pass runs.
- `graph dispatch left an unproven predecessor to the standing full marker reason=…`
  — the sidecar's acknowledgement is not this checkpoint's predecessor, but a full
  marker already owes the whole-vault pass. A request or a background caller queues
  its paths, advances the marker over its generation and reports
  `graph_repair_queued`. The drain pays the marker once. The first writes after a
  worker replacement usually take this route.
- `graph dispatch registered a whole-vault rebuild reason=…` — a proven verdict:
  `graph_sync_predecessor_mismatch` or `…_absent` (the sidecar's acknowledgement
  is genuinely not this checkpoint's predecessor) or `graph_sync_snapshot_unusable`
  (no sidecar, a schema or relation-registry drift, a corrupt checkpoint). The
  reason `graph_sync_acknowledgement_covers` is a standalone caller in the state
  above: it must see a converged graph, so it still rebuilds.

A run of whole-vault rebuilds with an *unreadable* reason is the defect
`seamless-managed-worker-handoff` removed; a run of them with a mismatch or
unusable reason is a real lineage problem and belongs in reconcile.

Filesystem events the process cannot attribute to itself are recorded per path.
Any unrepaired external path still fences every read that requires a current
projection — relation-filtered recall reports `warming` rather than serving stale
edges — while a governed write on an unaffected path takes the incremental path
as usual. `freshness.snapshot()["external_pending_paths"]` names what is still
unrepaired.

When an incremental pass reports `stored_resolver_entries_unreadable`, the
preceding `graph stored resolver proof declined` record identifies its proof
branch. The reason distinguishes retained deletions, a caller create outside
the delta, a changed path outside the knowledge base, a missing row without
create proof, and an existing row with create proof. The record contains only
numeric counts; it emits no paths, titles or source text. These are provenance
failures, not evidence of a SQLite read error. A later sidecar snapshot cannot
identify which branch a historical attempt took.

## Event schema

A structured log record (`src/evermatter/log_events.py`) carries:

- `event` — a machine-readable name from a fixed catalog (`tool_start`,
  `tool_success`, `tool_failure`, `rest_failure`, `hosted_call`,
  `http_request`, …).
- `fields` — always content-free: tool names, codes, durations, scope kinds,
  request ids.
- `content` — present only for events the catalog explicitly allows to carry
  it (e.g. `tool_failure.content.message`, truncated to 300 characters).

In a hosted cell, a structured record for a cataloged event has its `content`
dropped and keeps the content-free `event`/`fields` skeleton; any other
(non-`log_event()`) record keeps today's full-blanking, fail-closed behavior.
`exc_info` is always stripped hosted, structured or not.

## Correlation

Every HTTP request gets one `x-exomem-request-id` (extracted from the inbound
header if UUIDv4-shaped, else minted), injected as both a request header (so
downstream MCP tool code resolves the same id) and a response header. The
access log (`event=http_request`), the tool trace
(`tool_start`/`tool_success`/`tool_failure`), `queries.jsonl`/`writes.jsonl`/
`reads.jsonl` (additive `request_id` field), and `mutations.jsonl` all carry
it, so one request id joins every source that touched that request.

The access event keeps `duration_ms` as the inner ASGI application await.
It excludes earlier authentication and body handling, plus its own logging and metrics.
Two additive fields describe the worker boundary:

- `worker_pre_access_ms` measures worker middleware entry through the existing access timer start.
- `worker_to_final_body_ms` measures that entry through completion of the final body send await.
  A successful final send remains known if later cleanup fails.

The entry stamp precedes FastMCP authentication and carrier handling.
The server error middleware and configured body limit can remain outside that stamp.
Missing entry wiring or an unfinished final send produces `null`, never zero.
Absent fields in older records also mean unknown.
Early refusals before access still produce no access event.

These intervals overlap; do not add them.
Final body timing excludes trailers, later cleanup, managed forwarding and client receipt.
A streaming response measures stream lifetime when its final send completes.
Compare finite MCP calls separately from streaming responses.

## The call ledger (`ledger.jsonl`)

One durable, structured row per **MCP tool call** — read or write, success or
refusal or error. It is the only source that covers every call: `queries.jsonl`,
`writes.jsonl`, `reads.jsonl`, and `mutations.jsonl` each cover one family, so a
tool that is none of those leaves no structured trace anywhere else. And it is
the only one that records **which client called**.

Read it with `evermatter logs --file ledger`, join it with `evermatter trace`, and check
it with `evermatter logs verify`.

### What a row carries

`schema_version`, `sequence`, `prev_hash`, `row_hash`, `ts_utc`, `request_id`,
`session_id`, `client_name`, `client_version`, `transport`,
`caller_principal_hash`, `principal_kind`, `tool`, `arg_names`, `args`,
`target_paths`, `outcome`, `error_code`, `duration_ms`, `total_ms`,
`request_bytes`, `truncated`, `access`, `item_count`, `implementation`,
`release`, and, when the request says, `protocol_version`,
`client_extensions` and `hook_fetch`.

- **`implementation` / `release`** say what served the call: `python`, `core`, or
  `fallback` when the core refused and Python served, and the running release.
  A row also carries `startup` within ten minutes of the process's start, `deep`
  for a deep search, and `probe` for the service's own probe client.
- **A recall over REST** (`transport` is `rest`) leaves a row too, once its key passed.
  It has no handshake, so it carries no session, no client version, no caller hash and no
  protocol. An argument that the command does not have is left out, name and text. No
  other REST call has a row.
- **`hook_fetch`** marks a recall that the owner's retrieve hook made. The header of any
  other caller is ignored. `for` is `start` (the start of a chat), `prompt`, `switch`
  (the agent entered another repository), `level` (only the saved involvement level) or
  `unknown` (a hook of an older release). `id` is random. `told` says how earlier
  fetches of that hook ended, because only the hook knows it. `outcome` is `arrived`,
  `gave_up`, `failed`, `no_context` (an answer in time that brought none) or `paused` (the
  hook asked nothing). `ms` is the time that the hook waited, and `ago_s` the seconds since
  then. The row never holds text of the turn.

- **Latency, on every call — read, write, success, refusal.** `duration_ms` is
  the tool leaf, the number the prose trace and `evermatter_tool_duration_ms` have
  always reported. `total_ms` is server-wrapper wall time, including the content
  guard and argument normalization, which run *before* the leaf clock starts.
  It excludes connector transit and model planning; those require a client
  trace. When the two diverge, the gap identifies wrapper overhead outside the
  leaf, not necessarily admission alone. `request_bytes` is the total
  serialized argument size, so a slow call is interpretable rather than merely
  slow.

  For a multi-call workflow, `scripts/durable_closure_ledger.py` reports both
  summed execution and interval-union occupancy. Time between calls remains
  unattributed without a client trace. See the
  [durable-closure investigation](benchmarks/durable-closure-investigation-2026-09.md).

- **`outcome`** is `ok`, `abstained`, `refused`, or `error`. `refused` is a governance
  refusal — the tool wrapper returns an error *envelope* rather than raising, so
  control flow alone cannot distinguish it from success; the ledger reads the
  wrapper's per-call breadcrumb to tell them apart. `error` is an uncaught
  exception. `error_code` is the refusal's `OpError.code`, or the exception
  class. A completed activation records `abstained` only when the final served
  packet has strict `abstained: true`. Its error code is null. Refusals and
  exceptions take precedence. A non-abstained budget-limited packet remains
  `ok`; this outcome does not certify usefulness, completeness or relevance.
- **`activation_result`** is an optional schema-1 observation for activation.
  It carries strict booleans `abstained` and `budget_limited`, plus a bounded
  `reason`: `ambiguous`, `unresolved`, `index_warming`, `unavailable`, `disabled`,
  `withheld`, or null. Unknown reasons become null; invalid booleans omit the
  block. Strict abstention still determines the outcome when metadata is invalid.
  The wrapper observes the final postfiltered packet and retains no material.
  An absent block means unknown server activation semantics. Historical rows
  and hashes stay unchanged. Timing joins can match historical activation `ok`
  with null error to client `ok` or `abstained` with null error. Readers keep
  those client facts separate from the raw server outcome and unknown semantics.
  Current disagreements and failure mismatches still invalidate the join.
- **`client_name` / `client_version` / `transport` / `session_id`** come from
  the MCP initialize handshake and are recorded **in the clear**: they identify
  software, the same class of value as a `User-Agent`. This is what makes one
  client's calls separable when several are connected to one vault at once. On
  stdio, `session_id` is one value for the life of the server process, so every
  call of one connection shares it and two connections never do. It
  is client-declared, so treat it as a diagnostic hint, not an authorization
  input. `caller_principal_hash` is the separate, hashed, authenticated
  identity. A stateless request carries no handshake; there the name comes
  from `User-Agent`. On a cloud cell, the gateway's `x-exomem-oauth-client`
  header comes first, because the gateway forwards no `User-Agent`.
- **`protocol_version` / `client_capabilities` / `client_extensions`** say which
  MCP revision the call used, which capabilities the client set and which
  extensions it declared. The SDK reads them from the initialize handshake, or
  on 2026-07-28 from each request's own envelope. `client_capabilities` names
  the set top-level capabilities (`roots`, `sampling`, `tasks` and so on) and
  `elicitation.<mode>` for each declared mode (`elicitation: {}` counts as
  `elicitation.form`). `client_extensions` is the sorted extension ids, official
  ones first, at most 16 of 64 characters each; a longer list records the dropped
  count in `client_extensions_truncated`. `[]` is a client that declares nothing.
  The fields are absent when the request does not say (a stateless call on an
  older revision keeps no handshake, and a server-side call has no client) and
  on rows written before the census. Extension ids are client-chosen text, and
  rows cannot be scrubbed once chained, so content-private logging keeps only the
  ids that the installed MCP packages name and records the number of the rest as
  `client_extensions_other`. It also keeps `protocol_version` only when it has
  the shape of a date. Capability names are fields of the SDK's own model, so it
  keeps them. `evermatter doctor` reads the last 24 hours of these rows, from the
  live ledger and its archive, and prints one line that names each client and
  revision with its capabilities and extensions, counted per tool call. It says
  "partial" and from when it counts when the history is shorter than a day, the
  read hit its row bound, or a failed append left a call without a row. After a
  failed append it counts only the calls later than that failure.
- **`principal_kind`** says which kind of caller that is: `owner` (stdio, the
  CLI or the REST key), `owner-oauth` (a remote sign-in the host bound as the
  owner with `EVERMATTER_OWNER_OAUTH_SUBJECT`), `principal`, or `unresolved`. An
  `owner-oauth` row keeps the remote identity's `caller_principal_hash`, so an
  owner action taken from a remote connector stays traceable to that door.
- **`args`** is `{name: {len, sha256}}` and **never a value**. Note bodies,
  query text, and credentials are reduced to a length and a hash by
  construction, not by a downstream filter — `privacy_log`'s process-wide
  redactor is gated on `EVERMATTER_HOSTED_CELL` and is off for local installs.
  Identical arguments hash identically on purpose: that is what answers "is this
  client retrying the same call?".
- **`target_paths`** records the page a call addresses, verbatim. A path is
  structure, not content, and it is the first thing a forensic pass needs.
- **`access`** and **`item_count`** arrive with schema version 2. `access` is
  `read` or `write`, as the dispatcher classified the call, or null when no
  classification reached the row. `item_count` counts what a successful call
  touched: the distinct items a read released, or the distinct pages a write
  committed. The dispatcher reports the pages a commit names, so a write whose
  destination the server chose still counts. Only when a commit reports no page
  does a write count the distinct targets its arguments name; the two are never
  added, because an argument can name a committed page by its reference. It is null
  for any other outcome and for a write that names no page. Null means
  unknown, never zero. Both fields carry no content, so a cloud cell keeps
  them. A version 1 row lacks both; readers treat them as unknown, and
  `evermatter logs verify` accepts a chain that runs from version 1 into version 2.
- **`refusal_holder`** is on a call that the store queue, its intake wait or the
  vault boundary turned away busy (`COLLECTION_STORE_BUSY` from those waits, and
  `MUTATION_BUSY`), and on the matching `mutations.jsonl` row: what held the
  store at that moment, as fixed labels and numbers. Other busy refusals carry
  no such field yet: a create refused while reads still borrow the store, and a
  read refused while that create waits. `source` is `store_thread` or `mutation_lock`.
  A `store_thread` holder carries `wait`, the wait that ended. After `queue` or
  `intake` the request was never taken, so the store thread's current turn is
  the cause and the holder names it: `holder_kind` is its kind of turn,
  `operation` its call site and `command` the command whose save sent the turn.
  `holder_kind` `untracked` is the thread busy outside any tracked turn, and
  null is the thread idle, which it marks explicitly while it waits for work.
  After `record_pool` (the acquisition pool was full) or `own_deadline` (a read
  passed its own deadline) the thread's turn is not the cause, so no turn is
  named. `queued_requests` is how many requests waited behind it.
  A `mutation_lock` holder is the vault boundary's current holder, with its
  `holder_kind` and `operation`; `cause` names a refusal that the lock did not
  cause, such as `request_budget`, so it never reads as an idle lock. `held_ms`
  is how long the holder had held it, and null when its age was never measured
  (another process's hold). The field holds no stack frame, path, page title or
  argument text. A person sees none of this in the reply's first sentence: an
  agent sees the same facts in a busy reply's `diagnostics`, and the operator
  reads them in the call ledger and `mutations.jsonl`. Rows that no busy
  refusal turned away have no such field.

### Where a write's time went (`spans`)

A row carries `spans`: named phases of that one call, slowest first, each with
a `count` and a total `ms`. They exist because two boundary clocks can prove a
call was slow and locate nothing between them — a live `edit_note` once
recorded `total_ms=24,394` with `boundary_hold_ms=3,348` and no account of the
other 21 seconds.

The names are stable and are the vocabulary a latency diagnosis uses:

| Span | What it covers |
| --- | --- |
| `corpus_context.build` | Semantic corpus context for the write. |
| `derived.canonical_commit` | Staging through canonical bytes landing on disk. |
| `derived.canonical_to_committed` | Canonical bytes landing through the mutation row reaching `canonically_committed` — the derived fan-out and terminal bookkeeping that used to be unattributed. |
| `derived.fanout`, `derived.terminal_persist` | The two halves of that umbrella: the derived work itself, then the hooks and the row write that follow it. They partition it, so a large `canonical_to_committed` says immediately which half to read. A near-zero `derived.fanout` means the write took the fast-ack route and its derived work is reported under `derived.acknowledgement` instead. |
| `commit_tail.mutation_committed`, `commit_tail.workspace_cleanup`, `commit_tail.census`, `commit_tail.self_write`, `commit_tail.batch_complete` | The steps of the commit tail inside `derived.fanout`: marking the mutation committed, removing the batch workspaces, noting the installed files in the artifact census, registering and closing the self-write, and completing the derived batch. The first three run on every route; the last two run only on the fast-ack route, where nothing fans out. |
| `derived.deferred_index_store` | The durable-defer arm of the semantic/embedding dispatch, which had no span: a write that took the cheap path used to look, in a row, like a write that did nothing. |
| `index.path_partition`, `index.semantic_states`, `index.policy_revalidate`, `index.corpus_publish`, `index.semantic_purge`, `index.path_custody` | The steps of `index.upsert_after_write` that run outside any component: the policy partition, parent-state resolution, the two policy re-proofs, the corpus publication, the raw-Record purge, and the read-side path custody. They existed unnamed, and `index.upsert_after_write` reported their cost with nothing to attribute it to. |
| `index.self_write_registration`, `index.graph_epoch_handoff` | The fan-out driver's own two steps, between the canonical mark and `index.upsert_after_write`. |
| `advisory.best_cosine` | The advisory's cosine sweep. On the encoding surface `texts`/`chars` say what was encoded. A note write's post-commit sweep adds `reused`: how many draft chunks took the vector its own commit had just published instead of being encoded again, so `texts=0 reused=N` is a sweep that encoded nothing. On every span `reused` counts only chunks whose vector came from the page's own published rows. `recalled`, disjoint from `reused`, counts draft chunks that took a vector a sweep had encoded moments before for text no row holds: an edit's sweep of the page's previous paragraphs. A sweep that recalled everything it did not reuse reads `texts=0` with `reused` plus `recalled` equal to its chunk count. `texts=0` with a `vectors` count and no `chars` is a surface that reuses published vectors and encodes nothing: the deferred write advisory, and the recall pack's proximity pass, which adds `pages` for how many packed pages had exact stored rows. |
| `advisory.overlap_groups` | Grouping and emitting that sweep's candidates — a ref batch and a review-state read per candidate. |
| `preflight.contract_eval`, `preflight.corpus_context`, `preflight.page_states`, `preflight.read_guarded`, `preflight.registries`, `preflight.relation_review`, `preflight.validity_token` | The write's preflight stages, from the per-stage collector (`MutationTimings`). |
| `preflight.entry_identity`, `preflight.resolver_freshness`, `preflight.unit_facts`, `preflight.unit_references`, `preflight.contracts`, `preflight.lifecycle_admission`, `preflight.lifecycle_prepared`, `preflight.relation_barrier`, `preflight.activation` | The rest of an existing page's preflight, from the same collector: the commit generation and store identity read at entry, the resolver freshness read before the corpus context, the stored unit facts and unit-reference checks (both inside `preflight.page_states`), the contract resolution, the lifecycle admission and prepared-decision reads, the relation barrier and the activation boundary. A stage that the write did not take is absent. |
| `commit.boundary_acquire`, `commit.creation_lock`, `commit.embedding_prewarm`, `commit.locked_commit`, `commit.manifest`, `commit.resolver_prime`, `commit.revalidate`, `commit.stamp_check` | Its commit stages, from the same collector. These are emitted into every row regardless of `EVERMATTER_WRITE_TIMINGS`; that flag governs only whether the *caller* is handed a timing envelope on its response. |
| `page_names.resolver` | The route for a title or short ID lookup. `resident` uses the resident store corpus. `borrowed` uses a current shared resolver. `awaited` joins the store corpus warm or the file resolver build for a bounded wait. `shared` can build the resolver for a call without a request budget. `warming` means the resolver was unavailable after the wait. `deadline` means starting the wait would spend the time reserved to send the answer. Both refusals use `RETRIEVAL_INDEX_WARMING` with site `page_names` and distinct remediation. |
| `writer.resolver_snapshot` | The wikilink resolver a writer prepares its draft with. One field names the route: `forked` from the warm resolver cache, `corpus_entries` from the current corpus context, or `disk`, a full read of the vault's titles. A caller that must not walk the vault, such as the due-state write delta, gets no resolver when both cheap routes decline and records `disk_declined` instead. A `changed_during_proof` decline means a write or an external edit landed during the proof; the writer then tries the corpus route once more, so one span can carry that decline together with `corpus_entries`, or with a second `declined_<reason>` and `disk` or `disk_declined`. When the corpus route declines, a `declined_<reason>` field says why: `external_pending`, `events_not_live`, `checkpoint_absent`, `freshness_differs`, `corpus_absent`, `checkpoint_differs`, `proof_failed`, `identity_changed`, `changed_during_proof` or `unkeyable`. |
| `preflight.creation` | A page creation's preflight, before the commit. `structural_ms` is its structural evaluation and `relation_review_ms` its relation review when the page needs one, both in whole milliseconds; the commit reuses that relation review while its validity stamp stays current. |
| `commit.source_closure`, `commit.relation_review_prepare`, `commit.catalog_prepare`, `commit.relation_review`, `commit.relation_review_attempt` | A page creation's commit stages, recorded directly. Before the guard: the source closure, the relation-review preparation and the model warm-up (`commit.embedding_prewarm`). Inside it: the catalog preparation and the relation-review commit. `commit.relation_review_attempt` is the commit's in-lock revalidation, with one field for its outcome: `reused`, `revalidated` or `unavailable`. `commit.relation_review_prepare` carries the same field for the preliminary attempt before the guard, which is offered the preflight's relation review: `reused` means the commit did not repeat it. |
| `post_commit.promotions`, `post_commit.structure_suggestion`, `post_commit.records_routing`, `post_commit.observation_delta`, `post_commit.records_delivery`, `post_commit.due_state`, `post_commit.capture_sweep`, `post_commit.entity_candidate`, `post_commit.undeclared_referents` | The steps a write runs after its commit, one span each, for a page creation and an existing-page commit alike: the recent-promotions record, then the advisory blocks it attaches. A save of the save core waits at most 200 ms of wall time for the names that no page answers to, in its `post_commit.capture_sweep`, `post_commit.entity_candidate` and `post_commit.undeclared_referents` together. The reply leaves without a name that is not ready by then, and the row's `budget.truncated` holds `capture_sweep.names`. |
| `write_advice.vocabulary_notice` | A store-mode save's vocabulary notice for the written page, on its request worker after the commit and before `command.write_advice`: the projection, the recovery row that outlives a crash, and the reservation of the notice. |
| `command.write_advice`, `write_advice.vocabulary_carrier`, `write_advice.tag_advisory`, `write_advice.topic_carrier`, `write_advice.vocabulary_take` | A store-mode save's advice on its request worker, after the commit, in the snapshot that releases the reply. `write_advice.vocabulary_carrier` is the vocabulary carrier work inside it, and it holds `write_advice.tag_advisory` (the tag-variant notice) and `write_advice.topic_carrier` (the topic-carrier consideration). `write_advice.vocabulary_take` reserves the carrier's notice in review state. The page's own advice inside `command.write_advice` takes the `post_commit.*` spans above. |
| `terminal_persist.graph_sync_progress` | The graph-sync progress hook inside `derived.terminal_persist`, which records the write's canonical evidence before its mutation row is updated. |
| `advisory.default_sweep` | The whole default duplicate and overlap sweep that a write runs after its commit. `advisory.best_cosine` and `advisory.overlap_groups` are parts of it. |
| `derived.receipt_prepare`, `derived.receipt_proof`, `derived.acknowledgement`, `derived.pending_visibility` | The receipt and acknowledgement path. |
| `index.upsert_after_write` | The whole derived fan-out, and the sum the per-component spans below break down. |
| `index.completion_check` | Verifying full-index completion after component dispatch, including current publication state. `paths` counts the written paths checked. |
| `index.full_refresh_store` | Persisting durable full-index refresh work when completion is incomplete or dispatch raises. `paths` counts the written paths submitted for repair. |
| `index.memory_refs`, `index.resolver`, `index.lexstore`, `index.epistemic_graph`, `index.embeddings` | One per derived component, recorded at the shared dispatch seam. |
| `graph.refresh_paths` | The graph's incremental pass inside `index.epistemic_graph`. |
| `lexical.rebuild_atomic` | A whole-corpus lexical rebuild. |
| `lexical.connect`, `lexical.connect.guard`, `lexical.connect.sqlite`, `lexical.connect.owner_family` | One ordinary lexical-store read connection, and three of its parts: entering the reserved-identity guard, the SQLite open with its pragmas, and the owner-family write. The rest of `lexical.connect` is the owner-target scope and the guard's exit. `lexical.connect.sqlite` also counts setup connections, which `lexical.connect` does not wrap. |
| `lexical.readiness`, `lexical.proof`, `lexical.query` | A catalogue read's readiness verdict, its re-proof inside the pinned read transaction (schema, checkpoint, policy and catalogue identity), and the query itself. `lexical.proof` also covers capturing a selection's read view and the resolver-entries proof. |
| `lexical.resolver_entries` | Reading a scope's resolver entries from the catalogue; `rows` counts the entries returned. |
| `lexical.catalogue_rows` | Bringing the kept page rows, page identities and unit revisions to a new catalogue snapshot. `patched` is 1 when the change journal named the paths written since the kept snapshot, and 0 when every row was read. `paths_read` counts the paths whose rows were read. |
| `lexical.query.admission`, `lexical.query.catalogue_rows`, `lexical.query.match`, `lexical.query.statistics`, `lexical.query.postings`, `lexical.query.scoring` | The stages of one ranked lexical query, each inside `lexical.query` and none inside another, so together they take at most the query's time. The remaining time includes unit selection and SQL construction. A live call sums all catalogue queries in `lexical.query`. The carry term query and its admission check have no stage spans, so they also contribute to the remaining time. A query records only the stages that it ran. `admission` decides which pages the caller may rank on, and `admitted` counts them; a caller whose admission can withhold nothing ranks on the catalogue and records none. `catalogue_rows` brings the kept page rows to the snapshot and builds the candidate pool from them. The rows that `admission` or `statistics` read for themselves belong to those two. `match` is the FTS5 MATCH, timed through the read of its rows, and the admitted ranking path records its candidate count in `candidates`. The catalogue ranking path records only time. On the catalogue's own statement it also holds the bm25 rank and the corroboration test. `statistics` is the figures that the query ranks on: the admitted pages' corpus statistics or, for a query that ranks on the catalogue, the catalogue's term frequencies. `postings` counts the query's words over the admitted corpus, for the words not yet kept. `scoring` is the Okapi score of each candidate, with its word counts, and the top-k selection. |
| `recall.projection.checkpoint`, `recall.projection.snapshot`, `recall.projection.scope_snapshot`, `recall.projection.relativize` | The recall projection when no admitted catalogue view answers it: choosing the checkpoint, copying the live registry's projection (`snapshot`) or the offline scope snapshot (`scope_snapshot`), each with `rows`, and turning the entries into vault-relative paths. |
| `embeddings.model_load` | Lazy load of the embedding model weights. |
| `embeddings.encode` | Encoding text to vectors. |
| `embeddings.matrix_load` | A full vector-matrix load from the sidecar; the log line `embedding matrix full load: … rows=… cached_gen=…` names the reason. |
| `embeddings.matrix_load.policy` | Read the recall policy identity. |
| `embeddings.matrix_load.connect` | Open the sidecar, including identity coordination and connection setup. |
| `embeddings.matrix_load.snapshot` | Begin the snapshot and read its generation, vector space and row count. |
| `embeddings.matrix_load.allocate` | Allocate the final matrix and metadata list. Physical pages can be allocated later during row copying. |
| `embeddings.matrix_load.rows` | Read, validate and copy vector rows. Fields report `expected_rows`, completed `rows`, `width_sum` and copied `vector_bytes`, including failed loads. |
| `embeddings.matrix_load.release` | Sum transaction rollback and connection close. |
| `embeddings.matrix_load.finalize` | Observe the snapshot identity, read the sidecar timestamp and construct the cache. |
| `embeddings.disk_score.connect` | Open the sidecar for the bounded, read-only `service-v1` chunk scan. |
| `embeddings.disk_score.snapshot` | Begin the snapshot, read its generation and vector space, prepare queries and check the producer space. |
| `embeddings.disk_score.fetch` | Execute the ordered vector query and fetch each block, including the final empty fetch. |
| `embeddings.disk_score.decode` | Allocate each block, validate vector widths and copy vectors. Fields report completed `rows` and copied `vector_bytes`, including failed scans. |
| `embeddings.disk_score.score` | Compute each block's matrix product. |
| `embeddings.disk_score.select` | Apply admission, select each query's winners and merge them into the stable top-k. |
| `embeddings.disk_score.hydrate` | Build results and, for searches that return text, read winning chunks from the scoring snapshot. |
| `embeddings.disk_score.release` | Roll back the read transaction and close the connection. |
| `embeddings.matrix_catch_up` | The bounded alternative to that full load. |
| `embeddings.unit_matrix_load` | A background thread loads all unit vectors once for every query that waits, on first use, after eviction or when a bounded update cannot prove the current rows. A new vector width, epoch or sidecar instance requires a full load. So does a generation rollback, a gap in the change log, a refused update or a change beyond `CATCHUP_MAX_GENERATIONS` or `UNIT_CATCHUP_MAX_PATHS`; what was saved during the load itself is caught up without these bounds. The log reports the number of loaded rows. |
| `embeddings.unit_matrix_catch_up` | The same thread updates blocks that contain changed parents and appends the new vectors. Both spans belong to the call that asked first, which can end at its deadline before them. The log reports changed paths and total rows. A refused attempt can precede a full load. |
| `delivery.vocabulary_after_commit` | Vocabulary delivery after the commit. |
| `derived.advisory_execute`, `derived.component_dispatch`, `derived.component_completion` | The derived drain. |
| `recall.*` | Retrieval phases, named by `find`'s own timings. |
| `recall.semantic.search` | The semantic entry and any separate deferred completion, aggregated under the existing name. `entry_ms` records the entry call, including inline completion. `finish_ms` records only a separate deferred completion. Both fields use whole milliseconds, rounded down per interval, and remain absent until their phase starts. |
| `recall.semantic.preflight` | Lazy imports, registry bases, snapshot setup and catalogue readiness before semantic candidate collection. This interval is inside `recall.semantic.search`. |
| `recall.due_state` | Serving the advisory due-state block a recall carries. On a memo hit its re-checks are `recall.due_state.verdicts` (`paths` = release verdicts re-asked), `recall.due_state.role` and `recall.due_state.exists` (`rows`); on a miss, `recall.due_state.build`. When the key matches no build but an older build of the same audience exists, `recall.due_state.reuse` (`rows`) cuts that build to what the projection and review state still hold, and no build runs on the request. |
| `recall.due_state.promotions` | Proving and serving the open promotion notices inside the due-state block. Each open edge notice is re-proved on every serve, against the process-shared link index. |
| `recall.due_state.emit` | Deciding whether that block is new to the session and recording its delivery. |
| `recall.working_set.carry.phrase`, `recall.working_set.carry.title` | An activation's retrieval carry, one span per rung inside `recall.working_set.carry`: the phrase rung, which names pages by a phrase of distinctive words, and the title rung, which lists pages whose title the turn says. Fields: `admitted` (the request's admitted pages), `stem_rows` (admitted catalogue rows its per-word rarity counts examined, summed over the words), `candidates` (rows its corroboration test examined), `stats_rebuilt` (1 when the rung rebuilt ranking statistics over the admitted pages instead of reusing them; summed over calls) and `pages_tokenized` (pages that rebuild tokenized: a full rebuild tokenizes every admitted page, an incremental one only the pages that changed). An owner whose configuration can withhold no page (no governance policy, collection-store marker or lifecycle marker) ranks on the catalogue's own statistics, so its `stats_rebuilt` stays 0. A restricted reader, and the owner under a governance policy, ranks on its admitted pages and rebuilds once per catalogue revision, whether or not any page is withheld. |
| `recall.working_set.skills_held`, `recall.working_set.skills_live` | The owner's skills listing, split by how each unit's release verdict was reached. `skills_held` counts the units whose kept, page-local verdict from an earlier listing was reused because the release identity, the membership inputs, the unit, the page's stat and the catalogue signature all match (field `units`). `skills_live` counts the units decided afresh in one pass (field `units`): every refusal, every unit that links another page, every Records collection, every unit whose page cannot be read, and any unit whose input changed. A caller that is restricted records neither span: a file-mode caller other than the owner, or any caller while a bound collection writer serves the request. With an empty policy, an authorization session, or a policy, caller or connector boundary that cannot be named, `skills_held` is 0 and every unit is live. With a blocked policy, or an unresolved caller under a governance policy, neither span is recorded and every unit is withheld. |
| `activation.request_snapshot`, `activation.subject_records_reserve`, `activation.subject_records`, `activation.sensed_model`, `activation.cite_leads`, `activation.owner_page`, `activation.vocabulary_delta`, `activation.registry_notice` | The activation carriers that run after the map is compiled, one span each, so a slow one is named instead of hiding in the call's remainder. Each span counts against the per-call name bound. |
| `activation.row_names` | Looking up the names of stored rows that the turn writes, on a reader and a time of its own, before the records block. |
| `activation.agenda.withheld`, `activation.agenda.read` | The activation agenda block: deciding which plan pages the caller may not see, then reading the visible plans. |
| `recall.working_set.heat_profile`, `recall.working_set.heat_release`, `recall.working_set.heat_marks` | The activation's heat lane: building the heat profile, deciding the release of its candidates, and reading the session's heat marks. |
| `working_set.readiness.identity`, `working_set.readiness.anchors`, `working_set.readiness.registry`, `working_set.readiness.refresh` | The working-set readiness check: the index identity, the anchor set, the project registry and the index refresh it may start. |
| `working_set.semantic.vectors`, `working_set.semantic.encode`, `working_set.semantic.bands` | The working set's semantic scores: loading the vectors, encoding the turn and banding the scores. |
| `recall.working_set.catalogue_family` | Reading the catalogue family for the activation's digest. |
| `release.policy`, `release.floor` | The release decision of an egress pass: reading the release policy, then applying the disclosure floor. |
| `recall.working_set.lanes.<position>` | One activation role lane, named by its position, never by its role. Fields: `rows_read` (rows the lane's maintained-catalogue reads returned), `pages_parsed` (unit-parent pages it read from Markdown and parsed), `catalogue_ms` and `hydration_ms` (whole milliseconds inside those two reads, rounded down). The rest of the lane's duration is its own selection work. |
| `runtime.gc` | Garbage-collection pauses inside one `recall_context` call: the duration is the pause time and `collections` the number of collections. A collection stops every thread, so the pauses counted are those inside the call's interval, whichever thread triggered them. Absent when no collection ran. |
| `command.leaf`, `command.postfilter` | The dispatcher envelope, then the MCP surface's own work after the dispatcher returns (an issuance projection, the activation capture). The dispatcher envelope includes its command body, its terminal filter and disclosure receipt. The leaf records its duration on refusals as well as successes. |
| `command.body`, `command.terminal_filter`, `command.disclosure_receipt` | Dispatcher stages on the read-only and the mutation path: invoke the command, filter its result or error, then, on a read, emit the disclosure receipt. Failed stages retain their duration. |
| `mutation.idempotency_claim` | Keyed claim attempts in the command body, including SQLite commit and close. Excludes capture queue waits, pending-replay polling, and the mutation operation. Wall and thread CPU totals aggregate repeated attempts. |
| `command.refusal_floor` | A restricted caller's direct-read refusal, held to the fixed disclosure floor. `work_ms` is the refusal's work, from dispatch to the refusal, rounded up to whole milliseconds. `overrun` is 1 when that work alone ran past the floor, so the refusal completed late, and 0 otherwise. `deferred` is 1 when the MCP or REST surface waits out the floor after its own handling of the refusal; the span's duration is then near 0. Otherwise the dispatcher's thread waits, and the duration is that wait. Absent on successes and on owner refusals. |
| `egress.cross_check`, `egress.scrub` | The terminal filter's withheld cross-check and credential scrub, beside `egress.artifact_gate`. The filter runs once per result, under `command.terminal_filter`. A raised error has no cross-check; its filter runs the gate and the scrub once per text value. |
| `spans.overflow` | Every span recorded under a name past the per-call name bound, summed: how many and how long. Present only when a call ran out of names. `command.leaf`, `command.postfilter`, `command.body` and `command.terminal_filter` keep four slots of the bound and are never summed here, so their fields survive any number of other names. |
| `egress.artifact_gate` | Artifact-gate construction and payload filtering, including failures. Fields report observed `thread_cpu_us`, measured `thread_cpu_calls`, and vault census `index_calls`. |
| `egress.artifact_gate.tombstones` | Capture the lifecycle tombstone set once for this gate pass. Each later pass captures a fresh set. |
| `egress.artifact_gate.index` | Build the artifact census and tombstone aliases for free-text references. `published_census` and `walked_census` count completed gates by source. The span count also includes gates that stopped early. |
| `lexical.publication_wait` | Time a request spent waiting for the lexical publication barrier, with `timeout_ms` (the bound it chose) and `acquired` (1 or 0). Recorded only on the MCP path. |
| `recall.pack.parents`, `recall.pack.units`, `recall.pack.neighborhood`, `recall.pack.tension` | The deep pack's phases: reading the packed parents, extracting claims and packing semantic units, the one-hop wikilink neighbourhood, and supersession plus proximity tension (the sidecar reads). `recall.graph_enrich` remains the fifth. |
| `store.call@<site>` | One request to the collection-store thread, covering the wait for store admission, the queue wait and the serve; `<site>` is the first caller outside the store plumbing, as `module:function:line` (`egress:annotate_hits:2879`). The name is the attribution because span fields are integers. Fields: `pages` (pages the request decides; a request that decides one page, or says nothing, counts 1), `refused` (1 when the request raised, a missed deadline or a closed store included) and `wake` (1 when it asked to wake maintenance; verdict reads never do). A command makes at most one request per decision shape per pass (its body and the dispatcher's terminal filter), so a `count` above 2 at one site, with `pages` near `count`, means that site is deciding pages one by one. The name is cut to 64 characters. |
| `store.read_beside@<site>` | One read-only request served beside the collection-store thread, over a reader of the store's last commit, so it never waits in the thread's queue. Release decisions for store-owned pages take this door. `<site>` and the fields `pages`, `refused` and `wake` (always 0) mean what they mean on `store.call@<site>`. Where the process holds no admitted writer, the request falls back onto the queue and also records a `store.call` span. |
| `store.behind@<site>` | The part of one store-thread maintenance turn that a queued request waited behind. The thread records it on each request that was queued when the turn ended. `<site>` names the turn: `derive` for derived-row derivation, `checkpoint` for the WAL copy, or the name of the tick that ran (`views`, for example). A request that waits behind several turns sums them per site. |
| `episode.revise`, `source.custody`, `source.commit`, `source.fanout`, `source.due_state` | The steps of a Source save inside `episode.write`: an episode revision as a whole, the full-refresh custody recorded before the commit, the atomic batch commit, the derived fan-out deferred until the terminal is durable, and the due-state delta. |
| `collection_create.guard`, `collection_create.prepare`, `collection_create.resume`, `collection_create.recover`, `collection_create.fence`, `collection_create.acquisition`, `collection_create.marker`, `collection_create.views`, `collection_create.head_report`, `collection_create.routine`, `collection_create.cutover` | The steps of a collection create: the entry of its consistency guard, the prepared intent, the resumed cutover as a whole and, inside it, the intent recovery checks, the store fence, the acquisition check, the marker install and the first view reconcile. A routine create's rest of the request is `collection_create.routine`, and its marker cutover once the replica carries the create is `collection_create.cutover`. The head report of a routine create reads the head that the writer lease's renewal last had acknowledged, so it never waits on the coordinator. |
| `collection_store.publish_epoch`, `collection_store.replica_recover`, `collection_store.replica_publish`, `collection_store.chain_verify` | The collection store's epoch publication, its replica recovery and copy, and each verification of the store's transaction chain. |
| `coordinator.request` | One request to the lease coordinator. `count` is the number of requests that the call made. |
| `encode.by.<module>` | Beside every `embeddings.encode`: the Evermatter module that asked for the encode (`context_pack`, `semantic_segments`, `index_sync`, ...). The name is the attribution because span fields are integers. |
| `index.embeddings.reuse` | Inside `index.embeddings`, once for the page's chunks and once for its semantic units: `texts` the write needed vectors for and `reused` how many came from the page's published rows instead of the encoder. `reused` near `texts` is an append; `reused` 0 on a long page is a first index or a rewrite. `reused` counts only texts whose vector came from the page's own published rows, the same meaning as on `advisory.best_cosine`. `recalled`, when present and disjoint from `reused`, counts texts that took an advisory sweep's just-encoded vector instead: an `add` commit taking the vectors its pre-commit sweep encoded. The encoder was handed `texts` minus both. |
| `read.page`, `read.history`, `read.links` | Decode the prepared page, read the edit log (`entries`), and build the wikilink summary (`inbound`, `outbound`). Page preparation precedes `read.page`. |
| `read.resolve_identifier` | Resolve the requested page identifier. `pending_custody_unknown` counts refusals caused by unprovable custody. `pending_identity_unknown` counts refusals because pending identities cannot prove uniqueness. These counters describe only this phase. Missing counters leave the branch unknown. |
| `memory_refs.identity_census` | Resolve the requested page identifier through the current identity projection, or a full KB scan. Vault state chooses the source before identifier lookup. `snapshot` is 1 for projection reuse and 0 for a scan. `cpu_ms` records thread CPU time; `pages` records readable pages after a scan. A read request also takes the projection while the file watcher holds an edit it has not yet published. One `declined_<reason>` counter names an acquisition failure or revalidation failure. Fields sum across calls and contain no paths or identities; an absent decline counter leaves the cause unknown. |
| `read.prepare`, `read.reference`, `read.release` | Acquire the page snapshot, resolve its stable reference and pending custody, then apply its release policy. These phases sit outside `read.page`; their durations include any waits. For a restricted caller, `read.release` also runs before `read.history` and `read.links` to refuse a withheld page early, so a read that is not refused counts it twice. |
| `read.prepare.resolve_path` | Check the literal and shortcut paths, then resolve the canonical vault path. Exclusion checks follow this phase. |
| `read.prepare.resolve_physical`, `read.prepare.inspect`, `read.prepare.held_read` | Resolve the physical spelling, inspect its identity, then acquire the held byte snapshot. These intervals include nested identity work. |
| `reserved.identity.baseline_build`, `reserved.identity.baseline_wait` | Build the cold baseline catalogue, or wait on another caller's build. These spans carry no flight or holder identity. A background builder without a call token emits no request span. |
| `reserved.identity.warm_wait` | A recall turn in a fresh process waits, up to its warm-up deadline, for the background build of the baseline catalogue. |

Spans are aggregated by name within a call, so a phase entered once per changed
path reports a count and a total rather than hundreds of rows. Instrumentation
never raises. A missing span leaves that phase's duration unknown.
Nested intervals overlap; do not add them to enclosing spans.
A wait span does not identify its leader or guard holder.
Missing baseline spans do not prove a cache hit.

Artifact-gate CPU is partial when `thread_cpu_calls` is less than the span's
`count`. An unavailable clock contributes no CPU sample. Both filtering passes
share this aggregate; it does not identify their separate costs.

Some spans also carry `fields`: named integer counts beside the duration. A
duration alone cannot separate a slow step from a large one — `embeddings.encode`
at 15.6 s with `texts=1` and at 15.6 s with `texts=400` are different defects
with different fixes — so the spans that cover per-item work report how many
items they covered (`paths` on the `index.*` components, `texts`/`chars` on
`embeddings.encode` and `advisory.best_cosine`, `candidates` on
`advisory.overlap_groups`). The key is absent on a span that measured only time,
so nothing about an existing row changes.

An `embeddings.encode` span also reports `execution_wait_us` for execution-context
entry and `model_encode_us` for the `model.encode` call. Each field sums attempted
intervals across batches and calls, including failures. Unattempted phases leave
their fields absent. Encoding includes tokenization, inference and normalization;
entry time does not identify a gate holder or prove contention.
These fields survive truncation when the enclosing encode span is retained.

An `embeddings.matrix_catch_up` span reports `prepare_us` for connection setup,
identity coordination, the decision snapshot, vector decoding and connection release.
It reports `splice_us` for constructing fresh metadata and matrix containers.
Both fields sum attempted intervals, including failures. Unattempted phases remain absent.
Prepared eligible attempts also report changed `paths` and expected matrix `rows`.
These counts describe the replacement workload; field presence does not prove successful publication.
The span can cover a refused or failed attempt before a full reload.

During MCP calls, spans opened with `call_spans.span` and recall stage spans
also carry `thread_cpu_us` and `process_cpu_us`, including spans that raise.
Spans recorded directly, such as `egress.artifact_gate` and
`lexical.publication_wait`, carry them only when their caller measured them. `thread_cpu_us` measures CPU on the executing thread.
`process_cpu_us` measures CPU of the whole process over the same interval; it
does not name the thread that used it, and it can read slightly below
`thread_cpu_us`. Wall time far above both clocks is a wait on a lock, I/O,
SQLite or another process. Process CPU far above thread CPU means other threads
ran meanwhile; it does not prove they blocked this one. On Linux these spans also
carry `thread_waits`: how many times the executing thread blocked. Compare it with
the off-CPU time, which is wall time minus `thread_cpu_us`. A thread that waits for
the GIL blocks once or twice per 5 ms switch interval. A count near the off-CPU
milliseconds divided by 5, or above it, points to GIL contention. A count far below
it means a few long waits: a lock, a SQLite busy wait (about 10 per second) or
another process. Each disk read also counts once, so check I/O pressure before you
blame the GIL for a high count.
On Linux the same spans carry the thread's `thread_user_us` and `thread_system_us`,
its `thread_major_faults` and `thread_minor_faults`, and `thread_preemptions`: how
many times the kernel took the CPU from the thread while it could still run. Major
faults and a high system share point to memory reclaim. Many preemptions point to a
host with more runnable threads than CPUs.
Spans opened with `call_spans.span`, recall stage spans and intervals closed by
`record_span_since` also carry `past_deadline_ms` when they end after their
call's request deadline: the milliseconds they ran after that deadline.
`command.leaf` shows the command's whole overrun. The innermost span with the
largest value names the stage that kept running.
`command.body` carries `unspanned_ms`: the milliseconds of the body that none of
its direct child spans covered, with overlapping children counted once. A child is
a `call_spans.span`, a recall stage span, a `record_span_since` interval or a
`record_span` that passes `covers=True` (`lexical.publication_wait`,
`egress.artifact_gate`). Time inside any other recorded span reads as unspanned. A
body with no children reports its whole duration. A body that ran more child
intervals than it keeps carries `unspanned_unknown`, the number of such runs, and
leaves their time out of `unspanned_ms`. `command.leaf` carries `outside_body_ms`:
the leaf's milliseconds outside its `command.body`, the dispatcher's own share. A
retried leaf counts each body once. Other recorded spans, such as
`lexical.publication_wait`, never carry `past_deadline_ms`, so its absence there
says nothing about the deadline.
Nested stage measurements overlap; do not add them. These fields do not change
public wall-time diagnostics. Outside MCP, recall does not sample this CPU clock.
Missing CPU fields leave consumption unknown.
A call keeps its spans for as long as it runs, however long one stage keeps it
quiet. Once a call ends, spans that no ledger row took are dropped five minutes
after its last span.

On Linux, a command whose wall time reaches 10 seconds adds a `cpu_sample` to its ledger row.
It names the window and its source (`proc_task`), the command thread's CPU during the command, the
process CPU and up to six other threads with the largest positive CPU deltas. A thread that serves many
requests, such as the collection store's, carries `shared`. A thread born after the start snapshot and still
alive at the end counts from its start. A Python thread that starts and ends in the served process is
named too: each ending thread records its own CPU, and one entry per label holds the CPU of the threads
that ended inside the window and have left the process by the end snapshot, less what the start snapshot
had read from them. A thread whose end is recorded can stay listed for a moment; the end snapshot then
counts it from its task line and not from its record, so no thread is counted twice. The record keeps the
last 1024 ends; a window that needed an older one reports `partial`. `residual_cpu_ms` is the process CPU
less all of these, the command thread's included, so it holds only CPU that no label explains, such as a
native library's pool thread. Threads match on native id and start time, so a reused id is never charged
the earlier thread's counters or marked `shared`. A label is the thread name
cut at its first dash-, underscore- or dot-separated part that holds a digit, at most 32 characters,
so `maintenance-job-ab12cd` reads `maintenance-job`. `omitted_threads`
counts the tail beyond six. `coverage` is `complete`, `partial` or `unavailable`; a missing figure is
never a zero. Counters tick at `resolution_ms`. The window starts at the shared task snapshot, taken at most once a second
across the process, so it can begin up to a second before the command. The sample shows CPU that
overlapped the command; it does not prove that another thread delayed it. A hosted or
content-private worker records no sample, and neither does a ledger that is off.

The existing retrieval-refusal log names its validated site and the bound MCP
`request_id`. Direct calls and invalid request IDs report `unbound`; they do not
mint an ID. Match a valid ID to the call ledger before attributing a refusal site.
A nearby log timestamp alone does not bind the site to a call.

Matrix-load child spans break down the outer load. They do not include the caller's
lock wait or vector scoring. Snapshot and release each aggregate two intervals.
The ledger retains the 32 slowest spans. A row that dropped any carries
`spans_truncated`, the number it dropped; a complete row has no such key. An
omitted phase has no retained duration. Before the ledger selects spans, the
collector bounds distinct names separately with `MAX_NAMES_PER_CALL`. It sums
the count and time of excess names under `spans.overflow`.
The row fields sum across loads, so `width_sum` equals the vector width only for one load.
A slow row phase alone does not distinguish storage, row conversion, copying or
memory pressure.

Disk-score spans describe chunk scans that keep vectors in bounded blocks rather
than a resident corpus matrix. Repeated phases aggregate within the call. Decode
fields sum completed work across blocks and scans, including repeated scans for
query blocks. They carry only integer counts, never paths, chunk text, queries or
identifiers. These phases can sit inside broader search or advisory spans, so
overlapping durations must not be added blindly. The same 32-span retention limit
applies: an omitted phase means unknown duration, never zero.

Governed walks reuse membership only for the same canonical path, vault, exact
source bytes, policy fingerprint and current registry assignment. A valid hit
skips Markdown parsing. Each walk still checks source freshness, tombstones,
content floors, projection authority, grants, sessions and bridges. Each fresh
carry still admits the whole non-raw corpus. Reuse depends on resident entries
in the bounded memo. A corpus walk larger than that memo can still parse every
page. This reuse does not establish a live latency improvement.

### Mutation-lock events dominate the log under writes

`mutation_lock_acquired`/`released` are logged per boundary acquisition, and the
derived drain re-enters the boundary once per claimed `(batch, component)` pair.
One busy write window on the personal service produced 758 of these lines —
`reserved_identity:deferred-index-store` (400), `refs-store` (246), `gate` (62),
`embeddings-store` (20). At the default rotation of 5 MB with 5 backups, that
window rotated the *earlier* part of the same incident out of the live file
within minutes, which is how a first write's evidence was lost while it was
still being diagnosed.

These lines are not per-call: they carry `operation`, `holder_kind` and
`wait_ms`, not a request id, and the drain that produces most of them runs on a
background thread, so a burst next to a slow write is not necessarily that
write's. Two knobs, neither changed by default:

- `EVERMATTER_LOG_MAX_MB` (default `5`) and `EVERMATTER_LOG_BACKUPS` (default `5`) size
  the rotation. Raising `EVERMATTER_LOG_MAX_MB` to `50` before reproducing a latency
  incident keeps the whole window in one file.
- Setting the `evermatter.mutation_lock` logger to `WARNING` drops the routine
  acquisitions while keeping the long-holder warnings, which is the right trade
  when the boundary is not what you are investigating.

`lease_acquired` logs at INFO when the grant changes the fencing token (a first
grant, a takeover or a re-grant after idle release) and at DEBUG when it
repeats the held token, because a governed write batch grants the writer lease
thousands of times an hour. `lease_reclaimed`, `lease_renew_rejected`,
`lease_idle_released` and `lease_released` stay at INFO. A mutation-lock hold
from a command or lifecycle boundary keeps its INFO audit pair. A reserved-state
or machine-frequency hold (`background`, `graph`, `derived-worker`,
`collection-read`) logs at DEBUG
when its acquire waited less than one poll interval (25 ms by default) and its
hold took less than 250 ms; `mutation_lock_hold_summary` counts these. A hold
that waited, took 250 ms or more, ran overdue or was refused logs at INFO or
higher. A boundary with no declared holder kind, such as `unknown`, also keeps
its INFO pair.

`lease_renew_failed` logs at INFO with the error code when a renewal of the
writer lease gets no answer, once until the lease is granted again.

Two log lines close loops the spans cannot: `lexical deferred upsert retry
completed paths=… outcome=…` says what became of a lexical upsert the
publication barrier was too busy to take, and `file watcher: startup graph
validation …` says whether seed-time validation waited out a busy boundary or
gave up on it.

### Integrity

Rows carry a monotonic `sequence` and a `prev_hash`/`row_hash` chain (genesis =
64 zeros), so a dropped, reordered, or edited row is detectable rather than
silent. A process restart resumes the chain from the live file's last row —
`sequence` never resets.

```
evermatter logs verify
```

Walks the archive and the live file as one chain, **anchored** to the genesis
row, and exits non-zero listing every break. The anchor is what catches a
dropped *oldest* segment: without it, nothing precedes the first surviving row
to contradict it and the chain merely appears to start later than it did.

The append does not fsync. It sits in every call's critical section and costs a
median 0.35 ms / p99 0.72 ms per row (Windows, 4 KB argument) — ~0.05 % of a
write, ~3 % of a read. Rows lost to a hard crash show up as a `sequence` gap,
which is exactly the visibility that makes the unsynced append safe.

### Rotation

Unlike `queries.jsonl` and its siblings, the ledger keeps a bounded live file:
past `EVERMATTER_CALL_LEDGER_ROTATE_BYTES` (default 8MB) the oldest rows move
byte-exact into a content-addressed `ledger-archive/ledger-<hash>.jsonl`. The
newest rows stay, at most `EVERMATTER_CALL_LEDGER_KEEP_ROWS` (default 2000) and
only while they fit in half the size limit, so the next call does not rotate
again. `sequence` does not
reset and the chain spans the boundary. Archive filenames are content-addressed,
so they say nothing about age — every reader orders segments by the `sequence`
the rows carry. Archives are not pruned automatically.

### How it differs from the neighbours

- `queries.jsonl` / `writes.jsonl` / `reads.jsonl` / `mutations.jsonl` each
  record one *family* of call and carry no caller identity; the ledger records
  every call and names the client.
- The `exomem.calls` prose lines in `exomem.log` are evictable by volume —
  including by the traceback storm that accompanies the incident whose calls you
  need. The ledger is structured, chained, and bounded rather than evicted.
- `.idempotency-<vault>.sqlite` is a **replay cache**, not a ledger:
  mutations-only, keyed so a replay overwrites the row, and TTL-pruned.

### Configuration

`EVERMATTER_DISABLE_CALL_LEDGER=1` turns it off. `EVERMATTER_CALL_LEDGER_DIR` moves it
off the log directory. `EVERMATTER_CALL_LEDGER_ROTATE_BYTES` and
`EVERMATTER_CALL_LEDGER_KEEP_ROWS` size the live file. Every ledger operation
soft-fails: a failure to build, hash, append, or rotate a row never raises into
the call path and never changes a call's result.

## Metrics

`src/evermatter/metrics.py` is one process-wide registry (counters + fixed-bucket
histograms) exposed at `GET /metrics.json` (beside `/health/ready`,
unauthenticated, `Cache-Control: no-store`). It persists to the writer-lease
state directory every `EVERMATTER_METRICS_SNAPSHOT_SECONDS` (default 60; `0`
disables the snapshotter thread) so counts survive a restart. Key metrics:

- `evermatter_tool_calls_total{tool,outcome}`, `evermatter_tool_failures_total{tool,code}`,
  `evermatter_tool_duration_ms{tool}` — per-tool call outcomes and latency.
- `evermatter_brief_reads_total{outcome}`, `evermatter_brief_failures_total{code}`,
  `evermatter_brief_read_duration_ms` — topic-brief reads (`read_page` with
  `part="brief"`, and `evermatter://brief/...` refs). Each brief read is also one
  `read_page` call in the `evermatter_tool_*` series, so a sum over `tool` counts it
  once. The brief series hold the brief reads alone, for their own latency
  budget. The duration covers the walk, the compile and the response, not the
  terminal guard that runs after it.
- `evermatter_mutation_busy_total{code}`, `evermatter_boundary_wait_ms`,
  `evermatter_boundary_hold_ms`, `evermatter_boundary_overdue_total` — mutation
  contention: busy refusals by code, acquire-wait and hold histograms, and
  holds that exceeded the long-holder threshold. `evermatter_mutation_busy_total`
  counts a busy refusal once, when it reaches a caller. A background holder
  (a graph or derived drain) that is refused and retries does not count.
- `evermatter_boundary_borrowed_total`, `evermatter_boundary_borrowed_hold_ms` — holds
  that ran on a loan: a long mutation, such as an import, lends its boundary
  between two committed units to a waiting derived proof. A lender's
  `evermatter_boundary_hold_ms` includes the time on loan; its
  `mutation_lock_released` and `mutation_lock_long_hold` events give that part
  as `lent_ms`.
- `evermatter_lease_ops_total{op,outcome}`, `evermatter_coordinator_errors_total{code}` —
  writer-lease coordination. An `acquire` with outcome `reused` is a collection-store
  write nested in an operation that kept the operation's grant instead of
  asking the coordinator again. A non-preferred holder releases an idle lease
  after `EVERMATTER_WRITER_LEASE_IDLE_SECONDS` (default `0`, off: another service
  that shares the coordinator, such as one on a second state root, takes the
  lease when this one stops; preferred holders never idle-release).
- `evermatter_idempotency_replays_total` — identical retries served from the
  receipt store instead of re-executing.
- `evermatter_http_requests_total{status}`, `evermatter_stale_session_serves_total` —
  HTTP traffic.
- `evermatter_log_write_errors_total{where}` — a logging/journal write that failed
  (itself never fatal).
- `evermatter_kept_write_misses_total{cause}`, `evermatter_kept_write_last_miss_unixtime` —
  refused saves whose input was not kept, by cause (`unavailable`, `too_large` or the
  kept cap that was full), and the time of the last one.

`EVERMATTER_DISABLE_METRICS=1` turns the registry off entirely (`/metrics.json`
returns 404; counters stop accumulating).

## Tracing a request

```
evermatter trace <request-id>
evermatter trace <request-id> --json
```

Joins `exomem.log`, `ledger.jsonl`, `queries.jsonl`, `writes.jsonl`,
`reads.jsonl`, and `mutations.jsonl` for one request id into one time-ordered
report. Best-effort: a missing or unparseable source is skipped, never raised.

```
evermatter logs tail --file server -n 50 [-f]
evermatter logs grep --file mutations 'MUTATION_BUSY'
evermatter logs grep --file ledger '"outcome":"refused"'
evermatter logs verify
evermatter logs close-item read_old_page
```

`--file` accepts
`cli | ledger | media | mutations | queries | reads | server | writes`.

## Latency watch

`request_latency_contract.json` is the packaged source for latency bars. Each
bar names its owner, boundary, profile, population, outcomes, reference and
window. Python consumers load the validated resource with `importlib.resources`.
The source keeps provisional p90 recall diagnostics separate from live warm
activation's strict p95 bar. Pending bars have null thresholds and no pass.

The existing watch retains up to 2,048 content-free observations. MCP dispatch,
REST command and public activation have separate boundary identities. REST
command timing includes response construction and excludes transmission. Earlier
REST refusals count as excluded ingress coverage with unknown duration.
Activation timing includes packet finalization and every known terminal outcome.
Existing `total_ms`, `duration_ms` and metrics keep their original meanings.

The ring reports retained samples, its oldest retained time, errors, refusals,
abstentions, missing joins, invalid readings and evictions. Its requested window
is not a traffic census. Evictions across the window boundary have an unknown
window count and a known lifetime count. Unknown timings never become zero.
Incomplete coverage cannot establish acceptance. A breach still diagnoses the
retained slow observations. The existing startup grace, conditional sweep and
hourly breach interval remain unchanged.

A store-mode vault's governed writes have their own bar, `governed-write-hold`: the
99th-percentile hold of the vault mutation boundary is at most 100 ms over a day, with
at least 100 holds. The mutation lock gives each released `command` hold to a separate
ring of 2,048 holds, beside the `evermatter_boundary_hold_ms` observation and with the same
value, so the lent time of a long mutation counts. Background, graph, derived-worker and
reserved-state holds, and holds in a file-mode vault, are not in it. `doctor` reports the ring as
`hold-ring`; a breach names the operations that held longest. `read_instructions` never
reports it, because a hold belongs to no client.

A store-mode vault's reads have load bars of their own: `store-load-owner-first-read` (300 ms), `store-load-caller-first-read` (2 s), `store-load-caller-later-read` (1 s) and `store-load-warm-up` (30 s). The bars are provisional and never label live traffic. The store load drill (`.github/workflows/store-load-drill.yml`, run by manual dispatch at most weekly) builds a vault of 20,000 pages with a hub of 10,000 links. It runs `find`, the hub's relation read and `recall_context` as an owner and as restricted callers, and judges the median of each `find` and relation-read cell against its bar. `recall_context` has no store-load bar, because its activation bars judge it, so its drill cells are reported as `unbudgeted`. The bar's reference lists the callers and states that it covers; a cell that no bar covers, such as an owner's later request, is reported as `unbudgeted`. The cold service state runs the warm-up that a service runs at its start, the background warm and then the request-path warm, in a new process. A run below the target size reports `target_reached: false` and certifies nothing.

`read_instructions` (the `bootstrap` command) reports only the calling client's breaches, and the core command judge's open items to every client. Structured breach events
omit caller identities. `doctor` reads the ledger and activation log independently,
including their archived or rotated segments, and also reports the process ring.
A failed segment does not hide older samples. Each source exposes malformed rows,
failed reads and unknown window membership. Doctor warnings remain advisory;
absence of a breach means no observed breach, not accepted live performance.

Activation collects the existing named stages for host-local attribution even
without `include_timings`. Public packet timings remain opt-in. The activation
log preserves its outcome codes and stores timing-only stage rows. Observation
adds no request-path source reads or fsync and cannot change a request result.
The automatic runtime profile does not prove pre-call warmth or installed live
acceptance, so it uses a pending bar. Matching live acceptance remains separate.

`scripts/recall_latency_gate.py` resolves the current governed recall ceilings,
diagnostic targets and reference premise from the same source. It identifies
its legacy inner-timing boundary and reports full acceptance as not measured.
The owning task 6.1 remains open until reference, principal, encoder, contention
and stage evidence cover its current contract. Missed diagnostic targets fail
neither a ceiling nor a release.

## Core command judge

The serving HTTP runtime judges each sub-second command from its real calls in the
call ledger (`latency-judge` thread, one pass a minute). The class is the list of
operations of the `programme-public-warm` bar. The limit is 1,000 ms at p95
(`core-live`), and 5,000 ms for a deep search (`core-live-deep`).

A name is the internal command, the public name and the deep flag. Where one public
name stands for several commands, each text shows the command behind it, such as
`edit_note (edit_memory)`. A name that is gone also shows its command. Under one name,
the calls that Python served, that the core served, and that the core refused and
Python served are judged apart. The calls of one kind form blocks of 60:

- 5 slow calls among the first 20, or 8 among 60, confirm a miss when the slow
  calls span at least ten minutes. A new block then starts.
- A block passes when it is full and has at most 3 slow calls, so its p95 is within the
  limit. A full block with 4 to 7 slow calls neither passes nor confirms a miss: it is
  `just under the mark`. A block lasts at most 14 days, or until it is full while a miss
  stands.
- Calls within ten minutes of a start form their own blocks. A call that failed
  or was refused within the limit does not count.
- The time that a refused call waited at the core counts as part of that call.

Each name has one state, shown with its calls and its slow calls. The first one that
fits is shown:

| State | Meaning |
|---|---|
| `slow` | One kind has a confirmed miss that nothing has closed. |
| `slow in bursts` | The running block of one kind, or its last ended one, has the slow calls of a miss, but they came within ten minutes. |
| `just under the mark` | The last ended block of one kind is full and has 4 to 7 slow calls, so its p95 is over the limit. |
| `late at the hook` | Only for the hook's fetches: the service was fast enough, and too many chats or prompts got no context before the hook gave up. |
| `recovering` | Only for the hook's fetches: the last ended block passed, and the share of the last 14 days is still under the mark. |
| `met` | The last ended block passed, outside the time just after a start. It is a block of the kind that served most of the name's last 60 calls. |
| `not known yet` | Anything else, so also a name with few calls or none. |

An open item holds the state until it closes. A burst, a block just under the mark, or a
miss without an item holds it only while its kind still serves the name. `doctor` warns
about every state but `met`, `recovering` and `not known yet`.

Beside the states, `doctor` counts every slow call and every call that the core
refused in the last 14 days, whichever block it was in. Its details split the counts
by kind (`served`) and list every served name. Evidence lasts 14 days. With the
ledger off, the open items stay and every other name is `not known yet`, without
counts. A call without a row is unknown, not absent. So for 14 days after the ledger is
on again, or after a write to it failed, `doctor` says which calls the counts can miss.

The core opens an item from its first miss, and so do the calls that it refused.
Python opens one only after three passed blocks with no miss between them. Until then
it reads `slow` without an item. An item never closes for its age. It closes in one of
three ways:

- A full block of the same kind passes. A miss just after a start needs a passed block
  of such calls.
- For calls that the core refused: a full block of the core's own calls passes, with no
  counted refused call during it. A refused call that failed within the limit does not
  count.
- The owner runs `evermatter logs close-item NAME`. This works only when no call
  decides about the item any more, and the item then says why: the name can get no
  call, no call of that kind was counted for 14 days, or none of the name's last 60
  counted calls was of that kind. The last case is what a core that is switched off
  looks like. While the ledger is off, only the first case holds. The 14 days start
  again when the ledger is on again, and after a write to it failed. A miss after the
  closing opens a new item.

Each open item names the command, the kind, the counts, the longest stage, the work
and waiting time of the slow calls, the date of the miss, the slow calls since then,
and the last release that met the limit. Work is the CPU of the command's own thread;
other time is waiting. `doctor` fails its `latency` check while an item is open,
without failing the preflight of an upgrade or restart.

`read_instructions` tells every client about open items. The compact core names
the oldest slow command and counts the others. The compact sections give the
oldest item in one sentence and name the next four. The `full` and `diagnostics`
profiles give every item's figures.

The judge reads only rows past the sequence number in `latency-judge.json`, and
a first read goes back 14 days. The file therefore keeps what an older row told
it: the older items, the last release that met the limit, and whether Python passed
three blocks. It also holds whether the service's ledger is on, and since when it is on
again. Only the HTTP service writes the file. When it is lost, cannot be read or
is of another version, the service notes that at its first pass after a start, and `doctor` says for
14 days what is gone. Never delete the file to clear an item. Where only stdio servers
run there is no file, so `doctor` says that no service judges calls here and shows the
last 14 days.

The fetches of the retrieve hook come over REST and have names of their own under
`activate_context`. `chat start fetch` and `prompt fetch` are judged by their time in
the service. `chat start arrival` and `prompt arrival` are judged by what the hook saw:
in at least 95% of the cases the context must arrive before the hook gives up. A chat or
prompt that got no context counts there as a slow call does, whatever the reason. So it
counts when the hook gave up or the request failed, when an answer in time brought only
the saved level or nothing, and when the hook asked nothing, as it does at prompts for a
minute or more after two fetches without an answer. The time in the service reads `met`
only when the mark beside it does, because the hook gives up on a prompt before the
service's own limit. A missed mark for prompts makes `doctor` warn and opens no item
yet. The hook tells the end of a fetch with its next one, from the file `fetch_ends`
beside its other state. A fetch without a word for two days counts as unknown, never as
arrived, and a block with more than 3 slow or unknown calls does not pass. `doctor`
gives the share of the known ones and how many are unknown. Other recalls over REST have
a row and are not judged. Other REST calls and the CLI have no row.

## Recall availability

### Why recall still answers `index_warming`

An `index_warming` answer from `activate_context` carries `abstention.diagnostics`, set by the check that decided warming.
The agent repeats only `abstention.reason`; the diagnostics are for the operator.

- `waiting_on` names the warm-up the turn waited on:
  - `recall_seed` is the boot-time seed of the recall registry.
  - `identity_inventory` is the in-memory walk of private identities.
  - `activation_index` is the activation index build. Its slot is shared with the context catalogue fold.
  - `context_catalogue` is the context catalogue fold, which a maps turn needs. It is also the cause when the catalogue lags by work a restricted caller cannot be told about, or moved while a profile was built.
  - `context_lane` is a profile lane that failed, so the turn answers warming instead of serving the omission.
  - `recall_registry` is a refusal by the recall registry. `site` names the gate that refused.
- `build` is that warm-up's state in this process:
  - `state`: `building`, `waiting`, `failed`, `not_started` or `ready`. `waiting` is a scheduled build that holds back so that one build folds a burst of saves.
  - `seconds` is how long a running build has run, or a waiting one has waited. `job` names the work in a shared slot.
  - `last_failure` holds the exception class, `seconds_ago` and `failures`, the consecutive failures since the last success. It never holds the message, because a message can name a private path.

A warm-up that fails on every retry shows `failures` growing. A hung build shows `building` with `seconds` growing.

The packaged MCP canary checks private cases through `search_memory`,
`recall_context` and `read_page`.
On a schema mismatch, the attempt can retain `schema_failure` with the validator
keyword and `schema_path_sha256`. The hash covers the first rejected schema
path encoded with compact JSON separators. It comes from the same validation
pass and does not include raw paths, messages, constants or response content.

Join this fingerprint to the case-file digest, case identity and observer
version. It supports correlation; different assertions can share a validator
path through references or composition. It does not uniquely identify an
assertion, establish its product cause or list every failure. Predictable paths
can have guessable hashes;
the fingerprint permits correlation and does not guarantee secrecy. Missing
diagnostic metadata does not change the failed result.

## Doctor

The `observability` check covers log-directory writes, rotation sizes, and
metrics-snapshot freshness. It reports those conditions separately from latency.

`evermatter doctor` reports the core command judge's verdicts first, then
observation coverage beside each measured percentile.
It reports unavailable or partial sources independently and preserves healthy
request results when observation fails. Consult `sources` and each row's
`coverage` before using a percentile. The latency check does not contact a
service or change runtime state.

## Environment variables

See the "Observability" block in `env.example` for the full list
(`EVERMATTER_LOG_DIR`, `EVERMATTER_LOG_LEVEL`, `EVERMATTER_LOG_MAX_MB`,
`EVERMATTER_LOG_BACKUPS`, `EVERMATTER_JSONL_MAX_MB`, `EVERMATTER_METRICS_SNAPSHOT_SECONDS`,
`EVERMATTER_DISABLE_ACCESS_LOG`, `EVERMATTER_DISABLE_METRICS`,
`EVERMATTER_DISABLE_CALL_LEDGER`, `EVERMATTER_CALL_LEDGER_DIR`,
`EVERMATTER_CALL_LEDGER_ROTATE_BYTES`, `EVERMATTER_CALL_LEDGER_KEEP_ROWS`).
