# release-gate Specification

## Purpose
Define the release plane that decides, per item and audience, how much content a read may disclose along an ordered ladder from none to full. It covers fail-closed audience resolution, single-use content-bound escalation tokens, a terminal secret scrubber on every surface, and release decisions over derived structures, errors, counts, provenance and write targets.

## Requirements

### Requirement: Disclosure ladder and single per-level projector

The release plane SHALL support the ordered disclosure ladder L0 none, L1 notice, L2
constraint, L3 abstract, L4 bridge-approved abstraction, L5 fixed bounded excerpt, and
L6 full permitted representation. L4 SHALL NOT use the legacy redacted-excerpt
projector. It SHALL emit only the canonical abstraction carried by an exact approved,
non-stale bridge whose bound dependency identity/content hash verifies; missing,
conflicting, or stale bridge authority lowers/fails closed and MUST NOT fall back to a
source excerpt. L5 SHALL use only the canonical fixed `_excerpt_of` transform defined by
the active projector schema. L6 SHALL expose the full governance-permitted
representation, subject to the mandatory terminal secret scrubber.

A single registered per-level projector SHALL be the only path from any candidate (hit,
page, pack element, unit, or Markdown companion) to a wire representation. Ranking
signals, graph seed provenance, relation-match annotations, matched units, supersession
pointers, and parent references SHALL appear only at L5-L6 and SHALL be stripped at
every level when they name a sub-notice item. Lower-level textual projections apply only
to Markdown/page or explicitly registered companion representations. Dataset rows/
aggregates/profile, Records values/reductions, media bytes, and frame pixels remain
L6-or-missing because this change registers no lower structured projector. Any content-
returning representation without an exact registered projector SHALL fail closed.

#### Scenario: L4 is an approved abstraction and never an excerpt

- **WHEN** a Markdown item resolves at L4 with an exact current bridge approval
- **THEN** the projector emits only the bridge-approved canonical abstraction and no
  bounded/raw source excerpt, path, provenance, or hidden dependency field

#### Scenario: Stale L4 bridge does not fall back to redaction

- **WHEN** the L4 bridge or any bound dependency identity/hash is missing, conflicted, or
  stale
- **THEN** release lowers/fails closed and MUST NOT invoke the former redacted-excerpt
  projector or borrow L5/source text

#### Scenario: Low levels strip metadata oracles

- **WHEN** an item is released at L1
- **THEN** the response carries only its canonical notice/rule/scope projection and no
  score, signal, graph seed, relation match, matched unit, supersession pointer, or path

#### Scenario: Scores only at high levels

- **WHEN** an item is released below L5
- **THEN** no ranking signal or similarity score for it crosses the boundary

#### Scenario: Structured direct representations have no lower projector

- **WHEN** dataset, Records, media, or frame content resolves at L1-L5
- **THEN** that direct representation is the ordinary missing envelope; only a separately
  requested bound Markdown companion may receive its Markdown level projection

#### Scenario: Unregistered surface fails closed

- **WHEN** a content-returning command or representation has no registered projector
- **THEN** it emits no path, title, excerpt, row, byte, or frame, and coverage fails

### Requirement: Decision annotation and request-deterministic counts

Release decisions SHALL be computed over the complete indexed artifact catalog before
any caller-visible selection or reduction, per item, keyed on the caller's canonical
principal, declared purpose, verified authorization session, and active grants. For a
fixed caller, request, policy snapshot, and deterministic runtime configuration, every
public result SHALL be observationally equivalent to running the request against the
caller-visible projected corpus: L0 items and disallowed edges are absent, while L1-L6
items contribute only fields authorized by their level.

Governed retrieval SHALL NOT acquire candidates from a capped raw BM25, vector, rerank,
CLIP, or graph result and filter afterward. It SHALL use an authorization-projection
namespace whose complete key is exactly `(policy_fingerprint,
projector_schema_version, catalog_generation)`. Immutable content identity SHALL be a
row key inside that namespace. Extractor/model versions SHALL be per-lane measurement
subkeys beneath a projection row and MUST NOT alter or alias the namespace key. Each
request SHALL evaluate query-time membership and the per-scope decision over that exact
catalog snapshot and build a request-local authorization map selecting exactly one fixed
canonical projection variant or L0 for every artifact; principal, purpose, session, and
grant identity MUST NOT enter a persistent index or shared hot-cache key.

For each item, namespace construction SHALL enumerate only unique decision outputs
reachable from the finite compiled domain of audience equivalence class, declared/
undeclared purpose class, scope membership, and standing/session-grant levels. It SHALL
materialize at most `MAX_PROJECTION_VARIANTS_PER_ITEM = 256` non-L0 variants. L0 SHALL
have no row and consume no cap. More than 256 unique reachable outputs for any item SHALL
block policy activation with an owner-only diagnostic; no variant may be dropped,
permissively merged, lazily query-generated, or selected by authoring order.

Every row SHALL use
`projection_variant_id = SHA-256("exomem.authorization-projection.v1\\0" || JCS(value))`,
where RFC 8785 `value` contains exactly immutable item identity and content hash,
decision level, canonical closed-registry options, canonical release-strip set,
canonical bridge id plus approved bridge-dependency content hash or `null`, and projector
schema version. Its fixed canonical searchable representation SHALL be L0 absent; L1
notice only; L2 constraint only; L3 abstract only; L4 bridge-approved abstraction only;
L5 `_excerpt_of` the post-provenance/post-release-strip body; and L6 all and only full
permitted search fields after strip policy. A decision missing content required for its
level SHALL lower/fail closed before enumeration and SHALL NOT borrow sibling content.

L5 `_excerpt_of` SHALL compute `text = " ".join(body.split())`; return `text` when it has
at most 600 Unicode code points; otherwise set `prefix = text[:600]`, replace it with the
substring before its last U+0020 when one exists, and return
`prefix + U+0020 + U+2026`. It SHALL be fixed for the item/decision and independent of
query, scorer, requested limit, and text beyond the prefix. An L5 term outside that
excerpt SHALL not acquire the item. Lexical matching,
one fixed vector keyed by `(projection_variant_id, model_version)`, reranking, and search
snippets SHALL consume only that fixed variant; snippets MUST NOT open a query-centered
window over hidden source.

Lexical postings SHALL include every projection variant. BM25 candidate matching,
document frequency, IDF, scoring, and exact top-k SHALL intersect those postings with the
authorization map before any cap. Vector acquisition SHALL score the selected projected-
text embedding rows before its cap; a missing/stale selected embedding SHALL warm or
disable that visible lane and MUST NOT fall back to a raw embedding. Reranking SHALL
receive only selected projected fields and SHALL precede final top-k. CLIP pixels and
keyframes SHALL participate only for artifacts selected at L6, with the authorization
map applied inside the lane before its cap. Each L6 media projection SHALL bind one
immutable measurement row: exactly one untimestamped vector for an image, or one through
forty vectors for a video in strict canonical `frame_timestamp_ms` order. The forty-sample
ceiling SHALL NOT be configurable. The lane SHALL score every authorized sample, return
the parent media item once at its best score, and bind the earliest best frame timestamp.
Below L6, image/video recall SHALL use only
an authorized textual companion projection, or exclude the binary lane when none is
available. Graph vertices and edges SHALL be admitted before expansion and every graph
reduction SHALL run over the selected projected graph.

Fusion, ordering, snippets, public rank fields, top-k, pagination, cursors, totals,
facets, ambiguity, continuations, diagnostics, and error reduction SHALL consume the
complete outputs of those projected lanes. L0 artifacts SHALL NOT consume a posting,
lane, over-fetch, graph-frontier, top-k, or pagination slot. Hidden text, provenance,
pixels, vertices, edges, raw-corpus IDF, and raw candidate position MUST NOT affect a
released item's acquisition or position. An error belonging only to an L0 artifact SHALL
be absorbed as absence.

The only active authority SHALL be the transactional
`(policy_generation/fingerprint, projector_schema_version, catalog_generation)` tuple.
The required namespace SHALL be built and validated before that tuple activates. Policy
commits SHALL compare-and-swap the complete expected tuple including catalog generation;
content create/edit/delete and companion writers SHALL stage a new immutable catalog and
all required lanes, then compare-and-swap the complete expected tuple including policy/
projector. A race SHALL have one winner and one stale retry, never independently current
policy, catalog, graph, or projection pointers. Readers SHALL snapshot the tuple once.
Every catalog row SHALL bind immutable source identity and content hash; a held source or
companion snapshot that differs before its new tuple commits SHALL be content-free stale/
warming state and MUST NOT use the old projection or raw lane.
Item writes SHALL reuse only verified content-addressed unchanged rows rather than
mutating the prior namespace. Policy-fingerprint/projector changes SHALL build a fresh namespace tuple; model/extractor
changes SHALL version only their measurement subkeys. Initial migration SHALL build
exactly `(active_policy_fingerprint, projector_schema_version, catalog_generation)` from
the complete catalog while non-owner governed retrieval returns one stable content-free
warming response. Incomplete required lexical rows, duplicate identity, variant-id
mismatch, per-item variant overflow, or namespace overflow SHALL block activation; a raw
or prior-policy index MUST NOT be used as fallback. Old namespaces MAY be collected only
after no active request or cursor binds their exact tuple.

When the active tuple requires a CLIP measurement family, a content or companion
publication SHALL verify the complete active image/video family before canonical bytes
change. The successor SHALL carry only content-identical image/video rows, require an
exact target item identity and target content hash for each changed visual-media
replacement, and bind the complete successor family to the target projection namespace.
An image SHALL retain exactly one untimestamped sample and a video one through forty
strictly timestamp-ordered canonical samples. A derived frame companion carrying
`parent_media` SHALL remain a textual catalog artifact and SHALL NOT become an
independent CLIP measurement owner. Missing, stale, duplicate, mismatched, or dimension-
incompatible CLIP state SHALL refuse before canonical bytes change. The successor catalog,
projection namespace, vector/CLIP measurement roots, receipt, and active tuple SHALL
publish atomically.

When the active tuple requires a graph measurement family, a content or companion
publication SHALL verify that the active family contains exactly one row for every active
projection variant before canonical bytes change. The successor SHALL contain exactly
one row for every target variant. Variants below L6 SHALL carry an empty outgoing edge
tuple. A content-identical L6 variant MAY carry its verified active row; every changed L6
source item SHALL instead provide an immutable replacement bound to its exact target item
identity and content hash. Every replacement edge SHALL name that source and a target
identity present in the target catalog. A deletion that leaves an otherwise-carried edge
outside the target catalog SHALL refuse. Missing, duplicate, source-mismatched, outside-
catalog, or over-capacity graph state SHALL refuse before canonical bytes change. The
successor catalog, projection namespace, complete vector/CLIP/graph measurement roots,
receipt, and active tuple SHALL publish atomically. A live graph producer SHALL supply
target-bound replacements for every affected changed L6 source; another unsupported
required family SHALL remain blocked.

#### Scenario: Visual successor publication is complete and atomic

- **WHEN** an exact-v4 catalog edit carries an unchanged image or video, replaces a
  changed video's canonical samples, or adds a derived frame companion
- **THEN** the next namespace carries or replaces only exact target-bound CLIP rows,
  excludes the frame companion from binary ownership, and activates its complete vector
  and CLIP roots in the same catalog transaction

#### Scenario: Scene sampling publishes the parent row without a second model pass

- **WHEN** the live media worker or bulk backfill computes video scene vectors and
  persists the corresponding frame companions
- **THEN** it canonicalizes those same vectors once to bounded integer milliseconds,
  binds them to the guarded parent sidecar, and publishes the parent CLIP replacement,
  companion catalog rows, measurement roots, and active tuple together without
  re-running CLIP or creating pixel rows for the companions

#### Scenario: Incomplete visual state refuses before bytes

- **WHEN** the active CLIP family is incomplete or a replacement has a stale item,
  content hash, sample shape, timestamp order, or vector dimension
- **THEN** catalog preparation refuses before canonical content or the active tuple
  changes and does not fall back to a raw or prior CLIP family

#### Scenario: Graph successor rejects stale or incomplete lineage

- **WHEN** an exact-v4 content change would leave a missing variant row, carry an edge to
  a removed target, or change an L6 source without an exact target-bound replacement
- **THEN** publication refuses before canonical bytes change and never relabels the old
  graph family beneath the new catalog generation

#### Scenario: Complete graph successor publishes with the active tuple

- **WHEN** the complete active graph family verifies, every unchanged row remains bound,
  every changed L6 source has an exact replacement, and all lower variants have empty rows
- **THEN** the complete target graph root advances with the target namespace, other
  required measurement roots, receipt, and active tuple in one catalog publication

#### Scenario: Lower-only changed items retain empty graph rows

- **WHEN** a live producer conservatively returns a target-bound replacement for an
  affected item whose target namespace contains no L6 variant
- **THEN** publication validates its exact item/content binding, edge sources, edge
  targets, uniqueness, and aggregate capacity, discards the edge payload, and emits only
  empty lower-variant graph rows

#### Scenario: Semantic writes, creations, moves, recoveries, and trash derive graph successors from retained state

- **WHEN** an existing-page semantic write, semantic creation, semantic move, or semantic
  trash recovery or file/directory trash changes a direct edge, a path/title used by
  another page's link, or a reverse relation whose logical source is another page
- **THEN** the existing/edit/create/move/recovery writer derives target-bound replacements
  from the freshest validated detached before-corpus carried into the mutation boundary,
  the move or recovery's exact detached after-corpus when applicable, and exact guarded
  planned bytes; it includes every logical source whose outgoing edge tuple changes and
  does not reopen the live graph or current Markdown
- **AND** trash removes the exact held Markdown identity set before applying its guarded
  log overlay from one lazy detached before-corpus built only for an active graph family
  before canonical bytes change, so otherwise-unchanged inbound sources lose edges to
  removed targets
- **AND** open and lexical-only writes do not invoke the graph producer

#### Scenario: Machine-owned media Markdown uses the same graph successor

- **WHEN** Evidence preservation, a media-sidecar state update, or scene-frame companion
  creation changes Markdown while the active tuple contains a graph family
