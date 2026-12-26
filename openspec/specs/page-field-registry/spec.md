# page-field-registry Specification

## Purpose
Name which frontmatter fields on a page are pointers, so that a governed write may correct them on an append-only page, and state that only the shipped pack grants that role.

## Requirements

### Requirement: Pointer fields are registry data

The governed pointer write SHALL read which frontmatter fields are pointers from the `page-fields` vocabulary registry. That registry is a shipped pack, which the vault overlay may only narrow.
- Each entry SHALL name one frontmatter field and its `role`, a closed attribute whose one value is `pointer`.
- A pointer field names where a page belongs, which file it describes, or which sensitivity classes it carries.
- Code SHALL branch only on the `role` value. Code SHALL NOT branch on an entry key or hold a list of pointer fields.

#### Scenario: The shipped pointer set

- **WHEN** a vault has no overlay
- **THEN** the pointer fields are `project`, `projects`, `domain`, `source_type`, `ingested_into`, `evidence_file`, `data_file`, `artifact_path` and `sensitivity`

#### Scenario: A field outside the registry stays fixed

- **WHEN** a pointer write changes a Source's `captured` field
- **THEN** the write refuses with `APPEND_ONLY` and nothing changes

### Requirement: Only the shipped pack grants a pointer role

The pointer set defines what may change on an append-only page, so widening it is a contract change that ships through review. The shipped pack SHALL be the only source of a `role`.
- A vault overlay or a `schema_memory` save MAY retire a shipped entry by setting its status to deprecated. It SHALL NOT add an entry or change any other value of one.
- No source SHALL declare a key that the write protocol maintains.
- An entry MAY name a `writer`, a closed attribute whose values are `reclassify`, `custody`, `closure` and `classify`. Such a field changes on an append-only page only through that operation.

#### Scenario: Refusal codes

- **WHEN** an overlay row adds an entry, changes a fixed value, or declares `exomem_id`, `moved_from`, `reclassified_from`, `type` or `updated`
- **THEN** it refuses with `PAGE_FIELD_SHIPPED_ONLY`, `PACK_ENTRY_FIXED` or `PAGE_FIELD_PROTOCOL_OWNED`
- **AND** a malformed overlay leaves every shipped entry in force and reports a finding

#### Scenario: An agent widens the pointer set

- **WHEN** an agent proposes and saves a `page-fields` entry that declares `url` with `role: pointer`, then patches a Source's `url`
- **THEN** the save refuses with `PAGE_FIELD_SHIPPED_ONLY` and the Source is unchanged

#### Scenario: An overlay retires a shipped pointer

- **WHEN** the overlay sets the shipped `project` entry's status to deprecated
- **THEN** `project` is no longer a pointer field, and a pointer write that changes it refuses with `APPEND_ONLY`

#### Scenario: An overlay names a protocol key

- **WHEN** the overlay declares `exomem_id` with `role: pointer`
- **THEN** the registry reports a finding, and every shipped entry stays in force

#### Scenario: Only classify writes a Source's sensitivity

- **WHEN** a curation edit step patches `sensitivity` on a Source
- **THEN** it refuses and names the classify operation, and the Source is unchanged

### Requirement: Provenance fields are registry data

The page-field registry SHALL accept the role `provenance` for a frontmatter field that records where an imported file came from. A provenance entry SHALL carry `source`, either `envelope` or `member-time`, and an `envelope` entry SHALL name its envelope key. Only the shipped pack SHALL grant the provenance role, and a vault overlay MAY retire a provenance entry and nothing else. Code SHALL branch on the `source` attribute and SHALL NOT branch on a provenance entry's key.

#### Scenario: The shipped pack declares the origin fields

- **WHEN** the registry loads the shipped pack
- **THEN** it holds provenance entries for the origin label, upload device, upload browser and file modification time, each with its `source`

#### Scenario: An overlay tries to add a provenance field

- **WHEN** a vault overlay declares a new entry with role `provenance`
- **THEN** the registry refuses the entry, and filing writes only the shipped provenance fields

### Requirement: A provenance field may record a link's own metadata

A provenance entry MAY set the closed `source` value `link`. Its `link` attribute names its key in the link record, as an `envelope` entry names its envelope key. The shipped pack SHALL declare four such entries: `link_provider`, `provider_id`, `published` and `uploader`. Capture SHALL write a field only when the validated link record states it. Code SHALL branch on `source`, not on an entry key. A vault overlay MAY retire an entry and SHALL NOT add one.

#### Scenario: The shipped pack declares the link fields
- **WHEN** the registry loads the shipped pack
- **THEN** it holds the four link entries, each with `source: link` and its `link` key

#### Scenario: A record omits the uploader
- **WHEN** a link record states no uploader
- **THEN** the Source carries no `uploader` field and no empty value

#### Scenario: An overlay tries to add a link field
- **WHEN** a vault overlay declares a new entry with `source: link`
- **THEN** the registry refuses it

### Requirement: Life date fields are registry data
The shipped pack SHALL declare the fields that hold a birth or a death with the role `life-date` and a closed `bound`, `start` or `end`. Code SHALL find them by role and bound, never by name. A vault overlay SHALL NOT grant the role.

#### Scenario: An overlay tries to grant the role
- **WHEN** a vault overlay declares a field with the role `life-date`
- **THEN** the entry is refused, as for every other role
