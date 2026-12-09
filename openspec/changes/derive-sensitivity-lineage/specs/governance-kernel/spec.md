## MODIFIED Requirements

### Requirement: Query-time scope membership

Scope membership SHALL be evaluated at query time against an already-parsed Markdown
page or an explicit non-Markdown classification outcome using the scope's selectors
(path globs, projects, tags, types, detector classes, explicit refs, and in store mode sensitivity classes) minus its `exclude`
selectors, memoized per immutable content identity and policy fingerprint. In file mode,
membership SHALL NOT be materialized as an index-time table and SHALL NOT add a component
to the deletion/upsert fan-out. In file mode, a policy change SHALL invalidate membership
by fingerprint mismatch.

In store mode, the derivation of a stored page MAY record that page's scope set: the set
of scope ids that select it, computed by this same evaluation, with the membership epoch
it was computed under. The epoch SHALL be a digest of the release version, a scope-set
version, the facts version and the inputs that `membership.subject_inputs` names. The epoch SHALL hold no access-file input. A recorded scope set SHALL answer a request only under its
currency proof. Otherwise only a simple page (one whose admission fact `simple` is 1) whose row fails only the epoch check SHALL be evaluated from its stored subject, with its
stored effective classes under a class policy. A named
exception SHALL be decided per path, and any other page SHALL be absent for a filtering
caller until the store derives its row. Membership that is unresolved
SHALL be recorded as unresolved and never as an empty scope set. The derivation SHALL
record no scope set under a blocked policy, and SHALL NOT read the access file. A recorded scope set SHALL NOT
hold a caller's verdict, level, grant or purpose.

Non-Markdown membership SHALL distinguish `CLASSIFIED(scope_ids)` from `UNRESOLVED`.
For each scope, a path/ref exclusion SHALL first prove exclusion and a path/ref positive
SHALL next prove membership without semantic metadata. Only a still-undecided scope
whose positive selectors include project, tag, type, or class requires a valid companion.
If that companion is missing, malformed, unreadable, stale, or unsafe, the entire
artifact classification SHALL be `UNRESOLVED`. Missing companion metadata MUST NOT be
interpreted as empty metadata or an empty scope set. Every release, structured-read,
proposal, and grant-drift caller SHALL translate `UNRESOLVED` to the fail-closed
L0/missing contract. A policy containing only path/ref selectors remains classifiable
without a companion.

Semantic companions SHALL be located and bound by a closed artifact-class registry:
ordinary/media binaries use the sibling `<artifact-leaf>.md`; datasets use the unique
canonical card whose normalized `data_file` equals the artifact path and whose shape is either legacy `type: dataset` or `type: source` with explicit `source_type: dataset-export`; and a
scene frame uses its sibling `<frame-leaf>.md` inside the canonical
`<parent-media>.frames/` directory. Every valid companion SHALL carry a versioned
`governance_companion` descriptor with `state: classified`. Its immutable binding tuple
SHALL contain class, normalized artifact path, artifact SHA-256, and byte size; media also
contains media type and original filename; dataset also contains declared format; and a
scene frame also contains parent path/hash and an integer frame timestamp that agrees with
the canonical filename. That field SHALL be named `frame_timestamp_ms`, have integer
range `0..4_294_967_295`, and equal the integer milliseconds encoded in
`scene-<NNN>-t<frame_timestamp_ms>ms.jpg`. The descriptor SHALL also contain an exact `semantics` mapping
whose only keys are canonical string lists `projects`, `tags`, `types`, and `classes`;
these values classify the artifact and are distinct from metadata classifying the
companion page. The artifact and companion SHALL be canonical regular files read
from immutable snapshots. Zero/multiple dataset cards, a missing/incomplete descriptor,
binding mismatch, unsafe locator, changed bytes, or frame-parent/timestamp mismatch SHALL
be `UNRESOLVED` for every still-undecided semantic scope.

A descriptor with `state: classified`, a valid binding tuple, and all four semantic lists
deliberately empty SHALL be the only valid explicitly empty semantic companion.
Missing semantic keys without that marker MUST NOT mean empty. Pre-descriptor legacy media
sidecars—including the minimal stubs emitted by `preserve.py`, pending worker sidecars, and
completed transcripts—SHALL remain classifiable by path/ref policy only.

