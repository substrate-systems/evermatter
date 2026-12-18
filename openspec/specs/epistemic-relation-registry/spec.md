# epistemic-relation-registry Specification

## Purpose
Define every portable core relation in one versioned registry consumed by parsing, graph indexing, validation and suggestions, with governed namespaced extensions loaded from `Knowledge Base/_Schema/`. Raw and canonical relation identity stay distinct, unregistered labels are preserved without semantics, and inference and optional model suggestions only propose.

## Requirements

### Requirement: One versioned core relation registry
The system SHALL define every portable core relation in one versioned registry
consumed by semantic parsing, graph indexing, validation, suggestions, context,
and schema generation. A core relation definition SHALL include canonical key,
description, family, directionality, optional inverse, permitted origins, and
deprecation metadata. Vault configuration MUST NOT override or shadow a core
definition.

#### Scenario: Existing relation behavior survives consolidation
- **WHEN** the registry replaces the duplicated relation enums
- **THEN** every relation accepted before the change parses and indexes with the
  same canonical key and edge direction
- **AND** a parity test fails if parser and graph consumers expose different core
  sets

### Requirement: Governed namespaced relation extensions
The system SHALL load optional relation extensions from a generic governed YAML
file under `Knowledge Base/_Schema/`. Each extension MUST use a lowercase
namespaced key, map to exactly one core parent, describe its meaning, and pass
alias, inverse, node-kind, origin, status, and scope validation. Extension scope
MAY restrict valid projects or page types but MUST NOT redefine the extension's
meaning.

#### Scenario: Empty registry requires no user action
- **WHEN** a user never registers an extension or custom traversal profile
- **THEN** existing Markdown parsing and broad graph-context behavior remain
  compatible without setup prompts, mandatory validation, or corpus rewrites

#### Scenario: Domain relation refines a portable parent
- **WHEN** a valid extension `medicine.contraindicates` declares parent
  `contradicts` and is used inside its allowed scope
- **THEN** the graph records the extension key and its `contradicts` ancestry
- **AND** a traversal selecting the core parent can include the extension without
  treating the two labels as identical observations

#### Scenario: Extension cannot shadow the core
- **WHEN** a proposed extension key or alias collides with a core key or another
  active canonical key
- **THEN** validation refuses persistence with a stable collision finding and
  leaves the current registry unchanged

### Requirement: Raw and canonical relation identity remain distinct
Every derived typed edge SHALL retain the raw observed label, resolved canonical
relation when available, core parent for extensions, registry status, registry
version/hash, origin, source path, source anchor, and target-resolution status.
Alias resolution and registry updates MUST NOT rewrite Markdown automatically.

#### Scenario: Alias resolution remains inspectable
- **WHEN** Markdown uses a registered alias for an extension relation
- **THEN** the edge carries both the raw alias and canonical extension key with
  `registry_status="alias"`
- **AND** context can report how the observation was normalized

### Requirement: Unregistered observations are preserved without semantics
The parser SHALL preserve unregistered relation labels only in explicit typed
locations: semantic-block relation metadata or colon-bearing relation bullets.
Their derived edges SHALL carry raw label, target, and source provenance with
`registry_status="unregistered"`, but MUST NOT receive a core parent, inverse,
symmetry, confidence, or inferred epistemic meaning. Normal traversal profiles
SHALL exclude them; dedicated registry audit and explicit inference SHALL surface
them as advisory findings without adding them to default attention.

#### Scenario: Unknown relation is reviewable rather than dropped
- **WHEN** a page contains `- medicine.replicates [[Target]]` before that label is
  registered
- **THEN** graph diagnostics and corpus inference retain the observed edge and
  exact source anchor
- **AND** normal context warns about but does not traverse the edge as support or
  any other known family

#### Scenario: Navigation bullet does not become ontology noise
- **WHEN** ordinary Markdown contains `- See [[Target]]` with no registered `see`
  relation and no explicit typed-relation colon
- **THEN** normal wikilink indexing may retain the generic link but the registry
  does not create an unregistered typed edge or audit finding for `See`

