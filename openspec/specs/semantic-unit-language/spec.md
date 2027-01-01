# semantic-unit-language Specification

## Purpose
Define how rich semantic blocks are parsed: they follow heading hierarchy, empty units are diagnosed and excluded, and unit spans never overlap. It also governs `prediction` as a core kind and the `verdict` and `check_by` unit-metadata keys, with hierarchy changes rebuilding only derived state.

## Requirements

### Requirement: Rich Semantic Blocks Follow Heading Hierarchy

A recognized rich heading at numeric ATX level `N` SHALL own content until the
next non-fenced ATX heading whose numeric level is `<= N`. Headings with numeric
level `> N` SHALL remain inside
the parent body, even when their label is a recognized rich kind. A recognized
rich heading nested beneath an unknown structural heading MAY start a unit when
no recognized ancestor is open. Authors SHALL use sibling heading levels for
sibling rich units.

#### Scenario: Nested subsections remain in the rich body
- **WHEN** `## Finding` contains `### Mechanism` and `### Consequence` subsections before the next level-two heading
- **THEN** one finding unit spans both subsections and the nested headings neither truncate it nor become sibling units

#### Scenario: Sibling heading ends the block
- **WHEN** `## Decision` is followed by `## Risk`
- **THEN** the decision ends before the risk and the parser emits two independently validated rich units

#### Scenario: Unknown structural parent can contain a rich child
- **WHEN** an unknown level-two container contains a recognized level-three rich heading
- **THEN** the recognized child starts a rich unit because no recognized ancestor owns its span

#### Scenario: Fenced headings remain content
- **WHEN** a rich block body contains an ATX-looking line inside a fenced code block
- **THEN** that line does not end the rich block or start a nested semantic unit

### Requirement: Empty Rich Units Are Diagnosed And Excluded

After leading metadata, relation rows, descendant heading markers, and whitespace
are removed, a recognized rich block with no substantive body SHALL emit stable
diagnostic `empty_rich_unit` at the heading span and SHALL NOT produce a normalized
or indexable semantic unit. Metadata, relations, or descendant headings alone
SHALL NOT make a block non-empty.

#### Scenario: Metadata-only rich heading is empty
- **WHEN** a recognized rich heading contains only `id`, `category`, `tags`, `context`, or `relations` metadata before its boundary
- **THEN** parsing emits `empty_rich_unit` and no index, graph, pack, count, or recall unit for that block

#### Scenario: Nested outline without prose is empty
- **WHEN** a recognized rich heading contains descendant heading labels but no substantive body text
- **THEN** descendant labels do not fabricate content and the parent is excluded with `empty_rich_unit`

#### Scenario: Posthoc parsing preserves the source
- **WHEN** watcher or reconcile parses a directly authored empty rich block
- **THEN** the Markdown remains byte-for-byte unchanged while the invalid unit is excluded and the finding is surfaced

### Requirement: Normalized Semantic Unit Spans Do Not Overlap

One source span SHALL contribute to at most one normalized semantic unit. While a
recognized rich block is open, deeper recognized headings and compact-shaped
bullets SHALL remain part of that rich body rather than producing nested units.
Compact observations intended as independent units SHALL be authored outside rich
spans, canonically under `## Observations`.

#### Scenario: Compact-shaped bullet inside rich body is not duplicated
- **WHEN** a non-empty rich block contains a `- [category] content` bullet
- **THEN** the bullet remains rich body content and does not create a second compact index row, graph node, count, fingerprint, or recall hit

#### Scenario: Compact observation under Observations remains independent
- **WHEN** a valid compact bullet is under `## Observations` outside any recognized rich block
- **THEN** it produces one compact semantic unit with governed kind `observation`

#### Scenario: Reparse has non-overlapping stable spans
- **WHEN** the same nested Markdown is parsed repeatedly
- **THEN** unit spans are non-overlapping and normalized units, diagnostics, identities, and fingerprints are byte-stable

### Requirement: Hierarchy Migration Rebuilds Only Derived State

The hierarchy change SHALL increment the semantic parser/index schema version.
Rebuild and reconcile SHALL replace affected derived lexical, vector, graph, pack,
and count state from Markdown without rewriting source pages. Anonymous unit
references and expected fingerprints MAY become stale; stable authored anchors
SHALL retain their parent-qualified identity while still requiring the current
fingerprint for mutation.

#### Scenario: Upgrade rebuilds rich derived records
- **WHEN** a vault indexed under the earlier heading-boundary behavior opens under the new parser version
- **THEN** derived semantic-unit state is rebuilt from Markdown and stale empty or overlapping rows disappear without a source-file write

#### Scenario: Stale anonymous reference fails safely
- **WHEN** hierarchy migration changes an anonymous rich unit span or body and a caller submits its former reference or fingerprint
- **THEN** mutation fails as stale and does not select or edit a different unit