Backfill SHALL require an owner-authorized, receipt-first
`govern_memory(operation="backfill_companion")` proposal/commit. Version-1 input SHALL
contain exactly the artifact class, canonical artifact path, expected artifact SHA-256
and size, expected companion path and SHA-256, complete explicit four-list `semantics`,
and every class-specific binding field. The trusted adapter SHALL establish the local
owner. Companion-page tags/projects/type/classes, artifact metadata, policy, model text,
dataset rows, and media jobs MUST NOT authorize backfill or be inferred into artifact
semantics. Preview SHALL return the exact target descriptor and immutable identities;
commit SHALL revalidate them under the no-follow mutation boundary, write only the
descriptor, and record owner, proposal, prior/target hashes, and terminal outcome. It
SHALL preserve transcript/body, page-level metadata, and processing state, infer neither
non-empty nor empty semantics, remain idempotent only for the same committed input, and
refuse without partial metadata on ambiguity or drift.

Legacy scene-frame conversion SHALL parse finite non-negative `frame_ts`, calculate
`int(round(binary64(frame_ts) * 1000))` using round-to-nearest-ties-to-even, require the
bounded result to equal both the filename milliseconds and indexed frame timestamp, and
then store `frame_timestamp_ms`. A negative, non-finite, out-of-range, ambiguously
indexed, or disagreeing value SHALL refuse. After migration, the float SHALL NOT be
membership authority. New companions SHALL carry the descriptor at creation, except automatically captured dataset source cards whose artifact semantics have not been owner-reviewed; those cards SHALL omit the descriptor and remain unresolved for still-undecided semantic scopes.

#### Scenario: Selector kinds resolve membership

- **WHEN** a page matches a scope by any selector kind and is not caught by an
  `exclude` selector
- **THEN** the page is a member of that scope

#### Scenario: Policy change invalidates the memo

- **WHEN** the policy fingerprint changes
- **THEN** previously memoized membership is recomputed against the new policy

#### Scenario: A recorded scope set stops answering when its epoch moves

- **WHEN** a store-mode vault's scopes, rules or grants documents or release version change after a page's scope set was recorded
- **THEN** a request under the new epoch does not use that recorded scope set
- **AND** a simple page is evaluated from its stored subject, with its stored effective classes under a class policy, and a part, frame or inheriting page is absent until the re-derivation pass records a scope set under the new epoch

#### Scenario: Unresolved membership is not recorded as empty

- **WHEN** the membership of a page is unresolved at derivation
- **THEN** the page's row records the state `unresolved` and no scope set
- **AND** a filtering caller does not read the page through the recorded row

#### Scenario: A blocked policy records nothing

- **WHEN** the policy is blocked while a page is derived
- **THEN** the derivation records no scope set for the page
- **AND** the evaluation of a blocked policy never reads as an empty scope set
- **AND** the store queues the page for the scope-set pass, so the pass records the page once the policy recovers, also when recovery returns an epoch that the pass already finished

#### Scenario: A fail-closed access file changes no scope set

- **WHEN** the access file is fail-closed while a page is derived
- **THEN** the derivation records the scope set that it records otherwise, and no recall-exclusion value
- **AND** the access file's recovery moves no epoch and changes no record

#### Scenario: Missing companion under semantic-only scope is unresolved

- **WHEN** a non-Markdown artifact has no companion Markdown and a non-excluded scope
  can select it only by project, tag, type, or class
- **THEN** membership is `UNRESOLVED`, every non-owning content/structured surface treats
  the artifact as L0/missing, and no caller receives an empty-scope open decision

#### Scenario: Malformed companion is also unresolved

- **WHEN** the required companion exists but cannot be parsed, read consistently, or
  tied to the artifact's immutable identity
- **THEN** membership fails closed identically to a missing companion

#### Scenario: Path-only policy needs no companion

- **WHEN** every scope uses only path/ref selectors and exclusions and a non-Markdown
  artifact matches none of them
- **THEN** membership is the classified empty set and the existing unmatched default
  applies

#### Scenario: Path exclusion proves semantic scope exclusion

- **WHEN** a non-Markdown artifact matches a scope's path/ref exclusion before semantic
  selectors are needed
- **THEN** that scope is proven excluded without requiring companion metadata

#### Scenario: A path match does not erase an unresolved sibling scope

- **WHEN** a path/ref selector proves membership in scope A while semantic-only scope B
  cannot be evaluated because companion metadata is missing