### Requirement: Corpus relation inference is proposal-first
Relation inference SHALL report bounded frequency and example evidence for core,
extension, alias, deprecated, out-of-scope, and unregistered labels over an
optional project, page-type, and inclusive date scope. An unregistered candidate
SHALL remain semantically incomplete unless deterministic alias resolution
supplies an existing definition. Its promotion candidate SHALL nevertheless be
structurally usable: a normalized clean alias, a non-colliding `vault.<alias>`
canonical key, null reviewed-semantic fields, recurrence counts, and bounded
source examples. Saving a registry proposal SHALL be explicit, complete, atomic,
and expected-hash guarded on overwrite.

#### Scenario: Broad corpus proposes but does not adopt vocabulary
- **WHEN** inference observes an unregistered relation repeatedly across a
  selected corpus
- **THEN** it returns counts, example paths/anchors, and a namespaced promotion
  candidate whose parent, description, and direction are explicitly incomplete
- **AND** it does not change the registry or graph meaning

#### Scenario: Historical scopes can be compared without hardcoded release dates
- **WHEN** relation inference is called for two caller-supplied origin-date ranges
- **THEN** each response reports its sampled, undated, and excluded denominators and relation counts
- **AND** the system uses recorded `created` then `captured` provenance and does not infer product eras from `updated`, filesystem mtime, paths, private labels, or hardcoded dates

#### Scenario: Incomplete or stale proposal cannot persist
- **WHEN** save is requested with an unset required semantic field or a stale expected hash
- **THEN** the write is refused atomically and the existing registry remains byte-identical

### Requirement: Optional model suggestions remain outside graph truth
The system SHALL permit an optional model to suggest an extension description
or core parent only when explicitly requested. The capability SHALL be
default-off, response-only,
attributed, and soft-failing. It MUST NOT write registry files, resolve an edge,
change graph traversal, or populate a saved proposal without the reviewed data
being sent back through the guarded deterministic save path.

#### Scenario: Model unavailable does not block deterministic inference
- **WHEN** model suggestions are requested but the optional model dependency is
  absent
- **THEN** deterministic frequencies and proposal skeletons are returned with an
  unavailable warning and no mutation

### Requirement: Deprecation preserves historical observations
Registry definitions SHALL support `active` and `deprecated` status plus an
optional valid `replaced_by`. Deprecated keys and aliases SHALL remain
resolvable for historical Markdown and SHALL surface review findings; deleting a
relation still observed by the corpus MUST be refused or represented as
deprecation. The immediate replacement of a deprecated key SHALL be immutable.
Replacement chains SHALL be acyclic and terminate at one active survivor even
when an intermediate target is later deprecated; resolution SHALL report both
the immediate and terminal replacements. An active terminal-survivor query
SHALL include its deprecated predecessor chain with explicit replacement-match
provenance, while a deprecated-key query SHALL remain limited to that key's own
observations and report its chain. Both directions retain raw and canonical
observation identity.

#### Scenario: Deprecated relation remains readable
- **WHEN** existing Markdown uses a relation later deprecated in favor of another
  key
- **THEN** derived graph synchronization preserves the historical edge, marks it
  deprecated, and reports the replacement without rewriting the page

#### Scenario: Replacement filters bridge migration safely
- **WHEN** a caller filters by an active relation that replaces a deprecated key
- **THEN** observations under the active key and its deprecated predecessor are eligible with explicit replacement-match provenance
- **AND** filtering by the deprecated key does not include observations authored directly under the active replacement
- **AND** no returned edge is relabelled as if its original canonical identity had changed

#### Scenario: Immediate replacement history survives a later migration
- **WHEN** the active replacement of an older deprecated key is itself deprecated to a new active survivor
- **THEN** validation retains the older immediate link, accepts the acyclic chain, and reports the new terminal survivor
- **AND** no historical registry definition or authored observation is rewritten

### Requirement: Incremental extension saves preserve the complete registry