### Requirement: Prediction Is A Governed Core Semantic Kind
The semantic-unit language SHALL recognize `prediction` as a portable, product-owned core rich kind in the shipped vocabulary pack, with the heading alias `Predictions`. It SHALL resolve through the same core kind ring as every other built-in kind, so registry resolution, kind filters, schema profiling, and governed writers accept it without any per-vault registry entry. A vault-owned registry entry that shadows the built-in `prediction` kind SHALL report the existing canonical-collision finding rather than silently overriding product vocabulary.

#### Scenario: A prediction heading parses as a governed rich unit
- **WHEN** a compiled page contains `## Prediction` followed by a substantive body
- **THEN** the parsed document contains one rich semantic unit whose kind is `prediction`

#### Scenario: The plural heading resolves to the singular kind
- **WHEN** a compiled page contains `## Predictions` followed by a substantive body
- **THEN** the parsed unit's kind is `prediction`

#### Scenario: Prediction needs no registry entry
- **WHEN** the core semantic-language registry resolves the kind label `prediction` against a vault with no semantic-language registry file
- **THEN** resolution succeeds with core status and a definition rather than an unregistered status

#### Scenario: A registry extension may not shadow the built-in kind
- **WHEN** a semantic-language registry proposal declares a `prediction` kind
- **THEN** validation reports a `canonical_collision` error finding naming that key

### Requirement: Verdict Is A Governed Categorical Unit-Metadata Key
The semantic-unit language SHALL recognize `verdict` as a governed rich unit-metadata key whose value is exactly one key or label of the verdict registry (shipped entries `abandoned`, `confirmed`, `inconclusive`, `qualified` and `refuted`), matched after Unicode NFKC normalization and casefolding. Any other value, including any numeric value, SHALL produce a deterministic source-addressed error whose remediation names the registered verdicts and states that a degree of belief belongs in a belief unit. The normalized value SHALL be projected onto the parsed unit and included in its serialized form. A verdict SHALL NOT change a unit's lifecycle, standing, or rank.

#### Scenario: A valid verdict is normalized and projected
- **WHEN** a rich unit carries the metadata row `- verdict: Refuted`
- **THEN** the parsed unit's verdict is `refuted` and the document reports no error

#### Scenario: An unknown verdict value is rejected
- **WHEN** a rich unit carries the metadata row `- verdict: probably-wrong`
- **THEN** the document reports an `invalid_rich_verdict` error bound to that source line

#### Scenario: A numeric verdict is refused with the no-confidence reason
- **WHEN** a rich unit carries the metadata row `- verdict: 0.7`
- **THEN** the document reports an `invalid_rich_verdict` error whose remediation states that a confidence is not a verdict and points to a belief unit

#### Scenario: A refuted unit keeps active standing
- **WHEN** a rich unit on an active page carries `- verdict: refuted`
- **THEN** the unit remains an ordinary active unit and its parent page status is unchanged

### Requirement: Check By Is A Governed Date Unit-Metadata Key
The semantic-unit language SHALL recognize `check_by` as a governed rich unit-metadata key whose value is a strict ISO calendar date spelled `YYYY-MM-DD`. A value that is not an exact ISO calendar date, including a timestamp or an abbreviated date, SHALL produce a deterministic source-addressed error. The validated value SHALL be projected onto the parsed unit and included in its serialized form.

#### Scenario: A valid check-by date is projected
- **WHEN** a rich unit carries the metadata row `- check_by: 2026-11-01`
- **THEN** the parsed unit's check-by value is `2026-11-01` and the document reports no error

#### Scenario: A non-canonical date is rejected
- **WHEN** a rich unit carries the metadata row `- check_by: 2026-1-1`
- **THEN** the document reports an `invalid_rich_check_by` error bound to that source line

#### Scenario: A timestamp is rejected
- **WHEN** a rich unit carries the metadata row `- check_by: 2026-11-01T09:00:00Z`
- **THEN** the document reports an `invalid_rich_check_by` error

### Requirement: Governed Unit Metadata Is Rich-Form Only And Reserved
Governed unit-metadata keys SHALL be available only in the rich authoring form, because compact observations carry no metadata rows. `verdict`, `check_by`, `credence`, `credence_holder`, `credence_basis`, `asserted_by`, `modality`, `occurred_at`, `quantity_value`, `quantity_unit`, `quantity_error` and `inference_mode` SHALL be treated as reserved metadata rows, so a rich unit whose only content is governed metadata SHALL still be reported as an empty rich unit.

Invalid or misplaced governed rows SHALL produce errors that name the expected form and the repair. A metadata-only rich unit SHALL produce an `empty_rich_unit` error and SHALL be excluded from parsed units, stored structural views and search results. The parser version SHALL invalidate stored interpretations that retained these empty units before this rule.

#### Scenario: A metadata-only prediction is still empty
- **WHEN** a page contains `## Prediction` followed only by `- verdict: refuted` and `- check_by: 2026-11-01`
- **THEN** the document reports an `empty_rich_unit` error for that heading

#### Scenario: Compact observations carry no governed metadata
- **WHEN** a compact observation line is parsed
- **THEN** the resulting unit has no verdict and no check-by value

