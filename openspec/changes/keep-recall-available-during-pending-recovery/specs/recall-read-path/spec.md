## MODIFIED Requirements

### Requirement: Optional graph expansion does not veto admitted ordinary recall

Ordinary recall SHALL continue over its admitted retrieval projection and servable pending coverage when optional graph expansion cannot obtain a current resolver. The response SHALL disclose omitted graph work. Policy, trustworthy pending-path suppression, catalogue and graph-dependent relation/filter proofs SHALL remain mandatory; unproven graph edges SHALL NOT be represented as current.

#### Scenario: Resolver lags an ordinary write

- **WHEN** a managed hybrid lookup has valid catalogue and servable pending coverage but its optional resolver checkpoint is stale
- **THEN** it returns eligible direct matches with graph warming disclosed and performs no whole-vault resolver scan on the reader

#### Scenario: Relation semantics need the pending graph

- **WHEN** the caller requests a relation-dependent predicate whose graph proof is unavailable
- **THEN** retrieval retains its explicit warming refusal rather than returning an incomplete relation answer

#### Scenario: Pending coverage is unprovable

- **WHEN** a committed page cannot be hydrated but a complete pending-path footprint remains trustworthy
- **THEN** ordinary managed retrieval suppresses that page's persistent evidence, unless the word index provably holds its exact current text, and serves unaffected eligible results
- **AND** it discloses incomplete pending coverage without exposing unreleased paths or counts

#### Scenario: Pending custody is unknown

- **WHEN** authoritative pending custody is unreadable, malformed, or inconsistent with its receipts
- **THEN** retrieval returns an explicit unavailable outcome instead of treating unknown custody as empty

### Requirement: Published catalogue admission survives strict readiness demotion

After managed warm-up, and during it once this process has made a strict catalogue proof since its warm began, ordinary recall SHALL re-prove a policy-compatible published catalogue even when strict live-projection readiness has been demoted. Catalogue selection SHALL retain one transaction that binds both scope checkpoints, schema, semantic identity, and policy identity. Every catalogue read SHALL use that view, suppress every pending identity that is not released by "A waiting page is served when the word index provably holds its exact current text", and add only proven pending content. Exact and stale projections SHALL load their paths from that view without walking canonical files. Request admission SHALL NOT promote strict health readiness or escape into another request, vault, thread, or scope. Strict health retrieval readiness (`ready`, `admitted=true`) SHALL stay strict; only the serving status MAY follow a servable lag, after this process has made a strict proof, as `install-readiness` defines.

Selection SHALL materialize the evidence needed after the transaction closes. Query encoding, model loading, and reranking SHALL NOT retain the transaction, except the maps activation packet's request read view that `recall-latency-contract` defines: it MAY stay open across that packet's compilation, query encodes included, until compilation ends, which the request budget stops cooperatively, and SHALL close before final evidence checks. Canonical hydration SHALL match selected content hashes or exact request-owned pending evidence. A mismatch SHALL omit affected evidence and disclose incomplete coverage. Catalogue admission SHALL NOT weaken existing generation checks for independent indexes or claim a snapshot across separate stores. Partial results SHALL NOT enter shared result caches. Current disclosure authority and terminal byte checks SHALL remain mandatory.

#### Scenario: Repair demotes readiness while a pending edit is durable

- **WHEN** a compatible published catalogue exists, a committed edit has exact pending custody, and repair or health has demoted strict readiness
- **THEN** keyword and hybrid recall return the committed edit with projection lag disclosed, without walking the corpus

#### Scenario: Ordinary publication advances after request admission

- **WHEN** an ordinary data publication advances the content checkpoint after a compatible catalogue is admitted
- **THEN** selection continues from the retained catalogue without mixing rows, membership, or statistics with the newer publication
- **AND** the response discloses known lag without disabling unrelated recall

#### Scenario: Identity changes after request admission

- **WHEN** access policy or semantic catalogue identity changes while a request selects or finishes its admitted evidence
- **THEN** that read refuses rather than serving rows under an invalid interpretation

#### Scenario: Canonical bytes advance beyond selected evidence

- **WHEN** a selected page's current bytes differ from its admitted content hash and no exact request-owned pending page proves them
- **THEN** recall omits that evidence, preserves unaffected results, and discloses incomplete coverage without caching the partial result

#### Scenario: Global retirement follows pending admission