- **THEN** the writer lazily derives replacements from one detached before-corpus and the
  exact staged Markdown batch, and publishes graph, CLIP when applicable, catalog, and
  active tuple together before reporting success
- **AND** open and lexical-only writes do not invoke the graph producer

When the projected source is exhausted, L1-and-above items SHALL still emit the
projection their policy authorizes while L0 items SHALL produce a silently shorter list,
identical to physical absence. The canonical governed envelope for the same input SHALL
be byte-identical with an L0 item/edge present or physically absent. That normative
envelope includes application status, code, message, remediation, data/content, ranks,
top-k, pagination/cursors, order, counts, graph fields, warnings, diagnostics,
application timing fields, and any application request/correlation id after projection,
error normalization, canonical serialization, and terminal secret scrubbing. A
registered transport normalization MAY exclude only framing created outside that
envelope: an echoed JSON-RPC request id, HTTP `Date`/outer trace headers, TLS/chunk/
compression framing, and physical network arrival time. It MUST NOT delete arbitrary
application fields to obtain equality.

Governed find SHALL expose one optional input/output `continuation` with exact grammar
`pc1.` followed by 64 lowercase hexadecimal SHA-256 characters. The token SHALL be the
SHA-256 digest of NUL-terminated ASCII domain
`exomem.projected-find-continuation.v1\0` followed by RFC 8785 JCS containing only
canonical principal id, verified authorization-session id or null, declared purpose or
null, the SHA-256 request digest, next visible offset, and one caller-visible snapshot
digest. The request digest SHALL be SHA-256 over RFC 8785 JCS of the closed typed object
`{auto_rerank, graph, limit, mode, prefer_active, prefer_compiled,
prefer_source_passages, query, rerank, scope}` after public defaults are applied. The
snapshot digest SHALL stream the ordered item/variant-id pairs under NUL-terminated ASCII
domain `exomem.projected-visible-snapshot.v1\0`, followed by a big-endian u32 pair count and, for
each UTF-8 field, a big-endian u32 byte length plus its bytes. For a hit with a
verified Source passage, the variant field SHALL append the hex SHA-256 of the
RFC 8785 JCS array of its part, start, end, and released text. It SHALL exclude
vault/root identity, L0 identities, catalog count/generation, issuance
time, randomness, and server-only authorization facts. A bounded process-local record
SHALL retain the exact immutable runtime, authorization-map/selected-projection/request/
principal/visible-snapshot digests, next offset, and the first page's repository-derived
candidate depth for 15 monotonic minutes, with a hard 4,096-record process cap and
expired-record collection before admission. The token is a lookup key, not authority.

Every continuation SHALL be exact-vault/principal/session/purpose/request-bound. The
server SHALL require current policy fingerprint and projector schema parity, re-run
current authorization against the retained namespace, compare the current namespace's
selected-projection digest while excluding L0 rows, and compare the complete
authorization-map and visible-snapshot digests before returning the next slice. Policy,
projector, session, grant, revocation, or visible-result drift SHALL return the same
content-free `INVALID_CONTINUATION` refusal; hidden-only catalog change SHALL continue
over the retained namespace. Invalid, malformed, expired, evicted, restart-lost, cross-
binding, and registry-capacity outcomes SHALL share that refusal under the fixed public
completion class. Retry SHALL be deterministic, read-only, non-consuming, and SHALL NOT
extend expiry. Old runtimes SHALL remain strongly referenced only by live continuation
records and become collectible when the last record expires or is removed.
A separately issued first page MAY refresh a byte-identical token to the current
verified runtime and fixed expiry; a continuation replay MUST NOT replace that newer
record with prior state.

Later pages SHALL reuse the first page's retained candidate depth exactly. Advancing an
offset MUST NOT widen a primary vector/BM25 prefix, reclassify a graph-only hit, or
recompute a different ordered window; exhaustion of that bounded window SHALL omit the
continuation.

Serialized timing suppression alone SHALL NOT satisfy timing non-interference. Governed
non-owner payloads SHALL use one stable `timings_suppressed` shape chosen from public
policy/principal state. The repository SHALL normatively define
`MAX_HIDDEN_CORPUS_WIRE_DELTA_MS = 25`,
`MAX_HIDDEN_CORPUS_WIRE_DELTA_RATIO = 0.10`,
`MAX_GOVERNED_CATALOG_ITEMS = 16_384`,
`MAX_GOVERNED_SEARCH_BYTES_PER_ITEM = 1_048_576`, and
`MAX_GOVERNED_GRAPH_EDGES = 262_144`. A release manifest MAY lower the 25 ms
`hidden_corpus_wire_delta_ms` but MUST NOT raise it. Raising any timing or supported-
capacity constant SHALL require a reviewed spec change and MUST NOT be possible through
a manifest, environment, or operator override.

`capacity` SHALL mean a present replica with exactly 16,384 governed catalog identities,
at least one item at exactly 1,048,576 searchable bytes, and exactly 262,144 indexed
graph edges. Larger binary artifacts MAY be supported only through separately bounded
extracted text/visual measurements and MUST NOT increase query-time searchable bytes.
An actual-wire gate SHALL fix at least 200 samples per condition, the hardware/runtime
profile, and one repository-registered public deadline/padding class before sampling,
then randomize and interleave warmed, quiescent hidden-present and physically-absent
replicas for zero, one, and the exact maximum capacity across lexical, vector, rerank,
CLIP, graph, error, and pagination routes. Scheduler tolerance MAY be reported but MUST
NOT be subtracted from observations or added to a ceiling.

Each model execution profile SHALL have a closed literal identity, exact device/backend/
hard-off configuration, exact required measurement families, exact route set, and exactly
one repository-owned completion class. Evidence or a manifest for one profile MUST NOT
activate another profile. `vectors-cpu-torch-v1` SHALL mean text embeddings enabled,
`EXOMEM_DEVICE=cpu`, `EXOMEM_EMBED_BACKEND=torch`, absent per-model and legacy device
overrides for the embedding lane, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`, CLIP
hard-off, and reranking hard-off. It SHALL require the exact active
`projected-text-v1`/`BAAI/bge-base-en-v1.5` vector family and SHALL use only
`projected-find-vector-cpu-v1` with 1,000 ms padding and a 1,500 ms deadline. Its vector
model input SHALL normalize whitespace with `" ".join(query.split())`, retain at most
the first 600 Unicode code points, and, when truncated and a U+0020 exists, retreat to
the preceding complete token. This model-only transform MUST NOT alter lexical input or
the full-query request/continuation binding. Every unregistered, mixed, override-bearing,
GPU, ONNX, reranker-active, or CLIP-active profile SHALL remain non-serving.

For every route/public request class, the 99% bootstrap upper confidence bounds for
absolute median and p95 completion-time differences SHALL each be no greater than the
manifest differential, 25 ms, and 10% of the physically-absent p95. Both conditions
SHALL use the same fixed public deadline and padding based only on registered request
shape/runtime configuration. Failure to complete maximum capacity under that class or
to meet either absolute or relative ceiling SHALL fail the release; capacity, lanes,
padding, or ceilings MUST NOT be adapted after observation. This is a bounded empirical
threat/test contract, not a cryptographic constant-time or arbitrary-Internet-jitter
claim. Operational server logs MAY retain timings but SHALL NOT contain hidden item
identity or authorization bearers.

#### Scenario: L0 presence cannot displace top-k

- **WHEN** the same query is run with a highly ranked L0 item present and then physically
  absent
- **THEN** the serialized top-k permitted results, their order, ranks, and shown count
  are byte-identical

#### Scenario: Vector evidence cannot be borrowed by another runtime

- **WHEN** an operator relabels hard-off evidence, supplies a device override, omits the
  exact vector family, or enables reranking or CLIP under the vector CPU profile
- **THEN** projected serving refuses before model invocation or content disclosure

#### Scenario: Maximum public query has a fixed vector cost

- **WHEN** a valid 4,096-code-point query reaches `vectors-cpu-torch-v1`
- **THEN** lexical lanes and request binding use that complete query while the vector
  model receives only the fixed canonical at-most-600-code-point projection used by the
  release gate

#### Scenario: Projection-only lexical match is acquired

- **WHEN** an authorized L2-L5 projection contains a query term absent from the stored raw
  candidate fields used by the legacy BM25 source
- **THEN** the projection posting acquires and scores the item with projected-corpus IDF,
  even when raw candidates ahead of it exceed every legacy lane cap

#### Scenario: Projection-only vector and rerank use selected text

- **WHEN** a lower-level projected abstraction is semantically relevant but the hidden
  body is not, or vice versa
- **THEN** vector acquisition and reranking use only the selected projection embedding/text
  and return the exact projected-corpus top-k without raw fallback

#### Scenario: Namespace and row identities do not drift across lanes

- **WHEN** one catalog generation has multiple item identities and model/extractor
  versions
- **THEN** its namespace key remains exactly the policy fingerprint, projector schema
  version, and catalog generation; item identity is a row key and lane versions are
  measurement subkeys

#### Scenario: Reachable variants are finite and capped

- **WHEN** the compiled audience/purpose/scope/grant domain yields duplicate outputs or
  more than 256 unique non-L0 outputs for one item
- **THEN** identical canonical variant ids deduplicate, but overflow blocks policy
  activation without dropping or query-generating a variant

#### Scenario: L5 find uses one fixed excerpt

- **WHEN** an L5 item's first canonical 600-code-point whole-token excerpt omits a term
  that occurs later in the hidden body
- **THEN** that term does not acquire, embed, rerank, or snippet the item, while a term in
  the fixed excerpt uses the same variant vector and may acquire it

#### Scenario: Snippet cannot reopen hidden context

- **WHEN** a query matches near the boundary of an L1-L5 fixed projection
- **THEN** its snippet is derived solely from the selected fixed variant and never from a
  query-centered source-body window

#### Scenario: CLIP is full-only and pre-cap authorized

- **WHEN** a hidden image or video would be the highest raw CLIP match
- **THEN** it is excluded inside the CLIP lane before the cap, cannot displace an L6 visual
  hit, and below L6 participates only through an authorized textual sidecar projection

#### Scenario: Pagination is computed after authorization

- **WHEN** L0 items sort before, between, or after permitted items across multiple pages
- **THEN** page membership, cursor/continuation, total, ordering, and exhaustion are
  identical to a corpus where the L0 items do not exist

#### Scenario: Hidden-only change preserves a live continuation

- **WHEN** a caller obtains a continuation and only L0 catalog items change before the
  next page
- **THEN** the retained projected snapshot returns the identical next page and token
  behavior while current authorization is revalidated

#### Scenario: Authority drift invalidates rather than broadens a cursor

- **WHEN** policy, projector, principal, verified session, grant, revocation, purpose,
  request shape, or any caller-visible selected variant differs from the cursor record
- **THEN** the request returns the same content-free `INVALID_CONTINUATION` refusal and
  emits no stale page, count, path, or drift detail

#### Scenario: Ranking uses only projected fields

- **WHEN** an L1-L5 item contains query terms or provenance outside its permitted
  projection
- **THEN** those hidden fields do not improve its candidate selection, fusion score,
  rerank, snippet, graph rank, or order

#### Scenario: Hidden graph structure has no public effect

- **WHEN** an L0 vertex or edge would change degree, reachability, relation matching,
  shortest path, or graph-assisted rank between two visible vertices
- **THEN** the visible graph and ordered result are identical to the graph with that
  vertex or edge absent

#### Scenario: Hidden malformed item produces no error oracle

- **WHEN** an L0 candidate is malformed, stale, duplicated, or fails a sidecar parse
- **THEN** the success/error envelope, diagnostics, counts, and remediation are identical
  to the same request with the candidate absent

#### Scenario: Governed timings do not reveal corpus size

- **WHEN** the actual-wire paired gate interleaves a governed non-owner request first with
  zero/one/exact-maximum-capacity L0 artifacts and then with them physically absent
- **THEN** payload timing shapes are identical and both 99% upper bounds stay within the
  checked manifest value, 25 ms, and 10% of absent p95

#### Scenario: Release cannot self-waive timing closure

- **WHEN** a manifest raises the normative differential, reduces capacity or a lane,
  adapts padding after observation, or maximum capacity misses the fixed deadline
- **THEN** the gate refuses the release and only a reviewed specification change may
  alter the repository-owned limits

#### Scenario: Cache stays principal-free

- **WHEN** two different principals run the same query and the second reuses retrieval
  measurements from the hot cache
- **THEN** the second response carries its own decisions and reductions and no cached
  candidate copy carries the first principal's decision, purpose, session, or projection

#### Scenario: Namespace activation is complete or unavailable

- **WHEN** the policy fingerprint, projector schema version, or catalog generation changes
  while its exact namespace tuple is rebuilding, or a required lexical row is missing
- **THEN** the old namespace is not relabeled, raw indexes are not used as governed
  fallback, and non-owner retrieval receives the same content-free warming/unavailable
  envelope until the complete generation activates

#### Scenario: Policy and content races cannot make a stale namespace active

- **WHEN** policy publication races create/edit/delete or companion publication from one
  expected active tuple
- **THEN** only one complete tuple CAS wins, the loser rebuilds/reviews against it, and a
  reader never joins the winner's policy to the loser's catalog/index generation

#### Scenario: Out-of-band content cannot reuse a stale projection

- **WHEN** a file or companion's held identity/hash differs from the active catalog row
  before its watcher publishes a new complete tuple
- **THEN** direct and retrieval routes return the registered content-free stale/warming
  outcome and never emit the changed bytes through the prior raw/projected lane

#### Scenario: Canonical envelope has an exact transport boundary

- **WHEN** hidden-present and absent requests use different outer JSON-RPC ids, HTTP dates,
  or trace headers but the same application input
- **THEN** one registered transport normalizer removes only those enumerated outer fields
  and the entire remaining governed envelope is byte-identical

#### Scenario: Explicit notices remain deliberate projections

- **WHEN** a policy permits an item at L1 or above
- **THEN** that projected item may participate in public count and order using only its
  authorized fields, while an L0 item remains counterfactually absent

#### Scenario: Withholding does not change the visible count

- **WHEN** a query would return N permitted items and some candidates are withheld
  while the over-fetch pool can still fill N
- **THEN** exactly N items are returned and the count does not reveal that any
  were withheld

#### Scenario: Withheld matches fill the over-fetch pool

- **WHEN** withheld items are so many among a query's candidates that the fixed
  over-fetch pool cannot fill N, for recall or for link suggestions under a
  governed policy
- **THEN** fewer than N items are returned, from the same single fetch, as a
  deterministic recall limit rather than a defect

#### Scenario: A restricted move judged again without a skipped linker

- **WHEN** a restricted writer's move skips a withheld linker whose rewrite its contract
  would refuse, and is judged again without it
- **THEN** the answer is byte-identical to the twin without that page, and the extra
  judgement's time is an accepted low-severity residual of the same class as the recall
  limit, not a disclosure the answer carries

### Requirement: Canonical audience resolution, threaded and fail-closed

Every content-returning read SHALL resolve a canonical principal at its surface boundary
— MCP OAuth principal, REST key/identity scope, hosted gateway principal, or explicit
local owner for stdio/CLI — normalized into one comparable audience space, and SHALL
thread it to the release decision. A standing policy grant authored against one surface
SHALL match the same canonical principal on another surface.

Session-scoped authority SHALL additionally require a verified server-issued
authorization-session capability bound to that canonical principal, its trusted issuer/
surface family, and expiry. Canonical-principal equivalence alone MUST NOT move an
ephemeral grant, purpose, token, or revocation between issuer families or authorization
sessions. When identity or required session capability should resolve but cannot, the
release decision SHALL fail closed to the most restrictive outcome, never to full
disclosure or an implicit owner.

For every session-aware content route—find/search/ask, get/fetch/read, browse/list,
graph/link suggestions, review/audit/provenance, Records/Planning, dataset, media/frame,
retrieve/inject hooks, and content-bearing writer results—the protected credential SHALL
be optional with absent meaning standing-only, present-valid installing the session, and
present-invalid rejecting the complete request. Extraction/redaction, trusted principal
resolution, and capability verification SHALL happen before ordinary validation, cache
key/lookup, idempotency lookup, membership/decision, or content/state work. No route may
silently ignore an invalid credential or reuse a standing-only cached decision for a
verified session.

#### Scenario: Same principal across surfaces keeps standing authority

- **WHEN** the same human queries through two surfaces that normalize to one canonical
  principal
- **THEN** standing rules and standing grants authored for that principal apply on both

#### Scenario: Session authority also requires its issuer binding

- **WHEN** the same canonical principal has a session grant in issuer family A and calls
  through issuer family B without opening a B session
- **THEN** the standing policy still applies but A's session grant, purpose, and tokens do
  not

#### Scenario: Verified session resumes across transport reconnect

- **WHEN** the caller presents the valid capability after reconnect or replica routing
  within the bound issuer family
- **THEN** the same internal session state participates without using process-local
  transport identity

#### Scenario: Unresolved identity denies

- **WHEN** an authenticated surface cannot resolve the expected principal
- **THEN** the decision is most-restrictive, not OPEN

#### Scenario: Unresolved required session does not fall back

- **WHEN** a request attempts session-scoped grant or purpose authority without a valid
  principal/issuer/session binding
- **THEN** that authority is absent and the operation fails closed rather than treating
  the caller as owner

#### Scenario: Invalid optional credential does not degrade to standing policy

- **WHEN** a caller presents an invalid credential to any session-aware content route
  that could otherwise return standing-policy content
- **THEN** the whole request receives the common credential refusal before validation,
  cache, idempotency, membership, decision, or content work

#### Scenario: Same principal across surfaces

- **WHEN** the same human queries via MCP and via REST
- **THEN** a grant authored for that principal applies on both

### Requirement: Single-use content-bound escalation tokens

A withheld or abstracted item MAY carry a single-use escalation token bound to the
audience, the item's content fingerprints, a maximum level, and an expiry, minted
with a per-machine secret and consumed exactly once in a per-machine store. A
token SHALL NOT authorize a level above its bound maximum, SHALL NOT be replayable
across sessions or clients, and SHALL fail closed when the referenced item's
content has changed since minting, offering a fresh escalation rather than
disclosing changed content.

#### Scenario: Single use, bounded

- **WHEN** an escalation token is redeemed
- **THEN** it discloses at most its bound level, and a second redemption is
  refused

#### Scenario: Content drift invalidates the token

- **WHEN** the item's content changed after the token was minted
- **THEN** redemption is refused and a fresh escalation referencing the new
  content is offered

### Requirement: Terminal secret scrubber at the shared dispatcher

An always-on deterministic secret and authorization-bearer scrubber SHALL run at the
dispatcher shared by MCP, REST, Hosted, CLI, and retrieve/inject hooks over the final
result of every command. It SHALL cover successful content, raised/returned errors,
governance inspection and authoring, authorization-session lifecycle, receipts and
mutation previews, diagnostics, warming/unavailable responses, and every other control
envelope before serialization. It SHALL run when no governance policy exists and SHALL
be non-disableable whenever governance is active. No rule option, scope, grant, purpose,
surface, owner status, error handler, or control route MAY bypass, weaken, or disable it.

The closed governance option registry SHALL NOT contain `credential_scrubber`. Every
authored occurrence or legacy spelling/value, including `false`/`off` and `true`/`on`,
SHALL be a compile ERROR that leaves the immutable active tuple unchanged, blocks
ordinary content serving while the enrolled workspace is invalid, and requires a
reviewed owner migration removing the field. It MUST NOT be normalized into permission
to emit a secret. The scrubber MAY structurally allowlist registered identifier fields
such as content hashes, refs, and policy fingerprints only when their values do not
match an authorization bearer or registered secret form.

The authorization-bearer matcher SHALL be generated from the canonical bounded bearer
parser: exact 70-byte ASCII `as1.` plus 22-character canonical unpadded base64url locator,
`.` plus 43-character canonical unpadded base64url 32-byte secret. Candidate scanning
SHALL call the same decode/re-encode validation and MUST NOT use an independently edited
regex, alphabet, padding rule, or length. Thus every credential the parser accepts is
also scrubbed wherever it is not the exact typed issuance exception.

The only bearer exception SHALL be the exact `issued_credential.bearer` occurrence in a
successful authorization-session `open` or `rotate` response after route-variant/schema
validation and equality with the just-minted non-serializable request-context value.
That exception SHALL remain non-disableable and non-extensible; any duplicate, wrong
field, malformed response, error, receipt, log copy, or other envelope SHALL be scrubbed
and malformed issuance SHALL refuse.

#### Scenario: Credential blocked on an ungoverned vault

- **WHEN** any content or control result contains a private key, API-key-shaped token, or
  authorization-session bearer and the protected registry proves never-enrolled state
- **THEN** the value does not cross the boundary and a content-safe notice reports the
  block

#### Scenario: Structural identifiers are not false positives

- **WHEN** a result contains registered content hashes, fingerprints, and `exomem://`
  refs that are not bearer or secret forms
