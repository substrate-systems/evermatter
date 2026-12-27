# relation-vocabulary-evolution Specification

## Purpose

Give reasoning agents a deterministic, governed way to discover, reuse, propose, and activate vault-local relation semantics without turning Exomem into an ontology-authoring agent.

## Requirements

### Requirement: Relation intent resolution is deterministic and non-authoritative

The system SHALL expose one read-only relation-intent resolution operation through the shared product command surface. Given a requested label and/or a plain-language semantic intent, it SHALL return the complete portable core vocabulary, a bounded relevance-ordered set of active and deprecated vault extensions, exact canonical and alias matches, inverse and immediate/terminal replacement metadata, parent-family evidence, deterministic lexical evidence from labels and descriptions, and bounded indexed recurrence evidence for similar unregistered observations. Exact canonical and alias collision checks SHALL cover the full registry. The response SHALL identify total, returned, and omitted extension and observation counts plus an opaque continuation or inventory route for every unexamined remainder. It MUST NOT invoke a reasoning model, choose a relation for the caller, mutate the registry, or author an edge.

#### Scenario: Existing portable relation remains visible despite different wording
- **WHEN** an agent asks how to express that a child organisation belongs to a parent organisation
- **THEN** the response includes `part_of` in the complete core vocabulary with its meaning, direction, and inverse
- **AND** the response does not propose or create `belongs_to`

#### Scenario: Existing extension alias is found before another relation is proposed
- **WHEN** an active extension already carries a normalized alias matching the requested label
- **THEN** that extension is returned as an exact alias match with its canonical key, parent, description, direction, status, and replacement metadata
- **AND** no registry or Markdown content changes

#### Scenario: Semantic evidence remains evidence
- **WHEN** description or lexical evidence makes several relations appear nearby
- **THEN** the response reports the contributing evidence separately for each candidate
- **AND** it does not assert that the highest-scoring candidate is semantically adequate

#### Scenario: Bounded candidate evidence names what was not examined
- **WHEN** a vault has more extension definitions than one resolver response may return
- **THEN** the response reports the total and returned counts, `extensions_truncated=true`, and a continuation or inventory route
- **AND** exact canonical and alias collisions from anywhere in the registry still appear even if descriptive candidates remain unreturned

### Requirement: Honest generic and abstaining outcomes remain first-class

Guidance SHALL tell the caller to choose the most specific truthful registered relation.
When none fits, the caller SHALL propose a durable recurring relation type, keep the link in prose between two pages that are not both entities, or author no edge.
Guidance SHALL NOT suggest the generic relation or the plain link for new authoring.
Resolution SHALL NOT turn topical proximity into directional meaning, require a proposal for every connection, or use a vocabulary-diversity quota.

#### Scenario: Legitimately generic connection stays generic
- **WHEN** two notes have a durable connection but the available evidence supports no more specific semantic claim
- **THEN** guidance names the prose link as the honest last resort
- **AND** it emits no requirement to create a new relation and does not present the generic relation or the plain link

#### Scenario: A relation that no registered one expresses is proposed
- **WHEN** an agent can state a truthful relation that no registered relation expresses
- **THEN** guidance names the relation proposal route before the prose link

#### Scenario: Two people get no plain-link last resort
- **WHEN** two person entities have a durable connection that nothing says how
- **THEN** guidance names the relation proposal route and no edge as the outcomes, and tells the agent to say so to the user

#### Scenario: A relation stated in passing is recorded
- **WHEN** the user says how two people relate while asking for something else, such as "I talked to Dana, who is Sam's wife"
- **THEN** guidance tells the agent to record that relation as a typed edge in the same turn, within the engagement level

#### Scenario: Two names together are not a relation
- **WHEN** the user only puts two names together, such as "Dana and Sam both came"
- **THEN** guidance tells the agent to write no relation between them

#### Scenario: Topical proximity does not become a directional claim
- **WHEN** two notes discuss the same topic without evidence of support, causation, implementation, or another directional relation
- **THEN** deterministic similarity evidence does not convert the connection into `supports`, `causes`, `implements`, or another specific predicate

### Requirement: Vault relation proposals use clean authoring labels and governed canonical identity

The system SHALL expose a read-only relation proposal operation for a reviewed semantic need. The operation SHALL normalize a clean requested label, choose `vault.<label>` as the default canonical key unless an explicit valid namespace is supplied, preserve the clean label as an alias when it differs from the canonical key, and require the caller to provide an explicit core parent, description, and direction. It SHALL return the current registry hash, a complete proposed extension change, validation findings, and the same duplicate-candidate evidence, total/returned counts, and continuation metadata used by resolution. A proposal MUST NOT mutate the registry or graph or imply that a truncated candidate page exhausted the vault vocabulary.

