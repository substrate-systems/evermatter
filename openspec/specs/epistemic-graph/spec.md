# epistemic-graph Specification

## Purpose
Maintain a rebuildable SQLite graph sidecar derived from Markdown, wikilinks, references and supersession fields, using the shared relation registry. It exposes a read-only `graph_context` operation and propose-only relation suggestions, with model-backed paths optional, default-off and soft-failing, and bounded graph-native relation review.

## Requirements

### Requirement: Derived Epistemic Graph Sidecar
The system SHALL maintain rebuildable SQLite graph rows derived from page bytes, frontmatter, wikilinks, source/evidence references, supersession fields, semantic blocks, and existing media metadata. In file mode, the rows SHALL live in a graph sidecar and Markdown files SHALL remain the canonical source of truth. In store mode, the rows SHALL live in the vault's canonical store and SHALL be derived on the store thread from a derivation intent that commits in the same transaction as the page bytes they derive from (`canonical-vault-store`). In both modes the rows SHALL store typed nodes, typed edges, provenance, schema version, and source freshness metadata, and MUST NOT require a graph database service.

#### Scenario: Graph builds from governed Markdown
- **WHEN** the graph index runs over a governed KB containing notes with `sources`, `supersedes`, wikilinks, and semantic sections
- **THEN** the graph rows contain nodes for files and semantic blocks
- **AND** they contain typed edges such as `derived_from`, `supersedes`, `links_to`, and `evidenced_by` where those relations are present in the source pages

#### Scenario: Sidecar can be rebuilt from files
- **WHEN** a file-mode graph sidecar is deleted and the graph index is rebuilt from the same unchanged Markdown files
- **THEN** graph context over the same seed returns equivalent nodes, edges, and provenance
- **AND** no Markdown file needs to be modified to recover the graph

#### Scenario: Store-mode graph rows follow their page's derivation intent
- **WHEN** a store-mode governed write changes a page's links
- **THEN** the page bytes and the page's derivation intent commit in one transaction
- **AND** graph context that starts after the write returns shows the new edges without a watcher event or repair, or answers with the derived-behind notice

#### Scenario: Store-mode graph rows can be re-derived from the store
- **WHEN** an operator rebuilds the graph rows of a store-mode vault
- **THEN** the rebuild derives them from the store's page bytes
- **AND** the result equals the rows the writes committed, apart from write-time and write-order columns

#### Scenario: Restricted store reads retain scalar admission parity
- **WHEN** a restricted caller reads a stored graph after a commit, on process start or during an owner pass
- **THEN** batch admission equals scalar admission for selectors, exclusions, purposes, grants, connector ceilings and tombstones, except for the differences and exceptions of the requirement "A restricted read equals the vault without the pages withheld from the reader"
- **AND** container, bridge, RAW and unnameable-caller cases, and pages whose facts are not simple, retain the scalar chain
- **AND** a page with a pending derivation, a page in the pending lineage set (the pages that a commit marks pending under the sensitivity propagation change), and an inheriting page whose row fails its proof are absent
- **AND** the differences are six effects: more visible hits for a search, no rank in store mode for a page that matched a search only through the text of a withheld child, a refusal when a deadline cuts a read, absence while a derivation is pending, absence of an inheriting page until the scope-set pass re-derives it (and of every page after a release upgrade or policy-document edit under a sensitivity selector, and of a page derived while the policy was blocked), and absence for up to ten minutes of a page whose access cannot be resolved for a moment
- **AND** an ordinary page uses versioned selector facts, or a stored scope set that passes its currency proof, bound to the same snapshot's canonical page hash
- **AND** a part, frame or inheriting page whose stored scope set fails its proof is withheld until the store derives its row again, and is never evaluated from its own subject alone
- **AND** a withheld homonym changes link resolution exactly as the corpus-wide scalar algorithm does, whether the reader re-resolves the link or resolves it for the view from stored link candidates
- **AND** file-mode answers remain unchanged

### Requirement: Explicit Relationship Vocabulary
The graph SHALL consume the portable core and governed vault-extension relation
registry rather than a duplicated relation enum. Accepted typed edges SHALL
retain origin and source provenance and SHALL NOT store authority or confidence
floats on notes. Explicit unknown relation observations SHALL be retained as
unregistered derived edges for audit and later re-resolution, but SHALL NOT be
accepted into normal traversal or assigned a family, inverse, direction, or
epistemic meaning until registered.

#### Scenario: Relationship provenance is returned
- **WHEN** a graph edge is derived from a note's frontmatter, semantic unit, or body
- **THEN** graph lookups return its raw and canonical relation identity, source path, origin method, and source anchor or span when available
- **AND** the relation can be traced back to the file content that produced it

#### Scenario: Unsupported relation label is not persisted
- **WHEN** an explicit typed location contains an unrecognized optional relation label
- **THEN** the graph persists its raw observation and provenance with `registry_status="unregistered"`
- **AND** indexing continues while normal traversal excludes that edge from accepted typed semantics

