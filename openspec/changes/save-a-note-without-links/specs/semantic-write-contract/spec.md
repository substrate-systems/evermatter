## ADDED Requirements

### Requirement: An unlinked page saves and waits in the review queue

A create, replacement, edit, activation, move or recovery SHALL commit when its page has no current relation disposition. The `RELATION_DISPOSITION_MISSING` or `RELATION_DISPOSITION_STALE` finding SHALL be a warning, at the write and in every later check. The writer SHALL add no link and SHALL record no reviewed-none decision that the caller did not give. The `unlinked` review queue SHALL list the page while it has no relation and no link in its text.

#### Scenario: A note with no link lands in one call
- **WHEN** a create sends a note that links to no other page and gives no reason for it
- **THEN** the first call saves the note as sent, with no added link and no review decision
- **AND** the `unlinked` queue lists the page

#### Scenario: The reply names one optional step
- **WHEN** a write creates or activates a page that links to nothing, or removes a page's last link
- **THEN** the outcome sentence is that of an ordinary save, and the reply holds `not_linked_yet: true`
- **AND** the next step names an edit of the saved page that adds a link, says that it is optional, and says not to send the page again and not to ask the person

#### Scenario: A later edit does not repeat the hint
- **WHEN** an edit changes a page that had no link before it either
- **THEN** the edit commits and its reply does not hold `not_linked_yet`

#### Scenario: An edit that removes the last link commits
- **WHEN** an edit removes the last link of a page and sends no review field
- **THEN** the edit commits with the `RELATION_DISPOSITION_MISSING` or `RELATION_DISPOSITION_STALE` warning
- **AND** an older reviewed-none decision does not cover the edited page

#### Scenario: A later link clears the item
- **WHEN** a listed page gains an outbound relation or a link in its text
- **THEN** the next read of the `unlinked` queue does not list it, and nobody closes the item by hand

#### Scenario: A real decision is kept
- **WHEN** a create gives a reviewed-none decision with a reason for a page that links to nothing
- **THEN** the decision is recorded as before, and the reply does not hold `not_linked_yet`

#### Scenario: A link to a page that does not exist yet
- **WHEN** the only link of a new page reaches no page yet
- **THEN** the page saves with the warning, and the reply does not hold `not_linked_yet`
- **AND** the `unlinked` queue does not list it, and the audit's list of forward references does

#### Scenario: A link to a hidden page reads as one to an absent page
- **WHEN** the only link of a new page reaches a page that is hidden from the writer, or that is created hidden between the preview and the commit
- **THEN** the stored page and the whole reply equal those for a page that does not exist

#### Scenario: A type that requires a relation still requires it
- **WHEN** the saved schema of the page's type requires a relation and the page has none
- **THEN** the write is refused by the saved schema, as before this rule

### Requirement: A relocation names the pages it disconnects

A move, its undo and their previews SHALL give one warning when they take the last current connection of a page. The warning SHALL give the number of those pages and SHALL name at most three. It SHALL NOT name or count a page that had no connection before, or one that the caller may not see. A recovery and its validation SHALL warn of each recovered page without a connection.

#### Scenario: A move makes another page's link ambiguous
- **WHEN** a move gives a page the name that the only connection of another page uses
- **THEN** the move commits, and its preview and its reply name the other page in `warnings`

#### Scenario: The other page is hidden from the caller
- **WHEN** the caller of that move may not see the other page
- **THEN** no warning names it or counts it

#### Scenario: A recovered page has no connection
- **WHEN** a page that links to nothing is recovered from the trash
- **THEN** the validation and the reply hold the warning that any save of such a page gives

### Requirement: An incomplete unlinked decision never refuses a save

When a caller's reviewed-none decision lacks a valid reason, lacks the hash of the draft or the transition that the call names, or comes with an edit of a page without one stable id, the write SHALL commit without the decision and SHALL return one warning that says what is missing. A decision with a hash of other content SHALL still be refused. A `generic` disposition SHALL keep its validated route.

#### Scenario: A decision without its hash
- **WHEN** a commit from a named draft gives reviewed-none and a reason but no hash
- **THEN** the page saves without a decision, and one warning names `relation_review_hash`

#### Scenario: A decision on a page without an id
- **WHEN** an edit of a page without a stable id gives reviewed-none and a reason
- **THEN** the edit saves without a decision, and one warning says that the page needs an id to hold one

#### Scenario: A decision with the wrong hash
- **WHEN** a commit gives reviewed-none with a hash of other content
- **THEN** the write is refused and the page is unchanged

### Requirement: An edit keeps the page's own id