- **WHEN** publication retires global custody after a request obtained exact pending pages and their complete suppression footprint
- **THEN** that request retains its proven pending evidence and does not revive suppressed persistent identities

#### Scenario: Provider work follows catalogue selection

- **WHEN** recall outside the maps packet's compilation loads a model, encodes a query, or reranks selected candidates
- **THEN** it holds no retained catalogue transaction during that work

#### Scenario: The maps packet's request view is bounded

- **WHEN** the maps activation packet encodes a query while its request read view is bound
- **THEN** the view stays open across the encode
- **AND** it stays open until compilation ends, which the request budget stops cooperatively, and closes before final evidence checks

#### Scenario: Strict health observes a newer publication

- **WHEN** a request retains an older admitted catalogue while strict readiness checks the current publication
- **THEN** readiness uses its independent current proof and cannot borrow the request's older transaction

#### Scenario: Nested recall or an exception ends a request

- **WHEN** another recall begins inside a request or a request exits through an exception
- **THEN** its catalogue binding stays isolated and the prior scope is restored without leaking admission

#### Scenario: Requested outside-KB widening needs a live catalogue

- **WHEN** ordinary KB recall is admitted but the vault catalogue used by an explicitly requested widening is lagging
- **THEN** widening declines without a scan and preserves the KB results
- **AND** an earlier cached widening cannot bypass that decline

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

## ADDED Requirements

### Requirement: Pending hydration limits reduce coverage without disabling recall

Pending content hydration SHALL remain bounded. A legitimate pending burst beyond that bound SHALL use a complete trustworthy path footprint to suppress pending identities that are not released and serve unaffected admitted results. Partial answers SHALL disclose incomplete coverage and SHALL NOT enter shared result caches. Public status SHALL NOT reveal unreleased pending paths or counts.

#### Scenario: A pending burst exceeds content hydration capacity

- **WHEN** pending custody exceeds the content hydration bound and its complete path footprint is valid
- **THEN** keyword and hybrid recall serve unaffected eligible pages and suppress every pending persistent identity that is not released
- **AND** the response reports incomplete coverage without reading every pending page body

#### Scenario: Pending references cannot prove current identity

- **WHEN** a pending identity lacks a proven current reference mapping and its canonical bytes cannot be read
- **THEN** reference lookup cannot revive its persistent mapping or claim an unresolved identifier is unique
- **AND** unrelated released recall hits remain available

#### Scenario: A pending page body is unproven but readable

- **WHEN** a pending page's body cannot be proven against its receipt but its canonical bytes can be read
- **THEN** exact reference lookup takes that page's identity from those bytes, as the canonical scan does, and reads every such page whichever identifiers were asked
- **AND** a page with no well-formed identifier owns none, so an ordinary write by reference proceeds
- **AND** a page holding the requested identifier beside another owner refuses as ambiguous
- **AND** more such pages than one hydration holds refuse the lookup with the warming outcome
- **AND** recall keeps suppressing that page's persistent evidence unless the page is released; only exact reference lookups, including the response gate that checks memory references in governed output, read identities

#### Scenario: Concurrent writes invalidate body hydration

- **WHEN** ordinary pending writes invalidate a body-hydration fence
- **THEN** recall obtains a fresh complete path footprint and serves degraded unaffected results without repeating full body hydration
- **AND** the next request re-hydrates once, re-reading only bodies without retained proof, instead of serving the footprint until custody next changes

#### Scenario: A hidden page is pending

- **WHEN** pending custody covers a page that the caller cannot access
- **THEN** the response reveals no additional page content, identity, path, count, or diagnostic about that page

### Requirement: A waiting page is served when the word index provably holds its exact current text

Recall SHALL release a waiting page to its word lanes when the after hash of its newest active save is not null and equals the page's content hash in the request's retained catalogue view. Older waiting saves SHALL NOT count. The catalogue SHALL write its hash in the transaction that writes the page's word rows, from the same bytes. A released hit SHALL still match the bytes on disk. Without that proof the page SHALL stay suppressed; a time, a size or a generation SHALL NOT replace the hash.

#### Scenario: An imported page is found while the import still indexes

- **WHEN** more saved pages wait than the content hydration bound, and the word index holds the exact current text of one of them
- **THEN** keyword and hybrid recall return that page for a word in its text

#### Scenario: The word index holds an older text