#### Scenario: Policy applicability produces a reviewable extension proposal
- **WHEN** an agent supplies the synthetic intent “an organisation policy applies to a specific employee case”, requested label `applies_to`, an explicit truthful description, parent, and direction
- **THEN** the response proposes canonical key `vault.applies_to` with clean alias `applies_to`
- **AND** it remains a proposal until a separate guarded save

#### Scenario: Incomplete semantic definition is refused
- **WHEN** a proposal omits its description, core parent, or direction
- **THEN** validation returns stable incomplete-proposal findings
- **AND** no registry or graph state changes

#### Scenario: Near-equivalent candidates remain a human-or-agent judgment
- **WHEN** an existing extension has a different label but overlapping description or aliases
- **THEN** the proposal response places that definition in its duplicate-candidate evidence
- **AND** lexical or semantic proximity alone neither vetoes a reviewed distinction nor silently creates a duplicate

### Requirement: Relation changes persist as explicit hash-guarded deltas

The system SHALL expose a governed relation-save operation that accepts a reviewed extension delta, the current registry hash, and a non-empty audit reason. It SHALL merge and validate the delta atomically so a caller need not echo the entire registry. Exact canonical or alias collisions, invalid ancestry, invalid replacement chains, incomplete definitions, and stale registry hashes MUST refuse the write without changing the registry. For an existing canonical extension, every meaning-bearing field and existing alias SHALL remain immutable in place; saves MAY add non-colliding aliases or deprecate an active key with a replacement that is active at that commit. Once deprecated, its status and immediate `replaced_by` link SHALL be immutable. Later deprecation of that immediate target MAY extend the preserved acyclic chain only when its terminal survivor remains active. A semantic change or alias retirement MUST use a new canonical key and deprecate/replace the old definition. The existing full-registry inference/save path SHALL remain readable and SHALL enforce the same semantic-continuity rules.

#### Scenario: Reviewed extension is accepted without whole-registry reconstruction
- **WHEN** a valid proposal is saved with its current registry hash and an audit reason
- **THEN** only the reviewed extension delta is merged into the vault registry
- **AND** unrelated registered extensions remain byte-equivalent in meaning

#### Scenario: Concurrent duplicate proposals converge through optimistic concurrency
- **WHEN** two agents propose equivalent new labels from the same registry hash and one save commits first
- **THEN** the second save is refused as stale
- **AND** a fresh resolve exposes the now-registered extension for reuse instead of silently adding another definition

#### Scenario: Existing canonical meaning cannot be rewritten in place
- **WHEN** a save attempts to change the parent, description, direction, inverse, origins, kinds, scope, or an existing alias of a registered extension
- **THEN** the save is refused without changing the registry or graph epoch
- **AND** the response directs the caller to create a new canonical key and deprecate the old definition when the semantic change is intentional

### Requirement: Accepted extensions become coherent graph semantics

The canonical batch writer SHALL recognize the exact relation-registry target and inject a new full-scope graph epoch floor/checkpoint around the caller-supplied registry YAML; registry callers MUST NOT append epoch files themselves. After that recoverable ordered batch completes, one full-marker convergence dispatcher shared by live synchronization and deferred restart drain SHALL attempt registry-only rebind when registry/source/schema proofs hold and otherwise run the full-rebuild fallback. The durable epoch/full marker SHALL remain sufficient for recovery if the process stops before an in-memory worker is registered, and an abrupt partial publication SHALL be classified through the existing recoverable epoch protocol. A drain awakened by the pre-commit marker MUST NOT start derived work until it has sampled a settled epoch under the canonical mutation boundary. After successful publication it SHALL compare-and-swap clear only the marker generation it covered. The mutation result SHALL report whether the derived graph is completed or pending. Until a graph snapshot carrying the new registry hash acknowledges that epoch, graph-backed reads MUST report a typed warming or pending state rather than serving the old vocabulary as current. Once published, the extension SHALL work for note-level and semantic-unit parsing, exact and alias resolution, graph context and traversal, ordinary recall graph fusion, relation filters, parent-family roll-up, provenance and explain output, schema audit, and relation review.

