## MODIFIED Requirements

### Requirement: Deletion evidence outlives the source

Deleting a governed file or directory SHALL use the critical-event protocol and
carry affected refs, hashes, exact source/trash locations, and a batch manifest
without retaining deleted plaintext. After intent, Exomem SHALL fsync a
content-free tombstone before moving content. Every content-returning
operation/mode adapter and non-command download/frame/prompt/resource route SHALL
suppress tombstoned refs even when metadata, semantic, CLIP, or scene derivatives
remain. Coverage SHALL be structurally bound to the receipt-outcome branch
registry, with explicit non-command entries, and SHALL fail when a new branch
lacks tombstone gating.
Exact prior means captured source content present and exact trash target absent;
exact target means source absent, the captured trash manifest present, and zero searchable derived residue after ordinary reconcile. A deletion by statement removal, as the `statement-removal` capability defines it, has no trash: its intent SHALL name the source by its identity and hash and carry no trash location, and its exact target SHALL be source absent and zero searchable derived residue. Receipt reconciliation
SHALL run after ordinary derived-state reconciliation. It MAY repeat idempotent
derived cleanup but SHALL NOT repeat the semantic move.

Recovery from trash SHALL emit the inverse when the restored item is currently
governed or a matching governed deletion event exists, even if policy changed
after deletion. The exact restore and derived reindex SHALL remain hidden by the
tombstone until committed evidence is fsync'd; tombstone removal SHALL activate
recovery last. Exact recovery prior SHALL be captured trash present, source
absent, and deletion tombstone active. Exact staged target SHALL be source at the
captured hash, trash absent, required metadata/semantic/CLIP/scene derivatives
matched, and tombstone still active. Deletion receipts SHALL NOT be removed by
content deletion.

#### Scenario: Deletion leaves evidence, not plaintext

- **WHEN** a governed page or a directory containing governed pages is deleted
- **THEN** deletion receipts record the affected refs and hashes, and no deleted
  content is retained in the log

#### Scenario: Policy changes do not break recovery lineage

- **WHEN** a governed item was deleted and its governing policy is changed or
  removed before the item is recovered
- **THEN** the matching deletion event causes recovery to emit the inverse
  receipt and preserve the lineage

#### Scenario: Crash after move cannot terminal over searchable residue

- **WHEN** deletion moved the source but crashed before semantic/CLIP/scene
  cleanup or terminal evidence
- **THEN** the tombstone suppresses all stale derivatives, ordinary reconcile
  removes the residue first, and only then may receipt reconcile append committed

#### Scenario: Ambiguous placement stays hidden

- **WHEN** source/trash placement or hashes match neither exact prior nor target
- **THEN** reconcile retains the tombstone and blocks for manual repair

#### Scenario: Missing tombstone gate fails coverage

- **WHEN** a content-returning operation/mode branch or explicit non-command
  route is registered without tombstone suppression
- **THEN** the route-coverage gate fails before the surface can ship

#### Scenario: A removed page is not waited for in trash

- **GIVEN** a governed page that a confirmed removal deletes whole
- **WHEN** reconcile checks the deletion after a stop
- **THEN** it accepts the absent source without a trash manifest and does not block for manual repair
