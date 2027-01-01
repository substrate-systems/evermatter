# recall-read-path Specification

## Purpose
Keep the recall read path fast and correct on a managed server: idle reclamation retains the recall resolver, request threads never rebuild projections, and published catalogue admission survives strict readiness demotion. Optional graph expansion cannot veto admitted recall, and offline invocations keep a bounded source-of-truth fallback.

## Requirements

### Requirement: Idle Memory Reclamation Keeps What Is Expensive To Rebuild

Reclaiming memory from an idle process SHALL retain the recall resolver.

Measured on a 2,400-page vault: the resolver holds 3.05 MiB, and rebuilding it
costs a vault walk, an admission pass and a read of every admitted page —
39 seconds of page reads alone, paid on the thread of the next reader. Releasing
three megabytes from a process that is also holding a roughly one-gigabyte
embedding model does not justify that.

Eviction for correctness SHALL remain unchanged and SHALL continue to clear it,
because there a stale resolver is a wrong answer rather than a slow one.

#### Scenario: The idle reaper keeps the recall resolver

- **WHEN** an idle process reclaims rebuildable RAM
- **THEN** the page cache and the hot find caches are cleared
- **AND** the recall resolver remains resident

#### Scenario: Correctness eviction still clears it

- **WHEN** a caller evicts caches to force a re-derivation
- **THEN** the recall resolver is cleared

#### Scenario: A reader after idle reclamation does not rebuild

- **GIVEN** a resident recall resolver
- **WHEN** idle reclamation runs and a reader then requests a resolver for the
  same identity
- **THEN** it is served from memory without walking the vault

### Requirement: Server Recall Never Rebuilds Projection On The Reader Thread

An activated managed server request SHALL NOT rebuild a recall projection, projected resolver, referent projection, or catalogue allowlist by walking the vault. It SHALL consume one exact checkpoint-bound proof tying maintained catalogues to the live projections used by that request, or return an explicit retryable warming/unavailable outcome. Correctness-triggered cache eviction and downstream resolver or referent acquisition MUST NOT silently convert the next server reader into the rebuild worker.

#### Scenario: Missing projection fails fast

- **WHEN** a server reader requests recall after correctness eviction and no replacement projection is live
- **THEN** it receives the retryable retrieval-warming outcome
- **AND** the full-vault walk and resolver rebuild seams are not invoked on that reader

#### Scenario: Background recovery restores readers

- **WHEN** background seed and catalogue repair publish matching authoritative checkpoints after eviction
- **THEN** subsequent server readers resume using the maintained projection without a process restart

#### Scenario: Downstream resolver miss preserves the no-walk boundary

- **WHEN** top-level admission succeeds but a hybrid, vector, resolver, or referent stage cannot obtain the matching maintained generation
- **THEN** that stage declines or returns the retryable warming outcome
- **AND** it does not rebuild from a vault walk on the request thread

#### Scenario: Cold optional referents warm away from the request

- **WHEN** a managed request has an entity cue but no registry cached for its exact live projection
- **THEN** the response omits the optional referent block and schedules one single-flight background build
- **AND** the request thread does not enumerate entity folders or parse the full entity registry

### Requirement: Offline Recall Retains A Correct Fallback

An explicit offline or CLI invocation with no activated runtime SHALL retain a bounded source-of-truth walk fallback so watcher-free maintenance remains correct. The fallback SHALL apply the same access, structured-record, alias, and no-follow policy as maintained publication.

#### Scenario: Offline maintenance can reconstruct recall

- **WHEN** an offline command runs without an event-maintained projection
- **THEN** it may reconstruct the projection from canonical Markdown
- **AND** the result excludes every path the maintained publication policy would exclude

### Requirement: Optional graph expansion does not veto admitted ordinary recall
Ordinary recall SHALL continue over its admitted retrieval projection and exact pending-write overlay when optional graph expansion cannot obtain a current resolver. The response SHALL disclose omitted graph work. Policy, pending-visibility, catalogue and graph-dependent relation/filter proofs SHALL remain mandatory; unproven graph edges SHALL NOT be represented as current.

#### Scenario: Resolver lags an ordinary write
- **WHEN** a managed hybrid lookup has valid catalogue/pending visibility but its optional resolver checkpoint is stale
- **THEN** it returns the eligible direct matches with graph warming disclosed and performs no whole-vault resolver scan on the reader

#### Scenario: Relation semantics need the pending graph
- **WHEN** the caller requests a relation-dependent predicate whose graph proof is unavailable
- **THEN** retrieval retains its explicit warming/refusal rather than returning an incomplete relation answer

#### Scenario: Pending coverage is unprovable
- **WHEN** a committed write cannot be represented by a valid bounded pending overlay
- **THEN** ordinary managed retrieval still refuses before consulting a stale catalogue