A relation extension save SHALL accept a validated delta against the current extension-registry hash, merge it under one guarded mutation, and supply only the resulting complete YAML document to the canonical batch writer. The batch writer SHALL recognize the exact protected registry target and inject its full-scope graph epoch floor/checkpoint so existing debt enqueue, fanout filtering, and handoff repair remain authoritative. The saved response SHALL identify added, alias-extended, and deprecated keys, the previous and new hashes, the audit reason, and derived-graph synchronization state. Validation and duplicate evidence MAY run before writer admission, but the hash recheck and canonical registry batch MUST occur inside the mutation boundary. Existing canonical keys SHALL NOT change meaning-bearing fields or lose aliases in place through either delta or full-document save; intentional semantic evolution SHALL use a new canonical key plus deprecation/replacement.

#### Scenario: Unrelated extensions survive an incremental save
- **WHEN** a vault with two active extensions saves a third extension as a delta
- **THEN** the resulting registry contains all three definitions
- **AND** the saved response reports only the reviewed delta as changed

#### Scenario: Meaning-bearing edit is refused without a graph obligation
- **WHEN** a save attempts to change an existing extension's meaning-bearing definition in place
- **THEN** the registry remains byte-identical and no new graph epoch is committed
- **AND** the finding identifies new-key-plus-deprecation as the migration route

#### Scenario: Registry and recovery demand commit together
- **WHEN** a valid extension delta crosses the canonical commit point
- **THEN** the resulting registry YAML, graph generation floor, and full-scope checkpoint are all durable
- **AND** a process restart can recover the unacknowledged graph obligation without relying on prior in-memory worker registration

### Requirement: Recurring unregistered relations become proposal candidates

Relation inference SHALL expose recurring unregistered labels as incomplete
promotion candidates at a recurrence threshold defaulting to three. A candidate
SHALL retain the normalized observed label as a clean alias and use a
non-colliding namespaced canonical key. Its parent, description, and direction
SHALL remain unset for explicit caller judgment. Below-threshold observations
SHALL remain counted evidence, not proposed vocabulary. Inference MUST remain
read-only; persistence requires a separately reviewed complete proposal and the
existing hash, semantic-continuity, and observed-deletion guards.

#### Scenario: Label at threshold is proposed
- **WHEN** inference observes the same unregistered label three times under the
  default threshold
- **THEN** it returns a namespaced promotion candidate with its clean alias and
  explicitly incomplete semantic fields
- **AND** it creates or modifies no registry file

#### Scenario: Label below threshold stays observational
- **WHEN** a label is observed fewer than three times under the default threshold
- **THEN** its count and examples remain in the response without a candidate

#### Scenario: Proposal requires explicit guarded save
- **WHEN** inference returns recurring candidates without a separate save
- **THEN** it writes nothing
- **AND** a later reviewed save must satisfy completeness, current-hash,
  semantic-continuity, and observed-deletion validation

### Requirement: New authored-edge cohorts report their provenance and coverage

The census SHALL preserve its historical graph cohort and report a separate new authored-edge cohort split by endpoint class.
The cohort SHALL use server UTC time and exact governed write additions from the existing atomic operation log, including rotation archives.
Spelling-only edits, inherited predecessor edges, replay and graph rebuilds SHALL NOT create additions.
Page creation dates and graph rebuild timestamps SHALL NOT substitute for edge authoring time.

Every metric SHALL state its numerator, denominator, window, source and coverage.
Metrics SHALL cover generic share, referent outcomes and placement by actual basis.
Among the new edges that writers authored as a relation, meaning a `## Relations` bullet or a semantic relation and never a body wikilink, metrics SHALL also cover `specific_share`, the share that names a specific relation, and `plain_link_share`, the share that is a plain link.
Events logged before the generic-relation refusal keep their recorded edge reasons in the existing reason metrics, and no later event records a reason.
A general mutation rationale SHALL NOT count as an edge-review reason.
Missing history, unsupported writers, an event that names no relation, or missing instrumentation SHALL remain partial or unavailable, never counted zero.
Referent outcomes SHALL require correlated observations; a cleared review item SHALL NOT count as acted.