#### Scenario: A reserved row is invalid
- **WHEN** a claim carries `- modality: video`
- **THEN** validation and commit report an error that names `modality`, its registered values and the repair
- **AND** the invalid row projects no modality value

#### Scenario: A metadata-only unit is excluded
- **WHEN** a claim body contains only `### Detail` and `- modality: should`
- **THEN** parsing reports an `empty_rich_unit` error and emits no claim unit
- **AND** stored structural views and search results emit no claim unit for that heading
- **AND** the parser invalidates an older stored interpretation that retained that heading as a unit

### Requirement: Compact Observation Grammar
Outside fences, the parser SHALL accept `- [category] content #tags (context) ^anchor` anywhere and keep each raw label and the source span. Writers SHALL place new compact observations under `## Observations`. The bracket SHALL hold one to eight comma-separated categories in author order, primary first. The parser SHALL reject a repeated canonical key, empty element or ninth element and name the offending element. Writers SHALL separate labels with `, `.

#### Scenario: Each label follows the same grammar
- **WHEN** the parser reads one or several labels
- **THEN** it trims each label and accepts 1–64 Unicode code points beginning with a letter
- **AND** it permits only Unicode letters and digits, spaces, `_` and `-`
- **AND** it applies Unicode NFKC and casefold, then collapses runs of spaces, `_` and `-` to one `_` before resolving registry aliases

#### Scenario: Suffixes are optional and have a fixed order
- **WHEN** the parser reads a compact observation from the end
- **THEN** it removes a terminal Obsidian `^anchor` of 1–64 ASCII letters, digits or hyphens with alphanumeric ends
- **AND** it then removes one balanced, unescaped parenthesized context preceded by whitespace
- **AND** it then removes a contiguous run of trailing `#slug` tags
- **AND** a slug starts with a letter or digit and holds 1–64 Unicode letters, digits or `_`, `-`, `/`
- **AND** no path segment is empty and no slug ends with `/`
- **AND** escaped parentheses, embedded hashes and tag-like text elsewhere remain content

#### Scenario: Compact observation is parsed
- **WHEN** a Markdown page contains `- [config] Session lifetime is 30 days #auth (security review)` outside a fence
- **THEN** the parser returns one compact semantic unit with raw category `config`, canonical category `config`, content, tag `auth`, context `security review`, and the original line/span

#### Scenario: Tasks and fenced examples are not observations
- **WHEN** Markdown contains `[ ]`, `[x]`, `[X]`, or `[-]` task bullets and an observation-shaped bullet inside a fenced code block
- **THEN** none of those bullets is parsed as a semantic unit

#### Scenario: Existing bracketed workflow rows are not observations
- **WHEN** Markdown contains an Exomem `[take: ]` row or another reserved bracketed workflow label containing punctuation outside the category grammar
- **THEN** the row remains ordinary Markdown and does not produce an observation diagnostic

#### Scenario: Unicode category canonicalization is deterministic
- **WHEN** observations use raw categories `Äri Reegel` and `äri-reegel`
- **THEN** both retain their raw labels and normalize to authored canonical category `äri_reegel`

#### Scenario: Suffix punctuation is unambiguous
- **WHEN** an observation ends with content containing escaped parentheses, followed by contiguous trailing tags, a balanced final context, and a terminal anchor
- **THEN** only the trailing tags/context/anchor are structured and the escaped parentheses remain content

#### Scenario: Canonical category collision is a visible union
- **WHEN** two valid raw categories normalize to the same authored canonical category
- **THEN** an exact category filter matches both, results retain both raw forms, and schema profiling reports the collision

#### Scenario: Open category vocabulary is accepted
- **WHEN** valid compact observations use previously unseen categories such as `config`, `rule`, and `term`
- **THEN** each observation is valid and searchable without a registry write
- **AND** no epistemic kind is inferred from those category names

#### Scenario: A compact observation carries two categories
- **WHEN** a page contains `- [requirement, constraint] Every export is encrypted at rest` outside a fence
- **THEN** the parser returns one unit with categories `requirement` then `constraint`, and primary category `requirement`

#### Scenario: A bracket of plain labels becomes a unit
- **WHEN** a page contains `- [Alice, Bob] met at the station`
- **THEN** the parser returns one unit with categories `alice` then `bob`, as it returns a unit for `- [Alice] met`

#### Scenario: A repeated category is refused by name
- **WHEN** an observation is written `- [risk, Risk] Disk may fill`
- **THEN** parsing reports a duplicate-category error that names `risk`, and no unit is emitted for the line

### Requirement: Unified Compact And Rich Semantic Units
The system SHALL normalize compact observations and recognized rich semantic blocks into one semantic-unit result shape. Compact observations SHALL have governed kind `observation`. A rich block SHALL retain its governed heading kind, SHALL default its category to that kind, and MAY override its category through explicit block metadata. The `category` row MAY list several categories separated by commas, under the same rules as the compact bracket.