### Requirement: Read-Only Graph Context Surface
The system SHALL expose a read-only `graph_context` operation through the single command registry on MCP, REST, and CLI. The operation SHALL accept a path or query seed plus bounded traversal controls such as depth, relation-type filters, node-type filters, and caps. The response SHALL include seed nodes, related nodes, edges, provenance, graph availability, and explicit truncation entries whenever caps omit content.

#### Scenario: Graph context returns a bounded neighborhood
- **WHEN** `graph_context` is called for a note with depth `1`
- **THEN** it returns the seed note, directly related nodes, typed edges, and provenance
- **AND** no files under the vault are created, modified, moved, or deleted

#### Scenario: Graph context is exposed consistently
- **WHEN** the command registry is inspected
- **THEN** `graph_context` is available as an MCP tool, `/api/graph_context` REST route, and CLI subcommand
- **AND** all three surfaces call the same leaf function

### Requirement: Relation Suggestions Are Propose-Only
The system SHALL expose relation suggestions as proposal output, not durable accepted facts. `suggest_relations` SHALL accept an existing path or draft title/body and return candidate edges with relation type, method, evidence paths/spans, and explanation text. It MUST NOT write Markdown, mutate the graph sidecar as accepted state, change supersession fields, or change `find` ranking.

For an existing path, a candidate that the relation queue holds open SHALL carry
`review` with the queue's `ref`, `fingerprint` and `source_content_hash`,
computed as relation acceptance computes them; any other candidate SHALL carry
none. Computing `review` MUST NOT write. When the queue cannot confirm a
candidate, the response SHALL add a warning and SHALL NOT let the missing
`review` stand for an empty queue.

#### Scenario: Suggestions do not mutate the vault
- **WHEN** `suggest_relations` is called for an existing note
- **THEN** it returns candidate typed relations with evidence
- **AND** no file under the vault is created, modified, moved, or deleted

#### Scenario: Embeddings unavailable still yields deterministic suggestions
- **WHEN** embeddings are disabled or unavailable
- **THEN** `suggest_relations` still returns deterministic candidates from wikilinks, frontmatter, shared sources, and entity mentions when available
- **AND** embedding-based candidates are omitted with an availability indication rather than causing the operation to fail

#### Scenario: A queued candidate carries the fields that accept it
- **WHEN** `suggest_relations` is called for an existing note and the relation queue holds one of its candidates open
- **THEN** that candidate carries `review` with the queue's ref, fingerprint and source content hash
- **AND** `connect_memory(operation="accept-relation")` with those values is not refused for drift

#### Scenario: A candidate the queue has decided carries no review
- **WHEN** the queue has dismissed a candidate or the page already holds its edge
- **THEN** a `suggest_relations` candidate for that pair carries no `review`

#### Scenario: A failed queue lookup is visible
- **WHEN** the relation graph is not current, or the queue cannot confirm a shown candidate
- **THEN** the response adds a `warnings` entry that names the lookup and the class of its failure, not its message
- **AND** the candidates are still returned, without `review` for the unconfirmed ones

#### Scenario: A candidate the queue leaves out on purpose is not a failed lookup
- **WHEN** a suggestion generator proposes a pair that the page already authors
- **THEN** the candidate carries no `review` and the response adds no lookup warning

### Requirement: Model-Backed Graph Suggestions Respect Pure Substrate
Any model-backed relation, contradiction, polarity, or claim-classification path SHALL be optional, default-off, and soft-failing. Such paths SHALL be labelled as measurement and SHALL only propose candidate edges for review; they MUST NOT author note text, auto-accept relations, auto-supersede notes, or run as a server-side reasoning agent.

#### Scenario: Default graph indexing uses no reasoning model
- **WHEN** the graph sidecar is built with default configuration
- **THEN** graph indexing uses deterministic extraction and available measurement sidecars only
- **AND** no generative or reasoning model is invoked

#### Scenario: Optional model failure does not break graph context
- **WHEN** optional model-backed relation suggestion is enabled but the model cannot load
- **THEN** graph context remains available from deterministic graph data
- **AND** the response reports the optional suggestion path as unavailable

### Requirement: Structural Relation Suggestions From Authored Semantic Units

`suggest_relations` SHALL return deterministic structural candidates derived
from authored semantic units held in the typed graph sidecar, in addition to the
existing wikilink, frontmatter-source, shared-source and embedding-proximity
candidates. The structural methods SHALL be `unit_relation_lift`,
`shared_open_question`, and `shared_resolution_target`. Every structural
candidate SHALL name a page-level target and SHALL carry a relation type, a
method, and evidence. The operation MUST NOT write Markdown, mutate graph edges,
change supersession fields, or change `find` ranking.

#### Scenario: A typed unit relation is lifted to a page-level proposal

- **WHEN** a page carries a semantic unit whose `relations` metadata names a registered relation kind and target, and the page holds no page-level edge of that kind to that target
- **THEN** `suggest_relations` returns a `unit_relation_lift` candidate proposing that authored kind to that target
- **AND** no file under the vault is created, modified, moved, or deleted