When an existing page has an id of its own, an edit that would damage or change it SHALL be refused with `RELATION_REVIEW_STABLE_ID_REQUIRED`, and nothing SHALL be written. The refusal SHALL NOT depend on a link, a reason or a decision, and SHALL say what to leave out of the next call. A call that replaces a whole file is no such edit and SHALL keep its own guards. An edit that gives a page its first id SHALL be allowed.

#### Scenario: Lines of another field join the id
- **WHEN** an edit replaces a folded field value that stands right below the id and its old lines would join the id
- **THEN** the edit is refused, the reply says that the page's own id would be damaged, and the page is unchanged

#### Scenario: The page has a link
- **WHEN** the same edit is made on a page that links to an existing page
- **THEN** it is refused in the same way

#### Scenario: A file of a skill is replaced as a whole
- **WHEN** a call replaces the whole text of a skill page that has an id, and the new text holds none or another
- **THEN** the new text is saved, as before

### Requirement: A page that becomes an unlinked note keeps its id

A whole new text that makes an untyped page with an id a note without a connection SHALL be refused with `RELATION_REVIEW_STABLE_ID_REQUIRED` when it holds no id. The reply SHALL give the line to add.

#### Scenario: The new text leaves the id out
- **WHEN** a call replaces such a page with a note that has no link and no id
- **THEN** nothing is written, and the same text with the line of the id is saved

### Requirement: Unregistered relations warn and never qualify

When an authored relation row resolves with registry status `unregistered`, the evaluator SHALL emit an `unregistered_relation` warning and no blocking error. The fact SHALL NOT qualify as a typed edge or as connectivity, and SHALL NOT satisfy the relation disposition. Deprecated relations and registry scope violations SHALL stay blocking errors under their existing rules. A successful write SHALL show the unknown-relation guidance through the shared compact reply.

#### Scenario: A separate governed connection permits advisory feedback
- **WHEN** a compiled write contains an unregistered relation row and another outbound relation satisfies the connectivity lane on its own
- **THEN** the evaluator reports `unregistered_relation` with warning severity
- **AND** the disposition is satisfied only by the other relation, and the unknown one does not block the write

#### Scenario: A page with only an unknown relation saves unlinked
- **WHEN** the only authored relation row uses an unregistered label
- **THEN** the write commits with the `unregistered_relation` warning and the relation-disposition warning
- **AND** neither lane accepts the unknown fact, and the reply does not hold `not_linked_yet`

#### Scenario: Governed registry violations remain errors
- **WHEN** a relation resolves as deprecated or outside its permitted scope
- **THEN** its existing registry finding remains an error

## MODIFIED Requirements

### Requirement: Contract Applicability Is Lifecycle-Specific

Active governed compiled create/replacement, active Tier-2 create/overwrite/append under compiled-memory paths, and active adoption compile SHALL receive full precommit syntax and saved-schema enforcement and relation-disposition evaluation. An inactive governed compiled create SHALL receive structural and saved-schema precommit only, SHALL NOT join the active relation corpus, and SHALL NOT receive reviewed-none or bootstrap state. Activation SHALL re-enter the full current contract before the primary update. `draft`, `planned`, `dropped`, and `archived` SHALL be inactive; `planned` is the production-log outline phase. Replacements SHALL produce active successors. Governed compiled edit/observe SHALL receive precommit evaluation with grandfathering where applicable. Other governed-KB Tier-2 documents SHALL receive structural/safety checks only. Move SHALL build the final corpus and reevaluate the deterministic dependency-affected closure, including unchanged pages whose relation resolution or disposition changes, before refreshing identity/index state. Delete/trash SHALL skip departing-content validation while applying existing inbound/lifecycle guards and derived cleanup. Sources/Evidence SHALL never receive mutation-time semantic enforcement, though read-only parsing/indexing MAY expose valid units as raw-parent observations. Watcher/reconcile SHALL be posthoc and nonblocking.

#### Scenario: Inactive draft defers relation disposition
- **WHEN** a newly created compiled page has an inactive lifecycle status
- **THEN** structural and saved-schema precommit run without reviewed-none or bootstrap state
- **AND** a later transition to an active status evaluates the full current relation disposition before the active primary update, and a missing one is a warning

#### Scenario: Planned production log is inactive
- **WHEN** a production log is created in its `planned` outline phase
- **THEN** it is excluded from the active compiled corpus until it transitions to `recorded`, `edited`, `published`, or `reflected`

#### Scenario: Source observations remain read-only evidence
- **WHEN** a Source contains valid compact observation syntax
- **THEN** read-only parsing may expose it with raw-parent/provenance status but `observe_memory` and compiled-page enforcement do not mutate it

