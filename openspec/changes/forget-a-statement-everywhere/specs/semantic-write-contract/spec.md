## MODIFIED Requirements

### Requirement: Legacy And Out-Of-Band Content Is Preserved

Pages recorded as pre-existing by the semantic-contract activation boundary SHALL
remain grandfathered under the existing before/after non-worsening rules. A
guarded edit that does not worsen existing missing-unit debt MAY proceed with a
visible warning, but a post-activation compliant page SHALL NOT lose its final valid semantic unit. Statement removal, as the `statement-removal` capability defines it, SHALL NOT be refused for this: the page stays, and an audit reports the missing unit. A move SHALL preserve grandfathering and SHALL NOT create a
new-unit obligation solely because the path changed. Watcher and reconcile SHALL
never rewrite or delete direct-editor Markdown solely for violating the minimum
or rich-unit validity; they SHALL surface current debt and index only valid units.

#### Scenario: Grandfathered unrelated edit remains possible
- **WHEN** an unrelated guarded edit is applied to a grandfathered active page that already lacks semantic units
- **THEN** the edit may commit with visible legacy debt and does not fabricate a unit

#### Scenario: Compliant page cannot remove its final unit
- **WHEN** an in-process edit would remove the only valid semantic unit from a post-activation active compiled page
- **THEN** precommit refuses the edit with `missing_semantic_unit` and leaves Markdown and indexes unchanged

#### Scenario: Move preserves the compatibility boundary
- **WHEN** a grandfathered page is moved without semantic content change
- **THEN** it remains grandfathered and the move does not become a new active creation

#### Scenario: Direct invalid edit is non-destructive
- **WHEN** a direct editor removes the final unit or creates an empty rich unit and watcher or reconcile observes it
- **THEN** the Markdown remains byte-for-byte authored, valid remaining units are indexed, and actionable posthoc findings are surfaced

#### Scenario: Repair clears debt
- **WHEN** the page is later repaired with either a valid compact observation or a valid non-empty rich unit
- **THEN** repeated reconcile clears the corresponding findings and is otherwise idempotent

### Requirement: Retained Interpretations Record The Writing Release

The parent of a compiled-history entry SHALL be a page other than a Source or
Evidence page that the semantic writer changes, or an episode page whose
previous text the episode recorder or the recap fold step retains. No other
Source or Evidence page SHALL have an entry.

Each compiled-history entry that the semantic writer retains for a changed
interpretation, and each entry that the episode recorder or the recap fold step
retains for an episode page, SHALL record `exomem_version`, the release of the Exomem server
that planned the transition, carried in the transition token so that an exact
retry re-plans identical history bytes. A history read SHALL return that field with the revision.
Entries retained before this field existed SHALL keep their stored bytes, except for words that statement removal cuts, as the `statement-removal` capability defines it, and SHALL remain admissible without it; the system SHALL NOT backfill them. The
system SHALL NOT record a model identity, because the server cannot know it.

#### Scenario: A correction names its writing release

- **WHEN** a governed writer changes an interpretation and retains the prior
  interpretation in compiled history
- **THEN** the retained entry records the Exomem release that planned the change
- **AND** a history read of that page returns the release with the revision

#### Scenario: An entry from before the field still reads

- **WHEN** a history read meets an entry retained before `exomem_version`
  existed
- **THEN** the entry is admitted on its existing checks and returned without
  the field
- **AND** no stored entry is rewritten to add it

#### Scenario: A recap revision retains the previous episode text

- **WHEN** the episode recorder revises an episode page in place
- **THEN** one entry holds the page's previous bytes and records the Exomem release that wrote it
- **AND** a history read of the episode page returns the entry with that release

#### Scenario: Another Source page has no entry

- **WHEN** any writer changes a Source or Evidence page that is not an episode page
- **THEN** no compiled-history entry is created for that page