- **WHEN** a page waits and the word index still holds its text from before the save
- **THEN** recall returns the page neither for a word of the old text nor for a word that both texts share

#### Scenario: Two saves of one page wait

- **WHEN** the word index holds the text of the older of two waiting saves with different texts
- **THEN** recall does not return the page

#### Scenario: The newest of two waiting saves is indexed

- **WHEN** two saves of a page with different texts wait, and the word index and the file hold the text of the newer one
- **THEN** recall returns the page for a word of the newer text
- **AND** it does not return the page for a word that only the older text holds

#### Scenario: A page was deleted or moved

- **WHEN** a waiting save deleted a page, or moved it to a new path, and the word index still holds the row of the old path
- **THEN** recall does not return the old path
- **AND** it returns the new path when the word index holds the exact current text there

#### Scenario: A file changed after its save

- **WHEN** the save and the word index agree and the file on disk holds a newer text
- **THEN** recall does not serve the page from the indexed text

#### Scenario: The proof is missing

- **WHEN** a waiting page has no row or no stored hash in the word index, its custody cannot be read, or the request has no retained view
- **THEN** recall suppresses the page's persistent evidence

#### Scenario: Body hydration loses its fence

- **WHEN** a save invalidates body hydration and recall takes a second, path-only footprint
- **THEN** a release uses only the after hashes of that second footprint

### Requirement: A release covers only the word lanes

Only words, titles, substrings, lexical units, filters, catalogue browse and the hydration of their hits SHALL use a release. Page-vector, image and graph evidence, exact references and redaction SHALL keep the complete pending footprint. The page-vector and image lanes SHALL leave out every waiting page, and the unit-vector lane every released page, before they take their best rows. While custody is active, the response SHALL stay out of shared caches.

#### Scenario: Another index still holds the older text

- **WHEN** a released page's vectors or graph edges come from an older text
- **THEN** they give the page no rank, score or excerpt
- **AND** the graph lane finds no other page through such an edge, also when a frame or a part of the page matches

#### Scenario: A released page has a stale unit vector

- **WHEN** a released page has a unit vector of an older text, and other pages have current unit vectors
- **THEN** the unit lane still returns the units of the other pages

#### Scenario: A page was saved a moment ago

- **WHEN** the overlay holds a waiting page with its current text, and its unit vectors come from that text
- **THEN** a search by meaning returns its units as it does for a page that does not wait

#### Scenario: A word matches only in an inflected form

- **WHEN** hybrid recall runs for an inflected form of a word that a released page holds
- **THEN** the stemmed word lane returns the page

#### Scenario: A released hit has no proven reference

- **WHEN** recall returns a released page whose reference mapping is not proven
- **THEN** the hit carries the page's path and no `ref`, and a hit on one of its units keeps its `unit_ref`
- **AND** a read by that path returns the page

### Requirement: The mark for waiting pages reveals no withheld page

While custody is active, the response SHALL be marked as one that may miss saved pages. A restricted caller SHALL get this mark only when the server finds a waiting page that this caller may see, and never because of a withheld page. The server SHALL decide a bounded number of waiting pages for one search. When all of these are withheld, the response SHALL carry no mark, also when a further waiting page would be visible to the caller.

#### Scenario: A restricted caller searches while a page that it may see waits

- **WHEN** a page that the restricted caller may see waits, beside withheld pages in another folder
- **THEN** the response carries the mark, and it names no page and no number

#### Scenario: Only withheld pages wait for a restricted caller

- **WHEN** every waiting page is withheld from the caller, or was deleted
- **THEN** the response is the same as with no waiting page

### Requirement: Only a search that reads no graph edge uses a release

A search SHALL use a release only when neither the search nor its caller reads a graph edge of its hits. A relation filter, a dimension filter, a dimension group, a pack, the context of a question, a topic brief and related pages SHALL leave every waiting page hidden above the hydration limit. The search for named persons and things SHALL leave released hits out. An unlisted caller SHALL get no released page.

#### Scenario: A page keeps, drops or gains a relation

- **WHEN** more pages wait than the hydration limit, and the newest text of one of them keeps, drops or adds a relation to another page
- **THEN** each reader of edges gives the same answer before and after the word index takes that text
- **AND** a negated dimension returns no unit of the other page while the graph holds the relation

#### Scenario: A plain search for the new words

- **WHEN** the word index has taken the newest text of that page
- **THEN** a plain search for its words returns it, in keyword and in hybrid mode