#### Scenario: Previously unregistered applicability observations activate
- **WHEN** a graph contains a raw `applies_to` observation and the reviewed `vault.applies_to` extension with alias `applies_to` commits
- **THEN** derived synchronization preserves raw `applies_to`, resolves canonical `vault.applies_to`, records its parent and registry hash, and makes the edge traversable after publication
- **AND** Markdown remains byte-identical

#### Scenario: Extension rolls up without losing identity
- **WHEN** `vault.applies_to` inherits from `relates_to`
- **THEN** an exact filter returns the canonical extension observation and a `relates_to` family filter may include it
- **AND** both results preserve the observation's raw label and exact canonical key

#### Scenario: Derived activation is pending under contention
- **WHEN** the registry commit succeeds but the graph publication cannot complete immediately
- **THEN** the mutation reports committed registry state and pending graph synchronization
- **AND** graph-backed reads fail closed with a bounded retryable state until a current snapshot is available

#### Scenario: Registry activation survives a stop before worker registration
- **WHEN** the canonical registry-and-epoch batch commits and the process stops before registering derived work in memory
- **THEN** restart or reconcile discovers the unacknowledged durable epoch and provisions rebind or full rebuild recovery
- **AND** no second registry write or Markdown census is required to make the new vocabulary current

#### Scenario: Live and deferred convergence retire one marker exactly once
- **WHEN** a full marker for a registry epoch is observed by live synchronization or restart drain
- **THEN** both routes use the same rebind-or-rebuild dispatcher and successful publication acknowledges the checkpoint
- **AND** compare-and-swap cleanup removes the observed marker without erasing a newer marker or leaving a redundant rebuild behind

### Requirement: Deprecation and replacement provide a migration path

An extension MAY be deprecated with a valid active `replaced_by` target while historical raw and canonical identities remain readable. Its immediate replacement link SHALL then remain immutable; if that target is later deprecated, validation SHALL preserve an acyclic chain with one active terminal survivor. Resolution and diagnostics SHALL report both the immediate replacement and terminal active survivor. A filter for the terminal active survivor SHALL include observations from its deprecated predecessor chain and identify `matched_via="replacement"` when applicable. A filter for any deprecated key SHALL return only that key's own observations, report the chain metadata, and MUST NOT include successor observations. Every result SHALL preserve its raw label and stored canonical key. The system MUST NOT rewrite Markdown or synthesize inverse edges as part of deprecation.

#### Scenario: Survivor query includes deprecated observations
- **WHEN** `vault.applicable_to` is deprecated in favor of `vault.applies_to` and historical Markdown still uses the old key
- **THEN** filtering for `vault.applies_to` includes the historical observation with replacement-match provenance
- **AND** the result still reports raw and canonical identity from the historical edge

#### Scenario: Deprecated narrow query does not expand into a broad survivor
- **WHEN** a deprecated extension points to an active broader relation such as `relates_to`
- **THEN** filtering for the deprecated key returns only historical observations under that key plus replacement guidance
- **AND** unrelated observations authored directly under the broader survivor are not included

#### Scenario: A replacement target can later be deprecated without rewriting history
- **WHEN** deprecated `vault.old_label` points immediately to `vault.middle_label` and the latter is later deprecated in favor of active `vault.current_label`
- **THEN** `vault.old_label.replaced_by` remains `vault.middle_label`, the chain is acyclic, and diagnostics report terminal survivor `vault.current_label`
- **AND** filtering for `vault.current_label` may include both predecessor histories while either deprecated-key filter remains historically exact

### Requirement: Relation evolution is isolated per vault

Core relation definitions SHALL remain portable and immutable, while extension resolution, recurrence evidence, proposal hashes, saved definitions, graph activation, and review results SHALL be derived only from the addressed vault or hosted tenant cell. No process-global cache or sidecar SHALL allow one vault's extension or unregistered vocabulary to affect another vault.

#### Scenario: Two hosted vaults use different clean aliases safely
- **WHEN** two tenant cells register different namespaced extensions or meanings under their own clean aliases
- **THEN** each cell resolves, filters, and traverses only its own registry and graph state
- **AND** neither cell's resolver response contains the other's extension metadata or recurrence counts

### Requirement: Historical relation audits remain cohort-based and non-authoring

Explicit relation audit and inference SHALL accept caller-supplied origin-date and page-type scopes and report sampled, included, excluded, and undated denominators for core, extension, deprecated, generic, unregistered, zero-authored-relation, and zero-body-connection counts. Origin date SHALL use recorded `created`, then `captured`, and SHALL NOT infer product eras from mutable `updated`, filesystem mtime, paths, or hardcoded release dates. The audit MUST NOT classify every disconnected page as defective, author a backfill edge, or promote a recurring raw label.