#### Scenario: A plain relation bullet is not lifted

- **WHEN** a page expresses a relation as a plain relation bullet inside a block body, which already produces a page-level edge
- **THEN** `suggest_relations` returns no `unit_relation_lift` candidate for that relation

#### Scenario: An already promoted unit relation is not lifted again

- **WHEN** a page carries a typed unit relation and also a page-level edge of the same relation type to the same target
- **THEN** `suggest_relations` returns no `unit_relation_lift` candidate for that relation type and target

#### Scenario: Pages sharing an open question are proposed as related

- **WHEN** two pages each carry a semantic unit that is an open question with the same normalized question text
- **THEN** `suggest_relations` returns a `shared_open_question` candidate from each page to the other

#### Scenario: Pages answering the same target are proposed as related

- **WHEN** two pages each carry a unit-level `answers` or `resolves` edge to the same target
- **THEN** `suggest_relations` returns a `shared_resolution_target` candidate from each page to the other

### Requirement: Question Recall Spans Both Indexed Unit Axes

Structural question matching SHALL select question units from both the unit-kind
axis and the unit-category axis, so that a rich open-question block, a
rich open-question block carrying a category override, and a compact question
observation all participate. The selection SHALL use separately indexed branches
rather than a disjunction across the two columns. Question text SHALL be
normalized identically on both sides of the comparison; that normalization is
ASCII-only case folding plus removal of trailing question marks, and those
limits SHALL be treated as deterministic recall limits rather than defects.

#### Scenario: All three question forms match one another

- **WHEN** one page carries a rich open-question block, a second carries a rich open-question block with a category override, and a third carries a compact question observation, all with the same question text
- **THEN** each page receives a `shared_open_question` candidate naming both of the others

#### Scenario: Case and trailing question marks do not prevent a match

- **WHEN** two pages carry the same ASCII question text differing only in letter case and a trailing question mark
- **THEN** the two pages receive a `shared_open_question` candidate for each other

#### Scenario: A non-ASCII case difference is not normalized away

- **WHEN** two pages carry question text differing only in the case of a non-ASCII letter
- **THEN** no `shared_open_question` candidate is returned for that pair

### Requirement: Structural Suggestions Share One Snapshot And Soft-Fail

All structural generators for one page SHALL read the typed graph sidecar
through a single validated read snapshot. When that snapshot is unavailable,
`suggest_relations` SHALL return zero structural candidates, SHALL still return
its deterministic non-structural candidates, and MUST NOT raise. Each structural
generator SHALL issue a bounded, constant number of sidecar queries independent
of corpus size.

#### Scenario: Unavailable sidecar still yields deterministic suggestions

- **WHEN** the graph read snapshot is unavailable and `suggest_relations` is called for a page carrying wikilinks and typed unit relations
- **THEN** the wikilink candidates are returned, no structural candidate is returned, and no error is raised

#### Scenario: Query count does not grow with the corpus

- **WHEN** `suggest_relations` runs against a two-page corpus and against a corpus of two hundred additional matching pages
- **THEN** the number of sidecar queries issued is the same in both cases

### Requirement: Structural Candidates Aggregate And Are Bounded

Each structural generator SHALL emit at most one candidate per pair of proposed
relation type and target, folding every contributing match into a list inside
that candidate's evidence. Each generator SHALL emit a bounded number of
candidates per page, and each candidate SHALL fold a bounded number of matches
into its evidence. Repeated calls over an unchanged corpus SHALL return
identical candidates.

#### Scenario: Two matches between the same pair yield one candidate

- **WHEN** two pages share two distinct open questions
- **THEN** exactly one `shared_open_question` candidate is returned for that pair, and its evidence lists both questions

#### Scenario: Two authoring units yield one lift candidate

- **WHEN** two semantic units on one page each author the same relation kind to the same target, and no page-level edge of that kind exists
- **THEN** exactly one `unit_relation_lift` candidate is returned, and its evidence lists both authoring units

#### Scenario: A large matching corpus stays bounded

- **WHEN** two hundred pages each carry the same open question as the requested page
- **THEN** at most three `shared_open_question` candidates are returned

#### Scenario: Folded evidence is capped and the total stays honest

- **WHEN** two pages share more open questions than one candidate's evidence may carry
- **THEN** the candidate's evidence lists the capped number of matches and separately reports the true total

#### Scenario: Two co-participation methods do not propose the same edge twice

- **WHEN** two pages both share an open question and both answer the same target, so `shared_open_question` and `shared_resolution_target` would each propose `relates_to` to the same page
- **THEN** exactly one structural candidate is returned for that relation type and target

### Requirement: Structural Evidence Identifies The Driving Unit

A structural candidate whose evidence is derived from a page other than the
candidate's source page SHALL include that other page's semantic unit identity —
its unit reference, its anchor, and the relation kinds it used where applicable.
A dismissed candidate SHALL therefore resurface with a different fingerprint
when the page that produced its evidence changes, even while the source page
remains byte-identical.

