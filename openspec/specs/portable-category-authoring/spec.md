# portable-category-authoring Specification

## Purpose
Provide a versioned immutable core category vocabulary and an authoring contract that prefers a meaningful epistemic or operational category, with a domain escape for open vocabulary. Semantic writes return bounded advisory category feedback, and reviewed corpus inference proposes registering recurring unregistered categories.

## Requirements

### Requirement: Portable Core Category Vocabulary

The versioned `categories.yaml` pack SHALL define the immutable core category keys and their built-in aliases. The system SHALL expose exactly the keys and alias mappings from that pack, including `goal` and its alias `goals`, without a vault overlay. Key and alias normalization SHALL use the existing NFKC, case-fold and whitespace, hyphen and underscore rules.

#### Scenario: Core vocabulary works without an extension registry

- **WHEN** a semantic unit uses `[constraints]` with no semantic-language registry file
- **THEN** the category resolves to core key `constraint`
- **AND** the unit remains authored and retrievable without creating a registry file

#### Scenario: Unknown spelling is not fuzzily coerced

- **WHEN** a syntactically valid category is absent from the exact core alias table and extension registry
- **THEN** resolution preserves its normalized unknown key with status `unregistered`
- **AND** the system does not infer a semantically similar core label

### Requirement: Legacy Core Collisions Do Not Invalidate The Registry

When an existing extension registry defines a key or alias reserved by the core vocabulary, core resolution SHALL win and the extension entry SHALL remain preserved in extension-only serialization. The registry SHALL emit a non-fatal `core_category_shadowed` warning. A warning MUST NOT cause unrelated category resolution to return `registry_invalid`; only error-severity findings may do so.

#### Scenario: Existing config definition survives an upgrade

- **WHEN** a pre-upgrade registry contains a custom `config` category or `configuration` alias
- **THEN** loading after upgrade resolves those labels through core `config`
- **AND** the original extension entry remains present in the serialized proposal with a non-fatal warning
- **AND** an unrelated extension category still resolves normally

### Requirement: Role-First Category Selection With Domain Escape

The authoring contract SHALL define category as one primary open-vocabulary lens. It SHALL instruct agents to prefer a meaningful epistemic or operational role and put domain in tags, while using a domain category when the role would otherwise be generic and the domain is the durable retrieval lens. Kind SHALL remain the governed form, tags secondary facets, and relations typed edges. Unknown well-formed categories MUST remain valid and MUST NOT receive a default ranking boost or write rejection.

#### Scenario: Meaningful role wins over domain

- **WHEN** an agent authors a code-related operating constraint
- **THEN** guidance uses a unit such as `- [constraint] Keep retry windows bounded #code`
- **AND** it does not alternate the same fact between `[constraint]` and `[code]`

#### Scenario: Domain wins when role would be generic

- **WHEN** a durable observation is primarily useful as design knowledge and has no more specific role
- **THEN** guidance permits a unit such as `- [design] Keep the public adapter stateless #api`
- **AND** `design` is the category, `observation` the compact kind, and `api` a secondary tag

### Requirement: Rich Semantic Teaching Examples

The canonical full guidance SHALL include compact paired examples and a rich example
demonstrating category, governed kind, tags, stable identifier, and typed relations.
The role and domain compact examples and the rich example SHALL use non-software life
domains, and the rich example SHALL retain identical feature coverage (governed kind,
stable identifier, tags, typed relation with a governed-relative wikilink target, and
category defaulting to kind). It SHALL discourage a redundant explicit rich category
when category equals kind, and SHALL encourage several non-duplicative observations and
relations only when the note actually contains them.

#### Scenario: Rich kind and category do not duplicate accidentally

- **WHEN** an agent writes a rich `## Decision` whose intended category is also `decision`
- **THEN** guidance tells it to omit redundant `- category: decision`
- **AND** inference and retrieval still treat the defaulted category as core `decision`

#### Scenario: Primary examples are not software-flavored

- **WHEN** the canonical contract renders its role example, domain example, and rich example
- **THEN** none of them uses a software or infrastructure domain
- **AND** each still parses to valid semantic content demonstrating the same contract features as before

### Requirement: Bounded Advisory Category Feedback

Shared semantic write results SHALL provide at most eight deterministic `category_feedback` entries plus `category_feedback_omitted`. Each entry MUST contain `unit_ref`, `authored`, `normalized`, `canonical`, `status`, and nullable `replacement`; `status` MUST be one of `alias`, `deprecated`, `scope_violation`, or `open`. Feedback MUST NOT rewrite the committed note or change default write acceptance.