The default review target SHALL be fifteen percent generic among new authored edges that touch an entity over thirty UTC days.
The vault MAY configure the target and window; crossing the target SHALL emit only an audit or upkeep signal.
A write cannot add a generic relation, so the generic share covers cohorts that the refusal does not cover, such as bulk imports, and events logged before it.
Note-to-note edges SHALL have no target, and the census SHALL NOT refuse a write.

#### Scenario: An edit and graph rebuild preserve event identity

- **WHEN** a governed edit adds an edge to an old page, a replay repeats that edit, and the graph rebuilds
- **THEN** the new cohort counts one authored addition and the historical graph cohort keeps its existing meaning

#### Scenario: Rotation retains authored history

- **WHEN** a recorded edge addition moves into a rotation archive within the selected window
- **THEN** the census still includes it once with its recorded time and endpoint class

#### Scenario: Uninstrumented history is unknown

- **WHEN** retained history lacks the structured data required by a metric
- **THEN** that metric reports partial or unavailable coverage with its source instead of a measured zero

#### Scenario: The share of specific and plain-link edges is reported

- **WHEN** the window holds new authored relation edges, some specific and some plain links, and a body wikilink
- **THEN** `specific_share` and `plain_link_share` count only the authored relation edges and report their numerator, denominator and coverage

#### Scenario: A log that cannot classify an edge reports unavailable

- **WHEN** a logged edge names no relation
- **THEN** the specific and plain-link shares exclude it from their denominator and report their coverage, and report unavailable when no edge can be classified

#### Scenario: The configured target creates an audit review item

- **WHEN** the recorded generic share for edges that touch an entity exceeds the configured target
- **THEN** the `relation_generic_share` audit check returns an informational review item with the measurement, window, source and coverage
- **AND** raising the target above that share removes the item without changing any write permission

### Requirement: Relations carry a display label rendered by one formatter

A relation entry SHALL carry an optional `label` as registry data.
When the label is absent, a core relation's label SHALL be its key, and an extension's label SHALL be the segment after its namespace.
One registry formatter SHALL render a core relation as its label and an extension as `<label> (a kind of <parent label>)`.
It SHALL add the namespace only when two active entries share a label, and SHALL mark a deprecated entry.
Every response that emits a relation key SHALL also emit `relation_label` from that formatter, and prose renderings SHALL use the label.
When a stored projection lacks admitted presentation evidence for an extension, `relation_label` SHALL be null.
The producer SHALL NOT load an unrelated registry overlay to guess that label.
Every existing key field SHALL keep the namespaced key as the machine identity, and a label SHALL resolve as an alias in calls.

#### Scenario: An extension reads as a kind of its parent

- **WHEN** graph context returns an edge of the extension `vault.has_pet` with parent `owns`
- **THEN** the edge carries `relation_type: vault.has_pet` and `relation_label: has_pet (a kind of owns)`

#### Scenario: A shared label is qualified

- **WHEN** two active extensions in different namespaces share the label `applies`
- **THEN** each rendering of either adds its namespace, and a core relation's rendering is unchanged

### Requirement: Endpoint families and the generic marker are registry data

A relation entry MAY declare `endpoints` with `subject` and `object` lists.
Each list SHALL use the typed grammar `entity:<type>`, `entity:*`, or `role:<note role>`.
Entity types SHALL come from the entity-type registry, and roles SHALL come from the note-type schema.
An extension SHALL inherit its parent's endpoints, and a narrower declaration SHALL stay inside them.
The core pack SHALL mark exactly one active relation `generic: true`, and extensions SHALL NOT inherit the marker.
Code SHALL read genericity and endpoints from these attributes and SHALL NOT compare relation keys for them.
An endpoint mismatch SHALL remain a non-blocking finding.
The relation menu of the generic-relation refusal SHALL use fitting endpoint declarations as specified by `refuse-generic-relation-authoring`.

#### Scenario: An extension narrows its parent's endpoints

- **WHEN** an extension under `owns` narrows `entity:*` to `entity:animal` on its object side
- **THEN** the save validates and the extension's endpoints are its own

#### Scenario: A wider declaration is reported

- **WHEN** an extension declares an object family outside its parent's declared object families
- **THEN** validation reports a stable finding and the save is refused