- **THEN** the scrubber leaves them intact

#### Scenario: Every surface and envelope family is covered

- **WHEN** the same secret-shaped value appears through MCP, REST, Hosted, CLI, or the
  retrieve/inject hook in content, error, governance, session, receipt, diagnostic,
  warming, or other control output
- **THEN** every copy is scrubbed at the shared terminal boundary

#### Scenario: Active policy cannot disable scrubbing

- **WHEN** one or multiple scopes/items attempt to author any `credential_scrubber`
  option, including a legacy off value
- **THEN** compilation fails with an owner migration finding, no new generation
  activates, enrolled content serving fails closed until repair, and all emitted
  error/control envelopes remain scrubbed

#### Scenario: Mixed decisions cannot weaken the terminal boundary

- **WHEN** an output aggregates items with different scopes, purposes, grants, levels,
  or option conflicts and one contains a secret
- **THEN** the final scrubber removes the secret independently of every per-item decision
  and aggregation order

#### Scenario: Issuance exception remains exact

- **WHEN** successful open/rotate carries its just-issued value once in the typed field
  and the same bearer also appears in another field or envelope
- **THEN** only the exact typed occurrence may cross; every other copy is scrubbed and an
  invalid issuance shape refuses

#### Scenario: L6 raw content remains exact only when scrub-safe

- **WHEN** an L6 governed or registry-proven never-enrolled raw read contains no
  registered secret or canonical authorization bearer
- **THEN** `content` is byte-for-byte the immutable file snapshot and `content_hash` is
  the hash of those exact raw bytes

#### Scenario: L6 secret hit refuses raw without changing hash semantics

- **WHEN** the same L6 raw snapshot contains a registered secret or canonical bearer
- **THEN** the terminal boundary omits `content` and returns deterministic content-free
  `SECRET_BLOCKED`; it does not label a redacted rendering as raw
- **AND** any otherwise-authorized `content_hash` and every stale-edit comparison remain
  computed over the complete unmodified raw file bytes

#### Scenario: Every surface is covered

- **WHEN** the same restricted query is issued over MCP, REST, and CLI (including
  the retrieve-inject hook path)
- **THEN** all three responses carry field-identical projections with no
  sub-notice paths or excerpts

### Requirement: Empty-policy fast path

The release plane MAY short-circuit to OPEN only when a fresh authenticated protected
external cell-registry record proves `governance_enrolled=false`, carries a null expected
activation tuple, and agrees with absence of `_Governance` plus every registered
activation-store artifact. Absence of `_Governance`, `.governance.sqlite`, an in-process
policy object, or a compiled generation by itself SHALL NOT prove never-governed state.
Missing, stale, corrupt, unreachable, or contradictory external state SHALL return the
content-safe BLOCKED floor.

For a registry-proven never-enrolled vault, ordinary user-content behavior and latency
SHALL remain baseline except for two permanent structural boundaries: the always-on
terminal secret scrubber, and exclusion of the closed internal-state/reserved-path
registry from ordinary enumeration, retrieval, export, dataset/media, transfer,
recovery, and mutation. The obsolete claim that scrubbing is the *only* behavioral
difference SHALL NOT survive. The fast path SHALL not open or allocate the governance
activation sidecar.

Once `governance_enrolled` becomes true it SHALL never become false. A reviewed empty
policy remains an enrolled active policy/projector/catalog tuple; deletion/corruption of
workspace/store/generation/tuple or registry mismatch fails closed and MUST NOT recreate
OPEN.

#### Scenario: Proven never-enrolled recall is baseline

- **WHEN** the external registry proves never-enrolled state and a query targets ordinary
  user content with no registered internal path
- **THEN** results match baseline except for terminal secret scrubbing, and the existing
  ungoverned latency budget remains satisfied without opening the activation store

#### Scenario: Internal state is reserved even before enrollment

- **WHEN** a never-enrolled caller lists, searches, reads, downloads, exports, queries as
  dataset/media, transfers, recovers, or mutates a registered internal-state name/alias
- **THEN** reads treat it as structurally absent and generic writes refuse before
  existence or membership; owner/L6 cannot turn it into ordinary content

#### Scenario: Enrolled deletion is blocked rather than empty

- **WHEN** an enrolled vault loses its workspace, activation store, active tuple, named
  generation/catalog, projection namespace, or trusted registry parity while stopped or
  running
- **THEN** warm and restart requests both receive the BLOCKED floor and no cached OPEN or
  last-good policy is served

#### Scenario: Ungoverned recall is baseline

- **WHEN** a query runs on a vault with no `_Governance/` directory
- **THEN** results match baseline except that credential-shaped strings are
  blocked, and the latency gate is unchanged

### Requirement: Error Payloads Cross The Same Terminal Boundary

The terminal filter at the shared dispatcher is the last thing between a command result
and the wire, and an error is a result. Every payload leaving a content-returning command
at the shared dispatcher SHALL pass the same terminal filtering as a successful return
value, whether the command returned or raised. An error raised inside a governed command
MUST NOT reach a caller carrying a vault path, title, reference, count, or diagnostic
derived from an item the caller is not permitted to see.

Errors that name colliding or ambiguous stored items SHALL carry a content-free code and
only ambiguity information computed from caller-visible projected candidates. An L0
candidate SHALL be absent before ambiguity is decided; adding or removing it MUST NOT
change code, text, count, remediation, or timing shape. The identifying detail an owner
needs to repair a collision SHALL be reachable only through an owner-authorized surface
that applies a disclosure decision.

#### Scenario: An identity collision does not name hidden pages

- **WHEN** a caller-visible identifier matches one released item and any number of L0
  stored items
- **THEN** resolution is identical to the vault containing only the released item and no
  ambiguity count or identity from an L0 item crosses the boundary

#### Scenario: Visible ambiguity remains content-free

- **WHEN** an identifier matches more than one caller-visible projected item
- **THEN** the error carries the stable ambiguity code and a count derived only from
  those visible candidates
- **AND** the error carries no vault path, title, or reference beyond the permitted
  projection

#### Scenario: A raised error is filtered like a returned result

- **WHEN** a governed content-returning command raises an error whose payload names a
  vault item withheld from the caller
- **THEN** the reference and every derived count are removed before the error crosses the
  dispatcher boundary
- **AND** the caller cannot distinguish the withheld item from one that does not exist

#### Scenario: An ungoverned vault keeps its error text

- **WHEN** the protected external registry proves the vault was never governance-enrolled
  and a command raises
- **THEN** the error text is unchanged apart from the always-on secret scrubbing that
  already applies

#### Scenario: an identity collision does not name the colliding pages

- **WHEN** a caller resolves an identifier that matches more than one stored item
- **THEN** the error carries the ambiguity code and the number of matches
- **AND** the error carries no vault path, title, or reference of any match

#### Scenario: a raised error is filtered like a returned result

- **WHEN** a governed content-returning command raises an error whose payload names a vault
  item withheld from the caller
- **THEN** the reference is removed before the error crosses the dispatcher boundary
- **AND** the caller cannot distinguish the withheld item from one that does not exist

#### Scenario: an ungoverned vault keeps its error text

- **WHEN** a vault has no governance configured and a command raises
- **THEN** the error text is unchanged apart from the always-on secret scrubbing that
  already applies