- **THEN** the artifact remains `UNRESOLVED` and a grant for A cannot make it public

#### Scenario: Explicitly empty companion is classified only when bound

- **WHEN** a non-Markdown artifact's canonical companion carries `state: classified`, no
  semantic selector values, and the complete tuple matches its immutable artifact snapshot
- **THEN** the semantic result is a valid explicit empty classification rather than
  unresolved

#### Scenario: Legacy preserve stub needs verified backfill

- **WHEN** a `preserve.py` legacy media stub or pending/completed sidecar lacks the complete
  descriptor under an applicable semantic-only scope
- **THEN** the artifact is unresolved until backfill verifies and binds the current binary,
  and backfill preserves the existing body and processing state

#### Scenario: Backfill semantics require explicit owner input

- **WHEN** a legacy companion page has tags/projects/type/classes but the reviewed
  backfill input omits or differs from its explicit artifact `semantics`
- **THEN** Exomem does not copy page metadata, refuses incomplete input, and writes no
  descriptor without an authenticated owner proposal and receipt-backed commit

#### Scenario: Backfill race is receipt-first and atomic

- **WHEN** artifact, companion, parent, dataset card, or expected bytes drift after
  preview or the operation crashes at any receipt/mutation boundary
- **THEN** state is exact prior or the one reviewed descriptor with a recoverable
  terminal; no partial tuple or inferred semantics appears

#### Scenario: Dataset card is unique and content-bound

- **WHEN** no card, two cards, or a stale card points at the same dataset, or its declared
  format/hash/size does not match the immutable data snapshot
- **THEN** dataset membership is unresolved and no row, aggregate, profile, count, or parse
  diagnostic crosses the boundary

#### Scenario: Scene frame binds its parent and timestamp

- **WHEN** a scene-frame companion's parent hash/path or timestamp differs from the frame
  directory, canonical filename, or current parent snapshot
- **THEN** both semantic membership and the frame-to-parent recall mapping are unresolved

#### Scenario: Legacy frame timestamp migration is canonical

- **WHEN** a legacy finite `frame_ts` rounds ties-to-even to the same bounded integer
  milliseconds encoded in the canonical filename and index
- **THEN** owner-reviewed backfill stores that exact `frame_timestamp_ms`; any rounding,
  range, filename, parent, or index mismatch refuses without choosing a source

#### Scenario: Dataset source card retains unreviewed semantics

- **WHEN** a new evidence upload produces a `type: source`, `source_type: dataset-export` card without a governance descriptor
- **THEN** its source type and tags govern the Markdown card and it remains eligible as a source citation
- **AND** raw dataset membership stays unresolved for still-undecided semantic scopes until owner-reviewed receipt-first backfill supplies a bound descriptor

#### Scenario: Mixed dataset card variants are ambiguous

- **WHEN** a legacy dataset page and an explicitly marked dataset source card both identify the same original
- **THEN** classification and companion backfill refuse the duplicate set without choosing one variant

#### Scenario: A class scope reads proven effective classes

- **WHEN** a policy holds a scope `sensitivity: [health]` and a filtering caller reads a note that cites a page labelled `health`
- **THEN** the note is a member of that scope through its effective classes
- **AND** a page whose effective classes the store cannot prove at the request's snapshot is `UNRESOLVED` for that scope, never unclassified, and is withheld

#### Scenario: A recorded scope set holds class scopes

- **WHEN** the store records a page's scope set under a class policy
- **THEN** the set includes each class scope that the page's effective classes select

### Requirement: A residual scope selects what no other scope selects

A policy MAY declare at most one residual scope: a scope document with `residual: true` and no selector or exclude fields. Membership SHALL assign the residual scope to a page or file exactly when no other scope selects that item and no vocabulary registry binding classifies it. The public instance's registry storage SHALL count as classified with no scope. The residual scope SHALL never select a directory. Otherwise it SHALL be an ordinary scope that rules, grants, release grants, `default_deny`, organisation caps, connector denied sets and private vocabulary instances name by id. Membership SHALL remain a function of the item, its path and the compiled policy. A policy without a residual scope SHALL produce exactly its previous membership. The compile SHALL refuse a residual document with selector or exclude fields, a second residual scope, or a non-boolean `residual`. When the connector boundary protects the residual scope, its pinned document SHALL include `residual`.