#### Scenario: A mismatched edge is kept

- **WHEN** an agent authors an `owns` edge whose subject family is outside the declared subject families
- **THEN** the edge is written and its receipt carries `endpoint_mismatch`

### Requirement: Core Kin Relations
The core pack SHALL declare `parent_of` and `child_of` as directed inverses and `sibling_of` as symmetric, each in the `kinship` family with person endpoints. `kin_of` SHALL remain for other relatives.

#### Scenario: A parent found from the child's side
- **WHEN** a page records `parent_of` to another person page
- **THEN** a relation query from the other page for `parent_of` inbound returns the first page

### Requirement: Core relations say how two people relate

The core pack SHALL define `spouse_of`, `partner_of`, `friend_of`, `colleague_of`, `manages`, its inverse `reports_to`, and `knows`, with person endpoints on both sides.
`partner_of` SHALL NOT assert marriage; `kin_of` stays the relation for relatives.
`knows` SHALL carry the new `fallback` behaviour.
A saved vault alias equal to one of these keys SHALL keep its binding with a warning.

#### Scenario: Two people get person relations first
- **WHEN** a write is refused for an untyped relation between two person entities in a vault with no usage of the person relations
- **THEN** the menu lists the person relations before relations that declare no endpoints

#### Scenario: A saved alias keeps its binding
- **WHEN** a vault saved an extension with the alias `partner_of` before the core relation existed
- **THEN** the registry loads, `partner_of` still resolves to that extension, and the load reports a `core_shadowed` warning
- **AND** a refusal menu that offers the core relation gives `core.partner_of` as the spelling to write

### Requirement: Core relations say how people, organizations and things relate

The core pack SHALL define, with declared endpoints, `works_at` / `employs`, `founded` / `founded_by`, `subsidiary_of` / `has_subsidiary`, `uses` / `used_by`, `lives_in` / `home_of`, the symmetric `compatible_with`, `owned_by` as the inverse of `owns`, and `made_by` as the inverse of `produces`.
Each new family SHALL belong to a dimension.

#### Scenario: A person and an organization get employment and founding first
- **WHEN** a write is refused for an untyped relation from a person entity to an organization entity
- **THEN** the menu lists `works_at` and `founded` among the relations whose endpoints name both pages

#### Scenario: Two things can be related without a person
- **WHEN** a write is refused for an untyped relation between two entities of a vault-defined equipment type
- **THEN** the menu offers `compatible_with` first, ahead of every epistemic relation, and the full list offers `part_of` and `contains`

### Requirement: A fallback relation is the last option

A relation with the `fallback` behaviour SHALL rank after every other admissible relation, whatever its tier or the vault's usage of it.
The core relations `knows` and `mentions` SHALL carry the `fallback` behaviour. A vault extension SHALL NOT inherit `fallback` from its parent, because it names a more specific meaning.

#### Scenario: Knows stays off the menu for two people
- **WHEN** the vault already holds more `knows` edges between people than any other person relation
- **THEN** the eight-option menu for two person entities does not list `knows`, and the full list ends with it

#### Scenario: Mentions ranks last for two notes
- **WHEN** a menu for two notes lists `mentions`
- **THEN** it is the last option

#### Scenario: An extension of knows ranks with the specific relations
- **WHEN** a vault extends `knows` with a more specific person relation
- **THEN** the menu ranks the extension by the ordinary keys, not last

### Requirement: A page names the collection that holds its entries

The core pack SHALL hold the directed relation `recorded_in`, with no inverse, no behaviour and no dimension.
Its subject SHALL be a page with the `compiled` or `entity` role, and its object a page with the `collection` role.
For an edge to a collection's manifest page, the menu SHALL list it first; for any other target it SHALL NOT be admissible.

#### Scenario: A page links the collection that holds its entries
- **WHEN** a note adds `- recorded_in [[Records/Car Service/_collection]]` and that path is a collection's manifest page
- **THEN** the write commits with no endpoint finding, and the graph holds a qualified `recorded_in` edge to the manifest

