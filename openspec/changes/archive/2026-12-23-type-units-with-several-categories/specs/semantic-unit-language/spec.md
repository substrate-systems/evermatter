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