### Requirement: Reverse Provenance Is Stripped Below Full Release

Provenance runs in both directions: a compiled item records what it cites, and a cited
item records what compiled from it. Both directions name items that may be withheld. The
frontmatter provenance fields stripped below full release SHALL include the reverse
citation field that records which compiled items ingested a source, alongside forward
citation, evidence, supersession, parent-media, history, link, and relation fields.

This requirement applies to every representation of a page, including opt-in raw bytes,
frontmatter-only reads, parsed payloads, history, and links. Exact stored bytes and exact
provenance SHALL be available only at L6. At L1-L5, `include_raw=true` SHALL NOT create a
second unprojected representation; at L0, the entire read remains identical to missing.

#### Scenario: A released source does not enumerate the compiled items that cited it

- **WHEN** a source item is released to an audience below full level and a compiled item
  withheld from that audience cites it
- **THEN** the reverse citation field is absent from every released representation
- **AND** the withheld compiled item's path, title and reference do not appear anywhere
  in the response

#### Scenario: Full release to a permitted audience is unchanged

- **WHEN** the same source item is released at full level to a permitted audience
- **THEN** the reverse citation field is present and complete

#### Scenario: Raw opt-in cannot restore provenance below full

- **WHEN** a caller below L6 requests the raw stored bytes of a page alongside its
  projection
- **THEN** no raw `content` field or exact provenance is returned and the response is the
  same level projection as if raw had not been requested

#### Scenario: a released source does not enumerate the compiled items that cited it

- **WHEN** a source item is released to an audience below full level and a compiled item
  withheld from that audience cites it
- **THEN** the reverse citation field is absent from the released representation
- **AND** the withheld compiled item's path, title and reference do not appear anywhere in
  the response

#### Scenario: full release to a permitted audience is unchanged

- **WHEN** the same source item is released at full level to a permitted audience
- **THEN** the reverse citation field is present and complete

#### Scenario: the guarantee is stated over the projected representation

- **WHEN** a caller requests the raw stored bytes of a page alongside its projection
- **THEN** the projected representation still omits the reverse citation field
- **AND** the raw-bytes surface is out of scope for this requirement and is governed
  separately

### Requirement: Operational Run State Is Not Released As Knowledge

Durable run state and administration state for governed multi-step operations record
paths, targets, content hashes, policy bytes, receipts, and authorization identities. It
is operational state, not knowledge, and it SHALL NOT be indexed into the content corpus
or surfaced by ordinary recall, get/fetch, browse/list, dataset, media, graph, export,
transfer, or recovery operations. `_Governance` SHALL remain reachable only through the
bounded `govern_memory` lifecycle. `_Consolidation` SHALL remain reachable only through
its owning consolidation command; until that command exists it SHALL have no public
reader. The closed internal-state registry—including governance/session DB and journal
family, raw lexical/vector/CLIP/reference/graph indexes, projected namespaces, catalog
descriptors, locks, temps, WAL/SHM, and retained/published physical identities—SHALL be
structurally absent from every ordinary Exomem operation. This is not a claim that direct
filesystem or block access as the OS vault owner cannot disclose, corrupt, move, or delete
state; that access is owner-equivalent and outside the command boundary. Owner or L6
status SHALL NOT turn a reserved tree or internal-state file into ordinary knowledge or
non-Markdown membership.

Text released from any surface MUST NOT embed a machine-readable enumeration of item
paths, targets, content hashes, policy documents, session capabilities, or per-item run
state. Where a run records a summary in released text, that summary SHALL carry counts
and the run reference only, with per-item detail confined to the run object behind the
governed owning command.

#### Scenario: Run and administration state do not appear in recall

- **WHEN** a run or administration tree has state naming vault items and a caller issues
  a recall query whose terms match that state
- **THEN** no operational-state item is returned
- **AND** result counts and order are the same as for a vault with that state absent

#### Scenario: Reserved trees have no ordinary projection

- **WHEN** any ordinary Exomem content, dataset, media, graph, export, transfer, list,
  or direct-read command targets `_Governance`, `_Consolidation`, a registered
  internal-state family, or a retained/published physical alias resolving into one
- **THEN** the tree is absent from the public corpus and no path, bytes, metadata, count,
  or existence signal is returned through that command boundary

#### Scenario: A released run summary carries no per-item detail

- **WHEN** a run records a summary into a released page
- **THEN** the summary carries counts and the run reference
- **AND** it carries no source path, target path, content hash, or session capability of
  any individual item

#### Scenario: The owner still reads full run detail through the governed command

- **WHEN** the owner requests the status of a run through the command that owns it
- **THEN** the full per-item detail is returned without exposing an authorization bearer
- **AND** the response is subject to the same disclosure decision as any other governed
  content-returning result

#### Scenario: run state does not appear in recall

- **WHEN** a run has recorded state naming items in the vault and a caller issues a recall
  query whose terms match that state
- **THEN** no run-state item is returned
- **AND** the result counts are the same as for a vault with no run present

#### Scenario: a released run summary carries no per-item detail

- **WHEN** a run records a summary into a released page
- **THEN** the summary carries counts and the run reference
- **AND** it carries no source path, target path, or content hash of any individual item

#### Scenario: the owner still reads full run detail through the governed command

- **WHEN** the owner requests the status of a run through the command that owns it
- **THEN** the full per-item detail is returned
- **AND** the response is subject to the same disclosure decision as any other governed
  content-returning result

### Requirement: An Error Names Back Only What The Caller Supplied

Filtering an error works by replacing a withheld reference with a marker. That is correct
where the marker sits inside content the caller was already permitted to receive, and
wrong where the error's payload IS a reference the caller just sent: the replacement then
distinguishes an item that exists and is restricted from one that does not exist, which is
the existence oracle the boundary exists to prevent.

A reference the caller supplied in the request SHALL therefore be echoed back unchanged,
whether or not it names an existing item and whether or not that item is withheld. A
reference the caller did not supply SHALL be redacted. An error's text SHALL remain a pure
function of the caller's own input.

#### Scenario: the same requested path reads identically whether or not it exists

- **WHEN** a caller requests a path that exists but is withheld from them, and later
  requests the same path after it has been removed
- **THEN** both errors are byte-identical
- **AND** neither reveals whether the item existed

#### Scenario: a reference the caller never named is redacted

- **WHEN** an error names a stored item that the caller did not supply in the request, such
  as a second candidate for an ambiguous identifier
- **THEN** that reference is replaced before the error crosses the boundary
- **AND** two different unsupplied references redact to the same text

### Requirement: Out-of-band download capabilities carry their minting principal

A download capability minted by `transfer_artifact(operation="download")` SHALL carry the canonical audience of the principal that minted it, signed together with the capability's scope and expiry under the transfer secret, so that the holder cannot alter it. `/download` SHALL resolve a presented capability to that audience, not to the owner, and SHALL decide the requested path under it through the same full-disclosure release decision other binary egress uses. Only a capability minted by the owner SHALL resolve to the owner, and the long-lived transfer secret itself SHALL remain the owner's credential. A minting caller whose principal is unresolved, or who has no principal bound, SHALL bind the most-restrictive audience.

A capability SHALL carry standing authority only. It MUST NOT carry the minting call's declared purpose or authorization session, because an out-of-band bearer is a move between issuer families that canonical-principal equivalence alone does not authorize.

A capability SHALL NOT be bound to a path. The tool takes no path, and clients choose the path at download time, so audience binding is the contract-compatible bound: it limits the capability to what its minter may read in full.

A download capability without an audience claim, including one minted before this binding existed, SHALL be refused as an unauthenticated download rather than resolved to any principal.

A path withheld from the resolved audience, a folder, and a path that does not exist SHALL receive one byte-identical refusal, whose reason is spelled from the request and not from the on-disk spelling the path resolver returns. A path the resolver refuses as outside the vault SHALL be refused with a fixed reason that names no server path, and a malformed bearer SHALL be refused as unauthenticated, never answered with a server error.

#### Scenario: A non-owner's capability is decided as its minter

- **WHEN** an OAuth principal or a Cloudflare Access principal mints a download capability and requests a path withheld from it
- **THEN** `/download` refuses the path exactly as it refuses a missing one
- **AND** a path released to that principal at full disclosure downloads with the same capability

#### Scenario: The owner keeps the owner's view

- **WHEN** the owner mints a download capability, or presents the transfer secret itself
- **THEN** `/download` resolves the owner and releases what the owner may read in full

#### Scenario: An unresolved or unbound minter binds the floor

- **WHEN** a capability is minted by a caller whose principal is unresolved, or with no principal bound
- **THEN** `/download` resolves it to the most-restrictive audience, never to the owner

#### Scenario: The bound audience cannot be swapped or extended

- **WHEN** a presented capability's audience claim, expiry, or signature has been altered, or the capability has expired
- **THEN** it does not verify and the download is refused as unauthenticated

#### Scenario: A claimless capability is refused

- **WHEN** a download capability carrying no audience claim is presented
- **THEN** `/download` refuses it as unauthenticated and does not resolve it to the owner

#### Scenario: Withheld and missing are indistinguishable

- **WHEN** the same requested spelling is refused once while its target exists but is withheld, and once after the target is removed, including on a filesystem that re-spells an existing path to its on-disk casing
- **THEN** both refusals have the same status and byte-identical bodies, and neither reveals the on-disk spelling

#### Scenario: A folder answers like a missing path

- **WHEN** a folder is requested, including one inside a withheld scope
- **THEN** `/download` answers with the same status and body it gives the same spelling once the folder is gone

#### Scenario: An escaping path names no server path

- **WHEN** a requested path traverses out of the vault or through a symlink whose target lies outside it
- **THEN** the refusal carries a fixed reason and neither the absolute server path nor the link target

### Requirement: Exact unit reads and graph seeds follow the page release decision

An exact semantic-unit read SHALL take the page release decision a page read takes before it resolves any unit reference, because a unit, its parent citation and its surrounding Markdown are the page's own contents and whether a reference resolves is a fact about the page. A page withheld from the caller SHALL answer an exact unit read byte-identically to an absent page, for every unit reference. A unit SHALL be served only from a page released to the caller in full, with its parent context cut from the released body and its parent citation built from the released frontmatter; below full release it SHALL answer as an absent page.

A graph-context seed SHALL be decided the same way. A unit reference whose parent page is released to the caller below the level at which the graph withholds a seed SHALL resolve, validate and report drift as a unit of an absent page, while the response still echoes the caller's own reference. A context seeded from a page withheld from the caller SHALL answer as for an absent page.

#### Scenario: Exact unit read of a withheld page

- **WHEN** a caller the page is withheld from reads it with a real unit reference, with an unknown anchor on the same page, or with an unrelated reference
- **THEN** every answer is byte-identical to the answer for the same request against an absent page, on every surface

#### Scenario: Exact unit read below full release

- **WHEN** the page is released to the caller at notice, abstract or excerpt level
- **THEN** no unit is served and the answer is the absent page's

#### Scenario: Graph seed of a withheld page

- **WHEN** a context or graph-context request is seeded with a page path, or with a unit reference that names its page by memory id or by path, and that page is withheld from the caller
- **THEN** the answer is the one the same request receives when the page is absent, with no resolution status or drift that exists only because the page does

#### Scenario: The owner's seed answer does not depend on the graph's row budget

- **WHEN** the owner seeds a context from a unit reference while a policy exists and the graph's index holds more parent rows for that reference than the resolver examines
- **THEN** the stale-index drift and budget report the owner would receive with no policy are not replaced by a withheld answer, even though a rule that names the owner audience still decides the owner's candidates the same way it decides any other caller's

### Requirement: Derived identifier fields are decided before egress

The terminal entry filter SHALL decide every field of a result entry that names a vault item, not only a path field. That includes relation endpoints (`to`, `from`), pair members (`a`, `b`), timeline anchors and heads (`topic_anchor`, `chain_id`), graph node keys (`src_key`, `dst_key`), and any key whose name marks an identifier (`*_path`, `*_key`, `*_anchor`, `*_source`, `*_target`, `*_ref`). A `file:` node key, a vault URI, and an extensionless page reference SHALL be decided as the page they name. A proposed relation bullet SHALL be scanned for wikilinks. An entry naming a page the caller may not see SHALL be dropped whole rather than rewritten. A value that names no vault item SHALL be kept.

#### Scenario: A relation endpoint names a withheld page

- **WHEN** a result entry carries a withheld page in `to`, `from`, `a`, `b`, `topic_anchor`, `chain_id`, a `file:` node key, or an identifier-suffixed field, with or without its extension
- **THEN** a restricted caller does not receive that entry, and receives the entries that name visible pages unchanged

#### Scenario: A proposed bullet links a withheld page

- **WHEN** a relation proposal's bullet text links a withheld page
- **THEN** the proposal is dropped whole for a restricted caller

#### Scenario: The owner keeps every identifier

- **WHEN** the owner receives the same entries
- **THEN** none is dropped

### Requirement: Derived structures decide their candidates before assembly

For a caller other than the owner, a derived structure SHALL decide each candidate page before it assembles, caps, ranks or counts it, so that its answer reads as if the pages withheld from the caller were absent. This SHALL hold for `connect_memory` `context` and `graph-context` (seeds, packed pages, the graph walk, edge endpoints and edge authors, contradictions), evolution timelines (anchors, heads and chain members), entity identity (`resolve-entity` status and `create-entity` duplicate refusal), and directory listings and overview folder totals. A reference that names no file SHALL be kept, since the absent case keeps it too. A requested page the caller may not see SHALL be refused exactly as a missing page. Under a governed policy, relation proposals, the relation queue, and triage or acceptance of a relation candidate SHALL be served to the owner only: another audience SHALL receive `available: false` with `reason: "audience_restricted"`, or the `AUDIENCE_RESTRICTED` refusal for an action, decided before any page or candidate is read. The owner's assembly SHALL be unchanged.

#### Scenario: Twin vaults give the same restricted answer

- **WHEN** one vault holds no withheld page, a twin holds one withheld page that collides with or links to visible pages, and a third holds one unrelated withheld page
- **THEN** a restricted caller's context, graph context, evolution timelines, entity lookups and listings are byte-identical across the three
- **AND** this holds for the `external` audience and for a verified principal named by the rule