#### Scenario: Decision category spans both forms
- **WHEN** one page contains `- [decision] Use SQLite` and another contains a `## Decision` block with no category metadata
- **THEN** both normalize with category `decision`
- **AND** only the rich block normalizes with kind `decision`

#### Scenario: Rich kind and domain category stay distinct
- **WHEN** a `## Decision` block carries `- category: config`
- **THEN** its kind is `decision` and its category is `config`
- **AND** neither field silently replaces the other

#### Scenario: Rich unit is normalized exactly once
- **WHEN** a recognized rich semantic block is parsed for context, indexing, and graph construction
- **THEN** one normalized rich-unit identity feeds every consumer and preserves the existing semantic-block graph node key
- **AND** no duplicate parse, index row, graph node, or result is emitted

#### Scenario: Legacy semantic-block context remains compatible
- **WHEN** an existing caller requests the bounded `semantic_blocks` context field
- **THEN** it receives a compatibility projection derived from `semantic_units` with existing fields preserved where representable
- **AND** the projection is not stored or ranked as a second semantic object

#### Scenario: A rich block lists two categories
- **WHEN** a `## Decision` block carries `- category: constraint, requirement`
- **THEN** its kind is `decision`, its categories are `constraint` then `requirement`, and its primary category is `constraint`

### Requirement: Semantic Unit Identity And Anchors
A unit reference SHALL combine its parent identity with an anchor or an anonymous fingerprint. Only a stable `exomem_id` makes a rich `id` or compact Obsidian anchor durable. Anonymous signatures SHALL use form, the authored primary key, the trimmed NFKC-normalized raw primary label, kind, content, tags, context, metadata and relations. Multiple categories SHALL add all authored canonical keys in order. Identical signatures SHALL use source order.

A unit read and a graph context that also name the page SHALL accept the short id that the page's unit list gives, when its lasting half names one unit of that page, and SHALL answer as they do for that unit's reference. A short id SHALL name nothing for a caller that the unit list is withheld from. A graph context with a short id and no page SHALL be refused with a message that asks for the page. A graph context SHALL resolve the path-fallback unit reference of a page without `exomem_id`.

#### Scenario: A short unit id opens the unit of its page
- **WHEN** a caller reads a page with the short id of one of its units
- **THEN** the answer is the one that the unit's full reference gives

#### Scenario: A short unit id of another page is missing
- **WHEN** the short id names no unit of the given page
- **THEN** the unit status is `missing` and no other unit is shown

#### Scenario: An implicit rich category has no raw label
- **WHEN** a rich unit omits `category`
- **THEN** its primary category key also supplies the raw label for its signature

#### Scenario: An explicit label retains its spelling
- **WHEN** a primary label is explicit
- **THEN** the signature includes both its authored canonical key and its trimmed, NFKC-normalized raw text

#### Scenario: Anchored compact unit survives a move
- **WHEN** a compact observation with `^session-ttl` belongs to a page with an `exomem_id` and that page moves
- **THEN** its durable unit reference remains the parent `exomem://memory/<uuid>` plus `session-ttl`

#### Scenario: Anonymous unit edit invalidates stale reference
- **WHEN** an anonymous compact observation's category or semantic content changes
- **THEN** its prior derived reference/fingerprint no longer authorizes mutation
- **AND** a stale mutation fails without editing another unit

#### Scenario: Duplicate anonymous units remain distinct
- **WHEN** a page contains two identical anonymous observations
- **THEN** the parser emits two distinct occurrence-qualified references and spans
- **AND** inserting or removing an earlier identical occurrence may invalidate later duplicate references

#### Scenario: Legacy path identity does not promise move stability
- **WHEN** a parent without `exomem_id` moves
- **THEN** its path-fallback unit references change and audit recommends durable identity backfill

#### Scenario: Duplicate authored anchor is rejected
- **WHEN** any compact/rich units in one page reuse the same authored anchor
- **THEN** parsing returns a duplicate-anchor error and no ambiguous durable unit reference

#### Scenario: Registry change preserves authored identity
- **WHEN** a category alias is added or changed without changing Markdown
- **THEN** existing unit references/fingerprints remain stable while resolved-category retrieval may change

#### Scenario: Single-category units keep their references
- **WHEN** a vault whose units each parse with one valid category is read again by a parser that accepts several
- **THEN** every unit keeps its reference and fingerprint

#### Scenario: Adding a category is a semantic edit
- **WHEN** an anonymous `- [requirement] X` becomes `- [requirement, constraint] X`
- **THEN** its reference changes and a mutation that holds the old reference fails without editing the unit
- **AND** an anchored unit making the same change keeps its durable reference

### Requirement: Open Category Governance
The primary SHALL expose `category_raw`, authored `category_key` and resolved `category`. Each category SHALL resolve to its key unless aliased. Profiling SHALL count a unit once per category. `schema_memory(subject="categories")` SHALL report frequency, scope, examples, collisions and alias candidates without writing. Only a reviewed save SHALL activate aliases, deprecation, replacements, scopes or restrictions. These SHALL preserve authored keys and identity.