#### Scenario: Delete does not deadlock on departing debt
- **WHEN** a governed page with schema debt is deleted or trashed through an allowed lifecycle path
- **THEN** content validation does not block departure, while inbound guards and complete index cleanup still apply

### Requirement: Current Relation Review Disposition

The relation-review disposition of each newly created active governed compiled page SHALL
be evaluated. It is satisfied by a qualifying typed inbound/outbound relation, a qualifying
outbound connectivity signal, an explicit reviewed-none decision bound to the page's stable identity, or an automatic no-candidates bootstrap disposition only for a genuinely
empty governed corpus.

A relation qualifies as a **typed edge** only when it is authored or explicitly
reviewer-accepted and its target resolves unambiguously at evaluation time. The target SHALL
be an eligible governed page or a collection manifest that qualifies under
"A collection's manifest page is a target only for a relation that names collections" below.
The canonical registry entry SHALL be active and scope-valid, SHALL NOT be marked
`generic: true`, and its relation SHALL NOT carry the `associative` behaviour (shipped on
`links_to`, `cites`, `derived_from`, `evidenced_by`, `mentions` and `observed_in`).
Its origin SHALL be `markdown_relation`, `semantic_relation`, or `semantic_block`.
An origin of `frontmatter` SHALL also qualify when its relation carries the `replaces` behaviour.
The sole inactive-target exception is an edge whose relation carries `replaces` to the
exact governed predecessor now marked `superseded` whose `superseded_by` resolves back to
the active successor.

When no typed edge qualifies, the disposition MAY be satisfied by an **outbound
connectivity signal**: an authored outbound connection whose target resolves unambiguously
to a connectable governed page, whose canonical registry entry is active and scope-valid,
and whose origin is `wikilink`, `markdown_relation`, `semantic_relation`, or
`semantic_block`, irrespective of registry family. A resolved outbound body wikilink SHALL
also satisfy this lane by normalized membership in the connectable target set without
requiring a relation fact. The connectable set SHALL be the eligible governed set widened
to admit append-only `Sources/` material, and SHALL be computed separately from the
eligible governed set so that the empty-corpus bootstrap disposition is unaffected by
captured sources.

Frontmatter origin SHALL NOT satisfy connectivity. This keeps the disposition aligned with
the relation-debt measurement, which clears a page on authored relation rows or body
wikilinks and ignores `sources:`. Provenance is a vertical edge to raw material and carries
no claim about how a conclusion relates to other conclusions; because every
adoption-compiled note cites a source by construction, counting it would make the
disposition a no-op for exactly the bulk-import case that most needs review.

Inbound edges MUST NOT satisfy connectivity. Unresolved or ambiguous forward targets MUST
NOT satisfy either lane. A disposition satisfied by connectivity SHALL report that signal
distinctly from a typed edge and SHALL emit a non-blocking typed-edge-absent warning, except when the authored-all-generic advisory already describes that pattern. The
disposition SHALL carry any reviewed-none reason and reference it was satisfied by, so
review decisions are observable rather than write-only. No minimum relation count SHALL be
imposed in either lane.

A reviewed-none decision SHALL bind the page's stable identity until an edit of the page
removes its last connection, not its exact bytes. An edit of a page that held a reviewed-none
decision before the edit SHALL carry that decision forward, and report the disposition
with `review_renewed: true`, when the page's identity is unique in the identity census,
the page is an eligible active compiled page before and after, and the operation is not
a creation, replacement, adoption compile or tier-2 creation. A carried disposition SHALL
keep the recorded reason and reference. An edit SHALL NOT carry a decision when the page
held a qualifying relation or connectivity signal before the edit, so an edit that
removes a page's last connection lapses it. A bootstrap disposition SHALL NOT
carry once a second eligible page exists. Audit and watcher evaluation SHALL carry a
reviewed-none decision that the loader finds for the page and report it as carried, so
audit and writes agree. A disconnection that no edit of the page made, whether an edit of
another page or a change outside the server, SHALL NOT lapse the decision: the older
decision carries and audit reports it as carried. A page whose only decision is a
lifecycle decision that no committed slot names, because an edit connected the page or its
bytes changed outside the writers, asks for relation review once more.

#### Scenario: Superseded predecessor remains a qualifying target
- **WHEN** an active successor canonically supersedes a governed predecessor and the predecessor is marked `superseded` with an exact backlink to that successor
- **THEN** the supersession edge remains qualifying after commit and during exact prepared recovery
- **AND** no other inactive target receives this exception