#### Scenario: Legacy and recent cohorts can be compared without changing either
- **WHEN** an operator supplies two synthetic origin-date ranges over the same vault
- **THEN** each report exposes its own page-type and relation denominators plus an explicit undated bucket
- **AND** no registry, Markdown, review disposition, or graph meaning changes

#### Scenario: Structural legacy vocabulary remains review evidence
- **WHEN** a historical cohort repeatedly contains structural labels such as `parent` or `sibling`
- **THEN** the audit reports bounded recurrence evidence without treating those labels as approved semantic extensions
- **AND** the existing proposal-first edge and vocabulary workflows remain the only adoption paths

### Requirement: A write that adds a generic relation is refused with specific options

A governed live write that adds a generic relation SHALL refuse before commit with `GENERIC_RELATION_REFUSED`, for every pair of pages.
The barrier SHALL judge only added edges: an edge on the page before an edit, or carried by a successor, SHALL NOT trigger it.
It SHALL cover create, replacement, edit, observe, overwrite and append, and SHALL skip pages that are not live and `adoption_compile`.
It SHALL read genericity from the registry attribute and SHALL NOT compare a relation key; no answer SHALL keep the generic relation.
A target the writer cannot see SHALL read as one that does not exist.
Identical bullets SHALL be refused once.

#### Scenario: A note-to-note generic edge is refused with the menu and three routes
- **WHEN** a create or an edit adds a generic relation between two notes
- **THEN** the write is refused with `GENERIC_RELATION_REFUSED`, the ranked options and the three routes
- **AND** the page is unchanged

#### Scenario: A retry with the top option commits
- **WHEN** the agent repeats the write with the first listed relation in place of the generic relation
- **THEN** the write commits and the page holds that relation

#### Scenario: A plain link commits
- **WHEN** the agent repeats a refused write with the plain link in place of the generic relation, and the target does not resolve
- **THEN** the write commits

#### Scenario: A prose link commits in place of the generic relation
- **WHEN** the agent repeats a refused note-to-note write with the edge removed and the link kept in the body
- **THEN** the write commits

#### Scenario: An entity edge is refused the same way
- **WHEN** a write adds a generic relation that touches an entity
- **THEN** it is refused with the same code and no plain-link route

#### Scenario: An edit that leaves a legacy generic edge alone commits
- **WHEN** a page already holds a generic relation and an edit adds no generic relation
- **THEN** the edit commits and the legacy edge is unchanged

#### Scenario: A draft and a bulk import stay writable
- **WHEN** a draft or pending page, or an `adoption_compile` write, adds a generic relation
- **THEN** the barrier does not refuse the write

#### Scenario: A carried edge is not newly authored
- **WHEN** a superseding page retains its predecessor's generic relation
- **THEN** the barrier does not treat it as an addition

#### Scenario: A withheld target reads as an absent one
- **WHEN** a restricted writer adds a generic relation to a target it cannot see
- **THEN** the refusal equals the refusal for a target that does not exist, and no option depends on the target's type

### Requirement: The refusal menu ranks admissible relations from registry data and usage

One producer SHALL build the menu of specific relations for every surface that offers one instead of the generic relation.
A relation SHALL be admissible when it is active, not generic, allowed in the page's scope, and fits the pages' declared endpoints; a relation that declares and inherits no endpoints fits every pair.
Admissible relations SHALL rank by these keys in order:
1. own endpoints naming both pages, then endpoints admitting them via `entity:*` or a parent;
2. a tie to the subject page's domains (`vocabulary-promotion`);
3. a relation the vault already authors between pages of the same note types, most used first, not counting generic relations or the plain link;
4. an extension before a core relation;
5. the registry's order.
The menu SHALL hold at most eight relations, stable per edge, a `fallback` one last.
Usage SHALL be counted in memory from the corpus the write holds, over only the facts whose pages the writer may see.

#### Scenario: A relation the vault already uses for the pair ranks first
- **WHEN** the vault authors one admissible relation between notes of the two note types more often than another
- **THEN** the refusal lists that relation before the other

#### Scenario: Endpoints that name both pages outrank usage
- **WHEN** an admissible relation declares endpoints that name both pages
- **THEN** it ranks before a relation that declares none, however often the vault uses the other

#### Scenario: An extension ranks before a core relation
- **WHEN** an extension and a core relation tie on the earlier keys
- **THEN** the extension is listed first

