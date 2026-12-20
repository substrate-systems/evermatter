## ADDED Requirements

### Requirement: read_page part about lists the units that concern a page

`read_page(part="about")` SHALL return the subject read with the vault mode in diagnostics. Each entry SHALL give its unit reference, parent, categories and origins with authored lines where available. It SHALL carry `as_of` and `until` with their precision and `occurred_at` as written when present. It SHALL identify evidence at its actual grain. A caller who cannot list unit references SHALL receive the same unavailable result as for `units`.

#### Scenario: A page's units come from every note

- **WHEN** a note about a shed rebuild holds a compact unit that links `[[Quill Harbour Trading]]`, and that Entity page exists
- **THEN** `read_page` of the Entity page with `part` `about` returns that unit, with the note as its parent
- **AND** it also returns any unit on the Entity's own page that concerns the Entity

#### Scenario: An entry's reference is the one that the units part shows

- **WHEN** an entry is returned for a unit
- **THEN** its reference is the form that `read_page` with `part` `units` returns for the same unit

#### Scenario: A source is stated at the grain it exists

- **WHEN** a rich unit cites a saved Source with `derived_from`, and a compact unit without its own citation sits on a page whose `sources` lists a Source
- **THEN** the rich unit's entry states its own citation with `grain: unit`
- **AND** the compact unit's entry states the page's `sources` with `grain: page`

#### Scenario: A compact unit has a stored citation

- **WHEN** the store holds a citation from a compact unit to a Source
- **THEN** the entry identifies that citation at unit grain

#### Scenario: An entry has more evidence than fits

- **WHEN** the number of admitted origins or citations exceeds the relationship page size
- **THEN** the reader bounds each list at that size and marks the affected list incomplete

#### Scenario: A citation is withheld

- **WHEN** a readable unit cites a Source the caller may not see
- **THEN** its entry discloses no withheld reference or count and gives no substitute citation

#### Scenario: A unit's own dates are shown

- **WHEN** a unit carries `as_of` and `until`
- **THEN** its entry shows both
- **AND** the entry of a unit that carries neither shows neither

#### Scenario: The vault's mode is stated

- **WHEN** an agent reads the `about` part in a file-mode vault, and again in a store-mode vault
- **THEN** each response states its vault's mode in its diagnostics

### Requirement: An agent can close an observation by giving its last day

`edit_note` with `action` `edit_observation` SHALL accept `until` without a replacement text or category. The write SHALL preserve every omitted part of the observation that the date edit does not require changing. Preview and commit SHALL apply the same date and drift checks. The `units` and `about` parts of `read_page` SHALL show the stored start and end dates with their precision.

#### Scenario: A date-only preview leaves the unit untouched

- **WHEN** an agent previews an end date on a dated observation
- **THEN** the preview shows the proposed date and the stored unit still has its original dates
- **AND** both preview and commit refuse an end date before the start date

#### Scenario: A change in the world keeps the old observation and its evidence

- **WHEN** an agent sets only the last day on an anchored observation with two categories, a start date and a citation
- **THEN** its reference, text, categories, citation and start date stay intact
- **AND** both reads show the last day with day precision
- **AND** the working set treats the observation as ended from the next day

### Requirement: The observation tools explain category choice from the registry

The category fields of `add_observation` and `edit_note` SHALL show the shipped keys from the category registry and direct agents to the scoped lookup. They SHALL explain when to use a single key and when to give several, primary first. A shared description SHALL reveal no private keys.

#### Scenario: A local category stays within its registry

- **WHEN** a vault adds a category to one project's vocabulary
- **THEN** the scoped lookup shows that category to an authorized caller
- **AND** neither shared tool description includes that addition

### Requirement: A create_note refusal of an Entity field names the operation that creates an Entity

The `create_note` refusal of a field that `connections.create_entity` declares SHALL name `connections.create_entity`. The refusal SHALL name that operation's required fields, read from its own declaration and never from a list kept in the refusal. A field that both operations accept, such as `summary`, SHALL NOT trigger the refusal. `create_note` SHALL gain no Entity path.

#### Scenario: An Entity field on a note write points to the Entity operation

- **WHEN** an agent calls `create_note` with the field `entity_type`
- **THEN** the refusal names `connections.create_entity` and that operation's required fields
- **AND** no page is created

#### Scenario: A generic field triggers no pointer

- **WHEN** an agent calls `create_note` with the field `summary`
- **THEN** the note is created without a refusal that names `connections.create_entity`

#### Scenario: A field that neither operation declares keeps its refusal

- **WHEN** an agent calls `create_note` with a field that neither operation declares
- **THEN** the refusal is the same as before this requirement
- **AND** it names no Entity operation

#### Scenario: The required fields follow the declaration

- **WHEN** the declaration of `connections.create_entity` adds a required field
- **THEN** the next refusal names that field with no change to the refusal's own text