#### Scenario: Typed relation satisfies disposition
- **WHEN** a new compiled page has a registered non-generic canonical relation to an existing page
- **THEN** its relation disposition is satisfied and reports the typed edge
- **AND** no typed-edge-absent warning is emitted

#### Scenario: Reviewed none is fingerprint-bound
- **WHEN** a reviewer records that a page has no qualifying relation candidates
- **THEN** the decision is recorded against the page identity and the fingerprint of the content reviewed, and that exact match satisfies the disposition on its own
- **AND** the recorded reason is reported on the disposition rather than discarded

#### Scenario: Reviewed none binds the page identity across edits
- **WHEN** a page that holds a reviewed-none decision is edited and still has no qualifying connection
- **THEN** the edit commits without asking for relation review again, writes no new decision and reports `review_renewed: true`
- **AND** the decision's recorded reason and reference stay on the disposition

#### Scenario: Removing the last connection is refused despite an old decision
- **WHEN** an edit removes the last qualifying relation of a page that holds an older reviewed-none decision, and sends the hash of that older decision as its review
- **THEN** the edit is refused with `LIFECYCLE_TRANSITION_REVIEW_MISMATCH`, because the old decision does not cover the edited page
- **AND** the same edit without review fields commits with the `RELATION_DISPOSITION_STALE` warning

#### Scenario: A disconnection that no edit of the page made does not lapse the decision
- **WHEN** a page with a reviewed-none decision gains a connection, and either an edit of another page or a change outside the server removes its last connection
- **THEN** audit reports the older decision as carried, with `review_renewed: true` and its recorded reason
- **AND** the next edit of the page commits without asking for relation review again

#### Scenario: A contested identity does not carry a decision
- **WHEN** a second path claims the identity of a page that holds a reviewed-none decision
- **THEN** an edit of the page does not carry the decision, and the edit commits with the relation-disposition warning

#### Scenario: Empty vault bootstraps without fake edge
- **WHEN** the first compiled page is created in a genuinely empty governed corpus and no target can exist
- **THEN** the writer records an automatic bootstrap disposition without fabricating a relation or placeholder

#### Scenario: Captured source does not consume the bootstrap exception
- **WHEN** a vault contains only captured `Sources/` material and the first compiled page is created
- **THEN** the page still receives the automatic bootstrap disposition
- **AND** the connectable target set does not widen the eligible governed set used to detect an empty corpus

#### Scenario: Bootstrap exception expires when a candidate can exist
- **WHEN** a second eligible compiled page is added after the first page received an automatic bootstrap disposition
- **THEN** the first page's bootstrap disposition becomes stale and enters ordinary relation review

#### Scenario: Excluded-family relation satisfies connectivity without a typed edge
- **WHEN** an active compiled page carries no qualifying typed relation but one or more authored relation rows that carry the `associative` behaviour resolving to connectable governed pages
- **THEN** its relation disposition is satisfied and reports the connectivity signal rather than a typed edge
- **AND** a typed-edge-absent warning is emitted at warning severity
- **AND** the write is not blocked

#### Scenario: Resolved body wikilink satisfies connectivity
- **WHEN** an active compiled page carries only an outbound body wikilink that resolves unambiguously to a connectable governed page
- **THEN** the disposition is satisfied and reports the connectivity signal rather than a typed edge
- **AND** a typed-edge-absent warning is emitted at warning severity
- **AND** the write is not blocked

#### Scenario: Cited provenance alone does not satisfy the disposition
- **WHEN** an active compiled page carries no typed relation and no body wikilink, but names existing `Sources/` pages in its `sources:` frontmatter
- **THEN** the disposition remains unsatisfied and enters ordinary relation review
- **AND** an adoption-compiled page, which always cites a source, still receives relation review

#### Scenario: A body wikilink to a Source does satisfy connectivity
- **WHEN** an active compiled page links a `Sources/` page from its body rather than only from frontmatter
- **THEN** the disposition is satisfied by the connectivity signal
- **AND** the target is not required to be an eligible governed page

#### Scenario: Inbound links and provenance back-references never satisfy connectivity
- **WHEN** a compiled page has no outbound connection of any kind, but a `Sources/` page links to it and its own `ingested_into:` back-reference names it
- **THEN** the disposition remains unsatisfied and enters ordinary relation review
- **AND** automatically written back-references cannot make the disposition vacuous

#### Scenario: Excluded-family relation does not qualify as a typed edge but may connect
- **WHEN** a page's only relation is `cites`, `evidenced_by` or `links_to` and resolves to a connectable governed page
- **THEN** it does not qualify as a typed edge
- **AND** it satisfies the disposition as connectivity, reported distinctly, with a typed-edge-absent warning