### Requirement: Existing-Page Review Decisions And Transition Recovery Are Separate
For an existing page with a unique valid stable memory UUID, a reviewed-none lifecycle decision SHALL be an immutable portable artifact at `Knowledge Base/_Schema/relation-reviews/lifecycle/<uuid>/<after-fingerprint>.json`. Its canonical bounded schema SHALL contain the schema/kind, normalized UUID, exact resulting review-content fingerprint, bounded non-empty reason, and a decision hash derived only from those stable decision fields. Its identity SHALL NOT depend on operation, prior bytes/path, transition token, log/index plan, or auxiliary digest. Transition-specific crash recovery SHALL use one separately guarded replaceable slot at `Knowledge Base/_Schema/relation-reviews/lifecycle/<uuid>/prepared.json`. Its canonical bounded schema SHALL contain the schema/kind, canonical transition UUID, operation, normalized page UUID, exact before/after paths and source hashes, after fingerprint, decision reference plus exact decision-bytes hash or JSON null when no decision is needed, transition-token hash, ordered auxiliary digest, and optional `carried_from` decision reference. The prepared slot SHALL NOT itself satisfy relation review. An exact unique UUID plus current-fingerprint decision match SHALL satisfy a reviewed-none disposition. An edit that carries a standing decision forward SHALL record in `carried_from` the lifecycle decision reference it carried and SHALL write no new decision. The loader SHALL read `carried_from` from a committed slot, that is, when the page's path, source hash and fingerprint equal the slot's after values, and from a pending slot when the page's path and source hash equal the slot's before values, because the pending slot copied the pointer from the decision it carried. A pending slot's own decision SHALL NOT review the before state. A slot or decision that cannot be read, a reference to anything other than a lifecycle decision of the same UUID, and a denied reference SHALL read as no decision for that page and SHALL NOT stop the evaluation of other pages. A reviewed-none request on an edit, validated or not, SHALL record a decision only when the edit needs one, so a pre-emptive request does not add decision files toward the bound. An edit that names a transition token and sends reviewed-none without `relation_review_hash` SHALL be refused with `INVALID_RELATION_REVIEW`. A `generic` disposition keeps the validated route: it SHALL be refused with `INVALID_RELATION_REVIEW` and `missing=["relation_review_hash"]` when it lacks the validated hash, and with `LIFECYCLE_TRANSITION_REVIEW_MISMATCH` only when the hash it sends does not match.

Lifecycle decisions and prepared slots SHALL NOT be created or loaded for path-only legacy identities. A legacy page requiring reviewed-none SHALL first acquire a stable UUID through the explicit backfill workflow. Decision lookup SHALL be direct by UUID/current fingerprint, alias/symlink/reparse safe, and bounded to 256 conforming decision files per UUID; overflow or unsafe/malformed exact lifecycle state SHALL fail closed with governed cleanup guidance. The immutable 6D v1/v2 receipt at `relation-reviews/<uuid>.json` SHALL NOT be overwritten, deleted, reinterpreted, or migrated. Statement removal, as the `statement-removal` capability defines it, is the one exception to the immutability of this receipt and of a lifecycle decision: it SHALL replace a reason that holds the words by fixed words and a path that holds them by the new path, SHALL compute the decision hash again, and SHALL write in the same atomic batch the decision-bytes hash of a prepared slot that names the decision. A page that it cuts SHALL carry its standing decision forward through `carried_from` before the reason is replaced, so that the cut asks for no new review. Any conforming lifecycle artifact SHALL reserve its UUID against later creation even when the page is absent and no creation receipt exists; unsafe or malformed lifecycle state at that exact UUID SHALL likewise fail creation closed as identity-in-use. Trash/delete SHALL preserve that history, except where the person removes the page whole through statement removal. Recovery MAY replace the last committed prepared slot only when the trash sidecar, original path, UUID, and trashed bytes exactly prove its committed after state and no live page owns the UUID. Reconcile SHALL preserve and report that `trashed_committed` proof and SHALL remove only a neither-side prepared slot with no exact trash proof.

Lifecycle decisions and prepared slots SHALL inherit operational admission only from their exact admitted primary UUID and transition. Both current and proposed primary images SHALL remain admitted. Auxiliary path and reference restrictions and access exclusions SHALL still apply. Publication SHALL bind exact generated lifecycle paths, bytes, hashes, and guards through the existing sealed auxiliary manifest. Creation receipts, operation logs, history, indexes, and backreferences SHALL retain independent admission.

The writer SHALL establish admission before inspecting required prepared slots, requested decisions, or decisions referenced by admitted prepared slots. Denied absent and present targets SHALL produce the same content-free refusal. Directory enumeration SHALL filter denied names before leaf inspection, alias checks, encoding, residue classification, and capacity counts. Forward rechecks SHALL preserve the captured admitted census and detect source, permission, directory, or leaf changes.

For a restricted caller, the 256-decision bound SHALL count only admitted lifecycle decisions. Denied siblings SHALL affect neither advice nor transition outcomes, including when physical directories exceed the admitted decision or residue bounds. Unrestricted callers SHALL retain the 256-decision bound and all unsafe-state checks. Publication entry, publication completion, and committed replay SHALL recheck primary admission and source bindings.

After an ordinary publication failure, rollback SHALL restore only exact unchanged installed artifacts through retained full ancestry and directory identities. Rollback SHALL NOT invoke live caller admission or enumerate unrelated lifecycle siblings. Each inverse attempt and retry SHALL prove installed content at the maintained operation boundary. An intervening owned edit or namespace substitution SHALL remain untouched and produce an explicit incomplete rollback. An unrelated new sibling SHALL remain untouched without preventing restoration of unchanged owned artifacts.

#### Scenario: Restricted stable-identity edit retains operational state
- **WHEN** a restricted caller edits an admitted compiled page with a stable UUID
- **THEN** exact bound lifecycle artifacts are admitted without granting the enclosing schema directory or unrelated auxiliary writes