### Requirement: Published catalogue admission survives strict readiness demotion
After managed warm-up, and during it once this process has made a strict catalogue proof since its warm began, ordinary recall SHALL re-prove a policy-compatible published catalogue even when strict live-projection readiness has been demoted. Every catalogue read in that request SHALL use the admitted checkpoint, with exact pending custody overlaid. A stale projection SHALL load its paths from the matching catalogue rather than walking current canonical files. Request-local admission SHALL NOT promote strict health readiness or escape into another request, vault or catalogue scope. Strict health retrieval readiness (`ready`, `admitted=true`) SHALL stay strict; only the serving status MAY follow a servable lag, after this process has made a strict proof, as `install-readiness` defines.

#### Scenario: Repair demotes readiness while a pending edit is durable
- **WHEN** a compatible published catalogue exists, a committed edit has exact pending custody, and repair or health has demoted strict readiness
- **THEN** keyword and hybrid recall return the committed edit with projection lag disclosed, without walking the corpus

#### Scenario: Identity changes after request admission
- **WHEN** access policy, semantic catalogue identity or the published content checkpoint changes before an admitted catalogue read
- **THEN** that read refuses rather than serving rows under the previous proof

#### Scenario: Nested recall or an exception ends a request
- **WHEN** another recall begins inside a request or a request exits through an exception
- **THEN** its catalogue binding is isolated and the prior scope is restored without leaking admission to later unscoped queries

#### Scenario: Requested outside-KB widening needs a live catalogue
- **WHEN** ordinary KB recall is admitted but the vault catalogue used by an explicitly requested widening is lagging
- **THEN** widening declines without a scan and preserves the KB results; a cached result from an earlier live widening cannot bypass that decline

#### Scenario: A served lag does not promote strict readiness
- **WHEN** a proven process serves recall from a published catalogue that trails a live projection and health reports retrieval as `lagging`
- **THEN** health reports `admitted=false` for that retrieval state
- **AND** the request still discloses the projection lag it serves

#### Scenario: A warm that proved its catalogue serves a later lag
- **WHEN** a managed process proved its catalogue strictly in its current warm and a live projection then advances before that warm finishes
- **THEN** keyword recall serves the published catalogue with the projection lag disclosed instead of refusing with the warming outcome
- **AND** lanes whose components are not ready are skipped and named in the `warming` object

#### Scenario: A warm that has not proved its catalogue still refuses
- **WHEN** a managed process has not proved its catalogue in its current warm and strict readiness is not admitted
- **THEN** recall refuses with the warming outcome while that warm runs

### Requirement: A lead's collection links rank above its generic links

When a served lead links a Records collection manifest, recall SHALL rank that link above the lead's generic links, so that generic links cannot push it past the per-lead link cap.

#### Scenario: A collection link is kept ahead of generic links

- **WHEN** a served lead links six pages through generic links, and one of them is a collection manifest ranked last by graph order
- **THEN** the lead's served links include the collection manifest

### Requirement: A Search Waits For A Warming Catalogue

While event indexes are enabled and the catalogue backend is not `python`, a search with a request budget and a result level other than `passage` that meets a retrieval catalogue still warming SHALL wait within its warm-up allowance, until the start no longer holds the search back, and read once more before it returns the warming outcome. A warming outcome after such a wait SHALL say how long the search waited.

#### Scenario: Search just after a start

- **WHEN** a timed search arrives before the catalogue is admitted and the catalogue is admitted within the allowance
- **THEN** the search returns its results

#### Scenario: A start that ends without announcing the catalogue

- **WHEN** the required part of the warm-up ends while a timed search waits, and nothing marks the catalogue ready
- **THEN** the search stops waiting and reads once more

#### Scenario: A catalogue that takes longer

- **WHEN** the catalogue is not admitted within the allowance
- **THEN** the search returns the retryable warming outcome, which says that nothing was read

### Requirement: Reads That Wait For A Start Leave Workers Free

Recalls that wait for the first build of a derived file, and searches that wait for a warming catalogue, SHALL together hold at most half as many of the process's request workers as waiting saves may hold, and SHALL NOT take a place that a waiting save could use. A read over that bound, and one whose thread holds a mutation boundary, SHALL answer at once, as a read without a request budget does.

#### Scenario: Many searches just after a start

- **WHEN** as many timed searches as there are request workers arrive while the catalogue is warming
- **THEN** at most a quarter of the workers wait, the other searches return the retryable warming outcome at once, and a call that needs no warm-up is served

#### Scenario: A process with two request workers

- **WHEN** a timed search meets a warming catalogue in a process with two request workers
- **THEN** the search returns the warming outcome at once