#### Scenario: A dentistry page sees health relations first
- **WHEN** an agent writes a relation from a page with `topics: [dentistry]`, whose parent domain is `health`, and `prescribes` and `treats` share the first key while only `prescribes` is tied to `health` and `treats` has more usage
- **THEN** the menu lists `prescribes` before `treats`

### Requirement: Generators leave relation choice to the agent

A relation candidate that observes only similarity or co-participation SHALL name no relation and no bullet.
It SHALL carry the ranked specific relations and no plain link where the plain-link predicate refuses it.
Accepting it SHALL require a `requested_relation` naming one of those, and SHALL refuse a missing choice or the generic relation with `RELATION_CHOICE_REQUIRED`.
Compile proposals, question-pair suggestions and upkeep link proposals SHALL carry the same choice.

#### Scenario: A generated candidate does not choose a relation implicitly
- **WHEN** a generator finds two notes that share a source, a question or a resolution target
- **THEN** its output carries the ranked options, no plain link, and names no relation

#### Scenario: A candidate between two people offers no plain link
- **WHEN** a generator finds two person entities that share a source
- **THEN** its output and its upkeep accept route carry the ranked options, no plain link, and a `when_none_is_stated` route that says to dismiss the candidate when the evidence does not state a relation

#### Scenario: Accepting without a choice is refused
- **WHEN** an agent accepts such a candidate without naming a relation
- **THEN** the call is refused with `RELATION_CHOICE_REQUIRED` and the page is unchanged

#### Scenario: An upkeep proposal still offers the pair and needs a choice
- **WHEN** two notes with no authored relation share a source
- **THEN** the upkeep link proposal for the pair is offered
- **AND** its route carries `choose` with the ranked options and no plain link, and leaves `requested_relation` for the agent to fill

#### Scenario: Accepting with a chosen relation commits
- **WHEN** an agent accepts the candidate with an offered relation
- **THEN** the page holds one bullet with that relation to the target

### Requirement: The plain link is offered only where it stays writable

One predicate SHALL decide whether the plain link answers an edge.
It SHALL refuse it for any two resolved pages.
A target that the writer cannot see or that does not resolve SHALL keep the plain link, so both states SHALL give the same result.
No surface SHALL offer the plain link where the predicate refuses it.

#### Scenario: A withheld entity target reads as an absent one
- **WHEN** a restricted writer adds a plain link to a page it cannot see
- **THEN** the write observes the same result as a plain link to a page that does not exist

#### Scenario: A prose link between two people is accepted only as a named relation
- **WHEN** an agent accepts, without naming a relation, a queue item for a body wikilink from one person entity to another
- **THEN** the call is refused with `RELATION_CHOICE_REQUIRED` and the person relations, and accepting it with one of them writes that relation

#### Scenario: A prose link between two notes is accepted only as a named relation
- **WHEN** an agent accepts, without naming a relation, a queue item for a body wikilink between two compiled notes
- **THEN** the call is refused with `RELATION_CHOICE_REQUIRED` and the ranked options, and no candidate offers the plain link

#### Scenario: Accepting a candidate with a refused plain link
- **WHEN** an agent accepts a relation candidate between two resolved pages with the plain link
- **THEN** the call is refused with the plain-link refusal for that pair, the ranked options and no plain link, and the page is unchanged

### Requirement: Relation refusals carry ranked options and exact routes

A `GENERIC_RELATION_REFUSED`, `PLAIN_LINK_REFUSED`, `UNTYPED_ENTITY_RELATION_REFUSED` or `FALLBACK_RELATION_NEEDS_REVIEW` refusal SHALL rank up to eight options with key, label, description and parent. It SHALL give a route to the full list and exact retry, propose and save calls. A shadowed key SHALL spell out what to write. It SHALL offer prose unless both pages are entities and omit a refused plain link. Its code, reason, remediation and routes SHALL agree.

#### Scenario: An option carries what the agent needs to write it
- **WHEN** a refusal lists an option whose key a vault alias shadows
- **THEN** the option carries its key, label, description, parent and the spelling to `write`, and the retry uses a placeholder key

#### Scenario: The untyped-entity refusal offers no plain link
- **WHEN** a write is refused with `UNTYPED_ENTITY_RELATION_REFUSED`
- **THEN** its routes are the specific route and the propose route, no candidate is the plain link, and its remediation names no plain link

