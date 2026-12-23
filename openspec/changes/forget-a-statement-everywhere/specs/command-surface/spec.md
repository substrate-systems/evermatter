## MODIFIED Requirements

### Requirement: Append-only pages change only in pointer spans

After capture, every write to a page in `Sources/` or `Evidence/` SHALL go
through the governed pointer write. The capture writers that finish a page's
processing record or assign its `exomem_id`, and statement removal, SHALL keep
their own rules. Each
caller of the pointer write SHALL declare the spans it intends to change. The
write SHALL admit a span only when it is one of these:

- a wikilink target whose old and new forms resolve to the same `exomem_id`,
  outside an origin carrier;
- the value of a frontmatter field that the `page-fields` registry declares
  with `role: pointer`;
- through a move, the page's own folder and one lineage entry appended after
  every earlier byte of `moved_from`. No declaration SHALL admit a removal
  from either lineage key or any change to `reclassified_from`; an undo's
  removal is checked against the entry its forward move appended.

The write SHALL parse the page and compare its before and after spans. A
collection value's span SHALL end at its last item's line, so a comment or
blank line after it lies outside every span. Every byte outside an admitted,
declared span MUST be identical, and any other difference SHALL refuse with
`APPEND_ONLY`. A page whose frontmatter uses YAML anchors or aliases SHALL
refuse with `APPEND_ONLY`, as an alias can alter another field. A pointer write
MUST NOT change original media, body text or provenance.

A call SHALL approve the pointer writes to the page it names: a direct move,
promotion or reclassification of that page SHALL need no digest, and a curation
plan approval SHALL approve its in-place pointer corrections. A pointer write to a page that the call did not name, such as
a referrer repoint, SHALL be approved either by a curation plan approval or by
a commit bound to the digest of the preview that listed the change. A commit
without that digest, or with a digest whose bindings no longer match, SHALL
refuse with `POINTER_PREVIEW_REQUIRED`, change nothing, and name the preview
call.

Each pointer write SHALL create one create-only, owner-only record. The record
SHALL name the page, the write's reason, its before and after content hashes,
and each changed span's location, old bytes and new bytes. A revert SHALL apply
only while the page holds the recorded after hash, and its result SHALL hash to
the recorded before hash.

#### Scenario: A move repoints a Source's link

- **WHEN** a pointer write repoints a Source's link to a moved note
- **THEN** only the declared link span differs
- **AND** the Source's body outside that span, its provenance fields and its
  original media keep their hashes

#### Scenario: A crafted repoint names another page

- **WHEN** a declared link span's new target resolves to a page with a
  different `exomem_id`
- **THEN** the write refuses with `APPEND_ONLY` and nothing changes

#### Scenario: A change outside the declared spans

- **WHEN** a pointer write's result differs from the page in a field the
  registry does not declare as a pointer, or in body text outside a link target
- **THEN** the write refuses with `APPEND_ONLY` and nothing changes

#### Scenario: A pointer write is reverted

- **WHEN** the owner reverts a pointer write while the page holds the recorded
  after hash
- **THEN** the page's bytes equal its bytes before the write

#### Scenario: A Source's frontmatter uses an alias

- **WHEN** a pointer write targets a Source whose frontmatter uses a YAML
  anchor or alias
- **THEN** the write refuses with `APPEND_ONLY` and nothing changes

#### Scenario: A revert after later work

- **WHEN** the page no longer holds the recorded after hash
- **THEN** the revert refuses and the page is unchanged

#### Scenario: A statement removal cuts a Source's body

- **WHEN** statement removal cuts a marked sentence from a page in `Sources/`
  or `Evidence/`
- **THEN** the cut is admitted although it changes body text
- **AND** every other sentence of the page keeps its bytes

#### Scenario: A revert after a statement removal

- **WHEN** statement removal took words out of a pointer write's record and the
  owner asks for its revert
- **THEN** the revert refuses and the page is unchanged