#### Scenario: The menu for an edge to a collection leads with recorded_in
- **WHEN** a write adds a generic relation from a note or an entity to a collection's manifest page
- **THEN** the refusal lists `recorded_in` first

#### Scenario: recorded_in stays off other menus
- **WHEN** a write adds a generic relation between two notes
- **THEN** the refusal does not list `recorded_in`

#### Scenario: An edge to a page that is not a collection gets a finding
- **WHEN** a note adds `- recorded_in [[Some Person]]` and the target is a person entity
- **THEN** the write commits with a non-blocking endpoint finding

### Requirement: Core relations carry closed behaviours
A core relation entry SHALL carry a `behaviours` list whose values come from the closed relation-behaviour set that the registry schema declares and code implements. A namespaced extension SHALL inherit its core parent's behaviours, resolved through the parent, never through a saved family, and SHALL NOT declare its own. Code SHALL read relation behaviour only through behaviours, and any remaining branch on a relation key or family value SHALL be named as debt. `presentation_role` stays renderer metadata for how a viewer draws an edge, and behaviours decide what code does with it. A pack or extension that names an undeclared behaviour, or an extension that sets `behaviours`, SHALL fail validation with a finding that names the relation and the field. For core relations, the shipped pack SHALL reproduce the behaviour of the hard-coded sets it replaces, except two widenings. A declared pair reads `settles`, so two `resolves` edges into one target declare a pair as two `answers` edges do. Entity hydration skips every `sources` relation, so a `cites` or `evidenced_by` edge is no more a content link than `derived_from`.

#### Scenario: An extension inherits its parent's behaviours
- **WHEN** a valid extension `legal.qualifies` declares parent `refines`, and `refines` carries `lifts`
- **THEN** a `legal.qualifies` unit relation may become a page proposal, with no code change

#### Scenario: An extension cannot declare behaviours
- **WHEN** a proposed extension sets `behaviours: [settles]`
- **THEN** validation refuses the save with a finding that names the extension and its `behaviours` field
- **AND** the current registry stays unchanged

#### Scenario: Shipped behaviour is unchanged for core relations
- **WHEN** behaviour reads replace the hard-coded lift, membership, resolution, prediction-evidence, provenance, supersession, correction, relation-review, plain-link and subject sets
- **THEN** lift proposals, membership answers, prediction and question audits, resolutions, activation counts, relation-review qualification, correction counterparts, currency, role review, census rows and referent ranking for core relations over a fixture vault are identical before and after
- **AND** an extension of `supports` in the fixture now counts toward settling a prediction, as its parent does

#### Scenario: An extension of supersedes replaces in every reader
- **WHEN** a valid extension `legal.overrules` declares parent `supersedes`, and a unit on page A `legal.overrules` page B
- **THEN** role review lists B as replaced, and the census and the sensed model record the supersession, as they do for `supersedes`

#### Scenario: A citation is not a content link
- **WHEN** a compiled page `cites` an entity page
- **THEN** entity hydration does not count that edge as a link to the entity

### Requirement: Frontmatter relation fields are registry data
A core relation entry MAY carry `frontmatter_fields`, a map from a page frontmatter field to `forward` or `reverse`. A `forward` field makes the page the source of an edge of that relation to each listed target. A `reverse` field makes the page the target. The shipped pack SHALL bind `sources` to `derived_from`; `evidence`, `evidences` and `evidence_paths` to `evidenced_by`; `supersedes` (forward) and `superseded_by` (reverse) to `supersedes`; and `related` to `links_to`. A field SHALL be bound to at most one relation, and a bound relation SHALL accept the `frontmatter` origin. Graph indexing, relation facts and activation SHALL read this binding and SHALL hold no copy of it. A namespaced extension SHALL NOT set `frontmatter_fields`.

#### Scenario: One binding, one edge
- **WHEN** page A's frontmatter carries `superseded_by: [[B]]`
- **THEN** the graph and the relation facts each record one `supersedes` edge from B to A
- **AND** activation counts one `supersedes` relation for that field and records no edge direction

#### Scenario: An extension cannot bind a field
- **WHEN** a proposed extension sets `frontmatter_fields`
- **THEN** validation refuses the save with a finding that names the extension and the field
- **AND** the current registry stays unchanged

