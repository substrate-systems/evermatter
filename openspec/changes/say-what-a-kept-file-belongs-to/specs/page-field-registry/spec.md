## MODIFIED Requirements

### Requirement: Pointer fields are registry data

The governed pointer write SHALL read which frontmatter fields are pointers from the `page-fields` vocabulary registry. That registry is a shipped pack, which the vault overlay may only narrow.
- Each entry SHALL name one frontmatter field and its `role`, a closed attribute whose one value is `pointer`.
- A pointer field names where a page belongs, which file it describes, or which sensitivity classes it carries.
- Code SHALL branch only on the `role` value. Code SHALL NOT branch on an entry key or hold a list of pointer fields.

#### Scenario: The shipped pointer set

- **WHEN** a vault has no overlay
- **THEN** the pointer fields are `project`, `projects`, `domain`, `source_type`, `ingested_into`, `evidence_file`, `data_file`, `artifact_path`, `parent_media`, `part_of`, `next_part`, `container_member`, `governance_companion`, `raw_protection`, `discussion`, `transcripts`, `transcripts_matched`, `text_from`, `belongs_to` and `sensitivity`

#### Scenario: A field outside the registry stays fixed

- **WHEN** a pointer write changes a Source's `captured` field
- **THEN** the write refuses with `APPEND_ONLY` and nothing changes