#### Scenario: Relation review under a governed policy

- **WHEN** a caller other than the owner asks for the relation queue or relation proposals, or triages or accepts a relation candidate, under a governed policy
- **THEN** it receives the `audience_restricted` refusal whatever page or reference it names, and the owner's queue, proposals and decisions are unchanged

#### Scenario: An identity only a withheld entity holds

- **WHEN** a restricted caller resolves or creates an entity whose name or alias only a withheld entity holds
- **THEN** resolution answers `no_match` and creation proceeds, exactly as with no such entity

#### Scenario: A folder that holds only withheld files

- **WHEN** a restricted caller lists a folder whose every file is withheld, or its parent
- **THEN** the folder is not an entry, asking for it answers as a missing path, and overview totals do not count it

### Requirement: A restricted writer's links resolve over the pages it may see

For a writer other than the owner under a governed policy, write-time wikilink resolution SHALL consider only pages the writer may see: stem, title and path matches in body links, `sources`, bridge sources, entity connections, draft relation suggestions, capture-sweep mentions, and the semantic contract's resolution of the written page's own relation targets and body links, including the registry scope and schema namespaces its relations are judged by. The semantic contract SHALL judge a page the writer may see without the relations that pages withheld from the writer author, so they count toward neither its disposition, its review candidates, their total nor its qualifying directions, and only visible pages count as its governed peers, including when a writer's first page is bootstrapped. Whether a linking page's relation review carries across a move, and which pages a move's closure judges, SHALL be decided over the same view, so a visible page reached only through a relation a withheld page authors is neither judged nor reported for that mover. That judgement SHALL be made where the page is judged: the corpus a write builds, which also feeds the graph it publishes, SHALL keep the owner's resolution. A link that matches only withheld pages SHALL resolve, warn and be reported exactly as it would if those pages were absent, and an ambiguity SHALL list only visible pages. A path that names no file SHALL be unaffected. The owner's resolution SHALL be unchanged.

#### Scenario: A guess matches a withheld page

- **WHEN** a restricted writer's page links a bare stem, a title, or a full path that only a withheld page matches
- **THEN** the stored page, the warnings, the capture-sweep mentions and the contract's relation disposition are identical to the twin without that page

#### Scenario: A withheld page relates to a restricted draft

- **WHEN** a withheld page authors a relation to the title a restricted writer drafts, or the draft's body links a name only a withheld page answers
- **THEN** the draft's validation is identical to the twin without that page, and the owner's draft still qualifies through that relation

#### Scenario: A restricted writer's first visible governed page

- **WHEN** a restricted writer validates a page in a vault where every governed page is withheld from it
- **THEN** the page bootstraps exactly as in a vault with no governed page

### Requirement: Write doors decide their target before acting

For a restricted writer, as "Restricted writers are confined to their writable scopes and inbox" defines it, a write door SHALL admit its target page before reading or changing its bytes. Resolving an opaque identifier MAY precede path admission; it SHALL reveal a withheld reference exactly as an absent one. `edit_memory`, `observe_memory` by path or memory reference, `replace_memory`, and `manage_memory_file` `append`, `move` source, `delete` of a file, and `reclassify` SHALL answer a target the writer may not see exactly as a missing target, and SHALL leave it unchanged. A declared recursive delete SHALL receive `AUDIENCE_RESTRICTED` before anything is read. A non-recursive folder delete SHALL first pass write admission, and a folder outside the writer's inbox SHALL receive `WRITE_REFUSED: target is unavailable`. An admitted inbox folder with visible contents SHALL receive `AUDIENCE_RESTRICTED`; an admitted folder holding only withheld pages SHALL be answered as a missing path, as its listing is. After identifier resolution, every file write door SHALL admit its target by that requirement before reading or changing it. A file path refused by confinement SHALL receive `WRITE_REFUSED: target is unavailable`, whether its target is withheld, absent or readable but not writable, and a withheld page SHALL stay unchanged, including under `overwrite`. A move that updates wikilinks SHALL rewrite the linking pages the writer may write, and SHALL report counts, paths and contract results for the linking pages the writer may see, with no index report and no derived-graph outcome, always as the committed terminal, so its answer in every response detail, on that move and every later one, is the same whether or not a withheld page linked the moved one. A linking page the writer may not write SHALL be left unchanged and the move SHALL commit, so that page's link dangles exactly as it would with `update_wikilinks=false`; the owner's audit reports it as a `broken_wikilink` or `forward_reference`. Any admitted activity log entry for such a move or file delete SHALL carry only the figures that writer may see; an entry outside the write ceiling SHALL be skipped. A file delete by such a writer SHALL count, list and log only inbound links from pages it may see; a link from a page withheld from it SHALL be orphaned as `force_orphan` would orphan it, and the owner's audit reports it. A reclassification proposal by such a writer SHALL count as references only inbound links from pages it may see. A page withheld from the mover whose bytes the move does not rewrite SHALL NOT be asserted against the move, even when the move changes how that page's own links resolve; it stays in the closure the move publishes, and its standing is the owner's to review. These rulings SHALL apply to restricted writers only; on a vault with no policy and no connector configuration every caller's writes SHALL be answered as the owner's are. An unfenced owner's writes SHALL be unchanged.

#### Scenario: A write door names a withheld page

- **WHEN** a restricted writer edits, observes, replaces, appends to, moves, deletes or reclassifies a withheld page
- **THEN** the answer is byte-identical to the answer for an absent page, and the withheld page's bytes are unchanged

#### Scenario: A restricted writer deletes a folder

- **WHEN** a restricted writer deletes a folder outside its inbox without declaring it recursive, whatever pages it holds
- **THEN** it receives `WRITE_REFUSED: target is unavailable` and nothing is trashed

#### Scenario: A restricted writer deletes a folder of withheld pages

- **WHEN** a restricted writer deletes, without declaring it recursive, a folder outside its inbox whose every page is withheld
- **THEN** it receives `WRITE_REFUSED: target is unavailable`, as an absent target outside its inbox does, and nothing is trashed

#### Scenario: A restricted writer deletes a folder in its inbox

- **WHEN** a restricted writer deletes, without declaring it recursive, a folder in its inbox that holds visible pages
- **THEN** it receives `AUDIENCE_RESTRICTED` and nothing is trashed

#### Scenario: A restricted writer declares a recursive delete

- **WHEN** a restricted writer declares a recursive delete for any target
- **THEN** it receives `AUDIENCE_RESTRICTED` before the target is read, and nothing is trashed

#### Scenario: A vault with no policy

- **WHEN** a caller other than the owner deletes a folder or moves a page on a vault with no policy, where an erased page's tombstone exists
- **THEN** it is answered as the owner is

#### Scenario: A destination a withheld page occupies
- **WHEN** a restricted writer creates, overwrites or moves a page to a path outside its inbox, once where a withheld page occupies it and once where nothing does
- **THEN** both answers are the same `WRITE_REFUSED` refusal and the withheld page's bytes are unchanged

#### Scenario: A move rewrites a withheld page's link

- **WHEN** a restricted writer moves a page that a withheld page links
- **THEN** the withheld page is unchanged, and the move's answer, and the answer to each later move of that page or another, match the twin without that page in every response detail

#### Scenario: A visible page only a withheld relation reaches

- **WHEN** a restricted writer's move changes how a relation a withheld page authors resolves, and that relation alone ties a visible page to the move
- **THEN** that visible page is neither judged nor reported, and the move's answer, in every response detail, matches the twin without the withheld page

#### Scenario: A withheld page the move does not rewrite

- **WHEN** a restricted writer's move, with or without updating wikilinks, changes how a non-compliant withheld page's own link resolves, and the move does not rewrite that page
- **THEN** the move's answer, in every response detail, matches the twin without that page, and that page is unchanged

#### Scenario: A withheld page links a page a restricted writer deletes

- **WHEN** a restricted writer deletes a page that a withheld page links, with or without `force_orphan`
- **THEN** the inbound refusal, the delete's answer and the activity log line match the twin without that page, in every response detail, and the owner's audit reports the withheld page's orphaned link

#### Scenario: A withheld linker the move cannot rewrite cleanly

- **WHEN** a restricted writer moves a page, with `update_wikilinks=true`, that a withheld page in an append-only tree links, or that a withheld page links whose contract would refuse the rewrite
- **THEN** the move commits with an answer, in every response detail, matching the twin without that page; that page is unchanged, and the owner's audit reports its dangling link

### Requirement: Link resolution for restricted readers follows their view

For a reader other than the owner, a derived answer that depends on how a visible page's link resolves SHALL use the resolution a vault without the withheld pages would give, for the links whose candidate set includes a withheld page. A page read's link list SHALL leave out each link that no page the reader may see answers. The owner's resolution and its cost SHALL be unchanged.

#### Scenario: A withheld page shares a visible link's stem

- **WHEN** a withheld page's stem or title collides with a visible link's target
- **THEN** a restricted reader's graph context, context pack, links and inbound counts are those of the twin without the withheld page
- **AND** only the links that the scenario "What may differ" names are excepted

#### Scenario: A graph around a link to a hidden page

- **WHEN** a restricted reader asks for the graph around a page whose units and relations link a page that no page it may see answers
- **THEN** the seeds, nodes, edges, counts and caps are the same whether the linked page is withheld or absent

#### Scenario: A bare link only a withheld page answers

- **WHEN** a visible page links a bare name that only a withheld page answers
- **THEN** a restricted reader's link list leaves the name out, and the page text and frontmatter show `[unavailable]` in its place, exactly as when no page answers it

### Requirement: Counts follow filtering and whole-vault aggregates go to the owner

A count or rank a restricted caller receives SHALL be computed over the entries it receives, and retrieval diagnostics computed before release decisions SHALL NOT be returned to it. Under a governed policy such a caller's recall SHALL run without the graph lane and graph enrichment, decided before the shared recall cache is consulted; its link suggestions SHALL rank over the pages it may see, without the graph lane and without whole-corpus rank numbers, from one recall of the fixed over-fetch pool that recall itself uses, so that a query withheld pages dominate returns fewer suggestions rather than taking more work. A whole-vault aggregate that a restricted view cannot recompute SHALL be served to the owner only under a governed policy, and SHALL answer other audiences with `available: false` and `reason: "audience_restricted"`, decided before anything is read.

#### Scenario: A count beside a filtered list

- **WHEN** a restricted caller receives a filtered list with a count or ranks
- **THEN** the count equals the list's length and the ranks are consecutive

#### Scenario: A whole-vault aggregate asked for by a restricted caller

- **WHEN** a caller other than the owner asks for an audit, a registry inferred from the corpus, or a coverage block under a governed policy
- **THEN** it receives `available: false` with `reason: "audience_restricted"`, and the owner receives the aggregate unchanged

#### Scenario: A restricted caller recalls without the graph lane

- **WHEN** a caller other than the owner asks for recall with graph enrichment under a governed policy
- **THEN** its hits carry no graph hop, in-degree or enrichment, and match the answer from a vault without the withheld pages; the owner's recall is unchanged

#### Scenario: A restricted caller's link suggestions

- **WHEN** a withheld page matches a draft a restricted caller asks link suggestions for, or links pages the draft could link
- **THEN** the suggestions and their reasons are identical to the twin without that page

### Requirement: Restricted writers are confined to their writable scopes and inbox

A restricted writer is a principal that is not the owner under a non-empty policy, including an unresolved principal, or the owner reached through a connector whose denied set is not empty. A restricted writer's writable scopes SHALL come only from the `writable_scope_ids` of the client entry that its verified client binding matches; a caller that matches no entry SHALL have none. A non-owner without writable scopes SHALL be read-only under any non-empty policy, even without a residual scope or connector configuration. The host SHALL refuse a connector configuration in which a client's writable scopes are not policy scopes, meet its own denied set, belong to a client with an empty denied set, or are not denied to the default context and to every other client with a non-empty denied set. The host SHALL also refuse a configuration in which a declared residual scope is missing from the default denied set. The host SHALL also refuse a configuration that grants writable scopes when the policy declares no residual scope.

For every write (create, edit, replace, append, observe, move source and destination, delete, reclassify and registry overlay publication), a restricted writer SHALL be admitted only in one of two cases. In the first case, the target lies in a configured capture path; the membership that its path alone gives is non-empty, lies within the writer's writable scopes and is readable by it in full; and the proposed bytes keep exactly that membership. In the second case, the target exists, the writer reads it in full, and its scope set before and after the write is non-empty and lies within the writer's writable scopes. A move destination and a reclassified path SHALL be judged as creations. For file paths, confinement SHALL precede any existence check or generated-name allocation, and a path refused by confinement SHALL receive `WRITE_REFUSED: target is unavailable`. Stable identifier resolution SHALL keep its opaque missing errors, identical for withheld and absent references. Structured Records and Planning mutations SHALL apply the same ceiling to their current and proposed canonical subjects. They SHALL keep their existing opaque unavailable errors and leave canonical data unchanged on refusal. Every writer, the owner included, SHALL keep each capture page's membership equal to its path's membership. Source capture, episode recap and note doors SHALL place a restricted writer's page under the first capture path, in sorted order, that lies in the same top-level tree as the shared destination and where the writer may create, keeping the folders below that tree; with no such path, the write SHALL be refused. An explicit destination SHALL never be redirected. Entity creation generates its destination from the entity type's folder and SHALL keep that destination; write admission SHALL refuse it outside the writer's inbox.

A write door's side effects on a page outside a restricted writer's writable scopes and inbox SHALL be skipped: neither written nor refused. These side effects are activity log and index entries, a cited Source's `ingested_into` back-reference, and link rewrites in linking pages. A Records transition SHALL NOT skip its audit entry: a caller whose write ceiling excludes the activity log SHALL be refused, with nothing written. A skipped side effect on a page withheld from the writer SHALL leave every response detail as it is with no such page. Workflow state that a door keeps under `_Governance/curation/` or `_Schema/relation-reviews/` SHALL be written for a restricted writer. Curation runs SHALL use their content-addressed run ids; episode journals SHALL stay keyed to their audience. No audience is served the governance tree, and the residual scope withholds unclassified relation reviews; the policy documents and the activation manifest SHALL stay refused. A vocabulary change that the vocabulary authority has granted to the caller SHALL be admitted to the registry storage that the grant names. Without that grant, the caller SHALL receive the vocabulary authority's own refusal. No other write SHALL gain authority from a vocabulary grant.