#### Scenario: A unit bears distinct keys that now share a meaning
- **WHEN** two labels on one unit resolve to one category
- **THEN** usage counts one unit for that category and the authored profile retains both labels

#### Scenario: Category inference is proposal-only
- **WHEN** category inference observes several spellings or frequent categories
- **THEN** it returns a structured proposal and examples without changing Markdown or the registry

#### Scenario: Reviewed alias preserves authored identity
- **WHEN** a saved registry aliases raw category `configuration` to canonical `config`
- **THEN** retrieval can match resolved category `config` while results still report raw `configuration` and authored key `configuration`

#### Scenario: Conflicting category aliases fail validation
- **WHEN** equal-scope registry entries map one authored canonical category to incompatible targets
- **THEN** validation returns a named conflict and does not choose a target silently

#### Scenario: Unknown category remains valid without restrictive contract
- **WHEN** a unit has an unregistered category and no resolved contract forbids unknown categories
- **THEN** parsing and indexing succeed without a validation error

### Requirement: Registry-Driven Rich Kinds
The system SHALL retain portable built-in semantic-block kinds and SHALL allow reviewed semantic-language registry extensions to add recognized rich kinds without a code release. Unknown headings SHALL remain ordinary Markdown until registered.

#### Scenario: Registered custom heading becomes a rich unit
- **WHEN** a reviewed registry extension adds kind `protocol` and a page contains `## Protocol`
- **THEN** the heading section is parsed and indexed as a rich semantic unit of kind `protocol`

#### Scenario: Unknown heading remains inert Markdown
- **WHEN** no built-in or extension kind matches a heading
- **THEN** the heading remains ordinary Markdown and does not cause a validation error

### Requirement: Deterministic Parsing And Diagnostics
Semantic-unit parsing SHALL be deterministic, SHALL invoke no model, and SHALL return structured errors/warnings with stable code, path, line/span, raw fragment, and remediation. Malformed observation-like content SHALL remain user Markdown and MUST NOT be partially indexed as a valid unit.

#### Scenario: Malformed observation is reported without partial unit
- **WHEN** an observation-shaped bullet has a valid category bracket but empty content or an overlong/invalid category label
- **THEN** parsing returns a span-addressed diagnostic and no semantic unit for that bullet

#### Scenario: Repeated parse is byte-stable
- **WHEN** identical Markdown and registries are parsed twice
- **THEN** the normalized units and diagnostics are byte-identical

### Requirement: A Kind Trait Marks The Rich Kind That Holds A Date

The closed kind trait `dated_default` SHALL mark the kind that a writer uses to keep `as_of` or
`until` when a caller names no kind. A compact observation SHALL stay metadata-free. Only the shipped
pack SHALL give the trait, to one rich kind that carries no assertion trait, and the registry SHALL ignore
it on a vault kind and report a warning finding.

#### Scenario: The shipped pack marks one kind as the dated default
- **WHEN** the shipped kinds pack is read
- **THEN** exactly one kind carries `dated_default`, that kind is `record`, and it carries no `assertion` trait

#### Scenario: A vault kind cannot carry the trait
- **WHEN** a vault registry gives `dated_default` to its own kind
- **THEN** the registry loads, the kind does not carry the trait, and the findings list a `trait_ignored` warning for it

#### Scenario: A compact observation carries no date
- **WHEN** a compact observation line is parsed
- **THEN** the resulting unit has no `as_of` and no `until`

### Requirement: A Unique Material Title May Qualify Its Parent Units
For a resolved subject request, the served material lane SHALL test residual task terms against admitted titles within that request's existing scope. It SHALL use indexed title postings and original token-unit contact thresholds before counting two matches. Exactly one complete match MAY qualify the parent's existing selected semantic units through the normal wildcard query, category exclusions, reader admission and hydration. The title witness SHALL remain separate from unit facts.

#### Scenario: A title identifies material with no body contact
- **WHEN** a resolved project's residual task matches exactly one admitted material title and its units do not repeat that title
- **THEN** the lane may append those selected units in source order without duplicate body hits or a category exemption
- **AND** another project's title does not compete across request scopes

### Requirement: Incomplete Title Contact Adds No Parent Units
Subject-only, ambiguous or incomplete title contact SHALL add no parent units. Incomplete or interrupted title contact SHALL remain visible through existing lane diagnostics while body results remain usable.

#### Scenario: A withheld early title cannot hide an admitted competitor
- **WHEN** a title lookup encounters a withheld title before two admitted contacts
- **THEN** both admitted contacts count before the limit and no unique parent is claimed

#### Scenario: An unavailable title projection preserves ordinary material
- **WHEN** title lookup is incomplete or reaches its deadline and body matches exist
- **THEN** the lane keeps those body results and reports the unavailable or interrupted title lookup

### Requirement: The Material Title Projection Derives Transactionally
The title projection SHALL use common transactional derivation, replay and deletion and SHALL participate in existing content-custody and offline verification. Recall SHALL consume published readiness without scanning or rebuilding the corpus. Arbitrary SQL corruption after valid publication is outside this transactional write guarantee.