#### Scenario: Alias feedback encourages canonical reuse

- **WHEN** a successful write authors built-in alias `constraints`
- **THEN** feedback reports normalized `constraints`, canonical `constraint`, and status `alias`
- **AND** the committed authored text is unchanged

#### Scenario: Unknown category is explicitly open

- **WHEN** a successful default write uses a well-formed unknown category
- **THEN** feedback reports status `open` and preserves its normalized key
- **AND** no replacement is invented

### Requirement: Reviewed Corpus Vocabulary Evolution

Category inference SHALL emit a deterministic `register_category` candidate for an unregistered normalized category used on at least five distinct selected pages. It MUST include exact counts, at most five bounded examples, and a complete extension-registry proposal using description `User-defined semantic category observed across multiple pages.` It MUST NOT infer aliases, scope, or semantic equivalence and MUST NOT save without an explicit reviewed operation. Core categories and defaulted core rich kinds MUST NOT become candidates.

#### Scenario: Recurring unknown category becomes saveable for review

- **WHEN** the same unregistered category occurs on at least five distinct selected pages
- **THEN** inference returns one stable `register_category` candidate whose proposal passes registry validation
- **AND** the active registry remains unchanged until explicitly saved

#### Scenario: Incidental and core categories stay observational

- **WHEN** an unregistered category appears on fewer than five pages or the observed category is core
- **THEN** inference may report frequency
- **AND** it produces no registration candidate for that category

### Requirement: Cross-Domain Teaching Breadth

The canonical contract SHALL carry a bounded `breadth` example set of exactly four
compact lines spanning at least three distinct non-software life domains plus exactly
one software line. Every breadth line MUST parse to exactly one valid semantic unit; at
least two MUST resolve to a core category and at least one MUST resolve `unregistered`,
demonstrating both role-first selection and the open-vocabulary domain escape. The
breadth set SHALL render in the projected contract block and in every bootstrap profile,
and MUST NOT appear in the bounded per-tool write guidance. Teaching breadth MUST remain
advisory: no ranking boost, no write rejection, and no registry mutation.

#### Scenario: Breadth set spans life domains and stays parseable

- **WHEN** the canonical contract renders its breadth examples
- **THEN** the set contains exactly four compact lines covering at least three distinct non-software domains and exactly one software line
- **AND** each line parses to exactly one valid semantic unit

#### Scenario: Breadth proves the open-vocabulary escape

- **WHEN** the breadth examples resolve through the category registry
- **THEN** at least two resolve with status `core`
- **AND** at least one resolves with status `unregistered` without rejection or coercion

#### Scenario: Breadth ships in bootstrap but not per-tool guidance

- **WHEN** bootstrap renders either the full or compact profile and a write tool renders its bounded guidance
- **THEN** both bootstrap profiles include the breadth examples
- **AND** the bounded per-tool guidance does not

### Requirement: The Save Tools List The Categories And When To Use Two
The `category` description of `add_observation` SHALL say that one statement can need several categories, that each clause and condition is checked, that a statement which both states something and sets a limit lists the two categories with the primary first, and that each distinct role takes one category. It SHALL list the shipped core categories, read from the category registry, and SHALL point to `schema.inspect` for the vault's own categories. It SHALL name no vault category.

#### Scenario: The description lists the shipped categories
- **WHEN** an agent lists the tools
- **THEN** the `category` description of `add_observation` names every shipped core category, including `goal`, and says when to list two

#### Scenario: The edit tool points to the save tool's text
- **WHEN** an agent lists the tools
- **THEN** the `category` description of `edit_note` points to that of `add_observation` instead of repeating it

#### Scenario: A vault category stays out of the tool description
- **WHEN** a vault registers its own category `oven_rule`
- **THEN** the tool description does not name `oven_rule` and points to `schema.inspect` for the vault's categories

### Requirement: The Save Tools Tell Close Categories Apart
The `category` description SHALL add, for each shipped core category whose registry entry carries a `contrast` attribute, that one line, such as that a goal has an end. The contrast lines SHALL come from the shipped category pack and SHALL NOT be written in code. A vault's `contrast` SHALL NOT enter the tool description.

#### Scenario: A contrast comes from the pack
- **WHEN** the shipped `goal` entry carries the contrast "has an end; a lasting direction is not a goal"
- **THEN** the `category` description carries that line after `goal`, and changing the pack text changes the description with no code change