#### Scenario: Inactive relation does not qualify in either lane
- **WHEN** a page has only a relation whose canonical registry entry is inactive or out of scope
- **THEN** the edge remains visible in its own semantics and the disposition remains unsatisfied

#### Scenario: Unresolved forward target does not qualify
- **WHEN** a registered authored relation points to a missing or ambiguous target
- **THEN** the relation remains visible with its resolution finding but does not satisfy relation review
- **AND** it does not satisfy connectivity

#### Scenario: Self wikilink does not qualify
- **WHEN** a page's only outbound body wikilink resolves back to that same page
- **THEN** the disposition remains unsatisfied and enters ordinary relation review
- **AND** the self-link does not satisfy connectivity

#### Scenario: Reviewed-none is not applicable to a connected page
- **WHEN** a caller submits a reviewed-none decision for a page that satisfies the disposition through connectivity
- **THEN** the write reports the decision as not applicable and names the connectivity satisfaction
- **AND** the page commits without a review artifact

#### Scenario: Generic links do not satisfy typed relation review
- **WHEN** a page contains only inline wikilinks, `links_to`, or source/evidence provenance
- **THEN** those connections do not qualify as typed epistemic edges
- **AND** an eligible resolved outbound connection may satisfy the separate connectivity lane, while frontmatter provenance alone does not

#### Scenario: Inactive or excluded-family relation does not qualify
- **WHEN** a page has only an inactive relation or a `cites`, `evidenced_by` or `links_to` relation
- **THEN** the edge remains visible in its own semantics but does not qualify as a typed edge
- **AND** an active scope-valid associative relation to a connectable target may satisfy connectivity, while an inactive relation satisfies neither lane

#### Scenario: Supersession frontmatter qualifies narrowly
- **WHEN** a registered active scope-valid supersession edge is authored through the supported frontmatter lifecycle field
- **THEN** it qualifies without making other frontmatter links relation-review eligible

#### Scenario: Inactive body wikilink target does not connect
- **WHEN** a compiled page's only outbound body wikilink resolves to an inactive page
- **THEN** that link does not satisfy connectivity or qualify as a typed edge

#### Scenario: A registry-marked generic relation is connectivity only
- **WHEN** a page authors an active scope-valid relation marked generic in the registry to a connectable governed page
- **THEN** that relation does not qualify as a typed edge, regardless of its behaviours
- **AND** it remains writable connectivity with non-blocking guidance

#### Scenario: A specific extension remains typed
- **WHEN** an authored relation resolves to an active non-generic extension and meets the other typed-edge conditions
- **THEN** it qualifies as a typed edge even when its registry parent is generic

### Requirement: Reviewed-None Creation Is Logically Atomic, Crash-Recoverable, And Content-Bound

Creation-capable governed writers SHALL support `validate_only=true`. Validation SHALL preassign a candidate page UUID and return `draft_id`, `draft_hash`, a bounded opaque `draft_token` for server-derived render inputs and ordered project auto-registration intent, deterministic relation findings/candidates, and no filesystem mutation. A reviewed-none commit SHALL repeat identical proposed content and supply the unused `draft_id`, echoed `draft_token`, `relation_disposition="reviewed_none"`, matching `relation_review_hash`, and a non-empty `relation_review_reason`. A creation that names no draft field (`draft_id`, `draft_hash` or `draft_token`) SHALL commit reviewed-none in one call with only `relation_disposition="reviewed_none"` and a non-empty `relation_review_reason`; the writer SHALL then derive the hash itself from the candidate identity and the normalized final content, so the receipt binds the committed content. The writer SHALL recalculate the hash over candidate identity plus normalized final content/destination and reject mismatch/reuse. A bounded portable creation receipt SHALL be prepared for every full active-compiled commit before its deterministic auxiliary writes, and the primary Markdown SHALL be replaced last as the logical commit marker, so a visible page never lacks required review state. Reviewed-none/bootstrap receipts SHALL also carry their disposition; a qualifying-relation receipt SHALL be transaction/recovery state only. Portable state SHALL live in governed Markdown/frontmatter or a vault-managed governed artifact in the same creation batch, not solely in a derived database, and SHALL survive index rebuild or vault transfer. Exact recovery SHALL reconstruct the same ordered auxiliary target/content digest, include already-applied expected targets unchanged, bind every existing leaf to its exact safely read content, and reject unrelated drift rather than overwrite it. An exact existing qualifying primary without an artifact SHALL remain an idempotent already-committed case after upgrade, while a page-less no-artifact attempt has no retroactive prepared-recovery guarantee.