#### Scenario: An unclassified page is withheld from an unnamed audience
- **WHEN** a residual scope declares `default_deny` and an audience that no rule names reads a page that no other scope selects
- **THEN** the page is answered as a missing page, and the owner receives it in full

#### Scenario: Classification moves a page out of the residual scope
- **WHEN** the owner adds a scope that selects a residual page
- **THEN** the next decision for that page uses the new scope and not the residual scope

#### Scenario: A fenced connector and an opted-in connector
- **WHEN** one client's denied set lists the residual scope and another client's does not
- **THEN** the first receives no unclassified page from any read, search, recall or recent-context door, and the second receives them

#### Scenario: Vocabulary and folders stay available
- **WHEN** a fenced connector interprets pages or browses a folder that holds pages it may see
- **THEN** public vocabulary overlays and history are admitted, and the folder is listed

#### Scenario: A vault without a residual scope
- **WHEN** a policy declares no residual scope
- **THEN** scope membership is unchanged

#### Scenario: A class scope leaves the residual scope in place

- **WHEN** a policy declares a residual scope and a class scope, and a page that no other scope selects holds that class
- **THEN** the page belongs to both the class scope and the residual scope, because a class scope's match does not count as selection

### Requirement: A restricted read equals the vault without the pages withheld from the reader

In store mode, a read by a caller that a filter applies to SHALL return the result that the same read returns for that caller on the vault with the caller's withheld pages removed. A withheld page is a page that the read neither shows nor turns into a notice. The only differences SHALL be seven effects, four exceptions and the listing exception, each named in the scenarios. An unfenced owner sees none of the seven effects. A fenced owner is a filtering caller and sees them.

#### Scenario: A withheld page does not take a candidate slot

- **WHEN** a restricted caller runs `find` and many withheld pages match the query better than any released page
- **THEN** the caller receives the released pages that the same read returns on the vault without the withheld pages
- **AND** no withheld page uses a slot that a released page could fill

#### Scenario: A match through a withheld child does not rank

- **WHEN** in store mode a restricted caller runs `find`, and a page that the caller may see matches the query only through the text of a withheld child, such as a video whose only match is its withheld scene frame
- **THEN** the page does not rank, as on the vault without the withheld pages
- **AND** the result does not show that the withheld child matched

#### Scenario: A graph hop through a withheld page breaks the path

- **WHEN** a restricted caller reads a neighbourhood in which the only route between two released pages crosses a withheld page, or an edge that a withheld page authored
- **THEN** the result holds neither the withheld page nor that edge
- **AND** the two released pages are not joined through it

#### Scenario: A deadline cut refuses and serves no partial result

- **WHEN** a time deadline cuts a restricted caller's read before it completes
- **THEN** the read refuses with a retry outcome
- **AND** no partial result reaches the caller, so the served content never depends on withheld rows

#### Scenario: A page with a pending derivation is absent

- **WHEN** a page's derivation is pending and a filtering caller reads
- **THEN** the page is absent until it is derived, with no notice
- **AND** under a class policy, the items that would gain a class from it are absent with it

#### Scenario: An inheriting page waits for its row

- **WHEN** a release upgrade, a policy-document edit or a source edit leaves a part's or frame's row stale
- **THEN** the page is absent for filtering callers until the pass re-derives it
- **AND** the stale route never evaluates it

#### Scenario: A sensitivity policy makes every page wait

- **WHEN** a release upgrade or a policy-document edit moves the epoch under a class policy
- **THEN** each page waits only for its own proof: a simple page takes the stale route with its stored effective classes, and an item with unproven lineage is absent until the store proves it
- **AND** a page that was derived while the policy was blocked stays absent after recovery until the pass derives it

#### Scenario: Unsettled lineage refuses and serves no partial result

- **WHEN** under a class policy the store cannot prove lineage for the vault, and a filtering caller reads
- **THEN** the read refuses with the retry outcome and serves no partial result
- **AND** a write's reply filter withholds every item instead of refusing

#### Scenario: An unresolved page is absent for up to ten minutes

- **WHEN** a page's access cannot be resolved for a moment and a filtering caller reads
- **THEN** the page is absent until the pass retries it, within ten minutes
- **AND** today's per-path chain recovers on the next request, so this is a named difference

#### Scenario: Governance inspection treats a withheld path as missing