#### Scenario: Title rows follow their page's transactional derivation
- **WHEN** a page's derived rows are written, replayed or deleted
- **THEN** its title projection rows change in the same derivation transaction
- **AND** content-custody and offline verification cover those rows
- **AND** recall reads the projection's published readiness without scanning or rebuilding the corpus

### Requirement: Kinds and verdicts have one registry source
The built-in unit kinds and verdicts SHALL be entries of the shipped vocabulary pack, and vaults MAY add entries through a reviewed registry save. A kind entry SHALL carry a `traits` list whose values come from the closed kind-trait set that the registry schema declares and code implements. Verdict entries SHALL carry labels and descriptions and no behaviours, because a verdict is state. The shipped pack SHALL hold every built-in kind, including `belief`, and every built-in verdict, and code SHALL read kind behaviour through their traits; any remaining branch on a kind key SHALL be named as debt.

#### Scenario: A vault-added kind gains a trait
- **WHEN** a reviewed registry save adds kind `protocol` with trait `procedure`, and a page contains `## Protocol`
- **THEN** role review reads that unit as a procedure, with no code change

#### Scenario: A vault-added verdict changes no standing
- **WHEN** a vault adds verdict `retracted`, and a unit on an active page carries `- verdict: retracted`
- **THEN** the unit parses without error, its verdict is `retracted`, and it keeps active standing

#### Scenario: Shipped kind behaviour is unchanged
- **WHEN** trait reads replace the hard-coded assertion set and the kind tests in the claims reader and role review
- **THEN** activation counts, page claims and role-review results over a fixture vault are identical before and after

### Requirement: A belief is a unit owned by its holder
The language SHALL recognize the kind `belief`. A belief unit is a unit whose kind has the `credence` kind trait, which ships on `belief`, so a vault kind with that trait is a belief unit too. A belief unit SHALL state the belief in prose, SHALL carry a governed `credence_holder` and a governed `credence`, MAY carry a governed `credence_basis`, and SHALL point at the claim it assesses through the core relation `assesses`. `credence_holder` SHALL be a plain name or a link to an entity page. The `credence` value SHALL be a key or label of the belief-level registry (shipped entries speculative, plausible, likely and near-certain) or a probability from 0 to 1. A probability SHALL be valid only when the unit also carries a `credence_basis`. A belief unit without `credence_holder`, or with a probability and no `credence_basis`, SHALL produce a deterministic source-addressed error that names the missing key. A `credence`, `credence_holder` or `credence_basis` row on a unit whose kind lacks the `credence` trait SHALL produce an error that shows the belief-unit form. Exomem SHALL keep the stated value as written, SHALL accept any basis text, SHALL NOT override a holder's belief, and SHALL keep the beliefs of several holders about one claim side by side. Exomem SHALL NOT write a belief unit on a holder's behalf. A belief unit that carries none of `credence`, `credence_holder` and `credence_basis`, or that carries its rows but no `assesses` relation, SHALL produce an error that names the missing key or the relation to add.

Missing belief rows and a missing assessed-claim relation SHALL produce errors with the repairs above. The parser SHALL NOT downgrade other errors because a belief omits its rows.

#### Scenario: A sourced forecast is accepted
- **WHEN** a belief unit says "The release will probably ship by Friday" and carries `- credence_holder: Platform team`, `- credence: 0.7` and `- credence_basis: last six release cycles`, and `assesses` a prediction
- **THEN** the unit parses without error, and its credence is 0.7 held by the platform team

#### Scenario: An unsourced number is refused
- **WHEN** a belief unit states a belief in prose and carries `- credence_holder: Platform team` and `- credence: 0.85` and no basis
- **THEN** the document reports an error that names `credence_basis`

#### Scenario: A level needs no basis
- **WHEN** a belief unit states a belief in prose and carries `- credence_holder: Finance lead`, `- credence: Likely` and an `assesses` relation to its claim
- **THEN** the unit parses without error, its level resolves to `likely`, and the stored text stays `Likely`

#### Scenario: A number on a claim points to the belief form
- **WHEN** a claim unit carries `- credence: 0.8`
- **THEN** the document reports an error that shows the belief-unit form with its holder and basis

#### Scenario: Two holders keep their own beliefs
- **WHEN** the platform team's belief unit says `likely` and the finance lead's says `speculative`, about the same claim
- **THEN** context presents both beliefs with their holders, and neither replaces the other

#### Scenario: An incomplete belief is refused
- **WHEN** a substantive belief unit omits its holder, credence and assessed-claim relation
- **THEN** validation reports errors that name the missing belief rows and the assessed-claim relation
- **AND** an invalid ordinary row under that heading remains an error

### Requirement: Asserter and modality keep views and norms distinct
A unit SHALL accept a governed `asserted_by` that is a plain name or a link to an entity page, and a governed `modality` whose value is a key or label of the modality registry (shipped entries is, should, must and may). Context SHALL present a unit with `asserted_by` as that party's claim. Retrieval and context SHALL NOT merge units about one subject whose modalities differ.