The reviewed-none creation batch SHALL use the shared descriptor-owned atomic
batch primitive and SHALL preserve auxiliary-first, primary-last logical commit
ordering. Abrupt process death MAY leave page-less prepared state or private
transaction-workspace residue. Workspace residue SHALL never be recovery
authority. An exact unchanged retry SHALL reconstruct fresh stages from the
current guarded inputs and SHALL finish the same prepared commit when every
bound primary and auxiliary target is in its exact expected pre-write or
already-applied state. Any mismatch SHALL fail closed and remain reserved for
explicit audit/cleanup. This protocol SHALL NOT claim cross-file all-or-none
power-loss atomicity. A qualifying typed relation or genuinely empty-corpus
bootstrap SHALL not require a reviewed-none decision from the caller.

Review fields SHALL be checked against whether a relation review applies to the page, with one check shared by validation and commit. When the page needs no review (a qualifying relation, connectivity signal or empty-corpus bootstrap), a commit that carries `relation_disposition`, `relation_review_hash` or `relation_review_reason` SHALL drop them, commit without a review artifact, and return one warning. A grouped tool's warning SHALL name the review fields it dropped. A typed tool's warning SHALL name the unlinked reason, the one review field it takes. When the page has no connection and the commit names a validated draft, a commit that sends some of the three fields and omits another SHALL save the page without a decision and SHALL return one warning, which names each absent field and says to copy `relation_review_hash` from the `validate_only` result. A commit that sends none of them SHALL save the page without that warning. No commit SHALL be refused for an absent field. Validation SHALL NOT compare the hash. When the caller names a draft and supplied any review field, validation SHALL report the fields a commit would find missing or ignored under `relation_review_fields`.

#### Scenario: Second disconnected page can be created after review
- **WHEN** validation for a second page returns no qualifying candidate and the commit repeats the draft with matching reviewed-none fields
- **THEN** portable review state is prepared before the page commit marker, and the returned visible page has a current disposition

#### Scenario: Interrupted prepared commit resumes exactly
- **WHEN** a process stops after portable review state or auxiliaries are replaced but before the primary page commit marker, and the caller retries the exact unchanged draft, reviewed disposition/reason, and auxiliary content
- **THEN** the writer reuses the matching prepared state, completes the primary page last, and rejects any non-exact draft from reusing that identity

#### Scenario: Changed draft cannot reuse review
- **WHEN** content, identity, or relation-relevant metadata differs after validation
- **THEN** the reviewed-none commit fails before mutation and requires a fresh validation hash

#### Scenario: Validation does not reserve a conflicting file
- **WHEN** `validate_only=true` returns a draft identity
- **THEN** no Markdown is created, and commit rejects the draft if that identity or destination became occupied

#### Scenario: Review disposition survives derived-state loss
- **WHEN** all rebuildable indexes/databases are removed and the vault is rebuilt
- **THEN** a still-current portable reviewed-none disposition is recovered from governed vault content

#### Scenario: A page that needs no review ignores the review fields
- **WHEN** a commit for a page with a qualifying connectivity signal carries `relation_disposition="reviewed_none"` and a reason but no hash
- **THEN** the page commits with a receipt of kind `qualifying` and no review artifact
- **AND** the result carries one warning that the review fields were ignored

#### Scenario: A retry that re-sends dropped review fields reports the page as already committed
- **WHEN** a caller repeats the commit of a page that needed no review, with the same review fields it sent the first time
- **THEN** the write is refused with `DRAFT_ALREADY_COMMITTED`, as a repeat without the fields is

#### Scenario: A fresh creation commits reviewed-none in one call
- **WHEN** a creation for a page that needs review names no draft field and carries `relation_disposition="reviewed_none"` and a reason
- **THEN** the page commits with a reviewed-none receipt whose fingerprint equals the committed content
- **AND** the caller sent no hash and made no validate call

#### Scenario: A page that needs review names the missing hash
- **WHEN** a commit for a page that needs review names a validated draft and carries the disposition and reason but no `relation_review_hash`
- **THEN** the page saves without a decision, and one warning names `relation_review_hash`
- **AND** the warning tells the caller to copy the hash from the `validate_only` result when the decision is to be recorded

#### Scenario: Validation names fields a commit would find missing or ignored
- **WHEN** `validate_only` names a draft and carries a review field for a page that needs review but omits the hash
- **THEN** `relation_review_fields.missing` lists `relation_review_hash`
- **AND** the same call for a page that needs no review lists the supplied fields under `relation_review_fields.ignored`