### Requirement: Precedes and follows order events
The core registry SHALL include `precedes` and `follows` as one inverse pair in family `order`. `precedes` SHALL carry the `earlier_than_target` behaviour and `follows` SHALL carry the `later_than_target` behaviour. The `order_in_time` display behaviour SHALL read edges with either behaviour and `occurred_at` values; no other rule orders events.

#### Scenario: Stated order survives compilation
- **WHEN** context is grouped by dimension `order`, and one timeline event `precedes` another
- **THEN** compiled context presents the first event before the second

#### Scenario: A follows edge orders the same way
- **WHEN** context is grouped by dimension `order`, and event B `follows` event A
- **THEN** compiled context presents A before B

### Requirement: Epistemic dimensions are registry data
The system SHALL keep epistemic dimensions in a vocabulary registry with shipped defaults and vault additions. A dimension entry SHALL carry a key, labels per language, a description, its members and its display behaviours. Members SHALL be relation families, unit kinds and governed metadata keys, and one member MAY belong to several dimensions. A unit SHALL belong to a dimension when its kind is a member, when it carries a member key, or when it is an endpoint of an edge whose family is a member. Retrieval SHALL filter by any dimension, unit search results and context packs SHALL group by any dimension, and reports SHALL count by any dimension. A display behaviour SHALL apply only within its own dimension's group, and a unit that belongs to several requested dimensions SHALL appear in full in the first requested dimension and as a ref in the others. Display behaviours SHALL come from a closed set that the registry schema declares: `lead_with_current`, `show_origin`, `flag_open` and `order_in_time`. A display behaviour SHALL change only the order and annotation of compiled context. It SHALL NOT hide a unit, change a unit's standing or change what a word means. Code SHALL NOT hold a dimension list or branch on a dimension key. A retrieval request SHALL ask for dimension groups through its filter alone: when the filter names `unit.dimension` at the top level, alone or under a top-level `$and`, `$eq` SHALL return one group and `$in` SHALL return one group for each named dimension, in the order given. `$ne` SHALL ask for no group. The request's limit SHALL count distinct units, and it SHALL cut the hits by rank before the display behaviours order them. Display marks SHALL come only from edges in the caller's view, so a page withheld from the caller SHALL NOT change a mark. When the edge state is unknown, no unit SHALL be marked open, edges SHALL NOT reorder a group, and the result SHALL say that the edge state is unknown. A per-dimension report row SHALL count each mark that the dimension's display behaviours produce, and SHALL give no count when the edge state is unknown.

#### Scenario: A vault adds a dimension
- **WHEN** a reviewed registry save adds dimension `regulation` with kinds `constraint` and `requirement` as members
- **THEN** retrieval can filter by `regulation`, and a per-dimension report shows a `regulation` row, with no code change

#### Scenario: An added dimension borrows a display behaviour
- **WHEN** dimension `regulation` names `show_origin`
- **THEN** compiled context shows where each `regulation` member came from, with no code change

#### Scenario: Leading with the current view hides nothing
- **WHEN** dimension `currency` names `lead_with_current`, and one decision supersedes another
- **THEN** compiled context places the current decision first
- **AND** the earlier decision stays in the context, marked as replaced, or as a ref when the budget is short

#### Scenario: An open question stays open until a visible answer settles it
- **WHEN** dimension `uncertainty` names `flag_open`, and an open question has no verdict
- **THEN** compiled context marks the question as open
- **AND** when another page that the caller may see links to the question with `answers`, the question is no longer marked as open

#### Scenario: A unit in two requested dimensions appears in full once
- **WHEN** a request filters by `unit.dimension` with `$in` `provenance` and `attribution`, and one unit belongs to both
- **THEN** the `provenance` group carries the unit in full
- **AND** the `attribution` group carries the unit as a ref that names the `provenance` group

#### Scenario: An undeclared display behaviour is refused
- **WHEN** a registry save gives a dimension the display behaviour `hide_refuted`
- **THEN** validation refuses the save with a finding that names the dimension and the value