### Requirement: An offline search says when the waiting list cannot be read

A search without a running service whose list of waiting pages cannot be read SHALL answer from the indexes, SHALL mark the reply as one that may miss saved pages, and SHALL NOT enter shared caches.

#### Scenario: The waiting list is damaged

- **WHEN** the list of waiting pages cannot be read and no service runs
- **THEN** a search returns its hits with the mark for pages that are still being indexed

### Requirement: A release weakens no privacy rule

A released page SHALL pass every admission check that a page with no custody passes, and SHALL reveal no path, count or reason to a caller who may not see it. Recall SHALL reuse a restricted caller's published verdict for a released page as it does for a page with no custody, and SHALL decide anew only the waiting pages that are not released.

#### Scenario: A private or replaced page waits

- **WHEN** the word index holds the exact current text of a waiting page that the caller may not see, or of a Source that a correction replaced
- **THEN** recall returns nothing for that page and reveals no path, count or reason

#### Scenario: A restricted caller searches again

- **WHEN** a restricted caller runs a second search while many released pages wait and no row changed
- **THEN** recall decides no released page again

### Requirement: The proof for waiting pages reads no page

The proof SHALL read and parse no page body, and SHALL cost at most one indexed lookup for each waiting page in one request. Its result SHALL NOT be reused in another request.

#### Scenario: Tens of thousands of pages wait

- **WHEN** 21,000 saved pages wait and a search runs
- **THEN** the proof looks up the stored hash of each waiting page at most once, and only the files of candidate hits are opened

### Requirement: A search checks only the changes of the waiting list

Recall SHALL read the list of waiting pages from the store again when its generation has moved, and SHALL check only the rows that differ from those that the last whole read checked. Its answer SHALL equal the answer of a process that has just started. While the generation stands still, recall SHALL NOT read a list above the hydration limit again.

#### Scenario: One page is saved while many wait

- **WHEN** more pages wait than the hydration limit and one more is saved between two searches
- **THEN** the second search checks the rows of that save only, and its list names the new page and its hash

#### Scenario: A checked row changes

- **WHEN** a row that an earlier search checked no longer belongs to its receipt
- **THEN** the next search checks the row again and refuses with the pending outcome

#### Scenario: A save lands while a long list is read

- **WHEN** more pages wait than the hydration limit and a save commits during the read
- **THEN** recall reads the list once for this request, and the next request learns of the save

### Requirement: Optional reference projection preserves admitted material

Optional reference projection SHALL preserve admitted material when trustworthy pending suppression exists but current reference identity remains incomplete. Free-text projection SHALL omit uncertain well-formed stable references uniformly rather than establish uniqueness or cancel the whole response. Structured pointer projection SHALL omit whole entries whose stable origins remain uncertain. Unknown authoritative custody SHALL remain unavailable.

The redactor SHALL retain raw canonical-owner evidence separately from current mappings after pending withdrawal. It MAY use that evidence only for redaction, with current disclosure checks. It MUST NOT use it to resolve an identifier, revive a suppressed mapping, admit content, or claim current uniqueness. Source selection SHALL retain the existing vault-wide projection-or-scan rule and current-snapshot recheck.

The redactor SHALL apply maintained body-free authority before excluding hidden pending uncertainty. It SHALL retain every custody withdrawal and every unresolved membership or possible widening grant. Equal canonical bytes and authority SHALL produce the same protected-reference redaction when only hidden pending custody changes. Public diagnostics SHALL expose no protected identifiers, paths, counts, or new per-reference state.

Structured pointer origins SHALL use current reference mappings and their existing unique-visible-owner proof when coverage is complete. Raw redaction evidence SHALL NOT admit an origin. When origin admission applies during incomplete caller-filtered coverage, a non-abstained guarded packet SHALL report one generic `missing` entry with `role: pointers` and `reason: identity_incomplete`. That entry SHALL depend on coverage alone, including an empty origin batch, and SHALL NOT assert that any pointer exists. Independently hidden uncertainty SHALL change neither the entry nor the packet. Pointer omission SHALL preserve admitted anchors and units and refund the existing pointer charge.

#### Scenario: Optional identity is unprovable but coverage is servable

- **WHEN** an admitted response contains an optional stable reference and potentially visible pending identity remains unprovable
- **THEN** the response retains its admitted material and replaces the uncertain token with the existing withheld marker
- **AND** exact identifier resolution still refuses when it cannot prove uniqueness