#### Scenario: Denied lifecycle siblings do not change an admitted transition
- **WHEN** two otherwise identical edits differ only in denied lifecycle siblings, including siblings beyond physical history or residue bounds
- **THEN** both edits have the same advice and transition outcome while admitted history still obeys its bound

#### Scenario: Required lifecycle denial precedes existence
- **WHEN** a required prepared slot or decision is denied, whether absent or present
- **THEN** the writer returns the same content-free refusal before inspecting that target

#### Scenario: Revocation after publication restores owned lifecycle state
- **WHEN** permission is revoked after the primary replacement and completion validation refuses the transition
- **THEN** rollback restores unchanged primary bytes and removes newly installed lifecycle artifacts without inspecting revoked sibling state

#### Scenario: Concurrent owned edit survives rollback
- **WHEN** an outside writer changes installed bytes or ancestry before an inverse operation or retry
- **THEN** rollback preserves that state and reports an explicit incomplete outcome

#### Scenario: Inactive page activates with reviewed-none
- **WHEN** an inactive stable-ID page is validated and committed into an active state with an exact reviewed-none decision
- **THEN** the immutable decision and prepared transition are installed before the active primary becomes visible

#### Scenario: Pending transition does not review the before state
- **WHEN** an `A -> B` prepared transition exists but the current primary still exactly matches `A`
- **THEN** the decision for `B` does not satisfy `A`, and a different transition is refused until the exact pending transition is retried or reconciled
- **AND** a decision that was in force at `A` through the slot's `carried_from` stays in force at `A`

#### Scenario: Interrupted existing-page transition resumes exactly
- **WHEN** a process stops after preparing the decision, transition slot, or deterministic auxiliaries and an exact retry repeats the same bound transition
- **THEN** the writer adopts the prepared slot, commits the resulting primary last, and rejects token, reason, content, path, or auxiliary drift
- **AND** when the page held a carried decision before the interrupted edit, the exact retry commits without asking for relation review
- **AND** when the interrupted validated edit recorded a decision, the exact retry commits and the page keeps that one decision file

#### Scenario: Committed replay is mutation-free
- **WHEN** an exact retry finds that the current primary already matches the prepared transition's after state
- **THEN** it returns the existing committed outcome without writing the primary, decision, slot, log, or indexes again

#### Scenario: Prior reviewed fingerprint is reusable across transitions
- **WHEN** a page follows `A -> B`, later changes to `C`, and then returns exactly to reviewed fingerprint `B`
- **THEN** the immutable `B` decision is reused while a distinct `C -> B` prepared transition binds the new before state and auxiliaries

#### Scenario: Changed content cannot reuse lifecycle review
- **WHEN** the proposed resulting fingerprint differs from every exact immutable decision for the page UUID and the edit does not carry a standing decision
- **THEN** a prior reviewed-none decision cannot satisfy it and fresh review is required before mutation
- **AND** an edit that carries a standing decision writes no new decision and needs no fresh review

#### Scenario: A decision made through an edit stays in force on later edits
- **WHEN** an edit records a reviewed-none decision and two later edits send no review field
- **THEN** both later edits commit in one call and the page holds one decision file
- **AND** the committed slot's `carried_from` names that decision

#### Scenario: A pre-emptive reviewed-none request records no decision
- **WHEN** an edit sends reviewed-none and a reason for a page whose standing decision already covers the edit
- **THEN** the edit commits and writes no decision file

#### Scenario: A validated reviewed-none request on a carried page records no decision
- **WHEN** an edit validates, then commits with its `transition_token`, `relation_review_hash`, reviewed-none and a reason, for a page whose standing decision already covers the edit
- **THEN** the edit commits and writes no decision file, however many times it repeats
- **AND** an exact replay of that commit is mutation-free

#### Scenario: An unreadable prepared slot does not stop an audit
- **WHEN** one page's `prepared.json` cannot be read
- **THEN** that page reads as having no carried decision and the audit still evaluates every other page

#### Scenario: Stale prepared slot is cleaned only without recovery proof
- **WHEN** current live bytes match neither side of a prepared slot
- **THEN** dry-run reconcile reports the state, and write-mode reconcile may guarded-remove it only when no exact trash-sidecar/UUID/bytes proof establishes `trashed_committed`

#### Scenario: Deleted identity cannot be stolen
- **WHEN** a stable-ID page is trashed or deleted while conforming lifecycle state remains and a new creation attempts to reuse that UUID
- **THEN** creation fails as identity-in-use, while exact guarded recovery of the original trashed bytes remains allowed

#### Scenario: The reason of a decision holds removed words

- **GIVEN** a page with a reviewed-none decision whose reason holds the words, and a prepared slot that names it
- **WHEN** the owner confirms their removal
- **THEN** the decision is still valid with the reason `removed on request`, and the next edit of the page is not refused
- **AND** the page needs no new review when the removal also cut its text