#### Scenario: A retry with a person relation commits without a body link
- **WHEN** the agent repeats the refused write with the first listed relation in place of the plain link
- **THEN** the write commits and the page holds that relation

#### Scenario: A generic edge between two people offers no plain link
- **WHEN** a write adds a generic relation between two person entities
- **THEN** the refusal is `GENERIC_RELATION_REFUSED` with the specific and propose routes and no plain-link route

#### Scenario: A generic edge between two notes names the prose link
- **WHEN** a write adds a generic relation between two notes
- **THEN** the refusal is `GENERIC_RELATION_REFUSED` with the specific, propose and prose-link routes and no plain-link route

### Requirement: A retry names no default relation

For every pair of pages, the specific route SHALL name a placeholder key, not a listed relation, and SHALL tell the writer to use the listed relation that the evidence states.

#### Scenario: A retry between two things names no default claim
- **WHEN** a plain link between two entities of a vault-defined equipment type is refused
- **THEN** the first candidate is `compatible_with`, and the retry names a placeholder key, not `compatible_with` or `supports`

#### Scenario: A retry between two people names no default either
- **WHEN** a plain link between two person entities is refused
- **THEN** the retry names a placeholder key, not `kin_of`

#### Scenario: A retry between two notes names no default either
- **WHEN** a plain link or a generic relation between two notes is refused
- **THEN** the retry names a placeholder key, not `supports`

### Requirement: A write that adds a plain link between two pages is refused

With the generic-relation scope and exemptions, governed live writes SHALL refuse added plain links only where the plain-link predicate refuses them. The barrier SHALL read declared plain-link behaviour, edge origin and endpoint roles. It SHALL return `UNTYPED_ENTITY_RELATION_REFUSED` between two writer-visible entities and `PLAIN_LINK_REFUSED` otherwise. The barrier SHALL permit prose links. The semantic write contract SHALL determine which prose links count for connectivity.

#### Scenario: A plain link between two notes is refused with the prose-link route
- **WHEN** a create or an edit adds `- links_to [[Other Note]]` under `## Relations` of a compiled note, and the target is a compiled note
- **THEN** the write is refused with `PLAIN_LINK_REFUSED`, the ranked options, and the specific, propose and prose-link routes
- **AND** the page is unchanged

#### Scenario: A related entry between two notes is refused the same way
- **WHEN** a compiled note adds a `related:` frontmatter entry that names another compiled note
- **THEN** the write is refused with `PLAIN_LINK_REFUSED`

#### Scenario: A plain link from a note to an entity is refused
- **WHEN** a write adds `- links_to [[Some Person]]` under `## Relations` of a compiled note
- **THEN** the write is refused with `PLAIN_LINK_REFUSED`

#### Scenario: A prose link commits and connects the page
- **WHEN** a new compiled note links another resolved compiled note only in its prose
- **THEN** the barrier does not refuse the write, and the link counts for the rule that a new page connects to the vault

#### Scenario: A prose link to a collection does not count for connectivity
- **WHEN** the only link in a new compiled note is a prose link to a collection manifest
- **THEN** the link does not satisfy the connectivity rule, as the semantic write contract requires

#### Scenario: An edit that keeps a legacy plain link commits
- **WHEN** a page already holds a plain link and an edit adds no new one
- **THEN** the edit commits and the legacy edge is unchanged

#### Scenario: A body wikilink between two entities commits
- **WHEN** an edit adds `[[Other Person]]` in the prose of a person entity
- **THEN** the barrier does not refuse the write

#### Scenario: A plain link between two people is refused
- **WHEN** an edit adds `- links_to [[Other Person]]` under `## Relations` of a person entity, and the target is a person entity
- **THEN** the write is refused with `UNTYPED_ENTITY_RELATION_REFUSED` and the page is unchanged

#### Scenario: Entity creation leaves the plain link out
- **WHEN** an entity is created with a `links_to` relation item that names another person entity
- **THEN** the entity exists without that edge, as markdown-relations "Entity creation leaves out a refused edge" requires

#### Scenario: A plain link between any two entities is refused
- **WHEN** an edit adds a plain link from a person entity to an organization entity, or between two concept entities
- **THEN** the write is refused with `UNTYPED_ENTITY_RELATION_REFUSED`, its routes are the specific and propose routes, and its remediation says to leave the edge out when the evidence does not say how the two relate

#### Scenario: A draft and a bulk import stay writable
- **WHEN** a draft page, or an `adoption_compile` write, adds a plain link between two pages
- **THEN** the barrier does not refuse the write