#### Scenario: Dismissal expires when the other page changes

- **WHEN** a `shared_open_question` candidate is dismissed and the other page's question unit is then re-anchored while the source page stays byte-identical
- **THEN** the candidate reappears in the relation queue with a different fingerprint

#### Scenario: Lift evidence names its authoring unit

- **WHEN** a `unit_relation_lift` candidate is returned
- **THEN** its evidence names the authoring unit's unit reference and anchor, the authored relation label, and the resolved relation family

### Requirement: Structural Generators Are Ordered Ahead Of Wikilink Suggestions

Structural generators SHALL be invoked before the wikilink, frontmatter-source,
shared-source and embedding-proximity generators, and those four SHALL retain
their existing order relative to one another. Because the response is truncated
at the requested limit, this ordering is a budget: an author-written typed
relation is the highest-evidence signal available and SHALL NOT be displaced by
unbounded body-wikilink candidates, which are the lowest-cost to regenerate on a
later read.

#### Scenario: A link-heavy page still yields its structural candidates

- **WHEN** a page carries more body wikilinks than the requested limit and also carries a typed unit relation with no page-level counterpart
- **THEN** the response still contains the unit-relation-lift candidate

#### Scenario: Candidate order places structural candidates first

- **WHEN** `suggest_relations` returns candidates from every generator for one page
- **THEN** every first structural candidate appears before the first wikilink candidate
- **AND** the first wikilink, frontmatter-source, shared-source and embedding-proximity candidates remain in that relative order

### Requirement: Registry changes rebind derived edges without a Markdown census

The graph synchronizer SHALL make `epoch_writes` recognize the exact protected relation-registry target and internally inject a graph generation floor and full-scope checkpoint around caller-supplied registry YAML. Registry callers MUST NOT append epoch files manually. One full-marker convergence dispatcher shared by live post-guard synchronization and `index_sync` deferred drain SHALL publish a new derived snapshot by re-resolving stored raw observations when the graph registry hash differs and schema, source freshness, instance identity, generation, and prior registry hash proofs hold; otherwise it SHALL run the existing recoverable full rebuild. Before dispatch, it SHALL sample the settled epoch and observed marker generation while holding the canonical mutation boundary, leaving pre-commit debt untouched when that boundary is busy. Rebind SHALL preserve edge keys, endpoints, raw labels, exact review-evidence inputs, source provenance, and unrelated metadata while updating registry-derived fields atomically. Successful rebind or rebuild SHALL acknowledge the checkpoint and compare-and-swap clear only the observed full marker. It MUST NOT parse or rewrite every Markdown page while the registry writer boundary is held. Startup and reconcile SHALL use the same dispatcher for a committed unacknowledged registry epoch even if no worker was registered before a process stop.

#### Scenario: Alias registration activates historical raw edges
- **WHEN** a current source graph contains unregistered raw `applies_to` edges and a registry with alias `applies_to` is committed
- **THEN** a derived rebind changes only the registry-derived fields for those edges and publishes one coherent current snapshot
- **AND** page content, source hashes, edge keys, endpoints, and provenance remain unchanged

#### Scenario: Unsafe rebind falls back visibly
- **WHEN** the previous graph is stale, has an incompatible schema, or does not carry the expected prior registry hash
- **THEN** the system does not publish a partially rebound graph
- **AND** it reports or schedules the existing recoverable full rebuild state

#### Scenario: Pre-commit full marker cannot race the registry batch
- **WHEN** the durable full marker is enqueued before canonical registry bytes are replaced
- **THEN** the convergence dispatcher cannot begin rebind or rebuild until it obtains the canonical mutation boundary and observes a settled epoch
- **AND** a successful publication compare-and-swap clears only the marker generation it covered, so newer graph debt survives

#### Scenario: Registry epoch survives every crash cut
- **WHEN** a caught failure occurs before the canonical commit point, an abrupt stop occurs during ordered floor/registry/checkpoint publication, the completed batch stops before worker registration, or private graph publication is interrupted
- **THEN** the caught failure rolls back registry and epoch, while an abrupt mid-batch newer-floor/older-checkpoint cut is classified recoverable rather than current
- **AND** every durable post-registry cut converges through rebind or full rebuild and acknowledges only a coherent snapshot carrying the committed registry hash

### Requirement: Relation filtering expands aliases, families, and replacements coherently

Every graph-backed relation filter SHALL resolve aliases to canonical identity, include extension descendants when a core family is selected, and expand valid acyclic deprecation chains only from their active terminal survivor to deprecated predecessors. A deprecated-key filter SHALL remain limited to that key's own observations and report both immediate replacement and terminal active survivor without pulling in successor observations. Explain and debug output SHALL preserve existing `matched_via="relation_type"` and `matched_via="parent_relation"`, add `matched_via="replacement"` for predecessor matches, and report alias normalization separately as requested and resolved relation identity while preserving stored raw and canonical fields. Match precedence SHALL be exact relation type, replacement, then parent family. Inverse metadata MUST NOT create an edge that was not authored or deterministically derived by an existing rule.