#### Scenario: A typed tool's warning names the unlinked reason
- **WHEN** a typed tool commits to a page that needs no review with `unlinked_reason`
- **THEN** the result carries one warning that says no link review applies, so the unlinked reason was not recorded
- **AND** the warning does not name `relation_disposition` or `relation_review_reason`, which the caller never sent

### Requirement: Existing-Page Review Decisions And Transition Recovery Are Separate

For an existing page with a unique valid stable memory UUID, a reviewed-none lifecycle decision SHALL be an immutable portable artifact at `Knowledge Base/_Schema/relation-reviews/lifecycle/<uuid>/<after-fingerprint>.json`. Its canonical bounded schema SHALL contain the schema/kind, normalized UUID, exact resulting review-content fingerprint, bounded non-empty reason, and a decision hash derived only from those stable decision fields. Its identity SHALL NOT depend on operation, prior bytes/path, transition token, log/index plan, or auxiliary digest. Transition-specific crash recovery SHALL use one separately guarded replaceable slot at `Knowledge Base/_Schema/relation-reviews/lifecycle/<uuid>/prepared.json`. Its canonical bounded schema SHALL contain the schema/kind, canonical transition UUID, operation, normalized page UUID, exact before/after paths and source hashes, after fingerprint, decision reference plus exact decision-bytes hash or JSON null when no decision is needed, transition-token hash, ordered auxiliary digest, and optional `carried_from` decision reference. The prepared slot SHALL NOT itself satisfy relation review. An exact unique UUID plus current-fingerprint decision match SHALL satisfy a reviewed-none disposition. An edit that carries a standing decision forward SHALL record in `carried_from` the lifecycle decision reference it carried and SHALL write no new decision. The loader SHALL read `carried_from` from a committed slot, that is, when the page's path, source hash and fingerprint equal the slot's after values, and from a pending slot when the page's path and source hash equal the slot's before values, because the pending slot copied the pointer from the decision it carried. A pending slot's own decision SHALL NOT review the before state. A slot or decision that cannot be read, a reference to anything other than a lifecycle decision of the same UUID, and a denied reference SHALL read as no decision for that page and SHALL NOT stop the evaluation of other pages. A reviewed-none request on an edit, validated or not, SHALL record a decision only when the edit needs one, so a pre-emptive request does not add decision files toward the bound. An edit that names a transition token and sends reviewed-none without `relation_review_hash` SHALL commit without the decision and with one warning. A `generic` disposition keeps the validated route: it SHALL be refused with `INVALID_RELATION_REVIEW` and `missing=["relation_review_hash"]` when it lacks the validated hash, and with `LIFECYCLE_TRANSITION_REVIEW_MISMATCH` only when the hash it sends does not match.

Lifecycle decisions and prepared slots SHALL NOT be created or loaded for path-only legacy identities. A legacy page SHALL first acquire a stable UUID through the explicit backfill workflow to record one. Decision lookup SHALL be direct by UUID/current fingerprint, alias/symlink/reparse safe, and bounded to 256 conforming decision files per UUID; overflow or unsafe/malformed exact lifecycle state SHALL fail closed with governed cleanup guidance. The immutable 6D v1/v2 receipt at `relation-reviews/<uuid>.json` SHALL NOT be overwritten, deleted, reinterpreted, or migrated. Any conforming lifecycle artifact SHALL reserve its UUID against later creation even when the page is absent and no creation receipt exists; unsafe or malformed lifecycle state at that exact UUID SHALL likewise fail creation closed as identity-in-use. Trash/delete SHALL preserve that history. Recovery MAY replace the last committed prepared slot only when the trash sidecar, original path, UUID, and trashed bytes exactly prove its committed after state and no live page owns the UUID. Reconcile SHALL preserve and report that `trashed_committed` proof and SHALL remove only a neither-side prepared slot with no exact trash proof.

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
- **AND** when the page held a carried decision before the interrupted edit, the exact retry commits and keeps that decision
- **AND** when the interrupted validated edit recorded a decision, the exact retry commits and the page keeps that one decision file

#### Scenario: Committed replay is mutation-free
- **WHEN** an exact retry finds that the current primary already matches the prepared transition's after state
- **THEN** it returns the existing committed outcome without writing the primary, decision, slot, log, or indexes again

#### Scenario: Prior reviewed fingerprint is reusable across transitions
- **WHEN** a page follows `A -> B`, later changes to `C`, and then returns exactly to reviewed fingerprint `B`
- **THEN** the immutable `B` decision is reused while a distinct `C -> B` prepared transition binds the new before state and auxiliaries

