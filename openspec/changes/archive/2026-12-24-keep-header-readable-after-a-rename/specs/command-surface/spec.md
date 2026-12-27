## MODIFIED Requirements

### Requirement: Append-only pages change only in pointer spans

After capture, every write to a page in `Sources/` or `Evidence/` SHALL go
through the governed pointer write. The capture writers that finish a page's
processing record or assign its `exomem_id` SHALL keep their own rules. Each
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

A link in the frontmatter SHALL be compared as its YAML value reads, not as
its escaped bytes. When an unquoted value cannot hold the new target, its span
SHALL cover the whole value, which the write puts in single quotes.

The write SHALL parse the page and compare its before and after spans. A
collection value's span SHALL end at its last item's line, so a comment or
blank line after it lies outside every span. Every byte outside an admitted,
declared span MUST be identical, and any other difference SHALL refuse with
`APPEND_ONLY`. A page whose frontmatter uses YAML anchors or aliases SHALL
refuse with `APPEND_ONLY`, because an alias lets an admitted change alter
another field's parsed value. Original media, body text and provenance MUST
NOT change.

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

#### Scenario: A withheld page holds the name that a link uses

- **WHEN** a restricted caller moves a page, and an append-only page that the
  caller sees links it by a name that a page withheld from the caller also holds
- **THEN** the caller's view decides whether the old and the new link name one
  page, so the withheld page holds no name
- **AND** the preview, the reply and the written bytes are the same as without
  the withheld page

#### Scenario: A new name needs an escape in the frontmatter

- **WHEN** a move gives a page a name with an apostrophe or a quote mark, and
  an append-only page links the old name inside a quoted frontmatter value
- **THEN** the write escapes the new name by that value's quoting, and the
  frontmatter reads as before with the new link
- **AND** the undo of the move restores the page's bytes