#### Scenario: Exact and family filters agree on one extension edge
- **WHEN** a stored `vault.applies_to` edge has parent `relates_to`
- **THEN** an exact extension filter and a core-family filter can each return it
- **AND** their match provenance distinguishes exact identity from family roll-up

#### Scenario: Replacement expansion reaches historical keys
- **WHEN** an active extension replaces a deprecated extension
- **THEN** filtering by the active extension can return both sets of observations while filtering by the deprecated key returns only its own
- **AND** replacement expansion does not overwrite their stored identities

### Requirement: Relation review queue assembly is graph-native and bounded

The batched relation-review queue SHALL assemble activation eligibility, coverage, deterministic structural candidates, authored-edge suppression, placeholder suppression, stable source ordering, and bounded source groups from one validated graph snapshot. The graph SHALL persist every versioned input needed to reproduce the exact public evidence object, ref, signal version, and fingerprint for each graph-representable deterministic generator, including raw authored body-wikilink target spelling and an internal occurrence order/location needed to select the same occurrence. Internal parity fields MUST NOT alter the public evidence shape. One queue request MUST NOT walk or parse the Markdown corpus, invoke embedding or model scoring, reconstruct the graph, or acquire the Markdown writer boundary. It SHALL preserve unchanged review identity and dismissal behavior, report coverage and truncation honestly, and leave embedding-proximity discovery available only through the explicit per-page suggestion operation.

#### Scenario: Small queue limit does bounded work at vault scale
- **WHEN** a current graph represents 3,600 eligible synthetic pages and the relation queue requests five source groups
- **THEN** candidate assembly uses one graph snapshot and a fixed number of indexed queries, beside one key-ordered query for each block of 500 pages that lists the pages
- **AND** a block query visits only the rows of its own block
- **AND** it performs zero full-vault Markdown parses and zero corpus cosine searches

#### Scenario: Concurrent mutations do not serialize the queue read
- **WHEN** mutation requests are active while a relation queue read begins
- **THEN** the queue reads a coherent published snapshot without taking the mutation boundary
- **AND** legitimate mutation-busy outcomes elsewhere do not force the queue into a corpus fallback

#### Scenario: Unavailable graph returns a typed state
- **WHEN** no current validated graph snapshot is available
- **THEN** the queue returns bounded `warming`, `pending`, or `unavailable` state with retry guidance and no candidate groups
- **AND** it does not fall back to a Markdown census or embedding work

#### Scenario: Indexed candidates preserve review fingerprints exactly
- **WHEN** an unchanged synthetic corpus is evaluated by the pre-change deterministic generators and by the graph-native batch
- **THEN** every candidate's public evidence object, stable ref, signal version, fingerprint, ordering, and dismissal visibility are byte-for-byte equivalent
- **AND** a body-wikilink candidate retains its authored target spelling and first-occurrence behavior while its public evidence remains exactly `source_path` plus `target`

#### Scenario: A read that was cut short says why
- **WHEN** the time of the call ends before the queue can answer, or the access rules change while its pages are judged
- **THEN** the queue returns `warming` with no candidate groups, names that reason and offers a retry at once
- **AND** it does not say that the graph is being rebuilt

### Requirement: Relation review decisions revalidate one hinted source

Each relation queue group and item SHALL carry its source path and content hash, and a decision by reference SHOULD echo that path. A hinted decision SHALL rederive and validate candidates only for that source page, the graph snapshot, the review fingerprint, and the content hash where required. A hintless request SHALL search only the bounded queue prefix; if no exact ref is found there, it SHALL refuse as `epistemic-inbox` says and SHALL NOT widen work or scan Markdown.

#### Scenario: Hinted acceptance stays page-local
- **WHEN** an agent accepts a current queue item with its ref, fingerprint, source path, page hash, and audit reason
- **THEN** the server rereads at most that source page before the governed edit
- **AND** it refuses drift without examining unrelated Markdown pages

#### Scenario: Legacy ref-only triage is bounded
- **WHEN** an existing client triages a relation ref without a source-path hint
- **THEN** the server resolves it only if it occurs in the bounded current queue prefix, and otherwise refuses as `epistemic-inbox` says
- **AND** it performs no activation census, full-vault candidate generation, Markdown walk, or embedding work

#### Scenario: Hintless ref outside the bounded prefix requires refresh
- **WHEN** a pre-upgrade ref identifies a deterministic candidate outside the current bounded prefix or a retired embedding-proximity candidate and no source hint can resolve it safely
- **THEN** the server refuses as `epistemic-inbox` says and preserves any recorded review state
- **AND** it does not scan the corpus, widen the queue, or recompute embeddings to recover the proposal

### Requirement: An inherited graph sidecar is proved once per identity