#### Scenario: Changed content cannot reuse lifecycle review
- **WHEN** the proposed resulting fingerprint differs from every exact immutable decision for the page UUID and the edit does not carry a standing decision
- **THEN** a prior reviewed-none decision cannot satisfy it, and the edit commits with the relation-disposition warning until a fresh decision or a link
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

### Requirement: An Existing Page That Takes No Link Review Ignores The Review Fields

A write to an existing page that takes no relation review, such as an entity page, SHALL accept
`relation_disposition`, `relation_review_hash`, `relation_review_reason` and `unlinked_reason` as a
no-op. It SHALL record no decision. A preview SHALL list the fields the caller sent under
`relation_review_fields`, and a commit SHALL return one warning. A page that
takes a review SHALL refuse a hash that does not match, and SHALL save without a decision that is incomplete.

#### Scenario: An unlinked reason on an entity page is ignored and the reply says so
- **WHEN** `add_observation` or `edit_note` sends `unlinked_reason` for an entity page
- **THEN** the write commits and no review decision is recorded
- **AND** the reply says that no link review applies to the page, so the unlinked reason was not
  recorded

#### Scenario: A preview names the ignored review fields
- **WHEN** a preview of an observation on an entity page carries `relation_disposition` and
  `relation_review_reason`
- **THEN** the preview lists both under `relation_review_fields.ignored`
- **AND** a typed tool's preview that sent `unlinked_reason` lists only `unlinked_reason`

#### Scenario: A page that needs review keeps its checks
- **WHEN** a write to an active compiled page that needs a review carries `reviewed_none` with a
  hash that does not match the validated transition
- **THEN** it refuses with `LIFECYCLE_TRANSITION_REVIEW_MISMATCH`

### Requirement: Canonical Relation Authoring And Validation

New note-level typed relations SHALL be authored as one registered lower-snake-case relation and one wikilink per bullet under `## Relations`. An empty section SHALL be structurally valid. Placeholder bullets such as `- (none yet)`, malformed bullets, and unregistered semantically inert labels MUST NOT satisfy the disposition.

#### Scenario: Placeholder relation is rejected
- **WHEN** a write proposes `## Relations` containing `- (none yet)`
- **THEN** the contract returns a malformed-relation error and no typed edge

#### Scenario: Empty section with reviewed-none is valid
- **WHEN** a page has an empty canonical Relations section and a current reviewed-none disposition
- **THEN** relation structure and disposition both pass

### Requirement: Existing Corpus Is Grandfathered Without Silent Worsening

Older pages lacking the relation/category contract SHALL stay readable and editable with migration warnings and enter activation/review queues, not bulk rewritten. Each error finding SHALL have stable key `(code, governed_element_identity, resolved_rule)`. An in-process edit MAY keep prior error debt only when its after-error keys are a subset of its before-error keys. New error keys SHALL block. Replacements SHALL be new compiled conclusions.

#### Scenario: Legacy debt does not block unrelated safe edit
- **WHEN** an existing grandfathered page lacks typed relations and receives an unrelated edit that preserves its prior semantic state
- **THEN** the write succeeds with migration/review warnings

#### Scenario: Edit cannot introduce malformed observation
- **WHEN** an edit to a grandfathered page introduces malformed observation syntax
- **THEN** the in-process edit is rejected before mutation

#### Scenario: Mechanical worsening is set-based
- **WHEN** a grandfathered edit retains all old error keys but adds one new schema error key
- **THEN** the edit is rejected even if the total error count is unchanged

#### Scenario: Repair may reduce legacy debt incrementally
- **WHEN** a grandfathered edit removes one old error and adds none
- **THEN** the edit may proceed with warnings for the remaining before-existing errors

#### Scenario: Existing-vault activation is portable and nonrewriting
- **WHEN** the capability first opens a non-empty vault
- **THEN** it records existing-page baselines in one governed activation manifest, does not edit the pages, and consistently distinguishes later creations after rebuild/transfer

#### Scenario: Empty vault has no grandfathered page
- **WHEN** activation occurs with no governed compiled pages
- **THEN** the manifest records an empty baseline and the first later page uses the narrow bootstrap disposition

#### Scenario: Replacement follows current contract
- **WHEN** a legacy page is superseded by a newly written compiled conclusion
- **THEN** the successor must satisfy the current semantic and relation contract

## REMOVED Requirements

### Requirement: Unregistered relation observations are advisory but non-qualifying

**Reason**: One of its scenarios says that an unknown-only relation is blocked by the relation disposition, which no longer blocks a save.

**Migration**: "Unregistered relations warn and never qualify" keeps every other rule.