### Requirement: A weak relation commits only from a reviewed preview

A governed live write that adds a `fallback` relation SHALL refuse with `FALLBACK_RELATION_NEEDS_REVIEW` unless `review` holds the token from a preview of this exact write.
For an edit that token SHALL be the transition token of its exact bytes; for a creation, the hash of the draft that preflight builds.
The check SHALL keep no state, and one preview SHALL cover every weak edge in the write.
The refusal SHALL carry the menu and the specific, propose and preview routes.

#### Scenario: A weak relation without review is refused
- **WHEN** an edit adds `- knows [[Other Person]]` to a person entity without `review`
- **THEN** the write is refused with `FALLBACK_RELATION_NEEDS_REVIEW`, a menu that does not list `knows`, and the preview route
- **AND** the page is unchanged

#### Scenario: The same write commits from its own preview
- **WHEN** the agent previews that write and sends it again with `review` set to the preview's `review_token`
- **THEN** the write commits and the page holds the weak relation

#### Scenario: Another write's token does not review it
- **WHEN** the agent sends the write with a token from a preview of a different write
- **THEN** the write is refused and the page is unchanged

#### Scenario: A vault extension of a weak relation is not weak
- **WHEN** a write adds a vault extension whose parent is `knows`
- **THEN** the write commits without review, because the extension names a more specific meaning

### Requirement: A revert may deprecate a root vault relation without a replacement

A promotion revert SHALL deprecate a used vault relation that has no parent with no `replaced_by`.
Its edges SHALL stay readable under its own key, and the menu SHALL stop offering it.
This rule SHALL apply only to a deprecation that a revert produces.
Every other deprecation SHALL keep the rule of "Deprecation and replacement provide a migration path": an active replacement, with rename chains allowed.

#### Scenario: A reverted root relation keeps its edges readable

- **WHEN** the owner reverts the promoted relation `mentors`, which has no parent and two edges use
- **THEN** `mentors` is deprecated with no replacement, a filter for `mentors` returns both edges, and no menu offers it

#### Scenario: A deprecation outside a revert still needs a replacement

- **WHEN** an agent deprecates the root vault relation `mentors` with the `deprecate` verb and names no replacement
- **THEN** the save is refused and names the missing replacement

### Requirement: Writers without review keep a weak edge out of the write

A writer that takes no `review` SHALL NOT commit a fallback relation. `supersede_note` and file create, overwrite and append SHALL refuse the write and name the route: write without the weak edge, then add it through a reviewed `edit_note`. The entity writer SHALL leave the weak edge out and create the entity.
Accepting a queue candidate SHALL review the accepted edge only, through an internal flag that no tool parameter carries; the generic and plain-link checks SHALL still apply to it.

#### Scenario: An entity with a weak relation is created without it
- **WHEN** an entity is created with a `knows` relation item
- **THEN** the entity exists without that edge, and `next_action` names the reviewed `edit_note` route

#### Scenario: A supersede with a weak relation is refused with the edit route
- **WHEN** a successor note is written with a `knows` relation
- **THEN** the write is refused with `FALLBACK_RELATION_NEEDS_REVIEW` and the reviewed `edit_note` route

#### Scenario: Accepting a weak candidate from the queue commits
- **WHEN** an agent accepts a relation candidate with `knows` as the requested relation
- **THEN** the page holds the `knows` bullet

#### Scenario: A direct edit cannot claim the queue's review
- **WHEN** a direct edit call carries a parameter that names the queue's review
- **THEN** the call is refused as an invalid argument and the page is unchanged

### Requirement: The listed observation tool stores a stated relationship in one save

The listed `add_observation` description SHALL tell a client that has only the tool list to store a stated, definite relationship between two resolved Entities in the same call as the statement. It SHALL name the operation that returns the registered relation and direction, and SHALL list no relation keys. It SHALL keep denied and uncertain relationships in the text only. The example call SHALL commit when its pages exist.

#### Scenario: A stated relationship is stored with its statement
- **WHEN** a client that has only the listed tools is asked to save that one existing organisation supplies another with a named product
- **THEN** the description leads it to one `add_observation` call whose text keeps the product and whose `links` carry the registered relation in the stated direction

#### Scenario: A denied or possible relationship stays in the text
- **WHEN** the person says that someone never worked at a company, or that a firm might become a supplier
- **THEN** the description tells the client to save the statement and to send no relation for it

#### Scenario: The example is a valid call
- **WHEN** a client sends the example of `add_observation` for pages that exist
- **THEN** the write commits with the relation that the example carries