A public graph reader that cannot use the exact live checkpoint SHALL NOT repeat
the source-bytes proof while nothing it depends on has changed. The system SHALL
remember the proof's verdict per sidecar, keyed by the sidecar's stored
metadata, its file identity, and the current recall projection identity. A
change to any of them SHALL require a new proof. A proof that raised SHALL NOT
be remembered. A remembered verdict SHALL NOT bypass the checks that precede
the proof: schema, registry, policy, read barrier, graph_sync acknowledgement,
projection identity, and external-pending.

Status and readiness probes SHALL NOT run the proof. They SHALL report the
remembered verdict, or `unproven` when no verdict covers the current identity.
At most one proof SHALL run per sidecar at a time. A blocking reader that
finds a proof running SHALL wait for it and reuse its verdict rather than
start a second proof. In a one-shot process, graph recall SHALL prove inline
when no proof is running, so a lone cold reader keeps the graph lane. In a
managed service, graph recall SHALL NOT run the proof on the request thread:
when no proof is running it SHALL start one background proof of the sidecar.
Graph recall SHALL NOT wait on a running proof: it proceeds without the graph
lane for that request and reports that lane as degraded. A find with a relation
filter is a blocking reader in either process, because it cannot answer without
the graph lane. The graph drain SHALL act on a
declined verdict by scheduling one whole-vault rebuild through the existing
marker path, and SHALL NOT re-prove the sidecar on each pass.

#### Scenario: Repeated availability over an inherited sidecar proves once

- **WHEN** a process opens a graph sidecar published by an earlier process lineage and checks availability repeatedly with no change to the sidecar or the corpus
- **THEN** the source-bytes proof runs once and later checks return its verdict

#### Scenario: A changed identity is proved again

- **WHEN** the sidecar or the recall projection identity changes after a verdict was remembered
- **THEN** the next public read does not use the remembered verdict

#### Scenario: The drain schedules one rebuild for a declined proof

- **WHEN** the proof over an inherited sidecar declines and the drain runs repeated passes while the rebuild is held
- **THEN** exactly one whole-vault rebuild is queued and the sidecar is proved at most once

#### Scenario: Readiness never proves

- **WHEN** readiness or coordination status is read for an inherited sidecar no proof has covered
- **THEN** the proof does not run and the graph state is reported as `unproven`

#### Scenario: Graph recall is bounded

- **WHEN** graph recall runs while another reader's proof of the inherited sidecar is in flight
- **THEN** recall returns without the graph lane, reports `graph` as degraded, and no second proof starts

#### Scenario: A lone cold reader keeps the graph lane

- **WHEN** graph recall runs in a one-shot process over an inherited sidecar no proof has covered and no proof is running
- **THEN** recall proves the sidecar inline once, remembers the verdict, and serves with the graph lane

#### Scenario: A managed request never pays the proof

- **WHEN** graph recall runs in a managed service over an inherited sidecar no proof has covered and no proof is running
- **THEN** recall starts one background proof, returns without the graph lane, and reports `graph` as degraded
- **AND** the next recall after that proof finishes uses its remembered verdict and serves with the graph lane

### Requirement: A Records link value names its page by its path whenever the writer can see it

A Records or Planning `link` value that names an existing page by vault path SHALL resolve through the path and the page's own identity, without a vault index. The duplicate-identity check SHALL run over the borrowed corpus, or over a cold walk that reads the whole vault; only when the walk stops at its cap SHALL the page's own identity be accepted without it.

#### Scenario: A path resolves on a vault larger than the cold walk

- **WHEN** the corpus cannot be borrowed and the vault holds more pages than the cold walk reads
- **THEN** a `link` value naming an existing page by its vault path is stored as that page's memory reference

#### Scenario: A path to a page with a duplicated identity stays as written

- **WHEN** the cold walk reads the whole vault and another page holds the same identity as the page a path names
- **THEN** the value is stored as written with a warning

### Requirement: A link warning never calls an unchecked value missing

A write SHALL say that a `link` value names no page only when a complete index found no visible target. When no complete index could answer, the warning SHALL say that the value could not be checked now. A value naming a page without an identity SHALL be kept as written with a warning that says so.

#### Scenario: An unchecked value is not called missing

- **WHEN** no index can answer for a bare title at write time
- **THEN** the value is stored as written and the warning says it could not be checked now

### Requirement: The relation census reports link health

The census SHALL count resolved links by page pair in the caller's graph view. Other links count by source page and spelling. Several matches are ambiguous. A match without an edge or a Records or Planning path is unresolved. The rest are forward references.

It SHALL report resolved links per page, overlapping written and derived counts, orphan and isolated rates, inbound coverage for entity pages and collection manifests, and referrer counts per forward-reference target.

#### Scenario: A repaired link moves the counts

- **WHEN** a link names no page, the page is then created, and the graph rebuilds
- **THEN** the next census reports one fewer forward-reference pair and one more resolved pair

### Requirement: Census counts name their source and show unknown

Each census count SHALL name the graph generation it read, and page classes SHALL come from registry attributes. A count that the census could not compute SHALL be reported as unknown with its reason, never as zero.

