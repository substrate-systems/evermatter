## MODIFIED Requirements

### Requirement: Identical bytes are stored once across the vault and one Evidence page lists every family

`preserve_evidence`, `preserve_artifacts` and the file-handle path of `capture_source` SHALL store identical original bytes once in the vault, per lane and protection class, whatever destination each call names. Before it commits a staged file, the call SHALL look up the file's SHA-256 through the duplicate-handling index, inside the mutation boundary, and SHALL re-hash the stored original. When a live original that the caller can read in full holds identical bytes, the call SHALL write no new original, no sidecar and no Evidence page. It SHALL return the existing path and ref with `state: "already_stored"`.

An Evidence page SHALL list `families`, a list of `{scope, category}` pairs naming every evidence family the original belongs to, as soon as it belongs to more than the folder it lives in. The first pair is that folder, and the page never moves. A page without a list is in its folder family only, so a page written without a second family keeps its bytes. When the requested `scope` and `category` are not yet listed, the call SHALL add that one pair through a frontmatter-only write that the page's content hash guards, inside the mutation boundary. The first addition writes both pairs. That write SHALL keep the original bytes and the body unchanged, SHALL add the family's tags so that a tag filter finds the page under each family, and the outcome SHALL carry `family_added: true`. Adding a pair that is already listed SHALL write nothing. An `already_stored` row SHALL carry `families`, the full list after the call. A raw-protected page SHALL never be rewritten, because a release grant binds to its content hash. Statement removal, as the `statement-removal` capability defines it, is the one exception: the grant then no longer matches the page, and the answer of the removal SHALL say so. A hand-over of the same protected bytes into another family stores its own copy there. When the caller cannot write the existing page, the call SHALL store its own copy in the requested family instead of adding the pair.

A filter by scope or category, and the page's own family list, SHALL read each page's `families` as well as its folder, so that a page appears under every family that lists it. No virtual folder entry stands in for a page under a family folder that does not hold it. Archive member pools stay per family and keep their own requirement: a `preserve_artifacts` call with `archive: members` stores no original, so it takes the members requirement and not this one. A replay of such a call that restores no blob wrote nothing and settles unwritten like any other reuse; one that restores a blob is a write.

#### Scenario: One photo filed in two families

- **WHEN** a client preserves a photo into family A and later preserves the same bytes into family B
- **THEN** one original and one Evidence page exist
- **AND** the page lists both families and the second outcome is `already_stored` with `family_added: true`
- **AND** browsing family A and browsing family B each find the page

#### Scenario: The same family again

- **WHEN** a client preserves bytes into a family that the page already lists
- **THEN** the outcome is `already_stored` with `family_added: false` and no file changes
- **AND** the audit chain does not advance

#### Scenario: A page without a family list gains its second family

- **WHEN** bytes stored before this capability are preserved into a second family
- **THEN** the page's list names its folder family first and the new family second

#### Scenario: A restricted caller cannot write the page

- **WHEN** the caller can read the existing page but cannot write it
- **THEN** the call stores its own copy under the requested family