### Requirement: The listed observation tool dates an ended relationship

The listed `add_observation` description SHALL tell the client to send `until` with a relationship that has ended: the stated date, month or year or, when none is stated, `<=` and the day on which the person said that it was over. It SHALL tell the client to save each relationship in its own call, and to send an end that is still to come as its last day.

#### Scenario: An ended relationship becomes history
- **WHEN** the person says that someone used to work at an existing company and gives no date
- **THEN** the description leads the client to send `until` as `<=` and the day of the statement, and recall marks the relation as history on that day, with the date as an upper bound

#### Scenario: Only the year of the end is stated
- **WHEN** a person says that one resolved Entity supplied another until 2015
- **THEN** the description leads the client to send `until` as `2015`, and recall marks the relation as history

#### Scenario: One statement holds an old and a current relationship
- **WHEN** a person says that someone worked at one company until 2015 and now works at another
- **THEN** the description leads the client to two calls, and only the first carries `until`

### Requirement: A saved relationship is ended where it stands

The listed `edit_note` tool SHALL take `until` with the action `edit_observation`, in every form that `add_observation` takes, and pass it to the same write. The listed `add_observation` description SHALL tell the client to end a claim that already says the relationship still holds with that action, instead of adding a second claim. An `edit_note` call that sends or clears an end SHALL keep the tags, context and links that it omits, and an empty value SHALL clear them.

#### Scenario: Someone leaves an employer that is on record
- **WHEN** a page holds a current claim that a person works at a company, and the user says that the person left in 2024
- **THEN** the description leads the client to edit that claim with `until` set to `2024`
- **AND** the page then holds one claim with its link, tags and context, which readers mark as history, and no current claim of the same relationship

#### Scenario: A saved claim holds an ended and a current relationship
- **WHEN** one claim links a person to two companies, and the user says that the person left only the first
- **THEN** the descriptions lead the client to end that claim with only the first link, and to save the second relationship in its own call

#### Scenario: An older client replaces a claim
- **WHEN** a client sends `observe_memory` an update with new text and `until`, and without `keep_omitted`
- **THEN** the omitted tags, context and relations are replaced by nothing, as before

### Requirement: A past end may be known to less than the day

An `until` on an added or edited observation SHALL accept, besides a full date, a year (`YYYY`), a month (`YYYY-MM`) or an upper bound (`<=YYYY-MM-DD`). The claim SHALL keep the last day of the period, or the bound, with its `until_precision`. The write SHALL refuse a period that has not begun or a bound later than tomorrow, and ask for the last day as a full date. It SHALL refuse a claim that its end already makes history while its `as_of` is later than tomorrow.

#### Scenario: The relationship ended in the current year
- **WHEN** a client saves in March 2027 that a person left an organization, with `until` set to `2027`
- **THEN** the claim holds `until: 2027-12-31` with `until_precision: year`, and readers mark the relation as history on the same day

#### Scenario: The end is still to come
- **WHEN** a client saves in March 2027 that a contract runs until the end of 2028, with `until` set to `2028`
- **THEN** the write is refused, nothing is stored, and the refusal asks for the last day
- **AND** the same save with `until` set to `2028-12-31` commits and reads as current

#### Scenario: The claim would end before it starts
- **WHEN** a client saves on 27 December 2026 a claim with `as_of` set to `2026-12-30` and `until` set to `2026-12`
- **THEN** the write and its preview are refused, because the period has begun and would make a claim history that has not started

### Requirement: An edited end date carries its own precision

The `until_precision` row SHALL stay while an edit omits `until` or repeats the stored date. An edit with another date, a form that names its own precision, or an empty `until` SHALL replace or drop the row, because it described the old end.

#### Scenario: A full date corrects a known year
- **WHEN** a client updates a claim that ended in a known year and sends a different full date
- **THEN** the claim holds that date and no `until_precision` row

#### Scenario: A repeated date keeps an upper bound
- **WHEN** a client updates the text of a claim with `until_precision: on_or_before` and repeats its date
- **THEN** the claim keeps the row

### Requirement: The listed observation text keeps the observer

The listed `add_observation.text` description SHALL tell the client to keep who saw, read, heard or did what the text reports, when the person states it, so that one person's observation is not stored as a plain fact.

#### Scenario: The observer survives the save
- **WHEN** the person says that they read or saw something themselves
- **THEN** the `text` description tells the client to say who read or saw it instead of stating the content as a fact