#### Scenario: An unreadable count is unknown

- **WHEN** stored edges do not record which resolution stage chose their targets
- **THEN** the census reports the count of links resolved by alias as unknown and gives the reason

### Requirement: A page derives a connection to each Entity it names without a link

For each unlinked Entity name in prose, the graph SHALL derive one `mentions` edge with origin `name_mention` from the first matching unit or its page. It SHALL use the longest exact title or alias and match one-word names in their NFC-normalised case. An ambiguous longest match SHALL yield no edge, and no shorter match SHALL replace it. It SHALL exclude the page's own Entity and any Entity it already links. Page text SHALL remain unchanged.

#### Scenario: A plain-text name becomes a labelled connection

- **WHEN** a note's body names `Harbour Supply Co`, the exact title of an active Entity, without a link
- **THEN** after the note derives, the graph holds one `mentions` edge from the note to that Entity with origin `name_mention`
- **AND** the note's bytes are unchanged

#### Scenario: An ambiguous or linked name derives no connection

- **WHEN** a note names `Marin`, which two active Entities list as an alias, and names `Kestrel`, an active Entity, in prose while it links `Kestrel` elsewhere in its body
- **THEN** the graph holds no `name_mention` edge for either name

### Requirement: Text that a model extracted from media derives no mention

An image, audio or video companion page SHALL derive no name mention from the text that a model extracted, which the sidecar's own boundaries locate. The page's caption and the owner's notes SHALL still derive. A legacy page with no ownership boundary SHALL derive none. The graph rows, the lexical candidate terms and a name walk's check SHALL read that text through one function, in both modes.

#### Scenario: A screenshot's text names an Entity and its caption names another

- **WHEN** an image companion page names Entity A in its extracted text and Entity B in its caption, and an authored note names Entity A
- **THEN** the graph holds an edge from the note to A and an edge from the companion page to B
- **AND** the graph holds no edge from the companion page to A
- **AND** a name walk for A's title offers the companion page no candidate key

### Requirement: A table header row derives no mention

The cells of a Markdown table's header row SHALL derive no name mention. A cell in the table body and a sentence beside the table SHALL still derive.

#### Scenario: A common word heads a column

- **WHEN** an Entity is titled `Surface`, a note holds a table whose header cell is `Surface`, and the note also holds the sentence `Surface check passed.`
- **THEN** the graph holds one edge from the note to the Entity, whose first line is the sentence's line
- **AND** a note that holds only the table has no edge to the Entity

### Requirement: An Entity page can keep its names out of mention derivation

An Entity page's frontmatter field `name_mentions` SHALL be `derive` by default, or `skip`. The titles and aliases of a `skip` Entity SHALL derive no mention. Setting the field SHALL end the Entity's derived edges, and removing it SHALL restore them, in both modes.

#### Scenario: An owner sets the field and then clears it

- **WHEN** an active Entity page sets `name_mentions: skip`, and later drops the field
- **THEN** the graph holds no `name_mention` edge to that Entity while the field says `skip`
- **AND** the graph holds the edges again once the field is gone

### Requirement: The connection follows the Entity's names

When an Entity is created, renamed, retired or removed, or its aliases change, the graph SHALL re-derive affected pages. It SHALL use existing name dependencies and lexical candidates for matches whose eligibility changed.
One derivation batch SHALL re-derive at most 20 such pages. It SHALL keep the rest as durable pending work, keep serving reads meanwhile, and report that work as pending until it runs.

#### Scenario: A new Entity connects to the notes that already named it