Durable import jobs SHALL retain verified client and origin-session identity without storing a bearer or a snapshot of writable grants. Each authority check SHALL revalidate the live origin and current host write authority. Older jobs without client bindings SHALL gain no client authority. Origin revocation SHALL pause the job at its committed checkpoint; revocation during the commit check SHALL roll the batch back. Explicit continuation SHALL prove the current caller's authority. Job ownership SHALL remain bound to audience and issuer.

#### Scenario: Read access does not grant structured write authority
- **WHEN** a non-owner appends or updates a readable SQL collection without host write authority for its canonical subjects
- **THEN** the operation returns its existing opaque unavailable error and leaves canonical rows unchanged
- **AND** a configured writer can mutate subjects inside its writable scopes only when their proposed membership remains admitted

#### Scenario: A granted import survives a writer restart
- **WHEN** a client-bound import commits a batch and the writer restarts while its origin and host grant remain valid
- **THEN** status reports that source proof needs rechecking, and later batches complete under the same client binding
- **AND** the service's own authority does not replace the job's authority

#### Scenario: A revoked import origin cannot keep writing
- **WHEN** the origin session of a granted import is revoked between batches or during a commit check
- **THEN** the job pauses with its last committed checkpoint and no later rows commit
- **AND** explicit continuation requires a currently authorized caller

#### Scenario: A fenced connector cites a shared Source
- **WHEN** a fenced connector creates a note in its inbox whose `sources:` names a Source that it may read but not write
- **THEN** the note is written, the Source's bytes are unchanged, and the response warns that the back-reference was skipped without naming a path

#### Scenario: Activity pages outside the inbox
- **WHEN** a fenced connector creates a page in its inbox, and the activity log and the top index lie outside its writable scopes
- **THEN** the page is written and the log and the top index are unchanged

#### Scenario: Workflow state of a restricted writer
- **WHEN** a fenced connector prepares, records and resumes an episode
- **THEN** each step succeeds, its journal is kept under the governance tree, and no policy document changes

#### Scenario: A vocabulary change by a non-owner session
- **WHEN** a non-owner session saves an entity type, once before the owner grants that change and once after
- **THEN** the first call receives the vocabulary authority's refusal with a request id and the registry is unchanged, and the second call changes the registry

#### Scenario: Write-down into a shared page
- **WHEN** a fenced connector edits a page it may read that carries a scope outside its writable scopes
- **THEN** it receives `WRITE_REFUSED` and the page is unchanged

#### Scenario: Declassification by move or metadata
- **WHEN** a restricted writer moves its matter page out of the matter, or edits the page's metadata so that the page leaves a writable scope
- **THEN** it receives `WRITE_REFUSED` and nothing changes

#### Scenario: Creation in another matter
- **WHEN** a restricted writer creates at a path in another client's matter, once where a withheld page occupies it and once where nothing does
- **THEN** both answers are the same `WRITE_REFUSED` and no bytes change

#### Scenario: Inbox creation and inbox privacy
- **WHEN** a fenced connector creates a page in its inbox, and another fenced connector searches, recalls and reads
- **THEN** the page is written and named in the response, and the other connector never receives it

#### Scenario: A writer without write authority
- **WHEN** a non-owner audience with no client entry writes a file path under a governed policy, or any restricted writer edits a page under `_Schema/`
- **THEN** it receives `WRITE_REFUSED`

#### Scenario: An overlapping configuration
- **WHEN** a client's writable scope is not denied to another fenced client
- **THEN** the connector boundary is unavailable until the host repairs the configuration

### Requirement: A restricted caller's answers name no withheld page

For a caller that the policy may withhold a page from, the dispatcher SHALL pass the whole answer of every command through the reference gate that excerpts use. The gate SHALL put `[unavailable]` in place of each reference that no page the caller may see answers, embed mark included. An answer whose raw `content` the gate changes SHALL omit `content`. The owner SHALL read every answer as released.

#### Scenario: A released page links a withheld page

- **WHEN** a restricted reader reads a page that the policy releases to it in full
- **AND** the page's body links a page that the policy withholds from that reader, as a wikilink with or without an alias, as an embed or as a vault path
- **THEN** the body carries `[unavailable]` where the link stood and keeps the rest of its text
- **AND** the answer has no raw `content` and names the withheld page nowhere, its outbound links included

#### Scenario: A search result for that page

- **WHEN** a restricted reader's `find` returns the released page
- **THEN** its excerpt carries `[unavailable]` where the link stood and names the withheld page nowhere

#### Scenario: An answer that prints a part of a page

- **WHEN** an answer prints a part of a page: a search excerpt that is cut inside a reference, a unit, a graph node, a title or the lines that an edit preview matched
- **THEN** the part shows no piece of a reference that the whole page's read marks

#### Scenario: A reference field with a hidden entry

- **WHEN** a restricted reader reads a page whose `sources`, `transcripts`, `superseded_by` or other reference field names a withheld page, quoted or as an unquoted YAML link
- **THEN** the field carries `[unavailable]` in place of that entry and keeps the others
- **AND** a read leaves no entry out of any frontmatter list, and words beside a link that the caller may follow stay, unless in a reference field those words end in `.md` and no visible file answers them
- **AND** a write or a preview that puts that value back over the entry is refused
- **AND** a filter reads the marker, and an answer that repeats the entry elsewhere shows the marker or leaves the entry out, the same for a withheld and an absent page
- **AND** no report tells a restricted caller whether the entry resolves to a page

#### Scenario: The owner reads the page

- **WHEN** the owner reads the same page
- **THEN** the body carries the link as written

#### Scenario: A policy that withholds nothing from the caller

- **WHEN** a caller other than an unrestricted owner reads a page that links a page nobody has written, in a governed vault that withholds nothing from that caller
- **THEN** the body carries `[unavailable]` where the link stood, as it would once a page is withheld

### Requirement: The guarantee and what it does not cover

No answer that the system writes to a restricted caller as text or data, and no text file that it hands over, SHALL contain a reference to a page that the caller may not open, whole or in part, in plain form, in one layer of percent, HTML or backslash encoding or as an `item_key`. A file of another kind that the caller may open SHALL be handed over as it is, and can hold such a name. A bare file name in a page's prose, and a path not written as a vault path, SHALL keep their text.

#### Scenario: A vault without rules

- **WHEN** a vault has neither a policy nor a collection in the store
- **THEN** every caller reads each reference as the owner does

#### Scenario: A path whose names hold spaces or punctuation

- **WHEN** a text holds a path from the managed root or from a top folder that the caller can see, and no visible file answers it
- **THEN** `[unavailable]` stands in place of everything up to the next file ending in that line, or up to a later path that ends at that file ending and that a visible file answers
- **AND** the longest start that ends at the end of a word and that a visible page or folder answers stays, but not a folder that a slash and a further name follow
- **AND** a link, a bracket, a quote, a code span or emphasis around the path ends it, and so does the cut of an excerpt that no page of the answer holds

#### Scenario: What a text can still show

- **WHEN** a path starts at a top folder that holds nothing the caller can see and is neither all that stands beside the links in an entry of a reference field nor the whole of a page property, a property name, a list entry or a field of a row that is read as a row, that names a page or an attachment and whose first folder name holds no space, or a path outside backticks has no file ending and holds a punctuation mark or a space before its second separator, or a name is encoded twice, or a name holds the mark that closes the bracket or quote around it
- **THEN** the path, the words from the punctuation mark or the closing mark on, or the encoded name keep their text, whether or not such a page exists

#### Scenario: A file that is not text

- **WHEN** a restricted caller may open a picture, a sound, a PDF, an office file or an archive
- **THEN** it gets the bytes as they are, and nothing checks them for the name of a hidden page
- **AND** the text that the system extracted from the file carries `[unavailable]` in place of such a reference

### Requirement: A restricted answer never tells whether a hidden page exists

The reference gate SHALL treat a withheld page and an absent page the same, so that a restricted caller's answer or error equals the one from a vault without the withheld pages. Only what the scenario "What may differ" names is excepted. A bare file name SHALL count as a reference only in an error or an adoption answer. A reference that a visible page or file answers, a web address, an anchor of the same page and other prose SHALL stay as written.

#### Scenario: A guessed name

- **WHEN** a restricted writer puts a guessed name in its own page, in any form of reference, and reads or searches that page
- **THEN** each answer is the same whether a withheld page answers the name or no page does

#### Scenario: A guessed path as the whole of a property or a row field

- **WHEN** a restricted writer puts a guessed path, from any top folder, as the whole of a page property, a property name, a list entry or a field of a collection or dataset row, and reads that page, that row, the row's history or any other answer that prints the value
- **THEN** a path that ends in `.md` or in the ending of a picture, a sound, a video, a PDF, an office file, a book or a saved web page reads as `[unavailable]` unless a visible file answers it
- **AND** a text whose first folder name holds a space, a text of several lines, a path of code or data and any other text follow the rules for text
- **AND** the page keeps its other properties and the collection keeps the row, whether a withheld page answers the path or no page does

#### Scenario: A page that the access file excludes

- **WHEN** `_access.yaml` excludes a page that no rule withholds, and a restricted caller reads a page that links it, or names it by path, bare name, title or id
- **THEN** the answer equals the answer for a page that does not exist, also in a vault whose rules were removed

#### Scenario: An excluded page that links a visible one

- **WHEN** `_access.yaml` excludes a page that links a visible page, and a restricted caller asks for the inbound links, the graph, the counts or the context of the visible page
- **THEN** the answer holds no row, no count and no text of the excluded page
- **AND** a link by bare name counts for the visible page, also when an excluded page has the same file name

#### Scenario: A recall item whose text names an excluded page

- **WHEN** a restricted caller's recall reaches a visible item whose title or line links an excluded page, in a vault with or without rules
- **THEN** the packet keeps the item and shows the link as it does when no page has that name

#### Scenario: A kept revision whose text names an excluded page

- **WHEN** a restricted caller reads the history of a page, and a kept revision links a name that a visible page and an excluded page have
- **THEN** the history is the one of a vault without the excluded page

#### Scenario: The history of a page that moved

- **WHEN** a restricted caller reads the history of a page that had another path when a revision was kept
- **THEN** the answer holds that revision, whether or not another page has the old path now
- **AND** it leaves the revision out when a rule or the access file hides the old path from the caller

#### Scenario: An excluded file is downloaded

- **WHEN** a restricted caller asks for a download of an excluded page or an excluded original, also through a link that was made before the exclusion
- **THEN** the refusal equals the one for a file that does not exist

#### Scenario: The access file changes

- **WHEN** `_access.yaml` starts or stops excluding a page that a restricted caller already read
- **THEN** the caller's next request follows the file as it is now, also where an earlier answer, verdict or set of pages was kept

#### Scenario: The parent of a page is hidden

- **WHEN** a page that a restricted caller may see names a video or a picture as its parent, and the caller may not see that parent
- **THEN** a search finds the page by its own words and its own fields, as it does when the parent does not exist
- **AND** no field of the parent decides whether the page is found
- **AND** a parent with a protected name takes its page along, whether or not the parent exists

#### Scenario: A page inherits its scopes from an excluded page

- **WHEN** `_access.yaml` excludes a video or a long Source, but not the pages of its scenes or parts, in a vault with rules
- **THEN** a restricted caller's answer about such a scene or part is the one of a vault without the video or the Source
- **AND** the exclusion and its removal count from the next request
- **AND** the unrestricted owner still reads the scene
- **AND** a restricted writer that edits, moves, deletes or files over the scene, or files a page that names the video as its parent, gets the refusal of a vault without the video
- **AND** the scene stays withheld from a restricted caller after its deletion, in the trash too
- **AND** the picture of the scene is withheld with its page, in each vault whose rules read what a picture is from its page, such as by a tag

#### Scenario: A page is deleted

- **WHEN** a restricted caller lists the trash, after the deletion of a page or a folder that it may not see
- **THEN** no listing names the copy or its deletion record, whose name holds the old path
- **AND** the record of a page that the caller may see still shows, and so does the record of a folder that held only such pages
- **AND** the list of the trash gives the caller no number of links that led to the page, and does not tell whether any was left
- **AND** no list names an empty folder when a rule withholds, by its path, all that lies in it
- **AND** the unrestricted owner's listing is unchanged

#### Scenario: The unrestricted owner and an excluded page

- **WHEN** the unrestricted owner reads a page that links an excluded page
- **THEN** the page's text and its fields are as the owner wrote them
- **AND** every other part of the answer is the one of a vault without the excluded page

#### Scenario: A visible file beside a hidden page of its name

- **WHEN** a file or folder that a restricted caller may see stands beside a withheld page whose name is that name with `.md`
- **THEN** each answer names the file or folder as in a vault without that page
- **AND** the media status of a file whose page is withheld or absent gives neither a name nor a state of that page

#### Scenario: What may differ

- **WHEN** a restricted caller's answer is compared with the one from a vault without the withheld pages
- **THEN** the order of full-text results MAY differ, and so which of them a small `limit` returns
- **AND** in a vault of files, the number of results under a small `limit` MAY differ
- **AND** where rules use sensitivity classes, a page that cites a withheld page with a class MAY be withheld with it
- **AND** a page that a bridge releases MAY be withheld when a source of the bridge is gone or excluded, and stay released when a rule withholds the source
- **AND** after the deletion of a folder that held a withheld page, its other pages MAY be withheld in the trash with it
- **AND** the presence of the trash folder and the number of folders MAY differ after a deletion
- **AND** in a vault of files, a list MAY name a folder that is empty since the deletion of its last page, when a rule or an entry of `_access.yaml` withheld that page by itself and not the folder
- **AND** in a vault of files, the downloaded record of a deletion MAY hold the number of links that led to the page
- **AND** under load, the names in `coverage_not_measured` MAY differ
- **AND** a data file that a visible page and a withheld page both declare MAY be withheld
- **AND** a file of an archive whose own page is excluded MAY be shown where the same file with no page is withheld
- **AND** a link to a visible page MAY be missing when its path also fits a withheld page outside the managed root or, in a context, a withheld page whose path differs only in upper and lower case
- **AND** a recall packet MAY leave out an item, and a page history MAY leave out its kept revisions, for a link to a page that a rule withholds, as they did before this requirement
- **AND** an entry MAY be missing when it repeats a writer's own row or mapping in a place that the gate does not know, and a field in it that has a name the product uses for paths holds the path of a withheld file; the answer without that file MAY print that path as written
- **AND** the preview of a stored plan that folds duplicates or episodes, or that is about an entity, and the refusal to run it MAY tell a page of the plan that is withheld from one that is gone, by the health and the code, but not by a name or by text of the page
- **AND** a writer that files a page with the id of a withheld page MAY be refused, without a name or a path