#### Scenario: A vendor's figure stays the vendor's
- **WHEN** a claim unit says the service has 99.99% uptime and carries `- asserted_by: Acme Hosting`
- **THEN** context presents the figure as Acme Hosting's claim

#### Scenario: A norm stays a norm
- **WHEN** one unit says deploys should need two approvals (modality should), and another says deploys need one approval (modality is)
- **THEN** context presents both with their modalities, and neither replaces the other

### Requirement: Event times, quantities and inference modes are governed keys
The language SHALL recognize these governed unit-metadata keys:
- `occurred_at` on a unit whose kind has the `dated_event` trait, which ships on `timeline_event`: an ISO date or date and time.
- `quantity_value`, `quantity_unit` and `quantity_error`: one measured quantity. `quantity_value` and `quantity_error` SHALL be numbers, and `quantity_unit` SHALL be present whenever `quantity_value` is.
- `inference_mode`: a key or label of the inference-mode registry (shipped entries deduction, induction, abduction, analogy, statistical inference and testimony), on a unit whose kind has the `assertion` trait.
An invalid value SHALL produce a deterministic source-addressed error that names the key and the expected form.

#### Scenario: A quantity without a unit is refused
- **WHEN** a finding carries `- quantity_value: 42` and no `quantity_unit`
- **THEN** the document reports an error that names `quantity_unit`

#### Scenario: An inductive finding records its mode
- **WHEN** a finding carries `- inference_mode: induction`
- **THEN** the parsed unit's inference mode is `induction`

### Requirement: Registry labels are aliases in any language
Every entry of the kind, verdict, modality, belief-level, inference-mode and dimension registries SHALL carry `labels` keyed by language. Parsing SHALL accept a label as an alias of its entry's key. The registry check SHALL refuse a label that collides with another entry's key or label in the same registry. It SHALL also refuse a belief-level label shaped like a probability, a number from 0 to 1 or a percentage, because `credence` takes both and the label would hide the probability's basis rule.

#### Scenario: A Finnish heading is the same kind
- **WHEN** the kind `claim` carries the label `Väite` for Finnish, and a page contains `## Väite`
- **THEN** the unit parses as kind `claim`

#### Scenario: A kind-label save says which headings it changes
- **WHEN** a categories validation or save adds or removes a kind label
- **THEN** its result leads with one sentence for each such label, which gives up to how many stored headings, on up to how many pages, start or stop being units of that kind
- **AND** the sentence says that each count is an upper bound, because a heading nested in another unit, or on a page outside the kind's scope, is no unit of its own
- **AND** the sentence says that the count is unknown, never zero, when the lexical store is not current
- **AND** the diff reports a removed labels-only entry as removed labels of that kind, never as a removed kind

### Requirement: A Unit's Categories Are An Ordered Set
Every semantic unit SHALL carry `categories`: its categories in authored order, primary first, each with its raw, canonical and resolved form. The scalar `category_raw`, `category_key` and `category` fields SHALL keep the primary and SHALL keep their wire types. A unit result SHALL add `categories`, as resolved keys, only when the unit has two or more. A reader that asks whether a unit has a category SHALL test every category; a reader that needs one label MAY read the primary.

#### Scenario: A second category is found
- **WHEN** a unit carries categories `requirement` and `constraint`
- **THEN** a search for constraint units returns it, with `category` `requirement` and `categories` `["requirement", "constraint"]`

#### Scenario: A single-category result is unchanged
- **WHEN** a unit carries one category
- **THEN** its result has no `categories` field and its other fields are as before

### Requirement: Category Reads Are Partial Until Rederived
While the parser pass has not read a page under the parser that accepts several categories, a reader that needs every category SHALL treat that page's units as unproven: the page MAY be a page hit, its units SHALL NOT qualify it for a unit filter, and the result SHALL carry the parser-pass warning. No such read SHALL report an exact miss.

#### Scenario: A pending pass is partial, not empty
- **WHEN** a constraint-category query runs before the rederive pass has reached a page
- **THEN** the result carries the parser-pass warning and does not claim that the page holds no constraint unit

### Requirement: Classification Uses Traits From The Kind And All Categories
Retrieval, routing and review SHALL classify a unit using the union of traits on its kind and all its categories. The parser and writer SHALL use the kind alone to determine permitted metadata and required evidence. Any remaining reader that branches on a category key SHALL be named as debt.

#### Scenario: A second category confers a position
- **WHEN** a unit carries categories `fact` and `preference`, and only `preference` carries the `position` trait
- **THEN** the unit is served as the person's own position

#### Scenario: A vault category can supply a routing trait
- **WHEN** a vault adds category `house_rule` with the `standing` trait, and a unit carries `[decision, house_rule]`
- **THEN** the standing reader considers the unit under the same rules as any other standing unit