- **WHEN** in store mode a non-owner uses `explain` or `simulate` for a path withheld at no disclosure, for any reason, and again after the path is deleted
- **THEN** both requests receive the same error class and text
- **AND** a path with a terminal `release_reason` stays inspectable, and owner inspection is unchanged

#### Scenario: A whole-vault maintenance pass is the owner's

- **WHEN** in store mode a filtering caller runs a maintenance mode whose report or plan id reduces every page (`fix`, `backfill-ids` or `reconcile`)
- **THEN** it receives the owner-only refusal that an audit receives, decided before anything is read

#### Scenario: An adoption scan refuses only its whole-vault census

- **WHEN** in store mode a filtering caller requests a scan-only adoption report
- **THEN** the scan returns its filtered overview and the owner-only refusal in its `semantic_census` field
- **AND** the scan does not run the semantic census

#### Scenario: Four cases stay exceptions

- **WHEN** a filtering caller reads a bridge, a pending identity duplicate, or a derived name mention of a name that matches a released page and a withheld page, or a filtering writer's write-path check meets a withheld page
- **THEN** the bridge discloses its abstraction of withheld sources as it does today, the duplicate follows today's identity rule, the name mention counts as ambiguous for every caller, and the write-path check sees the withheld page and refuses a colliding spelling
- **AND** these four, with the listing exception below, are the exceptions to the rule above

#### Scenario: A restricted listing leaves out entries it cannot tie to a released page

- **WHEN** a filtering caller reads a generated listing that holds an entry naming no page (such as a moved page), an entry naming a folder that holds only withheld pages, or a `log.md` entry for a withheld page
- **THEN** the listing omits each such entry, although the vault without the withheld pages could still show it
- **AND** this is the listing exception: a listing entry is free text that the store cannot tie to a released page, and an append-only log keeps entries that deleting a page would not remove, so the restricted listing errs toward leaving such entries out

### Requirement: No caller verdict is stored

A store-mode read SHALL NOT store a caller's verdict, level, grant or view in the store or in a connection that another request can borrow. An in-process memo of a decision SHALL be allowed only when its key covers every input that the decision reads. Under a class policy, a kept or published verdict SHALL key on the lineage stamp, which moves when an item's effective classes change without a change to its bytes.

#### Scenario: A request ends

- **WHEN** a restricted request ends
- **THEN** the store holds no row for that caller
- **AND** the next request on the same connection builds its own admitted view

#### Scenario: A memo keys on every input

- **WHEN** a grant, a policy, a tombstone or a page changes after a memoized decision
- **THEN** the changed input is part of the memo's key, so the memo does not answer
- **AND** the decision is evaluated again

## ADDED Requirements

### Requirement: A scope may select items by sensitivity class

A scope document MAY hold a `sensitivity` selector, a list of sensitivity class keys compared in registry token form. A scope that holds it SHALL hold no other selector, and an `exclude` mapping SHALL NOT name it. The selector SHALL compile only for a store-mode vault. A class scope SHALL only restrict: placement tests SHALL compare scope sets without class scopes, and a writer's own new bytes SHALL be placed without class input.

#### Scenario: A class scope compiles in token form

- **WHEN** a store-mode vault's scope document holds `sensitivity: [Health]`
- **THEN** the policy compiles and the scope selects items whose effective classes hold `health`

#### Scenario: An unknown class key refuses the compile

- **WHEN** a scope document names a class key that the vault's sensitivity-class registry does not hold
- **THEN** the compile refuses with an error that names the registered keys

#### Scenario: A class scope with another selector refuses

- **WHEN** a scope document holds `sensitivity` beside `tags`, or an `exclude` mapping names `sensitivity`
- **THEN** the compile refuses and names the field

#### Scenario: A file-mode vault refuses the selector

- **WHEN** a vault that is not in store mode compiles a scope with `sensitivity`
- **THEN** the compile refuses with an error that names the store

#### Scenario: A detector class selector names a sensitivity class

- **WHEN** a `classes` selector names a key that the sensitivity-class registry holds
- **THEN** the compile succeeds with a warning that points to the `sensitivity` selector

#### Scenario: A confined writer keeps a new labelled page

- **WHEN** under a class policy a confined writer saves a new page labelled with a class it may not read, in a folder it may write
- **THEN** the write is not refused for the class
- **AND** the writer still cannot overwrite, move or trash an existing page whose classes withhold it