#### Scenario: The product's own examples

- **WHEN** a restricted caller asks for a collection contract, the authoring contract or the starter folders
- **THEN** each example path and suggested folder in the answer stays as written, whether or not a page has that name

#### Scenario: A guess in a request argument that names no path

- **WHEN** a restricted caller sends a guessed reference in an argument such as `mode` or `note_type` and the error repeats it
- **THEN** the error is the same whether a withheld page answers the guess or no page does

#### Scenario: An error that names a hidden file

- **WHEN** the error of a restricted caller's command, or an adoption answer, names a file by its bare file name
- **AND** the caller did not send that name, no visible file has it and the product does not define it in every vault
- **THEN** the text carries `[unavailable]` in its place

#### Scenario: Text that names no hidden page

- **WHEN** a restricted reader reads a page that links a visible page, an image it may see, a web address and an anchor of the same page
- **THEN** each of them stays as written and the answer keeps its raw `content`

### Requirement: A closed folder is absent from every reply

A page or file in a folder that `_access.yaml` excludes SHALL be absent from every reply to every caller, the unrestricted owner included. The reply SHALL equal the one of a vault with the same rules and without what the folder holds: no path, title, text, count, suggestion or other refusal. This SHALL hold from the first request after the closing, in each kind of vault. The shared reads of pages SHALL leave out what is closed, and code that needs it SHALL say so where it reads.

#### Scenario: Every reading mode

- **WHEN** the owner or a restricted caller asks any reading mode of any command, in a vault that holds a closed folder
- **THEN** the answer equals the one of a vault without the pages, files, collections and pictures of that folder
- **AND** a reading mode that is added later is asked the same, or it gives its reason why it reads no page

#### Scenario: A folder is closed after its pages were read

- **WHEN** a folder is closed after its pages were indexed, listed, counted or reported
- **THEN** the next reply is the one that the vault gives when those pages are deleted
- **AND** no reply waits for a repair or a background pass to leave them out

#### Scenario: A new path beside a hidden folder

- **WHEN** a restricted caller writes a new page, folder or file at a path that is another spelling of a folder that is hidden from them, or that holds only files that are hidden from them
- **THEN** the hidden folder does not decide the spelling, and nothing is written into it
- **AND** no answer gives its name

#### Scenario: The owner writes beside a closed folder

- **WHEN** the unrestricted owner creates or moves a page, folder or file, preserves a file or saves a typed note at a path that is another spelling of a folder that `_access.yaml` excludes
- **THEN** the write is refused as a write into that folder is, and nothing is saved in an open folder
- **AND** the refusal does not give the name of the folder

#### Scenario: The status of all imports

- **WHEN** the unrestricted owner reads the status of all imports, and one stage holds a file of a closed folder
- **THEN** the status still lists that file, because the staged copy can be the only one

#### Scenario: A proposal that was made from a hidden page

- **WHEN** a caller lists, counts, opens, decides or applies an import proposal that names a page that is hidden from them
- **THEN** the answer is the one for a proposal that was never made
- **AND** a restricted caller gets a proposal that names no page only when they submitted it, also when somebody else submitted an equal one
- **AND** a new proposal that names such a page is refused as one that names a page that does not exist, and its reply tells nothing of the text of that page

#### Scenario: A file that left the stage

- **WHEN** a restricted caller reads an import after another caller filed a file whose text hides it from them
- **THEN** the import reads as if the file had never been staged, because the page that it was filed as is hidden
- **AND** while a rule or a closed folder can hide pages, a file whose page has moved or gone since is left out for this caller too

#### Scenario: The status of an import with many files

- **WHEN** a restricted caller reads the status of a folder whose files other callers filed, while a rule or a closed folder can hide pages
- **THEN** the reply lists the runs without a count of filed files, and it judges no page of the import for that
- **AND** the status of one run judges the pages of that run only
- **AND** the reply of a filing step counts the runs that this caller scanned and the run that it moves on, says that it counts no other, and is made without judging the pages of another run

#### Scenario: The record that an import keeps

- **WHEN** a caller other than an unrestricted owner reads or lists the run document of an import, the report page of its run, the index of its run or the series file of its stage
- **THEN** the answer equals the one for a file that does not exist

#### Scenario: A link to a closed page

- **WHEN** an open page links or cites a closed page or another closed file, by path or by name
- **THEN** each list, graph, count and check treats the link as one that leads to nothing, so an audit reports it like the link to a deleted file
- **AND** the text of the open page keeps the link for the owner, as its author wrote it
- **AND** a field that lists the pages it draws on leaves the link out, as it does for a page that is gone
- **AND** a name that an open page and a closed page share leads to the open page

#### Scenario: A page is deleted and its folder closed later

- **WHEN** a page is deleted, and the folder that it lay in is closed after that
- **THEN** its copy in the trash is as closed as the page would be, in the list of the trash and in a read of the copy
- **AND** a restore names no closed page

#### Scenario: Another path to a hidden file

- **WHEN** a caller names a file of a closed folder by a path with a doubled slash, with a step up or through a link, or a restricted caller names so a file that a rule withholds
- **THEN** the reply equals the one for a path that leads to no file

#### Scenario: Work on all that the vault holds

- **WHEN** an index is kept up to date, or the owner moves, backs up or exports the whole vault
- **THEN** the work takes the closed pages along, and it leaves no closed page behind or broken
- **AND** the reply that an assistant gets about that work names and lists no closed page

#### Scenario: What an earlier state can still change

- **WHEN** a folder was just closed
- **THEN** the raw score of a full-text search MAY change until the word index has followed, and the graph of a vault of files MAY answer that it is being refreshed, while an audit of its rows still takes the link of an open page to a closed one as resolved
- **AND** in a vault with a store, a link by a name that a closed page shared MAY be missing until the store has read the access file
- **AND** a count of what was shown or decided before MAY stay, as after the deletion of a page
- **AND** the state and the plan of an export or a cutover of all collections MAY follow from a closed collection, without its name

### Requirement: A restricted writer cannot write the marker over a reference

A write by a caller whose reads the gate restricts SHALL be refused with `WRITE_REFUSED`, before anything is written, when it drops a stored reference that no page the caller may see answers and adds an `[unavailable]`. The message SHALL tell the writer to leave that text as it is. Neither the decision nor the message SHALL tell whether a withheld page answers the reference.

#### Scenario: A writer writes its gated read back

- **WHEN** a restricted writer reads its own page, which links a page withheld from it, and writes that body back whole
- **THEN** the write is refused with `WRITE_REFUSED` and the stored page keeps the link

#### Scenario: A preview of that write

- **WHEN** the writer sends the same body with `validate_only`
- **THEN** the preview is refused with the same code and message as the commit

#### Scenario: The stored page holds a literal marker

- **WHEN** the stored page holds a literal `[unavailable]` and a link to a withheld page, and the writer drops the literal one and writes the marker over the link
- **THEN** the write is refused and the stored page keeps the link

#### Scenario: A write adds the marker to the frontmatter

- **WHEN** a restricted writer's text for a stored page holds more `[unavailable]` in its frontmatter than the stored page does
- **THEN** the write is refused, whether or not the stored page holds a reference that the writer cannot open
- **AND** a manifest revise takes this rule, and a record update or a bulk upsert does not
- **AND** a list whose one entry is the word `unavailable` is written, unless a reference that the writer cannot open goes from the frontmatter in the same write

#### Scenario: A writer edits other text of that page

- **WHEN** the same writer replaces other text of the page
- **THEN** the edit is written and the page keeps the link

#### Scenario: A writer deletes a reference it cannot open

- **WHEN** a restricted writer removes such a reference and writes no marker in its place, and the reference does not go from a frontmatter that still holds a marker
- **THEN** the edit is written, whether a withheld page answers the reference or no page does

#### Scenario: The stored page spells the link differently in YAML

- **WHEN** a frontmatter value of the page folds, quotes or escapes a link to a withheld page, and the writer sends back the value that its read showed
- **THEN** the write is refused and the stored page keeps the link

### Requirement: A restricted collection write cannot write the marker over a reference

A manifest revise and its validation, a record update, and each row that a bulk upsert replaces SHALL follow the same rule as a restricted writer's page write. A call that would put `[unavailable]` over a reference SHALL be refused with `WRITE_REFUSED`; a bulk upsert SHALL reject that row and name the reason in its outcome.

#### Scenario: A writer revises a collection from its gated read

- **WHEN** a restricted writer reads a collection's manifest page, which links a page withheld from it, and sends that text back as a revise or for validation
- **THEN** the call is refused with `WRITE_REFUSED` and the stored manifest keeps the link

#### Scenario: A writer replaces a record that links a withheld page

- **WHEN** a restricted writer sends a bulk upsert row or a record update whose text carries `[unavailable]` where the stored record holds the link
- **THEN** that row or update is refused with `WRITE_REFUSED` and the stored record keeps the link
- **AND** an update of the record's other fields is written

### Requirement: Every exit of stored text names where it is decided

Each HTTP route, MCP resource, prompt and extension method SHALL stand in the list of this requirement's first scenario with the place that decides a restricted caller's text. A check SHALL fail when one is registered that the list does not name. The check sees registrations only, not code that adds stored text after the dispatcher.

#### Scenario: The list of exits

- **WHEN** a restricted caller gets text through an exit
- **THEN** the place that this list names decides the text

| Exit | What it gives | Where it is decided |
| --- | --- | --- |
| MCP tools, `/mcp`, `/api/{exposed_name}` | A command's answer or error. A plugin hook's packet, a saved result, a job's state, a held save and an upload's state are fetched through these. | The dispatcher (`writer_lease.invoke_command`), by the caller's view |
| Page titles that an MCP reply gets after the dispatcher | Titles read from the stored page | `page_names.read_identity` and its link renderer, by the caller's view |
| `collections.sql_queries` | Values of an expression over stored text | `query_engine/sql_copy.py`, before a statement runs; then the dispatcher |
| `/download`, `evermatter://original/{grant}` | A file's exact bytes | `egress.release_allows_download`, when the link is minted and when it is served: the file's level, then each reference in its text |
| `/download` with a picture box, a frame or an audio range | Pixels or sound of one original | `egress.release_allows_download` and `release_allows_frames`: the file's level. A picture's words are not read. |
| `skill://{name}/{path*}`, `skills/list`, `skills/get` | A vault skill's files | `skills_extension._offered`: a restricted caller gets none |
| `evermatter://adoption/runs`, `evermatter://adoption/run/{run_id}`, `continue_adoption` | The state of an adoption run | `egress.owner_only_aggregate`: a restricted caller gets none; another caller's text passes the dispatcher's filter |
| `/upload`, `/upload/sessions`, `/upload/sessions/{session_id}` | A receipt of the caller's own file | The route: a receipt names only what this caller sent |
| `/review/confirm` | A page that settles a held save | The route: only the signed-in owner |
| `/upload/send`, `/upload/sessions/sender`, `/studio`, `/studio/`, `/studio/assets/{asset_path:path}`, `/claude-plugin.zip`, `/favicon.ico`, `/favicon.svg`, `/api/openapi.json` | Files that the package ships | No stored text |
| `/health`, `/health/ready`, `/metrics.json`, `/control/promote`, `/import-recipient`, `/.well-known/exomem-cell`, `/.well-known/evermatter-cell`, `/.well-known/openid-configuration`, `/.well-known/oauth-protected-resource` | State, counters, keys and identity of the server | No stored text |
| `/v1/vaults/{vault_id:str}/lease`, `/v1/vaults/{vault_id:str}/lease/{operation:str}`, `/v1/vaults/{vault_id:str}/collection-store-fence`, `/v1/vaults/{vault_id:str}/collection-store-fence/retire`, `/v1/vaults/{vault_id:str}/collection-store-fence/retired`, `/v1/vaults/{vault_id:str}/schema-fence`, `/v1/vaults/{vault_id:str}/schema-fence/admit`, `/v1/state/{namespace:str}/{operation:str}` | The lease and state records of writers | The coordinator's own token: a service of the operator, no caller of the vault |
| The command line on the vault's machine | Any stored text | None: it runs as the owner, whose account can read the files |
| `/internal/v1/restore/permission`, `/internal/v1/export/{step}`, `/internal/v1/import-recipient/register`, `/healthz` | Steps of a hosted export, import or restore | The service's own token: a service of the operator, no caller of the vault |

#### Scenario: A new route

- **WHEN** a change registers a route, a resource, a prompt or an extension method that the list does not name
- **THEN** the check fails and names the registration

#### Scenario: A title that is added after the dispatcher

- **WHEN** a restricted caller's MCP reply names a page whose title holds a reference that no visible page answers
- **THEN** the title carries `[unavailable]` in its place

### Requirement: A restricted caller computes on the marked text only

A window, a cut, a pattern, a comparison, a sort or a group that a restricted caller chooses SHALL work on the text in which `[unavailable]` stands for each reference that no page the caller may see answers. Positions SHALL count stored characters. Full-text search, and a comparison or an order by `item_key`, SHALL use the stored text. The first scenario lists the parameters that were checked. A name that many questions lead to is outside this requirement.

#### Scenario: The list of parameters

- **WHEN** a restricted caller sends a parameter that chooses a window, a cut, a pattern or a comparison
- **THEN** the parameter works on what this list names