- **WHEN** two notes name `Oriel Tannery` in prose, and later an Entity titled `Oriel Tannery` is created
- **THEN** once derivation has run (in store mode, once the drain has run the Entity's walk), both notes hold a `name_mention` edge to the new Entity

#### Scenario: A name that becomes ambiguous loses its connection

- **WHEN** a note holds a `name_mention` edge for `Marin`, and a second Entity gains the alias `Marin`
- **THEN** once derivation has run, the note holds no `name_mention` edge for `Marin`

#### Scenario: A large backlog is queued, not dropped

- **WHEN** a new Entity's title appears in more pages than one derivation batch re-derives
- **THEN** the batch re-derives the bound and keeps the rest as pending work that survives a restart
- **AND** reads keep serving, and status reports the pending work until it runs

### Requirement: An Entity's inbound read reports mentions that are still pending

While name work runs for one of an Entity's current names, or for a name that its own change started, the Entity's inbound read SHALL report `pending` and serve the mentions that exist.
In store mode, once that work has failed on a page, the read SHALL report `incomplete` instead, until a step gets past that page. Each state SHALL carry an outcome that says so.
A restricted reader SHALL hear either state only for work that an Entity it may see started or restarted.

#### Scenario: The mention list says it is still being built

- **WHEN** a new Entity's title appears in more pages than one derivation batch re-derives, and an agent reads the Entity's inbound links
- **THEN** the derived mentions report the state `pending` and list the mentions that exist
- **AND** once the pending work has run, the same read reports the state `available`

#### Scenario: A walk that keeps failing says the list may be incomplete

- **WHEN** in store mode the name work for an Entity's title fails on a page and waits for its retry, and an agent reads the Entity's inbound links
- **THEN** the derived mentions report the state `incomplete`, say that some pages could not be checked yet, and list the mentions that exist

### Requirement: The connection derives with its page's other graph rows

In store mode the `name_mention` edges of a page SHALL derive in the same derivation drain batch as the page's other graph rows, from the intent that the page's write commits.
File mode and store mode SHALL derive equal `name_mention` rows for the same bytes and the same Entity names.

#### Scenario: Both modes agree

- **WHEN** pages and Entities are written in store mode, and a file-mode graph is rebuilt from the same bytes
- **THEN** the two graphs hold the same `name_mention` edges, including after an Entity title change

### Requirement: Readers label a derived mention and never count it as a link

Edge reads, inbound links, recall connections and graph context SHALL carry each derived edge's origin.
Find ranking, find's graph hits and referent corroboration SHALL read no edge whose origin is in `DERIVED_ORIGINS`.
The census SHALL count `name_mention` edges on their own, outside the authored and plain-link shares.
The `orphan_entity` audit SHALL count only body and frontmatter wikilinks as inbound links, and SHALL report Entities that are only mentioned as their own count.

#### Scenario: Inbound links show where a connection came from

- **WHEN** an agent reads the inbound links of an Entity that one note links and another note only names
- **THEN** both notes are listed, and the second carries origin `name_mention`

#### Scenario: A mention gives find no hit and a referent no corroboration

- **WHEN** a note that matches a query names an Entity in prose, and the Entity's own page matches nothing in the query
- **THEN** find returns no hit for the Entity
- **AND** a referential question that the note answers reads no corroboration for the Entity from the mention

### Requirement: Deriving mentions stays cheap

The derivation SHALL read the Entity names as one input built once per pass or commit, with no model call. Deriving a page SHALL read no other page; a name walk step SHALL read only the candidate pages it checks, within its bound.
A recall connections read SHALL fetch at most a bound of admitted derived edges per seed and direction: the first in neighbour order that the reader may see. A task lead whose derived edges pass that bound SHALL say that its omitted count is a floor.

#### Scenario: A page derives from its own bytes and the name index

- **WHEN** a page's graph rows derive
- **THEN** the derivation reads that page and the shared Entity name index, and no other page

#### Scenario: An Entity named in many pages costs its connections read a bounded share

- **WHEN** an Entity that thousands of pages name is a seed of a recall connections read
- **THEN** the read fetches no more of its derived edges than the bound, and serves from those
- **AND** a task lead that went past the bound carries `links_truncated: true` beside its omitted count

#### Scenario: Withheld mentions leave a restricted reader's share unchanged

- **WHEN** pages that a restricted reader may not see name an Entity, and they come first in neighbour order
- **THEN** the reader's connections read serves the same mentions of the Entity as before those pages existed, while the read finishes within its budget

### Requirement: A derived mention discloses no more than a shared name

A restricted reader SHALL see a `name_mention` edge only when edge admission admits both ends.
A wikilink SHALL count as linking every page it can resolve to for some reader, so a withheld page that shares the Entity's name changes no stored row.
A restricted reader MAY infer that another Entity shares the name from a page that names a visible Entity without an edge, and a lower bound on withheld mentions from a connections read cut short by its budget. It SHALL learn nothing more.

#### Scenario: A withheld homonym changes no stored row

- **WHEN** a note links `[[Flint Registry]]` and names it, and a withheld page has the file name `Flint Registry`
- **THEN** the graph holds no `name_mention` edge from the note to the Entity
- **AND** a restricted reader sees the same edges as before the withheld page existed

#### Scenario: A withheld Entity stays withheld

- **WHEN** a restricted reader reads the inbound links of a note that names an Entity the reader may not see
- **THEN** the reader sees no edge to that Entity

### Requirement: Withheld mentions cost a restricted reader a bounded seek

A recall connections read SHALL seek an Entity's derived edges until it has enough or its read budget runs out, and a read that stops SHALL serve the mentions it admitted. A task-links read for an unrestricted caller that stops SHALL mark the seed truncated. A restricted read that stops SHALL carry no mark, because a mark would disclose how many withheld mentions exist, so it MAY serve fewer mentions than the reader may see.

#### Scenario: A task-links read that runs out of budget reads as truncated

- **WHEN** an unrestricted caller's task-links read runs out of its read budget while it seeks an Entity's derived edges
- **THEN** the read serves the mentions it admitted
- **AND** a task lead for the Entity carries `links_truncated: true` beside its omitted count

#### Scenario: A restricted read that runs out of budget carries no mark

- **WHEN** a restricted reader's connections read runs out of its read budget while it seeks past withheld mentions
- **THEN** the read serves the mentions it admitted, with no mark that more exist