#### Scenario: A category cannot grant belief semantics
- **WHEN** a claim has a category with the `credence` trait
- **THEN** the claim remains a claim and its author cannot add belief metadata to it

### Requirement: Category Definitions Are Served On Demand
A category entry MAY set `teach`, at most 160 characters, and `skill`, the name of a skill that applies to units of the category. `schema.inspect` with subject `categories` SHALL return each entry's `description`, `teach` and `skill`. A read SHALL serve a `skill` only when it names a skill the caller can see, and SHALL otherwise mark it unresolved without the name. Bootstrap SHALL NOT carry category definitions. The shipped pack SHALL include category `goal` with a `teach` line and no trait.

#### Scenario: An agent reads what a category means
- **WHEN** an agent inspects the `categories` schema
- **THEN** it receives `goal` with its description and `teach` line, beside every vault category's definition and skill

#### Scenario: An unknown skill is not served as if it exists
- **WHEN** a vault category names skill `budget-review`, and no skill of that name is visible to the caller
- **THEN** the definition marks the skill unresolved and does not name it

#### Scenario: Bootstrap does not grow
- **WHEN** bootstrap is rendered for a vault with many categories
- **THEN** it carries no category definitions

### Requirement: Shipped Goal Units Reach Profile Curation
The shipped `preferences` role SHALL include `goal` for working-set selection and profile curation. Goals and preferences SHALL share the role's budget and retain their category labels.

#### Scenario: A fresh goal prompts review
- **GIVEN** a dated domain profile and a visible active note in its domain, outside the profile pages
- **WHEN** the newer note contains a current `[fact, goal]` unit newer than the profile and within the curation limits
- **THEN** the `profile.curation` item includes the unit reference as evidence and leaves the profile unchanged

### Requirement: Categories Preserve The Separate Epistemic State
Changing only a unit's categories SHALL keep its provenance, evidence, `asserted_by`, `modality`, `as_of`, `until`, `credence`, `credence_holder` and `credence_basis` as they were. A category SHALL NOT derive any of those fields, turn a view into a fact, or add credence to a claim.

#### Scenario: A view stays attributed after it gains a category
- **WHEN** a rich unit holding the owner's view that backups must be encrypted gains category `goal`
- **THEN** its asserter and modality are unchanged, and no belief or credence is added to it

### Requirement: A Statement Carries At Most 32 Categories
A unit SHALL carry at most 32 categories. The parser and the save SHALL use the same fixed limit: a line over it SHALL stay plain Markdown when read, and a save that writes one SHALL be refused with `too_many_categories`, naming the first extra element and the limit. The limit SHALL NOT be a setting.

#### Scenario: A long list of categories saves
- **WHEN** an agent saves a statement with 12 categories
- **THEN** the save commits and the unit carries the 12 categories in order

#### Scenario: A runaway list is refused
- **WHEN** an agent saves a statement with 33 categories
- **THEN** the save is refused with `too_many_categories`, naming element 33 and the limit 32

### Requirement: Raising The Limit Derives Only Pages With A Longer List
A store whose rows were derived under a lower limit SHALL derive again the pages it derives, stored or not owned by the store, whose text holds a category list longer than that limit, found by a text pre-scan, and SHALL NOT derive any other page for this reason. The store SHALL record the limit its rows reflect in the `store_meta` key `vault_store_category_limit`, and SHALL keep serving reads while the pages derive.

#### Scenario: A stored 9-category line becomes a unit
- **WHEN** a store derived under 8 holds a hand-written page with a 9-category line and starts under 32
- **THEN** that page derives again and the line is a unit with all 9 categories, and pages with no longer list do not derive again

#### Scenario: A file the store does not own is derived again
- **WHEN** a store derived under 8 derives a hand-written file outside the managed root with a 9-category line and starts under 32
- **THEN** that file derives again and the line is a unit with all 9 categories

#### Scenario: A full pass resumed from an older build's cursor
- **WHEN** this build resumes a full pass whose cursor an older build under 8 wrote
- **THEN** the pass records the limit 8 when it ends, and the limit batches then derive the pages with a longer list that the older build passed

### Requirement: The Category Limit Enters No Identity
The category limit SHALL NOT enter a page's generation, the registry identity, the catalogue reconcile's generation check or the embedding publication's identity. A page whose bytes do not change SHALL keep its generation and its vectors across a change of the limit.

#### Scenario: Embeddings stay current
- **WHEN** a store starts under 32 after being derived under 8
- **THEN** the registry identity is unchanged and no embedding publication of an unaffected page goes stale

### Requirement: Python And Rust Read The Same Category Limit
The Rust side SHALL read the category limit only from the read engine's unit state, which carries `semantic_units.MAX_CATEGORIES`, and SHALL move to 32 in the same release as Python. A parity case SHALL cover a 9-category line and a 33-category save.

#### Scenario: Both engines agree on a 9-category line
- **WHEN** Python and Rust read the same page with a 9-category line under the limit of 32
- **THEN** both derive one unit with the same 9 categories in the same order