| Parameter | Commands | What it works on for a restricted caller |
| --- | --- | --- |
| `offset`, `next_offset` | `read_memory` on a long source | The marked text of the whole part, read with the edges of the parts beside it |
| The passage that a search picks | `find`, `search`, `ask_memory` | The marked text of the page, or of the whole part that holds the passage |
| `max_chars`, `max_body_chars`, `max_chars_per_source` | `fetch`, `get`, `review_item_context`, `connect_memory`, `adoption_studio` | The marked text, which is then cut |
| `max_chars` | `activate_context` | Whole entries. A text that an entry cuts takes the rule for a cut text. |
| `filters`, a negated one included | `find`, `ask_memory` | The marked value of each property. An index over stored text only proposes pages. |
| `filters`, `sort_by`, `aggregate`, `date_column`, `timeline`, and the filter, sort, group and total of a typed `query` | `record_memory`, `plan_memory` | The marked value of each field, before a row is chosen, ordered or counted |
| `filters`, `columns`, `sort_by`, `aggregate`, `date_column` | `query_data`, `query_dataset` | The marked rows and column names |
| `sql` | `record_memory` | The marked copy |
| `title` of an exact lookup | `record_memory` | A whole title. One that holds a hidden reference finds no row. |
| `old_string`, `edits`, `heading`, `row_key` | `edit`, `edit_memory` | The marked text. A match that touches a hidden reference does not count and is not replaced. |
| `span` | `observe_memory` | The marked text of each list item |
| `limit`, `cursor`, `continuation`, `after`, `depth` and each other `max_` count | Every listing | Whole entries that the caller may see |
| `item_key`, `unit`, `record_path`, `tag`, `key`, `value` | `record_memory`, `observe_memory`, `query_data`, `provenance_report` | A whole stored name or value. A caller that sends it exactly learns that it is there. |
| A title or path that no page answers | Each command that takes a page, and `sql` for the name of a collection | The visible titles nearest to it. A title that holds a hidden reference is never offered. |
| `region`, `tile`, `start_sec`, `end_sec`, `at_sec` | `read_media`, `get_video_frames`, `/download` | Pixels or sound: the file's level |
| `query`, `turn`, `conversation` | `find`, `search`, `ask_memory`, `graph_context`, `evolution`, `activate_context` | The stored words |

No command takes a regular expression.

#### Scenario: A window inside a hidden link

- **WHEN** a restricted caller reads a long source with an `offset` that lies inside a hidden reference, on its second bracket or in the part after the one where it starts
- **THEN** the window shows the marker and no letter of the name

#### Scenario: A filter with one more letter

- **WHEN** a restricted caller filters pages, records or a data file by a part of a hidden name, once with the right next letter and once with a wrong one
- **THEN** both answers are the same
- **AND** the same holds for a negated filter that a search index answers

#### Scenario: A title that is nearly right

- **WHEN** a restricted caller names a page or a collection that does not exist, with a part of a hidden name that a visible title holds
- **THEN** the refusal offers no title that holds a hidden reference

#### Scenario: A sort and a group over hidden names

- **WHEN** a restricted caller sorts or groups rows whose text holds hidden references
- **THEN** the order and the groups are those of the marked text

#### Scenario: An edit that is placed by a guess

- **WHEN** a restricted writer gives a part of a hidden name as the text, the heading, the row or the list item to change
- **THEN** the answer is the one for text that the page does not hold, and nothing is written

#### Scenario: A search for a hidden name

- **WHEN** a restricted caller searches for a name or a part of it that a page mentions
- **THEN** the search can return the page, and its text carries `[unavailable]` in place of the name
- **AND** the answer is the same whether a withheld page has the name or no page does, except that the order of results can differ

### Requirement: A restricted download of a text file gives no hidden reference

A download, and the mint of its link, SHALL refuse a restricted caller when the file's level releases it and its text holds a reference that no page the caller may see answers. The refusal SHALL say to read the page instead, and SHALL NOT tell whether a withheld page answers. A withheld file SHALL answer as a missing file. A file that is not text SHALL be decided by its level alone, whatever it holds. The owner's downloads SHALL be unchanged.

#### Scenario: A text that is too long to decide

- **WHEN** a restricted caller asks for a text file that is longer than the gate decides
- **THEN** the download is refused with that reason

#### Scenario: A page that links a withheld page

- **WHEN** a restricted caller asks for a link to a page that the policy releases in full and that links a withheld page, or uses a download token on its path
- **THEN** both answer with that refusal, which says that the file holds a link the caller cannot open, and name no page
- **AND** a page that links an absent page gets the same answers

#### Scenario: A page that links only visible pages

- **WHEN** a restricted caller downloads a page whose references visible pages answer
- **THEN** it gets the exact bytes

#### Scenario: A link that was minted before

- **WHEN** a page that a file links is gone or withheld after the link was minted
- **THEN** the link answers with that refusal

### Requirement: Restricted SQL computes over marked text

The copy that a restricted caller's SQL statement reads SHALL hold `[unavailable]` in place of each reference that no page the caller may see answers, before the statement runs.

#### Scenario: An expression over a hidden reference

- **WHEN** a restricted caller's statement takes a part of a text cell that links a withheld page, with `substr`, `replace`, `hex`, `instr` or `LIKE`
- **THEN** the result holds no part of the name and equals the result in a vault where no page has it

### Requirement: An encoded name is a name

The `item_key` of an imported row spells its natural key. For a restricted caller, an `item_key` that holds a hidden reference, or that was cut to its limit, SHALL read as `[unavailable]`, in a SQL copy too. A collection whose natural key has a link field SHALL give such a caller no `item_key`, because a link names its page by a bare name. A row's label SHALL leave out such a field.

#### Scenario: The key of an imported row

- **WHEN** a restricted caller reads a row whose natural key has no link field and holds a reference that no page it may see answers
- **THEN** the row's `item_key` is `[unavailable]`, and the answer equals the one where no page has that name
- **AND** the `item_key` of a row without such a reference is unchanged, and the owner reads every key

#### Scenario: A natural key with a link field

- **WHEN** a restricted caller selects, filters or sorts by the `item_key` of an imported collection whose natural key has a link field, in a typed query or in SQL
- **THEN** the request is refused as for a field that the caller cannot see, whether or not a page has the linked name

#### Scenario: The label of a row

- **WHEN** a restricted caller reads a link to a row whose natural key is a link to a hidden page
- **THEN** the label is the row's `item_key`, which for a record that was not imported spells nothing

### Requirement: A cut text that shows a hidden reference is marked

A restricted caller's answer SHALL carry `[unavailable]` in place of an unclosed `[[`, the text before an unopened `]]`, an unclosed Markdown or HTML address, and a vault path or a memory reference that an ellipsis cuts. A cut text whose answer names its page SHALL take the decision of that page's whole text. Three pieces with no page beside them SHALL keep their text, because nothing in them shows a reference. This requirement's last scenario names them.

#### Scenario: A cut link beside its page

- **WHEN** an answer gives a page's path or reference and a text of that page that ends inside a link
- **THEN** the text shows no part of the link's target

#### Scenario: A cut link beside nothing

- **WHEN** an answer gives a text that ends inside a link and names no page for it
- **THEN** the text shows no part of the link's target

#### Scenario: A cut piece that shows no reference

- **WHEN** an answer cuts a text by its own fixed length, names no page for it, and the piece is a text below 60 characters without an ellipsis, a bracket or a link mark, or is the end of a literal path or a bare word whose start was cut off, or is cut at both ends
- **THEN** the piece keeps its text, which can be a part of a hidden name

### Requirement: No file name is made from a title that hides something

An operation that a restricted caller runs SHALL make no file name from a stored text in which that caller reads `[unavailable]`, neither when it plans the name nor when it applies, resumes or retries what another caller planned. Its refusal SHALL repeat no word of the text. A file name that was planned from a stored text SHALL read as `[unavailable]` in an answer to a restricted caller. A name from the caller's own argument takes no such rule.

#### Scenario: A rename after a title that links a hidden page

- **WHEN** a restricted caller relocates a page whose title links a withheld page, and the file name does not follow the title yet
- **THEN** the page keeps its name and is listed as refused with a fixed reason
- **AND** the answer is the same when no page answers the link

#### Scenario: A plan that the owner made

- **WHEN** a restricted caller applies a stored plan of the owner that renames, creates or imports a page after such a title
- **THEN** the plan is refused with the fixed reason, and nothing changes
- **AND** the owner can still apply it

#### Scenario: The preview of a plan that would make a page

- **WHEN** a restricted caller previews a stored plan that creates a page
- **THEN** every field that names the new page reads `[unavailable]`, whatever the title holds
- **AND** the owner's preview names the page

#### Scenario: A stored step on a page that the caller cannot see

- **WHEN** a restricted caller applies or resumes a stored plan with a step on a page that is withheld from it, and the call is refused
- **THEN** the refusal reads `[unavailable]` in place of the page's whole path
- **AND** the preview, and the refusal to approve the plan, are those of a plan on a page that is gone, and the plan stays open for its owner
- **AND** the preview of that plan shows only the id and the kind of that step, also when a visible page has the same name in another folder

#### Scenario: A stored step that keeps older text

- **WHEN** a restricted caller previews a stored plan with a step that has run, a step that changes a row, or a step on a page that changed since the plan was sealed
- **THEN** the preview shows only the id and the kind of that step, also when the caller may read the page as it is now
- **AND** the preview shows `[unavailable]` as the title of the plan, only the codes of its blockers, and no entity that the plan is about
- **AND** a proposed undo shows only the id and the kind of each of its steps
- **AND** an undo that needs a page hidden from that caller is refused as when the page is gone

#### Scenario: A run that the owner began

- **WHEN** a restricted caller resumes a run that the owner approved, retries its failed import or finishes a row that another caller held, and what is left names a page after such a text
- **THEN** the call is refused with a fixed reason and makes no such page
- **AND** the owner can still finish it

#### Scenario: A collection row whose name field links a hidden page

- **WHEN** a restricted caller previews the filename maintenance of a collection with a row that would move to such a name
- **THEN** the plan is blocked with a fixed reason that names no row, and the row keeps its file name

#### Scenario: A rename after a title that the caller reads in full

- **WHEN** a restricted caller relocates a page whose title holds no hidden reference
- **THEN** the plan shows `[unavailable]` in place of the new file name, and applying it renames the page

### Requirement: A guessed path tells nothing

A command that takes a path from a restricted caller SHALL answer a path that a withheld file or folder has as it answers a path that nothing has. A folder asked for as a file SHALL answer a restricted caller as absent.

#### Scenario: A file that one vault holds

- **WHEN** a restricted caller sends the path of a withheld page, picture or folder to `browse_memory`, `overview`, `read_media` or any operation of `process_media`
- **THEN** the answer is the one of a vault without that file

#### Scenario: An import of a folder

- **WHEN** a restricted caller imports a folder that holds a file that a rule or the access file hides from them, or names such a file for an import
- **THEN** no scan, plan or copy of the files in that folder holds that file, and no count of them, also when the file is hidden after the plan was made
- **AND** the import derives nothing from that file for that caller: a hidden chat export makes no transcripts, a hidden photo sidecar gives no caption, and a recording brings no hidden transcript
- **AND** an import that this caller began ends as the import of a folder without that file does, after as many calls and with the same counts
- **AND** the import of the other files goes on, except that a run whose planned file is no longer there asks for a new scan
- **AND** a file that is absent, and not hidden, is reported to this caller as to every other caller
- **AND** a link in the folder that leads to a hidden place reads as a link that leads nowhere

#### Scenario: An import that several callers move on

- **WHEN** an owner and a restricted caller each run steps of the import of one folder
- **THEN** the restricted caller reads each run, its counts and its finish as if the hidden files had never been in the folder, and a run of a hidden folder as a run that does not exist
- **AND** a scan summary that was made for another caller is left out of what the restricted caller reads
- **AND** a hidden file that a page has not filed yet leaves the page when the restricted caller moves it on, with no failure recorded, and the next call of a caller who sees the file scans it again and files it
- **AND** the owner gets each transcript and caption that an import by the owner alone gives, except the caption of a photo that the restricted caller filed first
- **AND** the sidecar of such a photo is reported as not applied and counts as unfiled, because it can hold the only copy of the caption
- **AND** no chat export and no sidecar that is hidden from one caller stops or ends the reading of it for another caller

#### Scenario: What an import leaves behind

- **WHEN** a restricted caller asks which files of an import are still unfiled
- **THEN** the answer always says to keep the source folder until the owner's status says that nothing is left, whether a hidden file is there or not
- **AND** the answer of a step of the import offers no discard, and says that only the owner's own `file` call on the folder says what is left
- **AND** the figures of a discarded window, and the counts of the background filing of an import, read as unknown for that caller
- **AND** a restricted caller cannot acknowledge a member of a discarded window: the refusal is the same for every window and path, and changes nothing
- **AND** a pending rename shows only when the caller may see both the renamed file and the staged file that it came from
- **AND** an owner who reads an import that a restricted caller finished reads the files that are left when the owner reads it, with the discard that they allow
- **AND** the owner's answer lists and counts each file that is left, also one that the access file excludes, because it can be the only copy

#### Scenario: A guess sent beside the page that holds it

- **WHEN** a restricted caller asks a command about a page or a collection that holds a guessed path, and sends the guess in another path argument of the same call
- **THEN** the answer shows the guess only in the field that repeats the argument, in `path` or `paths` where it names an item of the answer, in `outcome`, and in a warning about the argument by the rules for prose, and the stored value reads as it does without that argument
- **AND** the answer is the same whether a withheld file has the path or none does

#### Scenario: A path that a command only repeats

- **WHEN** a restricted caller sends a path to a command that looks no page up for it
- **THEN** the answer is the same whether a withheld file has the path or none does

#### Scenario: A named original or import file that is hidden

- **WHEN** a restricted caller asks for the status or the processing of an original, for the context of its page, or for the import of a chosen file, and the file is hidden from it
- **THEN** the answer is the one for a file that is gone
- **AND** a skipped import file that is hidden or gone shows its place in the caller's own list, and not its path