#### Scenario: Pending withdrawal covers a known hidden owner

- **WHEN** canonical bytes and authority remain equal while a known hidden owner enters unprovable pending custody
- **THEN** raw ownership preserves its existing redaction without reviving its withdrawn current mapping
- **AND** an unrelated absent reference remains unchanged

#### Scenario: A budget pointer has an uncertain optional origin

- **WHEN** activation compiles admitted anchors and units with a stable-origin budget pointer while caller-filtered identity coverage is incomplete
- **THEN** the guarded packet retains admitted anchors and units, omits the whole pointer, refunds its charge, and reports incomplete origin coverage
- **AND** exact reference operations retain strict uniqueness proof

#### Scenario: A packet has no visible origin pointers

- **WHEN** caller-filtered identity coverage is incomplete and a non-abstained guarded packet has an empty or wholly hidden origin batch
- **THEN** both packets report the same generic incomplete origin coverage without revealing pointer membership

#### Scenario: Only hidden custody changes for a pointer origin

- **WHEN** canonical bytes and authority remain equal while an independently hidden owner enters unprovable pending custody
- **THEN** the structured pointer projection remains unchanged and adds no incomplete origin coverage marker

#### Scenario: New hidden uncertainty accompanies an absent reference

- **WHEN** independently hidden pending uncertainty appears without changing the canonical owner set of an absent optional reference
- **THEN** maintained authority excludes that hidden uncertainty and the optional reference remains unchanged

#### Scenario: Current mapping proves a pending move

- **WHEN** pending custody proves a unique current mapping at a new path
- **THEN** the redactor uses that current path and its authority without reviving the withdrawn old mapping

#### Scenario: Custody is unknown during optional projection

- **WHEN** authoritative pending custody cannot provide trustworthy suppression
- **THEN** optional projection preserves the unavailable outcome instead of serving material after citation omission

#### Scenario: The caller supplied an error reference

- **WHEN** an error echoes a stable reference that the caller supplied
- **THEN** the existing input exemption preserves that token without exposing its existence through redaction

### Requirement: The service recovers committed pending custody

The existing bounded service worker SHALL recover committed pending custody without manual reconciliation. Recovery SHALL cover ready live rows and stranded batches, preserve exact per-path supersession and unfinished component demand, and apply retry backoff. It SHALL repair only receipt-covered derived state. Unproven mixed canonical state SHALL remain explicit and SHALL NOT gain committed proof.

#### Scenario: A ready row names superseded bytes

- **WHEN** a ready live pending row names older bytes and both recall lanes hold the current bytes
- **THEN** service recovery retires that row through exact per-path proof
- **AND** remaining paths and component demand retain their custody

#### Scenario: A committed stranded batch needs current derived state

- **WHEN** a previously proven committed batch remains stranded after canonical bytes change
- **THEN** service recovery converges its current present files or deletions through existing derived owners
- **AND** it retires custody only after the required publication proof succeeds

#### Scenario: Work completes above the hydration bound

- **WHEN** required publications complete while pending bodies exceed the hydration bound
- **THEN** the service retires their exact custody without waiting for another foreground recall

#### Scenario: Restart follows component completion

- **WHEN** the process stops after component completion but before retirement, with more pending paths than the hydration bound
- **THEN** the restarted service retires completed live custody through exact targeted proof without a foreground request

#### Scenario: Restart follows a canonical deletion

- **WHEN** a proven deletion commits before the process stops and its index removal has not run
- **THEN** the restarted component worker removes stale index evidence before declaring its publication complete
- **AND** the same guarantee applies to tombstones inside a mixed batch

#### Scenario: A callback fails

- **WHEN** one batch's recovery callback fails
- **THEN** the worker retains its demand, applies bounded backoff, and continues unrelated due work

#### Scenario: An unrecoverable prefix precedes recoverable work

- **WHEN** earlier batches cannot establish their publication proof while later batches are recoverable
- **THEN** unsuccessful proof advances retry eligibility and later due work receives its bounded service turn

#### Scenario: A crash leaves unproven mixed canonical bytes

- **WHEN** a prepared receipt has no committed proof and its canonical paths match neither a complete before-state nor a complete after-state
- **THEN** automatic recovery retains the transactional reconciliation demand and does not declare the intended mutation committed
