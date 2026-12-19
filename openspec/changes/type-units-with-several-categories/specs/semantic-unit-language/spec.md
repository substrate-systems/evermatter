## ADDED Requirements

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

## MODIFIED Requirements

### Requirement: Compact Observation Grammar
The system SHALL parse compact Markdown observations of the form `- [category] content #tags (context) ^anchor` outside fenced code blocks and preserve raw category/source span. After trimming, a valid category SHALL begin with a Unicode letter, contain only Unicode letters/digits, spaces, `_`, or `-`, and contain at most 64 Unicode code points. Its authored canonical value SHALL apply Unicode NFKC and casefold, then collapse runs of spaces, `_`, and `-` to one `_`. Registry alias resolution SHALL remain separate from authored canonicalization. The parser SHALL accept observations anywhere for compatibility, while Exomem writers SHALL author new compact observations under a canonical `## Observations` section.

The bracket MAY hold several categories separated by commas, as in `- [requirement, constraint] content`. Each element SHALL follow the category grammar and canonicalization above on its own. The author's order SHALL be kept, and the first element SHALL be the unit's primary category. A bracket SHALL hold at most 8 categories. A repeated canonical key, an empty element, or a ninth element SHALL produce an error that names the element. Canonical rendering SHALL separate elements with `, `.

Suffixes SHALL be parsed from the end in this order: optional terminal Obsidian `^anchor`; one optional balanced, unescaped parenthesized context preceded by whitespace; then a contiguous run of trailing `#slug` tokens. A tag slug SHALL be 1–64 Unicode letters/digits or `_`, `-`, `/`, begin with a letter/digit, and contain neither empty path segments nor trailing `/`. A compact anchor SHALL be 1–64 ASCII letters/digits/hyphens and begin/end alphanumeric. Escaped parentheses, embedded hashes, and non-trailing tag-like text SHALL remain content.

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
The system SHALL identify every semantic unit through its parent memory identity plus either an authored anchor or a fingerprint-bound derived reference. Rich `id` metadata and compact Obsidian block anchors SHALL produce durable anchored unit references only when the parent has a stable `exomem_id`. Anonymous signatures SHALL use authoring form plus normalized authored/raw primary category and explicitly authored kind/content/tags/context/relation metadata, not mutable registry alias targets. A unit with two or more categories SHALL add their canonical keys, in order, to its signature; a unit that parses with one valid category SHALL keep the signature it had before units could carry several. A change to any category of an anonymous unit SHALL change its reference. Anonymous duplicate occurrence SHALL be source order among identical authored signatures. References on legacy path-identified parents SHALL change on move, and semantic edits SHALL change anonymous references.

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
The system SHALL expose `category_raw`, authored canonical `category_key`, and registry-resolved `category` for a unit's primary category, which defaults to the key when no alias applies, and SHALL resolve each further category in the same way. Profiling SHALL count a unit once under each of its categories. It SHALL keep unregistered categories valid by default. `schema_memory(subject="categories")` SHALL provide read-only frequency, scope, example, collision, and alias-candidate profiling. Registry aliases, deprecation/replacement, scopes, and category restrictions SHALL take effect only after an explicit reviewed save and SHALL NOT change `category_key` or unit identity.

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
