## MODIFIED Requirements

### Requirement: Curation exposes only governed step kinds

The v1 forward step vocabulary SHALL be exactly `create-note`, `create-entity`,
`accept-relation`, `edit`, `supersede`, `move`, `repoint-links`, `delete`, `recover`, `fold-duplicate`, and `fold-recap-revisions`. Each
kind SHALL have a closed per-kind argument schema and SHALL dispatch through
the matching governed leaf. The two fold kinds are the only steps that retire a Source or Evidence page, and they dispatch through their own leaf, so `supersede`, `move` and `delete` keep refusing Sources and Evidence. A plan MUST NOT contain a command name,
raw filesystem operation, callable, shell fragment, or free-form patch program.
A `move` step SHALL accept an optional `fields` patch. Each key of that patch
SHALL be a field that the `page-fields` registry declares with `role: pointer`,
and proposal SHALL refuse any other key with `CURATION_STEP_INVALID`. A `move`
step SHALL NOT take `update_wikilinks`: the plan's `repoint-links` step
rewrites links.
An `edit` step whose operation is `patch_frontmatter` MAY target a page in
`Sources/` or `Evidence/` only for a field that the `page-fields` registry
declares with `role: pointer`. That step SHALL run as the governed pointer
write that corrects a pointer field in place, and it is the only route for such a correction. Cutting words by statement removal is not a correction and does not run as a curation step. The plan approval SHALL be the write's approval. The step
SHALL set no `updated`, and its sealed postcondition SHALL be its exact after
bytes. Proposal SHALL refuse the same operation on any other field of such a
page with `APPEND_ONLY`, and on a pointer field whose registry entry names a
`writer` with `POINTER_FIELD_OWNED`, naming that operation.
All existing leaf confirmation, draft, content-hash, relation, source/evidence,
protected-tree, and path-confinement checks SHALL remain authoritative at plan
validation and immediately before commit. Except in a pointer correction on an
append-only page, an edit's transition alone SHALL be minted when its step runs, never taken from the plan, so the edited page
carries the commit instant in `updated` and the transition's age never refuses
an approved edit. Before any byte is written, the executor SHALL refuse with
`CURATION_BINDING_STALE` a planned page that, with `updated` set back to the
reviewed instant, differs from the sealed postcondition. Proposal SHALL refuse
with `RELATION_REVIEW_NOT_APPLICABLE` a step that gives a relation disposition
when its leaf's validation reports a fully governed page that needs none,
because the leaf refuses that review at commit; it ignores a review on any
other page. Proposal SHALL also refuse with `SEMANTIC_CONTRACT_BLOCKED` a step
whose leaf validation reports a blocking finding that the step does not answer,
because the leaf refuses that step at commit. This covers create, supersede
and edit steps. The step's own relation review answers a relation-disposition
finding. When the step writes a link to a page that an earlier step of the plan
creates, the relation-disposition judgement moves to execution, because the leaf
can judge that link only once the page exists; if the link does not qualify, the
leaf still refuses the step there.

#### Scenario: Plan requests an arbitrary command

- **WHEN** a plan step supplies a product command name or a step kind outside
  the closed vocabulary
- **THEN** proposal validation refuses the step before storing an executable plan

#### Scenario: Leaf guard changes after preview

- **WHEN** a plan previews successfully but its target hash, relation candidate,
  semantic draft, or registry changes before apply
- **THEN** the canonical leaf refuses the step and curation cannot bypass or
  weaken that refusal

#### Scenario: Plan gives a review the page does not need

- **WHEN** a step gives `reviewed_none` for a page whose leaf validation does
  not require it, such as a page that already links to an existing page
- **THEN** proposal refuses with `RELATION_REVIEW_NOT_APPLICABLE` and stores no
  plan

#### Scenario: Plan omits a review the page needs

- **WHEN** a create step has no qualifying relation and no review, or an edit
  step changes a page so that its saved relation review is no longer current
  and gives no new review
- **THEN** proposal refuses with `SEMANTIC_CONTRACT_BLOCKED` and stores no plan

#### Scenario: Edit approved days after proposal

- **WHEN** an edit step is applied more than a day after proposal and its
  target and link targets are unchanged
- **THEN** the edit applies the reviewed change and the page's `updated` is the
  commit instant

#### Scenario: Edit renders differently at approval

- **WHEN** another writer changes what an approved edit step renders, such as
  creating the target of one of its links
- **THEN** the step refuses with `CURATION_BINDING_STALE`, nothing is written,
  and the run records the refusal as not retryable

#### Scenario: Plan names a fold step

- **WHEN** a plan step has kind `fold-duplicate` or `fold-recap-revisions` with its closed arguments
- **THEN** proposal accepts it and the work item lists both schemas

#### Scenario: Plan deletes a Source

- **WHEN** a plan step has kind `delete` or `supersede` and targets a Source or Evidence page
- **THEN** the step is refused exactly as before this capability

#### Scenario: A plan corrects pointer fields on Sources

- **WHEN** a plan carries `edit` steps whose `patch_frontmatter` operations
  change the `project` field of several Sources, and the owner approves it
- **THEN** each Source differs only in its `project` value span, with
  `updated` unchanged
- **AND** each step's evidence holds its pointer-write record

#### Scenario: A plan patches a Source's classification

- **WHEN** a plan carries an `edit` step whose `patch_frontmatter` operation
  changes a Source's `domain`
- **THEN** proposal refuses with `POINTER_FIELD_OWNED`, names reclassification,
  and stores no plan

#### Scenario: A rehome patches a field that is not a pointer

- **WHEN** a `move` step's `fields` patch names a field that the `page-fields`
  registry does not declare as a pointer, such as `title`
- **THEN** proposal refuses with `CURATION_STEP_INVALID` and stores no plan
