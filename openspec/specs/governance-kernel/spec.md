# governance-kernel Specification

## Purpose
Define the governance kernel: policy authored as strict YAML under `Knowledge Base/_Governance/`, compiled with fingerprints, with scope membership evaluated at query time and a pure, order-free evaluator mapping item scopes, audience, purpose and grants to a disclosure ceiling. Records and Planning authorization precedes reduction, egress and receipts are content-safe, and sync conflict copies refuse policy compilation.

## Requirements

### Requirement: Canonical policy source in the vault

Governance policy SHALL be authored as strict YAML documents under
`Knowledge Base/_Governance/` — `scopes/*.yaml`, `rules/*.yaml`, `grants/*.yaml` —
one document per file, each carrying an immutable ULID `id` and
`governance_version: 1`. These documents SHALL remain the canonical reviewable
authoring workspace and history, but mutable workspace bytes SHALL be pending source
input and MUST NOT become active enforcement authority merely because they were
created, edited, renamed, conflicted, or deleted.

Runtime enforcement authority SHALL be exactly one `active_governance_tuple` in the
private no-follow `Knowledge Base/.governance.sqlite` activation store. Its value SHALL
be exactly `(policy_generation_id, policy_fingerprint, projector_schema_version,
catalog_generation)`, and no separately active policy pointer, catalog pointer,
projector selector, raw index, graph, or cache may override it. Every policy generation
SHALL retain the exact ordered source-document bytes and source fingerprint from which
its canonical compiled bytes and fingerprint were derived; every catalog generation and
projection namespace it names SHALL be immutable and independently verifiable.
Historical generations SHALL be append-only.
The exact v4 tuple-publication kind registry SHALL be `migration`, `policy`, `catalog`,
and `attachment-clone`. An authenticated offline clone publication SHALL retain the
complete active policy/projector/catalog tuple and immutable history, while one exclusive
transaction changes the activation-store/logical-vault identity, increments the
activation epoch, recomputes the activation digest, invalidates all copied session-derived
authority, preserves copied receipt evidence while atomically starting a fresh target
receipt instance/genesis head/label secret, and appends the predecessor-bound
`attachment-clone` row. No other
publication kind may change logical-vault or activation-store identity.

The protected external cell registry SHALL carry a monotonic `governance_enrolled` flag
and, after irreversible enrollment, the expected
`(activation_store_id, activation_epoch, activation_state_digest)`. Serving SHALL require
exact registry/store/active-tuple parity. `activation_state_digest` SHALL be
`SHA-256("exomem.activation-state.v1\\0" || JCS(value))`, where RFC 8785 `value` contains
exactly logical-vault id, immutable activation-store id, monotonic activation epoch,
policy generation id/fingerprint/immutable-row digest, projector schema version, catalog
generation/immutable-descriptor digest, and projection-namespace identity.
`_Governance/`, the activation store and its
WAL/SHM/journal family, and every registered internal raw/projected index/catalog file
SHALL be excluded structurally from content membership and SHALL never be returned as
knowledge, including to owner/L6 or through non-Markdown classification.

#### Scenario: Policy files are not indexed as content

- **WHEN** a `find`/`ask_memory` query runs on a vault with `_Governance/` policy files
- **THEN** no workspace policy file, compiled generation, or activation-store field
  appears as a hit

#### Scenario: Unknown workspace version remains pending and fails closed

- **WHEN** a workspace policy file declares an unrecognized `governance_version` or
  carries an unknown field
- **THEN** prospective compilation refuses with a clear owner finding, the immutable
  active tuple is not changed, ordinary content serving fails closed until workspace
  repair, and the invalid bytes do not become authority

#### Scenario: Direct workspace edit is not publication

- **WHEN** an external editor changes a valid `_Governance` document without a reviewed
  `govern_memory` commit
- **THEN** the active tuple and effective policy/catalog remain unchanged and owner
  diagnostics report the valid workspace as pending next-generation input

#### Scenario: Corrupt activation authority does not fall back to workspace

- **WHEN** the external enrollment record, activation store identity/epoch/digest,
  active tuple, named policy/catalog row, projection namespace, schema version, or
  no-follow store identity cannot be verified
- **THEN** enforcement fails closed and neither mutable workspace bytes nor another
  historical generation/catalog or cached last-good/OPEN object is selected implicitly

#### Scenario: Enrolled workspace deletion stops serving

- **WHEN** `governance_enrolled=true` and `_Governance` is deleted, unreadable,
  conflicted, symlinked, or unparsable while the process is stopped or running
- **THEN** restart and warm-process reads both fail closed; the active tuple remains
  immutable but is not served until owner repair

#### Scenario: Clone identity changes without relabeling policy or catalog

- **WHEN** an authenticated offline clone transaction creates a new logical vault from
  one verified exact-v4 copy
- **THEN** the active policy generation, projector version, catalog generation,
  immutable rows, and namespace remain byte-identical while the new activation identity,
  epoch/digest, session invalidation, fresh receipt append identity, and predecessor-bound
  `attachment-clone` publication commit atomically; copied receipt rows remain historical
  and source/clone cannot append under one shared instance

#### Scenario: Unknown version fails closed

- **WHEN** a policy file declares a `governance_version` the kernel does not
  recognize, or carries an unknown field
- **THEN** the compile fails closed with a clear finding and the last good policy
  remains in effect

### Requirement: Fingerprinted compile with empty-policy fast path

The kernel SHALL distinguish a workspace source fingerprint from the active compiled-
policy fingerprint. A prospective source fingerprint SHALL change whenever any policy
file byte changes, including timestamp-preserving replacement. The active policy
fingerprint SHALL change only when one complete immutable generation is atomically
selected in the complete active tuple. Only a fresh authenticated external-registry
record with `governance_enrolled=false`, null expected activation tuple, and no
`_Governance` or registered internal activation artifact MAY return the cached OPEN
singleton with stable `missing` fingerprint. Absence of files alone is never proof.
Once enrollment begins it is irreversible: a reviewed empty policy is an enrolled
governed generation, and missing/corrupt workspace/store/tuple state is BLOCKED rather
than OPEN.

Every user-visible prospective compile SHALL bind one stable live authoring snapshot.
It SHALL capture the exact workspace byte map and source fingerprint, conflict-set
digest, pending-authoring guard generation, no-follow regular-file identities, current
active policy/projector/catalog tuple, prospective canonical compiled bytes and target
fingerprint, and affected membership manifest. Conflict and identity probes SHALL run
before and after reading; an unstable, conflicted, aliased, symlinked, or non-regular
workspace SHALL return no reviewable target. A pure document compiler MAY be used
without live probes only for bytes already pinned by immutable generation, proposal,
journal, or receipt evidence.

Commit SHALL revalidate the proposal's complete expected active tuple and affected
membership, build the exact target-policy projection namespace for the expected catalog,
then use one SQLite `BEGIN IMMEDIATE` transaction to insert the complete append-only
target generation and compare-and-swap `active_governance_tuple` to `(target policy
generation/fingerprint, target projector version, expected catalog generation)`. Tuple,
receipt activation state, store-side activation epoch/digest, and ready namespace
reference SHALL commit atomically. The protected external registry SHALL then
compare-and-swap its expected tuple to those exact committed values; serving during any
mismatch SHALL be BLOCKED, and recovery may acknowledge only the receipt-proven committed
tuple. Active readers SHALL snapshot the tuple once and use only its
policy generation, immutable catalog, and exact projection namespace for the whole
request. The committed tuple transaction SHALL be the authority-publication
linearization point; a pre-write filesystem comparison, workspace mirror, independently
mutable catalog pointer, or cache SHALL NOT be treated as activation.

Every content create/edit/delete and companion mutation SHALL stage a complete immutable
next catalog plus all required raw/projected lanes for the expected policy/projector,
then CAS the same active tuple from that expected policy to the next catalog generation.
Policy commits SHALL CAS the catalog they reviewed; content/companion commits SHALL CAS
the policy they reviewed. A race SHALL have one tuple winner and one stale refusal/retry,
never an active policy/catalog pairing lacking its exact namespace. A held artifact or
companion identity/hash that differs from its active catalog row before publication SHALL
fail content-free as stale/warming and MUST NOT be served through the prior projection.

Writing the reviewed documents back to `_Governance` SHALL be a separate mirror under a
cooperative writer fence, with held-parent no-follow traversal and descriptor-identity
checks against the exact captured workspace identities. An observed byte or identity
drift SHALL refuse the mirror and leave those bytes pending next-generation input with
owner-only conflict/parity diagnostics; they SHALL NOT alter the immutable reviewed
generation or become active. Direct OS-owner mutation is outside the cooperative writer
fence. Mirror failure
alone need not abort an otherwise exact tuple transaction. Recovery SHALL derive source/
generation parity from the immutable source byte map, never from a fresh workspace walk,
and SHALL fail closed rather than select mutable or historical bytes when the active tuple
or external expected activation digest cannot be verified.

Only canonical policy YAML beneath `scopes`, `rules`, or `grants` is mutable mirror
input. A canonical safe non-operational companion captured in the reviewed workspace is
immutable pass-through only: its exact path-to-bytes map must equal the target before
planning or replay, and it produces no mirror effect or authority change.

#### Scenario: Empty policy short-circuits

- **WHEN** the protected external registry proves `governance_enrolled=false` with a
  null expected activation tuple and no `_Governance` or internal activation artifact
- **THEN** it returns the OPEN singleton without opening the governance sidecar,
  and any decision resolves to full disclosure (L6)

#### Scenario: Missing enrollment proof is not empty policy

- **WHEN** the external registry is missing, stale, corrupt, unreachable, says enrolled,
  or contradicts on-disk workspace/store state
- **THEN** the kernel returns BLOCKED and never enters the OPEN singleton

#### Scenario: Timestamp-preserving edit still invalidates

- **WHEN** a policy file's content changes but its mtime is preserved
- **THEN** the next prospective workspace source fingerprint changes while the active
  generation and effective policy remain unchanged until reviewed publication

#### Scenario: Conflicted copy refuses compile

- **WHEN** a supported conflict-copy policy sibling is present
- **THEN** prospective compile refuses, the active generation remains in effect, and the
  workspace conflict is reported for resolution

#### Scenario: Prospective compile refuses a live conflict

- **WHEN** a conflict copy exists before prospective policy documents are overlaid
- **THEN** prospective compilation refuses with the same conflict identity commit would
  validate and returns no reviewable target

#### Scenario: Concurrent live change invalidates prospective acquisition

- **WHEN** live policy bytes, the conflict set, or the pending authoring guard changes
  between the prospective compiler's before and after probes
- **THEN** the compile refuses as unstable and does not return a mixed snapshot

#### Scenario: Commit is bound to reviewed base and target

- **WHEN** any active tuple component, affected membership, stored target bytes, target
  fingerprint, or required projection-namespace readiness differs from the proposal at
  the tuple transaction
- **THEN** compare-and-swap refuses as stale, selects no target, and requires a fresh
  proposal unless receipt recovery already proves that exact transaction committed

#### Scenario: Observed workspace drift remains pending

- **WHEN** held-parent/descriptor checks observe a reviewed policy target changed after
  the last preflight probe but before or after the active-tuple transaction
- **THEN** the mirror refuses, the exact reviewed generation may activate if its active-
  base and membership checks still pass, and the observed bytes remain pending with a
  source/generation divergence diagnostic. Direct OS-owner mutation outside cooperative
  fencing is outside the cooperative writer fence

#### Scenario: Competing policy publication has one winner

- **WHEN** two reviewed commits compare-and-swap from the same active tuple
- **THEN** one tuple transaction may commit and the other refuses stale; no reader sees
  a hybrid generation and neither commit overwrites the other's immutable row

#### Scenario: Active tuple transaction is the concurrency cut

- **WHEN** the complete immutable target, receipt activation state, and ready projection
  namespace commit with the active-tuple compare-and-swap
- **THEN** that SQLite transaction is the publication linearization point and every
  request observes either the complete predecessor tuple or complete target tuple

#### Scenario: Policy and content publication race has one tuple winner

- **WHEN** a policy commit expecting catalog C races a content create, edit, delete, or
  companion commit expecting policy P from the same active tuple
- **THEN** exactly one complete tuple CAS commits; the loser refuses/rebuilds against the
  winner, and no reader sees P-next with an old projection or C-next under an old policy

#### Scenario: Reader never joins independently sampled generations

- **WHEN** policy, projector, or catalog publication occurs during a retrieval request
- **THEN** the request uses one previously snapped active tuple and never combines a
  newly sampled policy, graph, raw index, projected index, or catalog with it

#### Scenario: Recovery compiles only pinned bytes

- **WHEN** recovery invokes the pure document compiler
- **THEN** every input byte and target fingerprint comes from the operation's durable
  immutable generation/journal/receipt evidence rather than a new unguarded workspace
  walk

#### Scenario: Direct-source migration initializes one authority

- **WHEN** a v3 vault with valid live YAML is migrated under the cooperative whole-tree
  writer/schema fence
- **THEN** migration first marks external enrollment irreversible, snapshots and
  rechecks those bytes, stores one immutable compiled generation plus catalog descriptor,
  initializes its active tuple atomically, records the exact expected activation
  id/epoch/digest, and serves no v4 request before all authority verifies

### Requirement: Query-time scope membership

Scope membership SHALL be evaluated at query time against an already-parsed Markdown
page or an explicit non-Markdown classification outcome using the scope's selectors
(path globs, projects, tags, types, detector classes, explicit refs) minus its `exclude`
selectors, memoized per immutable content identity and policy fingerprint. In file mode,
membership SHALL NOT be materialized as an index-time table and SHALL NOT add a component
to the deletion/upsert fan-out. In file mode, a policy change SHALL invalidate membership
by fingerprint mismatch.

In store mode, the derivation of a stored page MAY record that page's scope set: the set
of scope ids that select it, computed by this same evaluation, with the membership epoch
it was computed under. The epoch SHALL be a digest of the release version, a scope-set
version, the facts version and the inputs that `membership.subject_inputs` names. The epoch SHALL hold no access-file input. A recorded scope set SHALL answer a request only under its
currency proof. Otherwise only a simple page (one whose admission fact `simple` is 1) whose row fails only the epoch check, under a
policy with no sensitivity selector (a selector over a page's effective sensitivity class, defined by the sensitivity propagation change), SHALL be evaluated from its stored subject. A named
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
- **AND** a simple page is evaluated from its stored subject under a policy with no sensitivity selector, and a part, frame or inheriting page is absent until the re-derivation pass records a scope set under the new epoch
- **AND** under a policy with a sensitivity selector, every page is absent until the pass completes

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

### Requirement: Pure order-free disclosure evaluator

The kernel SHALL expose a pure function mapping `(item scope_ids, audience, purpose,
active grants)` to a disclosure ceiling. It SHALL evaluate each matched scope
independently. For one scope, the standing value is the minimum matching standing rule,
defaulting to L0 when that scope declares default-deny for a non-owner and to L6
otherwise; only grants explicitly bound to that scope may raise that value; matching
organisation caps may then lower it. The item ceiling SHALL be the minimum of those
per-scope ceilings, defaulting to L6 when the item is classified into no scope.

The function SHALL be free of IO beyond its compiled-policy and grant inputs, SHALL be
order-independent (no rule priority), and SHALL treat an undeclared purpose
deterministically: a purpose-conditioned allowance does not apply, while an "outside
purpose" restriction does. A declared purpose MUST NOT produce a result more permissive
than the undeclared result. Active session grants SHALL carry exact scope IDs from their
reviewed membership manifest and policy fingerprint; an unscoped legacy session grant
SHALL NOT participate.

Decision options SHALL compose conservatively per scope rather than overwrite by rule-id
order. The compiler SHALL accept only a closed, versioned option registry. Authored rule
options are exactly bounded provenance-free strings `notice`, `constraint`, `abstract`,
and `bridge`, plus boolean control `suspended`, which is applied before matching and
never enters a decision.
Release-grant options are exactly non-empty canonical `strip_provenance` ref/path lists.
`constraint_source` and `constraint_ambiguous` are derived fields and SHALL NOT be
authorable. There is no authored numeric option in this version. An unknown key, wrong
type, unsafe/oversized value, non-canonical ref/path, custom YAML container/tag, or
non-finite value SHALL be a compile ERROR; it SHALL NOT survive opaquely in `Rule.options`.
`credential_scrubber` is retired and absent from the registry. Every authored spelling
or value, including legacy `false`/`off` and `true`/`on`, SHALL be that same compile ERROR
and require owner-reviewed removal; it SHALL NOT influence a decision or disable the
non-optional terminal scrubber.

Every registered option SHALL have a canonical associative, commutative, and idempotent
meet. Restrictive strip sets SHALL be normalized unions. Content-bearing singletons and
derived release identities/digests SHALL survive only when every contributing tied
operand has the same canonical value; absence or disagreement cannot be filled by a
sibling. Ambiguity SHALL lower below the level that would emit it, and conflicting L1
notices SHALL lower to L0.
The same decision meet SHALL fold tied rules inside a scope, matched scopes, and complete
declared/undeclared purpose decisions. Before the purpose meet, both branches SHALL be
projected to their lower numeric level; the result SHALL be no more informative than
either branch. Equal numeric purpose ceilings MUST NOT select the declared branch or add
any field. A scope grant SHALL change only that scope's ceiling, carry no options, and
SHALL NOT import options from another scope.

#### Scenario: Most restrictive value wins inside one scope

- **WHEN** multiple standing rules, a scope-bound grant, and an organisation rule all
  match one scope
- **THEN** that scope's ceiling is the organisation cap over the grant over the minimum
  standing value, independent of authoring order

#### Scenario: Item ceiling is the minimum across scopes

- **WHEN** an item belongs to scopes A and B whose independently evaluated ceilings are
  L5 and L0
- **THEN** the item ceiling is L0 regardless of document or scope ordering

#### Scenario: Grant cannot cross an overlapping scope

- **WHEN** an item belongs to default-deny scopes A and B and a grant explicitly names
  only A
- **THEN** A may be raised within the grant bounds, B remains L0, and the item remains L0

#### Scenario: Grant explicitly covering every scope can lift each one

- **WHEN** an item's active grant is bound to every matched scope and no organisation cap
  lowers the result
- **THEN** each scope is raised only to its own grant ceiling and the item receives the
  minimum raised value

#### Scenario: Default is full disclosure

- **WHEN** an item is classified into no scope for a given audience
- **THEN** the ceiling is full (L6)

#### Scenario: Undeclared purpose is deterministic

- **WHEN** a rule allows an item only for purpose P and no purpose is declared
- **THEN** the allowance does not fire; and an "outside P" restriction does fire

#### Scenario: Equal-level purpose cannot add an option

- **WHEN** the declared and undeclared purpose branches both resolve to L3 but only the
  declared branch supplies an abstract, notice, bridge, or release identity
- **THEN** the final decision retains none of those additional fields and is no more
  informative than either branch

#### Scenario: Session grant without scope identity is refused

- **WHEN** a legacy active session-grant row contains item paths but no exact reviewed
  scope binding
- **THEN** it contributes no ceiling and the caller must obtain a fresh authorization

#### Scenario: Tied scope constraints do not use last-write-wins

- **WHEN** two matched scopes both resolve to L2 but provide different canonical
  constraints
- **THEN** the item is lowered to L1, neither constraint is emitted, and reversing rule
  IDs or document order changes nothing

#### Scenario: Conflicting notices fail below notice

- **WHEN** two matched scopes tie at L1 with different notice text
- **THEN** the item resolves to L0 rather than selecting either notice

#### Scenario: Restrictive and permissive options compose conservatively

- **WHEN** overlapping operands contribute different strip sets or content singletons
- **THEN** strips are unioned and singleton absence/disagreement cannot add content

#### Scenario: Legacy scrubber option refuses compile

- **WHEN** any rule in a candidate workspace carries `credential_scrubber`, including
  legacy on/off or boolean syntax
- **THEN** prospective compilation returns an ERROR, the active compiled generation stays
  selected, and the owner must review removal of the field

#### Scenario: A raised sibling cannot import options

- **WHEN** a grant raises scope A to a level with a bridge while overlapping scope B
  remains lower or supplies a conflicting bridge
- **THEN** A's grant does not overwrite B's options and the final item projection uses
  the conservative item-level result

#### Scenario: Option meet is independent of order and grouping

- **WHEN** the same tied rules, scopes, and purpose branches are folded through every
  permutation and parenthesization, including absent/conflicting singleton values
- **THEN** every result has the same canonical level/options and satisfies commutativity,
  associativity, idempotence, and information no greater than every operand

#### Scenario: Unknown or untyped option refuses compilation

- **WHEN** a rule authors an unregistered option, a compiler-owned derived key, a custom
  YAML container/tag, an invalid boolean spelling, or an unsafe content string
- **THEN** compilation emits an ERROR and no decision can preserve or order-merge the value

#### Scenario: Most restrictive standing rule wins, a grant lifts it, org caps all

- **WHEN** multiple standing rules, a grant, and an org rule all match an item
- **THEN** the ceiling is the org cap applied over the grant applied over the
  minimum standing rule, independent of the order the rules were authored

### Requirement: Collection and record authorization precedes reduction
Every Records discovery, read, structured query, pagination total, aggregate, profile, rendered view, export-shaped response, template return, graph/reference expansion, and mutation receipt SHALL pass the existing governance and release boundary at the correct source or item granularity. Structured Records operations SHALL require `LEVEL_FULL` (L6) for every artifact whose complete values, hashes, or contents contribute to the response; the existing L5 excerpt floor SHALL NOT authorize full rows or reductions. A below-L6 collection or item SHALL behave as missing to the structured operation. Authorization SHALL occur before any public count, cap, sort, parse, ambiguity decision, snapshot, grouping, latest selection, min/max, sum/average, distinct set, profile, pagination, or observed-state reduction is computed.

#### Scenario: Withheld items do not affect aggregate
- **WHEN** a file-per-item collection contains both released and withheld record files
- **THEN** filtering by release decision occurs before totals or aggregates and no withheld value affects the result

#### Scenario: Withheld collection is indistinguishable from absent
- **WHEN** the collection manifest or sole canonical log/dataset is below L6 for a structured Records operation
- **THEN** Records reads and queries use the same public missing shape as a nonexistent collection

#### Scenario: Excerpt permission cannot authorize full Records values
- **WHEN** a caller has L5 but not L6 permission for a manifest, source, item, or template
- **THEN** `record_memory` does not return its complete rows, hashes, contents, aggregates, or existence while ordinary recall may still apply its existing excerpt projection independently

#### Scenario: UUID discovery hides withheld duplicates
- **WHEN** UUID resolution encounters both releasable and withheld candidate manifest paths
- **THEN** each path is authorized at L6 before identity-bearing content is parsed, internal raw-walk safety caps remain content-free, public candidate caps and ambiguity are computed only among authorized candidates, and withheld candidates remain indistinguishable from absence

#### Scenario: Hidden link targets cannot create public ambiguity
- **WHEN** an authorized Record link has a bare wikilink title or stable memory identifier that collides with a withheld page
- **THEN** candidate paths are authorized before their titles or identifiers are parsed, and adding or removing the withheld collision cannot change the projected public Record response

#### Scenario: Aggregate cannot reveal concealed rows
- **WHEN** rows that would be withheld contain an extreme value or unique category
- **THEN** count, min/max, latest, distinct, profile, progress, and pagination metadata reveal no contribution from those rows

### Requirement: Governance granularity follows canonical representation
Canonical source and template paths SHALL be governed vault-relative paths resolved without symlink escape. For one-file-per-item storage, the adapter SHALL receive an immediate path-authorization callback and SHALL authorize each candidate at L6 before it can affect public file/byte counts, caps, ordering, parsing, diagnostics, identity ambiguity, source versions, continuation snapshots, or reductions. Internal raw-walk bounds remain fail-closed and reveal no count. Authorized-only snapshots SHALL mean a hidden-only edit does not invalidate a caller's continuation. For a chronological log or dataset, the canonical file SHALL be the first-delivery governance boundary and all contained items SHALL share its release classification. Collections requiring mixed sensitivity SHALL use separately governed item files or collections until explicit row-level policy exists.

#### Scenario: Log is authorized as one canonical artifact
- **WHEN** a log-backed collection is queried
- **THEN** Exomem authorizes the manifest and log path before parsing any block and does not claim unsupported per-row secrecy inside that file

#### Scenario: Item files can have mixed release decisions
- **WHEN** a file-per-item collection contains paths in different governed scopes
- **THEN** only authorized item files reach filter, sort, pagination, aggregate, or view computation

#### Scenario: Hidden malformed item is not parsed
- **WHEN** a below-L6 item is malformed or would exceed a public released-item cap
- **THEN** the structured result is identical to that item being absent and the hidden file cannot cause a parse error, ambiguity, count, continuation change, or public-cap exhaustion

#### Scenario: Mixed-release collection mutation refuses
- **WHEN** a caller can read only a subset of a file-per-item collection and requests append or update
- **THEN** mutation refuses without publishing because an authorized-subset snapshot cannot safely substitute for the full canonical container CAS hash

### Requirement: Records egress and receipts remain content-safe
Records responses SHALL use default-deny typed envelope projectors per response shape rather than allowlisting an arbitrary nested `rows` value. Ordinary schema values require L6; schema-declared links, Planning descriptors, template targets, provenance, paths, identities, hashes, history, conflicts, continuations, counts, and aggregates SHALL be recursively projected before they can reach reduction or rendering. Errors and receipts SHALL not echo withheld values, template contents, plan titles, record bodies, or sensitive identifiers beyond their authorized projection.

Mutation authorization and disclosure SHALL run through a precommit hook inside the guarded Records mutation, after the final canonical re-read and target resolution but before `batch_atomic_write`. Failure SHALL leave canonical files and activity history untouched. A successful authorization receipt records the disclosure decision, not a false claim that later publication committed; no fallible postcommit disclosure step may turn a committed mutation into an apparent refusal. Governance receipts, activity events, operational journals, and terminal mutation receipts remain distinct.

#### Scenario: Stale refusal leaks no current item content
- **WHEN** an unauthorized or stale update is refused
- **THEN** the response provides a bounded remediation and safe hashes/identifiers only at the caller’s release level

#### Scenario: Mutation receipt names authorized affected paths
- **WHEN** a Records mutation commits
- **THEN** the terminal receipt includes only the authorized collection/item/path metadata and records disclosure outcomes through the existing receipt system

#### Scenario: Disclosure failure precedes publication
- **WHEN** the precommit governance or receipt hook refuses or fails
- **THEN** no canonical item, manifest audit head, or activity event is published

#### Scenario: Publication failure does not forge governance commit evidence
- **WHEN** precommit disclosure succeeds but guarded publication later rolls back
- **THEN** the governance receipt records only the authorization attempt and does not claim that the Record mutation committed

### Requirement: Guarded Fallback Never Serves An Open Policy

OPEN SHALL be returned only from a fresh authenticated external cell-registry record
that proves `governance_enrolled=false`, carries a null expected activation tuple, and
agrees with absence of `_Governance` and every registered activation-store artifact.
File absence, a cached empty compile, a process-local last-good value, or an old
`missing` fingerprint SHALL NOT establish never-governed state.

The first governance enrollment SHALL durably and irreversibly set
`governance_enrolled=true` before creating workspace/store state. Thereafter every load
SHALL verify the expected activation store id, monotonic epoch, activation digest, active
policy/projector/catalog tuple, immutable policy/catalog rows, ready projection namespace,
and valid workspace. A valid pending workspace edit or authoring guard may continue to
serve that verified tuple, but missing/corrupt/conflicted workspace or authority state
SHALL return BLOCKED. It MUST NOT serve OPEN, a historical tuple, mutable YAML, or an
in-process last-good fallback.

#### Scenario: First enrollment crash cannot reopen

- **WHEN** irreversible external enrollment commits and the process crashes before the
  workspace, activation store, generation, or active tuple is complete
- **THEN** warm and cold readers return BLOCKED and never the OPEN singleton

#### Scenario: Cached open does not survive enrollment

- **WHEN** one process cached OPEN before external `governance_enrolled` became true
- **THEN** its next content request revalidates the external record and refuses OPEN even
  if all enrolled on-disk state was deleted while the process was stopped

#### Scenario: Valid pending source keeps one verified authority

- **WHEN** an enrolled vault has a syntactically valid direct workspace edit or an
  authoring guard pending while registry/store/tuple parity remains exact
- **THEN** readers use the single verified active tuple; the pending source neither
  activates nor causes a historical/OPEN fallback

#### Scenario: Missing or corrupt enrolled state is always blocked

- **WHEN** the workspace, activation store, active tuple, named policy/catalog generation,
  projection namespace, or external expected identity/epoch/digest is deleted, corrupted,
  aliased, stale, or unavailable before restart or during a warm process
- **THEN** every content-returning surface fails closed with the content-safe BLOCKED
  floor until explicit owner repair restores exact parity

#### Scenario: Warm and cold processes agree

- **WHEN** the same enrolled fault or in-progress activation is observed by a process
  that previously served OPEN/another tuple and by a fresh process
- **THEN** both derive authority from the same external record plus active tuple and make
  the same non-OPEN disclosure decision

#### Scenario: a pending mutation on a previously ungoverned vault fails closed

- **WHEN** a vault's policy has previously loaded as the empty open singleton, an authoring
  guard is subsequently pending, and a content read arrives
- **THEN** the loader returns a blocked policy carrying the guard finding
- **AND** the returned policy is not empty, so no caller takes the open fast path
- **AND** every content-returning surface withholds rather than releasing at full level

#### Scenario: the cache refuses to retain an open compile

- **WHEN** a load resolves to the empty open singleton with no error findings
- **THEN** the last-good cache for that vault is left unchanged
- **AND** a later guarded load for the same vault does not return an empty policy

#### Scenario: a governed last-good compile is still served through the guard

- **WHEN** a vault has previously loaded a successfully compiled policy and an authoring
  guard is then pending
- **THEN** the loader returns that compiled policy with the guard finding appended
- **AND** its scopes, rules and grants are unchanged

#### Scenario: two processes agree during activation

- **WHEN** a policy mutation is pending and the same content read is issued from a process
  that has served the vault since before governance existed and from a freshly started
  process
- **THEN** both return a policy that is neither empty nor open
- **AND** the disclosure decision for a given item and audience is identical in both

### Requirement: Sync Conflict Copies Refuse Policy Compile

Mutable `_Governance` documents SHALL be pending authoring input, not policy authority.
Conflict-copy detection SHALL nevertheless recognize every supported synchronizer form,
including the parenthesized Obsidian marker and hyphenated sync-conflict marker, across
prospective policy discovery, held-handle workspace walks, mirrors, and the receipt tree.
A recognized workspace conflict SHALL make the enrolled workspace invalid: prospective
compile and every authoring operation refuse, and ordinary content serving fails closed
until repair. It SHALL NOT select either copy, synthesize a document set, or fall back to
OPEN, mutable YAML, or a historical policy.

Creating, editing, or deleting an ordinary conflict-free YAML document directly SHALL
change pending source only. In particular, deleting a grant document does not revoke
the grant in the active tuple. Revocation becomes effective only when a reviewed commit
stores the exact resulting immutable generation and atomically publishes it in the
complete active tuple. A conflict copy of a deleted or retained grant cannot restore,
remove, or otherwise change active authority.

#### Scenario: Direct deletion is pending rather than revocation

- **WHEN** an external editor deletes an active grant's conflict-free workspace document
- **THEN** the active tuple and grant remain unchanged, diagnostics show pending deletion,
  and revocation requires a reviewed commit of the new immutable generation

#### Scenario: Conflict copy of deleted grant changes no authority

- **WHEN** a synchronizer lands a conflict copy of a deleted grant
- **THEN** prospective compile and content serving fail closed, the active tuple is not
  changed, and the conflict copy neither restores nor revokes the grant

#### Scenario: Original plus conflict refuses before duplicate-id compile

- **WHEN** an ordinary policy document and its recognized conflict copy are both present
- **THEN** acquisition refuses at conflict detection before duplicate-id compilation and
  no reviewable target is returned

#### Scenario: Receipt-tree conflict cannot fork evidence

- **WHEN** a recognized conflict copy appears inside the per-machine receipt tree
- **THEN** receipt append and dependent authoring fail closed and the hash chain is not
  extended from either conflicted record

#### Scenario: Ordinary similarly named document is only pending input

- **WHEN** a document contains neither registered conflict marker and the workspace is
  otherwise valid
- **THEN** it participates in a stable prospective snapshot without becoming active
  until the reviewed active-tuple transaction commits

#### Scenario: a sync conflict copy of a deleted grant does not restore access

- **WHEN** a grant document is deleted to revoke access and the synchronisation tool later
  lands a conflict copy of that grant under a sync-conflict filename
- **THEN** the compile is refused with a conflict finding
- **AND** the revoked grant does not take effect
- **AND** the previously compiled governed policy continues to be served

#### Scenario: a sync conflict copy alongside its original is a conflict, not a duplicate

- **WHEN** a policy document and a sync-conflict copy of it are both present
- **THEN** the load is refused as a conflict before duplicate-identifier compilation is
  attempted
- **AND** the refusal does not fall back to a policy weaker than the last good governed one

#### Scenario: a sync conflict copy in the receipt tree does not fork the chain

- **WHEN** a sync-conflict copy appears inside the per-machine receipt tree
- **THEN** the conflict is detected and receipt append fails closed
- **AND** the hash chain is not extended from the conflicted record

#### Scenario: an ordinary policy document with a similar name still compiles

- **WHEN** a policy document has a name that contains neither conflict marker
- **THEN** it compiles normally
- **AND** no conflict finding is emitted

### Requirement: A Conflict Copy Refuses Policy Authoring While Reads Continue

Every governance-authoring operation SHALL refuse while a recognized conflict copy is
present under the governance workspace or receipt tree. The refusal SHALL occur before
proposal reservation, generation insertion, mirror, journal/marker allocation, receipt
append, or active-tuple mutation; pre-existing activation-store state SHALL remain
byte-for-byte unchanged.

"Reads continue" SHALL mean the service still returns the registered content-safe
fail-closed response and owner-only conflict diagnosis rather than crashing or guessing.
Because an enrolled conflicted workspace is corrupt trusted input, ordinary content
reads MUST NOT serve OPEN or the active generation until the conflict is resolved. Once
resolved, the existing active tuple may serve again if every external/store/workspace
integrity check passes; the newly resolved workspace remains pending and cannot activate
without a reviewed commit.

#### Scenario: Authoring refusal creates no new state

- **WHEN** a conflict copy is present and any governance-authoring operation is invoked
- **THEN** it returns the distinct content-safe conflict code and creates no proposal,
  generation, receipt, marker, mirror, or tuple update

#### Scenario: Content reads fail closed without guessing

- **WHEN** the same enrolled vault receives a content read while its workspace conflict
  exists
- **THEN** the response is the common BLOCKED/missing floor, not OPEN, a selected conflict
  branch, mutable YAML, or an unverified last-good object

#### Scenario: Resolving conflict restores review but not publication

- **WHEN** every conflict copy is removed and workspace/store/external parity verifies
- **THEN** the existing active tuple may serve and authoring may propose again, but the
  resolved bytes become authority only after a reviewed tuple commit

#### Scenario: authoring is refused while a conflict copy is present

- **WHEN** a conflict copy is present under the governance tree and any authoring
  operation is invoked
- **THEN** the operation is refused with a distinct conflict code
- **AND** no policy document, sidecar row, receipt or marker is created

#### Scenario: reads continue to serve the last good policy

- **WHEN** the same vault serves a content read while that conflict copy is present
- **THEN** the last good compiled policy is applied
- **AND** the read is not floored to the most restrictive level

#### Scenario: resolving the conflict restores authoring

- **WHEN** the conflict copy is removed and an authoring operation is retried
- **THEN** the operation proceeds normally

### Requirement: A Scope May Deny Audiences It Does Not Name

A scope MAY declare that the standing default for an audience is the most restrictive
level rather than the most permissive one. Where a scope carries that declaration and an
item is a member of it, an audience for which no standing rule matches that scope SHALL
resolve to no disclosure for that scope, instead of to full release.

The declaration changes the DEFAULT only. It SHALL NOT override an authored rule: where
a standing rule names the audience for that scope, that rule's ceiling applies exactly
as it does today. Grants SHALL continue to only raise the scopes they explicitly name,
organisation caps SHALL continue to only lower, and a declared purpose SHALL continue
to only narrow.

The owner SHALL never be subject to the declaration. An owner locked out of their own
scope is a vault that has lost its own contents, which is not the confidentiality this
expresses. Authored rules and organisation caps that explicitly name the owner remain
effective.

Where an item is a member of several scopes, each scope SHALL choose its own standing
default and grant contribution, and the most restrictive per-scope result SHALL govern
the item. A declared scope cannot be widened by adding an undeclared scope or by granting
a different overlapping scope.

A vault SHALL remain on the empty fast path only when the protected external registry
proves it has never been enrolled and the null expected activation tuple agrees with
absence of all governance/internal activation artifacts. An enrolled vault with an empty
generation, deleted workspace/store, or unavailable registry SHALL NOT use that path.

Authored audience-bearing fields SHALL NOT enter the evaluator's reserved NUL-prefixed
namespace. A NUL in `audience` or `to_audience` SHALL produce an ERROR finding and refuse
the compile, including the values reserved for unresolved principals and the unnamed-
audience transition probe.

Policy transition previews SHALL expose the post-change ceiling for the unnamed-audience
default as `unnamed_audience_ceiling`, separately from the authored-audience
`target_ceiling`. The field SHALL be present and nullable when no concrete membership can
be evaluated.

#### Scenario: An audience no rule names receives nothing

- **WHEN** an item belongs to a scope carrying the declaration and a request arrives from
  an audience for which no standing rule matches that scope and no scope-bound grant
  applies
- **THEN** the decision is no disclosure
- **AND** its complete serialized response, including rank, top-k, pagination, order,
  graph, count, error, and governed timing fields, is identical to the same request with
  the item physically absent

#### Scenario: Non-owner inspection does not reveal a default-denied path

- **WHEN** a non-owner uses `explain` or `simulate` for one path, first while it exists and
  is denied at no disclosure and again after the same path is deleted
- **THEN** both requests receive the same error class and text
- **AND** owner inspection behaviour is unchanged
- **AND** an established terminal `release_reason` remains inspectable

#### Scenario: Reserved audience ids refuse compilation

- **WHEN** a rule or grant authors an `audience` or `to_audience` containing a NUL
- **THEN** the compiler emits an ERROR finding
- **AND** the policy compile is refused

#### Scenario: A transition preview exposes the unnamed default

- **WHEN** a declared scope has an L1 rule for `external` and a proposal removes the
  declaration
- **THEN** `target_ceiling` remains 1 for the authored audience
- **AND** `unnamed_audience_ceiling` is 6 for the post-change default

#### Scenario: A newly minted audience id is denied by default

- **WHEN** a principal's credential is rotated so it resolves to an audience id that
  appears in no policy document, and it requests an item in a declared scope
- **THEN** the decision is no disclosure
- **AND** the outcome is identical to the pre-rotation audience having been unnamed

#### Scenario: An authored rule still governs the audience it names

- **WHEN** a standing rule names an audience for a declared scope with a ceiling above no
  disclosure
- **THEN** that audience receives the rule's ceiling for that scope
- **AND** the declaration does not lower it

#### Scenario: A grant raises only the declared scope it names

- **WHEN** an audience unnamed by any standing rule holds a grant for declared scope A
  and the item also belongs to ungranted default-deny scope B
- **THEN** the grant's ceiling applies to A, B remains no disclosure, and the item remains
  no disclosure

#### Scenario: An organisation cap still lowers

- **WHEN** an organisation cap applies to a declared scope alongside a rule permitting a
  higher level
- **THEN** the lower of the two applies, unchanged by the declaration

#### Scenario: The owner reads a declared scope

- **WHEN** the owner requests an item in a declared scope for which no rule names the
  owner
- **THEN** the owner receives full release

#### Scenario: One declared scope denies across an overlapping undeclared scope

- **WHEN** an item belongs to both a declared scope and an undeclared scope, and the
  audience is named by no standing rule
- **THEN** the declared scope is L0 and the item decision is no disclosure

#### Scenario: An undeclared scope keeps today's default

- **WHEN** an item belongs only to scopes carrying no declaration and no standing rule
  matches the audience
- **THEN** the decision is full release, exactly as before this change

#### Scenario: Inspection explains a default denial

- **WHEN** the owner explains the decision for an item withheld by the declaration
- **THEN** the explanation identifies the declaring scope and every per-scope ceiling
- **AND** it does not attribute the outcome to a standing rule that does not exist

#### Scenario: an audience no rule names receives nothing

- **WHEN** an item belongs to a scope carrying the declaration and a request arrives from
  an audience for which no standing rule matches that scope and no matching grant applies
- **THEN** the decision is no disclosure
- **AND** outside the relevance-ranking signals `bm25_rank`, `keyword_rank`, `vector_rank`,
  and `graph_in_degree`, its projected representation is indistinguishable from one that
  does not exist
- **AND** those signals reflect corpus position and are a known pre-existing channel
  tracked separately from this change

#### Scenario: non-owner inspection does not reveal a default-denied path

- **WHEN** a non-owner uses `explain` or `simulate` for one path, first while it exists and
  is denied at no disclosure and again after the same path is deleted
- **THEN** both requests receive the same error class and text
- **AND** owner inspection behaviour is unchanged
- **AND** an established terminal `release_reason` remains inspectable

#### Scenario: reserved audience ids refuse compilation

- **WHEN** a rule or grant authors an `audience` or `to_audience` containing a NUL
- **THEN** the compiler emits an ERROR finding
- **AND** the policy compile is refused

#### Scenario: a transition preview exposes the unnamed default

- **WHEN** a declared scope has an L1 rule for `external` and a proposal removes the
  declaration
- **THEN** `target_ceiling` remains 1 for the authored audience
- **AND** `unnamed_audience_ceiling` is 6 for the post-change default

#### Scenario: a newly minted audience id is denied by default

- **WHEN** a principal's credential is rotated so it resolves to an audience id that
  appears in no policy document, and it requests an item in a declared scope
- **THEN** the decision is no disclosure
- **AND** the outcome is identical to the pre-rotation audience having been unnamed

#### Scenario: an authored rule still governs the audience it names

- **WHEN** a standing rule names an audience for a declared scope with a ceiling above no
  disclosure
- **THEN** that audience receives the rule's ceiling
- **AND** the declaration does not lower it

#### Scenario: a grant still raises above the default

- **WHEN** an audience unnamed by any standing rule holds a grant for a declared scope
- **THEN** the grant's ceiling applies
- **AND** the declaration does not suppress it

#### Scenario: an organisation cap still lowers

- **WHEN** an organisation cap applies to a declared scope alongside a rule permitting a
  higher level
- **THEN** the lower of the two applies, unchanged by the declaration

#### Scenario: the owner reads a declared scope

- **WHEN** the owner requests an item in a declared scope for which no rule names the owner
- **THEN** the owner receives full release

#### Scenario: one declared scope denies across an overlapping undeclared scope

- **WHEN** an item belongs to both a declared scope and an undeclared scope, and the
  audience is named by no standing rule
- **THEN** the decision is no disclosure

#### Scenario: an undeclared scope keeps today's default

- **WHEN** an item belongs only to scopes carrying no declaration and no standing rule
  matches the audience
- **THEN** the decision is full release, exactly as before this change

#### Scenario: inspection explains a default denial

- **WHEN** the owner explains the decision for an item withheld by the declaration
- **THEN** the explanation identifies the declaring scope
- **AND** it does not attribute the outcome to a standing rule that does not exist

### Requirement: Planning authorization precedes identity and reduction
Every Planning discovery, inspection, read, structured query, lifecycle total, horizon grouping, hierarchy assembly, rendered view, export-shaped response, template return, history projection, and mutation receipt SHALL pass the existing governance and release boundary at the correct manifest or item granularity. Structured Planning SHALL require `LEVEL_FULL` (L6) for every artifact whose complete values, hashes, identity, contents, or relationships contribute to a response. Authorization SHALL occur before public count, cap, ordering, parsing, schema finding, identity ambiguity, snapshot, continuation, grouping, hierarchy, latest selection, or rendering.

#### Scenario: Withheld Planning collection is indistinguishable from absent
- **WHEN** a Planning manifest is below L6 for the caller
- **THEN** discovery, inspection, query, and mutation use the same public missing shape as a nonexistent collection

#### Scenario: Hidden item cannot shape a horizon view
- **WHEN** a Planning collection contains both released and withheld items
- **THEN** only authorized items contribute to counts, horizon groups, ordering, pagination, derived renderings, and truncation metadata

#### Scenario: Hidden parent cannot reveal hierarchy
- **WHEN** a released work item names a parent or area that is withheld
- **THEN** the target is authorized before identity, title, or kind is parsed and the public result/refusal is indistinguishable from a missing target

#### Scenario: Excerpt permission cannot authorize full Planning values
- **WHEN** a caller has L5 but not L6 for a Planning manifest, item, template, or linked governed value
- **THEN** `plan_memory` returns none of its full values, hashes, identity, hierarchy, counts, or existence while ordinary recall may still apply its independent excerpt rules to an eligible manifest

### Requirement: Planning item granularity and mutation require complete authorized state
The Markdown-item adapter SHALL receive an immediate path-authorization callback and SHALL authorize each candidate at L6 before it can affect public file/byte caps, ordering, parsing, diagnostics, identity ambiguity, relationship validation, source versions, continuation snapshots, or reductions. Internal raw-walk bounds SHALL remain fail-closed and reveal no count. Authorized-only snapshots SHALL mean a hidden-only edit does not invalidate another caller's continuation. Planning mutation SHALL refuse when the caller cannot receive the complete canonical collection snapshot required for safe hierarchy and container-CAS validation.

#### Scenario: Hidden malformed item is never parsed
- **WHEN** a below-L6 Planning item is malformed, duplicates an ID, or would exceed a public candidate cap
- **THEN** the structured result is identical to that item being absent and the file cannot cause a public parse error, ambiguity, count, or cap exhaustion

#### Scenario: Hidden-only edit preserves released continuation
- **WHEN** only a withheld Planning item changes after a released-only first page
- **THEN** the authorized continuation identity remains stable and reveals no hidden change

#### Scenario: Partial-view mutation refuses
- **WHEN** a caller can read only a subset of a Planning collection and requests add, update, or triage
- **THEN** mutation refuses before publication because an authorized subset cannot substitute for the complete canonical snapshot and relationship graph

### Requirement: Planning egress and precommit receipts are default-deny
Planning responses SHALL use shape-specific typed default-deny projectors. Ordinary schema values require L6; Planning references, parent/area edges, exact Records saved-view pointers, external execution pointers, templates, paths, identities, hashes, audit/history, conflicts, continuations, counts, groupings, and derived provenance SHALL be recursively shape-validated and projected before egress. Opaque Records collection references and execution references SHALL remain opaque and SHALL NOT trigger local stable-ID, wikilink, path, or remote-system resolution. Their disclosure authority is exactly the containing L6 Planning item; target existence or authorization SHALL NOT change their shape.

Mutation authorization and disclosure SHALL run through a precommit hook inside the guarded Planning mutation after final canonical re-read and relationship resolution but before guarded batch publication. Failure SHALL leave canonical files and activity history untouched. Governance receipts, Planning audit events, operational journals, and terminal mutation receipts SHALL remain distinct and SHALL not claim publication that did not commit.

#### Scenario: Stale refusal leaks no current Planning content
- **WHEN** an unauthorized or stale Planning update is refused
- **THEN** the response provides only bounded remediation and metadata allowed at the caller's release level, without current title, body, relationships, evidence, or execution references

#### Scenario: Evidence descriptor cannot leak a governed link
- **WHEN** an authorized Planning item contains a syntactically valid opaque Records collection and saved-view pointer whose target is hidden or absent
- **THEN** the exact pointer round-trips because Planning neither resolves nor target-authorizes it, while withholding the containing item suppresses the entire pointer

#### Scenario: Opaque execution reference is not resolved
- **WHEN** an execution pointer resembles a private vault path, memory reference, or external URL
- **THEN** Planning validates only its bounded opaque syntax and does not use target existence or authorization to change the public shape

#### Scenario: Disclosure failure precedes publication
- **WHEN** the precommit governance or receipt hook refuses or fails
- **THEN** no Planning item, `plan_audit` head, activity event, or committed terminal is published

#### Scenario: Publication failure does not forge governance commit evidence
- **WHEN** precommit disclosure succeeds but guarded publication later rolls back
- **THEN** the governance receipt records only the authorization attempt and does not claim that the Planning mutation committed

### Requirement: Navigation participates in canonical catalog publication

Governance migration SHALL include otherwise eligible navigation and log Markdown in
the initial immutable catalog. Ordinary retrieval's navigation filtering SHALL NOT
determine canonical catalog membership. A governed capture that updates navigation
SHALL publish those updates and its primary content in the same successor catalog.

Projected retrieval SHALL exclude navigation before candidate scoring, graph
admission and reranking, preserving ordinary recall's navigation exclusion. Complete
catalog membership SHALL NOT make navigation eligible as a result, graph seed or
target, scoring passage or continuation candidate. Structural exclusion SHALL NOT
be reported as an authorization denial.

#### Scenario: First capture after hosted enrollment

- **WHEN** a fresh scaffold with navigation pages completes governance enrollment and becomes serving
- **THEN** a valid reviewed capture commits its note and navigation updates in one complete successor catalog
- **AND** the initial catalog and its digest remain unchanged

#### Scenario: Public navigation names a restricted page

- **WHEN** an authorized navigation page contains a restricted page's name or link
- **THEN** keyword, hybrid and vector recall, including CLIP, graph expansion, reranking and continuation, exclude that navigation before candidate acquisition
- **AND** navigation presence does not change the public result sequence or expose its restricted references

### Requirement: Omitted legacy navigation rows require guarded adoption

When an existing navigation or log page has no row because earlier migration omitted
navigation, a canonical planned-write batch SHALL be able to add its successor row
only while retaining an exact content guard for the existing canonical file. The
guard SHALL bind the same path and predecessor hash as the planned mutation. This
compatibility path SHALL retain the normal current policy, activation tuple, writer
and measurement-closure checks. It SHALL NOT rewrite a historical catalog or bypass
the canonical file guard. Raw catalog mutations SHALL NOT acquire this permission.

An existing catalog row with a different predecessor, a non-navigation file without
a predecessor row, or navigation without the required exact guard SHALL remain a
refused mutation. An observed canonical file change before commit SHALL refuse the
batch without publishing a new active catalog or overwriting that file.

#### Scenario: Existing migrated vault repairs omitted navigation during capture

- **WHEN** a valid capture updates an exactly guarded navigation page absent from an older catalog
- **THEN** the normal successor includes that page and the new note with complete required projection lanes
- **AND** canonical predecessor checks remain active throughout commit

#### Scenario: Compatibility cannot adopt arbitrary missing content

- **WHEN** a non-navigation predecessor is absent, an existing catalog predecessor differs, or a raw catalog mutation requests navigation adoption
- **THEN** publication refuses before committing canonical bytes or changing the active tuple

#### Scenario: Navigation changes after preparation

- **WHEN** a navigation file changes after its exact guarded write was prepared
- **THEN** commit refuses without overwriting the changed file or activating the prepared catalog

### Requirement: A scene frame is also governed by its video

A scene-frame page SHALL belong to its own scopes and to the scopes of its video's Source page. A page SHALL take its video's scopes only when its `parent_media` field names the parent and the page sits in that parent's canonical `<parent-media>.frames/` directory. When the video's Source page cannot be read, the frame's membership SHALL be unresolved and fail closed. Live evaluation SHALL read the video's current membership. A governed projection catalog row of a frame published after this rule SHALL hold the video's scopes as of the frame's publication. A row published before this rule SHALL keep only the frame's own scopes until the frame is published again or the owner refreshes the projection.

#### Scenario: A frame belongs to the scopes of its video
- **WHEN** a governance scope selects a video's Source page by its stable identifier
- **THEN** each scene-frame page of that video is a member of the scope

#### Scenario: A frame keeps its own scopes
- **WHEN** a governance scope selects scene frames by their tag, path or identifier
- **THEN** each frame stays a member of that scope as well as of its video's scopes

#### Scenario: A claimed parent cannot widen a page
- **WHEN** a page names a parent in `parent_media`
- **THEN** it keeps every scope its own selectors give it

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

### Requirement: A governed catalog searches a long Source in full

A governed projection catalog SHALL hold the text of each further part of a Source's extracted text as content of that Source's full-text variant row. Projected search SHALL match a part only through that row: an audience whose decision selects a variant below full text SHALL NOT match a part. A match on a Source whose full-text row holds parts SHALL return one hit on the Source with `matched_part`, which is 1 when the Source page's own text matched, and a `passage` whose `offset` and `length` count the stored text and open a `read_memory` window at the match. When no stored position maps into the matched text, the hit SHALL name `matched_part` without `passage`. A part too large for one search document SHALL end the Source's parts in the catalog as a missing part does, and SHALL NOT refuse the write. A part SHALL follow its Source through every catalog change of that Source. A projector refresh SHALL reuse the stored vector of each row whose projection text is unchanged.

#### Scenario: A phrase in the last part is found
- **WHEN** the owner searches for a phrase that only the last part of a long Source holds
- **THEN** search returns one hit on the Source with `matched_part` equal to the last part
- **AND** `passage.text` contains the phrase
- **AND** `read_memory` at `passage.offset` returns a window that contains the phrase

#### Scenario: A phrase in the first part names it
- **WHEN** the owner searches for a phrase that only the Source page's own part of a long Source holds
- **THEN** search returns one hit on the Source with `matched_part` equal to 1
- **AND** `read_memory` at `passage.offset` returns a window that starts with `passage.text`

#### Scenario: A part too large to search ends the parts
- **WHEN** a part of a long Source holds more text than one search document may hold, and the Source is written
- **THEN** the write succeeds
- **AND** a phrase in an earlier part is found, and a phrase in that part is not

#### Scenario: An audience below full text never matches a part
- **WHEN** an audience that may read only an excerpt of the Source, or nothing of it, searches for a phrase that only a part holds
- **THEN** the response equals the response for a phrase that no page holds

#### Scenario: Parts follow a scope change
- **WHEN** an edit of the Source's tags, or a move into a folder that a path scope selects, takes the Source out of an audience's full text
- **THEN** no part of the Source matches for that audience
- **AND** a reverse edit makes its parts match again

#### Scenario: Re-extraction replaces the parts
- **WHEN** a Source is extracted again into fewer parts
- **THEN** a phrase from the removed tail finds nothing
- **AND** a phrase in the new last part returns a hit with that part as `matched_part`

#### Scenario: An existing catalog gains parts on upgrade
- **WHEN** the projector refresh runs on a catalog that a release before parts published
- **THEN** the refreshed catalog holds part text
- **AND** a phrase in the last part of a long Source is found

#### Scenario: The refresh measures no unchanged text again
- **WHEN** the projector refresh republishes a row whose projection text is unchanged
- **THEN** the embedding model is called for no such row
- **AND** the new row carries the stored vector of the old row

### Requirement: A restricted read equals the vault without the pages withheld from the reader

In store mode, a read by a caller that a filter applies to SHALL return the result that the same read returns for that caller on the vault with the caller's withheld pages removed. A withheld page is a page that the read neither shows nor turns into a notice. The only differences SHALL be six effects, four exceptions and the listing exception, each named in the scenarios. An unfenced owner sees none of the six effects. A fenced owner is a filtering caller and sees them.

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
- **AND** its absence depends on no other page

#### Scenario: An inheriting page waits for its row

- **WHEN** a release upgrade, a policy-document edit or a source edit leaves a part's or frame's row stale
- **THEN** the page is absent for filtering callers until the pass re-derives it
- **AND** the stale route never evaluates it

#### Scenario: A sensitivity policy makes every page wait

- **WHEN** a release upgrade or a policy-document edit moves the epoch under a policy with a sensitivity selector
- **THEN** every page is absent for filtering callers until the pass completes
- **AND** a page that was derived while the policy was blocked stays absent after recovery until the pass derives it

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

### Requirement: A read never uses a page's withheld state to choose its result

The filter SHALL apply before limit, count, ranking and recursion. A row limit SHALL count released rows only. A read SHALL NOT use a page's withheld state to choose a candidate, a count or a stopping point. Restricted ranking SHALL use statistics keyed by the admitted relation's content and never by the caller. FTS5 `bm25()` SHALL NOT rank a filtering caller.

#### Scenario: A new read joins the canary run

- **WHEN** a change registers a read operation that returns a withheld page's title to a filtering caller
- **THEN** the canary run, which enumerates every registered read, fails and names the operation
- **AND** the equality check also needs the new read's argument generator

#### Scenario: Restricted ranking ignores withheld pages

- **WHEN** a restricted caller runs `find`
- **THEN** its document-frequency statistics cover only the admitted pages
- **AND** the statistics are keyed by the admitted relation's content, not by the caller

### Requirement: A time deadline refuses the whole read

A time deadline SHALL refuse the whole read. Whether a deadline cuts a read MAY depend on the rows that the read scans, withheld rows included. This requirement does not cover timing or deadline outcomes.

#### Scenario: A deadline outcome may follow the scan size

- **WHEN** two restricted reads return the same released rows, and one scans more withheld rows before it ends
- **THEN** a deadline can cut the read that scans more
- **AND** whichever read finishes serves only released rows, and a cut read serves none

### Requirement: No caller verdict is stored

A store-mode read SHALL NOT store a caller's verdict, level, grant or view in the store or in a connection that another request can borrow. An in-process memo of a decision SHALL be allowed only when its key covers every input that the decision reads.

#### Scenario: A request ends

- **WHEN** a restricted request ends
- **THEN** the store holds no row for that caller
- **AND** the next request on the same connection builds its own admitted view

#### Scenario: A memo keys on every input

- **WHEN** a grant, a policy, a tombstone or a page changes after a memoized decision
- **THEN** the changed input is part of the memo's key, so the memo does not answer
- **AND** the decision is evaluated again

### Requirement: Project membership follows the current declaration

Readers SHALL combine the names in `project` and `projects`, reading lists, tuples and sets item by item at any depth.
They SHALL ignore cycles, mappings, booleans and false values, and read a number or a date as its text.
They SHALL trim each name, ignore blanks and duplicates, and keep its case.
Access decisions SHALL compare names without regard to case, and a collection manifest SHALL record its names in lower case.

#### Scenario: An author pads a project name

- **WHEN** a page declares `project: " alpha "` and `projects: [" ", alpha]`
- **THEN** ownership review, filters and access checks use the single project `alpha`

#### Scenario: A declaration contains a nested list

- **WHEN** a page declares `project: [[alpha]]` and `projects: [alpha, beta, false]`
- **THEN** the page names only `alpha` and `beta`

### Requirement: A page has one home project when its declaration names one

A reader that needs one project for scoping SHALL use the page's home project.
A `project` key that names one project SHALL give the home project, whatever `projects` also lists.
A `project` key that names several projects SHALL give no home project, and a `projects` list SHALL NOT replace it.
Without a non-blank `project` key, a `projects` list that names exactly one project SHALL give it; otherwise the page SHALL have no home project.
Membership SHALL stay the union of both keys.

#### Scenario: A projects list does not take the home project away

- **WHEN** a page declares `project: alpha` and `projects: [beta]`
- **THEN** the page names `alpha` and `beta`
- **AND** its home project for graph, activation and relation scoping is `alpha`

### Requirement: Project comparisons read names by one rule

Every value that a reader compares with a page's project names SHALL be read by the same trim rule.
That covers a policy scope's `projects` and `exclude.projects`, a filter operand for `page.project`, and a memory contract's `scope.project`.

#### Scenario: A restriction names a padded project

- **WHEN** a restriction scope lists `" harbour "` and a page declares `project: " harbour "`
- **THEN** the restriction selects the page and withholds it from a caller it restricts

### Requirement: Page admission uses current facts

A decision to release a page SHALL never use admission facts that an earlier rule produced.
A change to admission rules SHALL cause the store to refresh those facts even when the parser stays the same.

#### Scenario: An earlier admission rule missed a project

- **WHEN** a caller cannot see a project and an earlier admission rule omitted that project from a page's stored facts
- **THEN** the caller cannot see the page, including while the store refreshes the facts

#### Scenario: A refresh resumes after the rule changes

- **WHEN** an upgrade changes only the admission rules during a refresh
- **THEN** the store refreshes even the pages it processed under the earlier rules

### Requirement: Collections inherit current project membership

A collection and its records SHALL inherit the projects of the current manifest under the page membership rule.
This SHALL preserve the recorded history and all other access checks.

#### Scenario: A restriction applies to an existing collection

- **WHEN** the current manifest lists a restricted project that older metadata missed
- **THEN** the restriction covers the manifest and its records before any further edit
- **AND** the stored manifest and its history keep their original bytes

#### Scenario: A grant applies to an existing collection

- **WHEN** the current manifest lists a caller's only permitted project and every other check permits the read
- **THEN** that caller can read the collection even if older metadata omitted the project

### Requirement: A stored original is decided with its page

Query-time membership gives a stored original its own scope set. A decision about the original SHALL also use the set of the page that describes it and, for a picture of a scene, the sets that the place, the classes and the page of its video give. A rule, a denial and a read view SHALL each hold for every set. For a restricted caller, an original whose page cannot be decided SHALL be withheld, and a captured Markdown original SHALL get the lower of its levels as an original and as a page. A Markdown file outside the captured material is a note: a read of it as a page SHALL use its own scopes, and a download of it SHALL also use a page beside it that has a field of a stored original.

#### Scenario: The page carries a restricting tag

- **WHEN** a scope withheld from a caller selects the page of a stored file by its tag
- **THEN** the caller gets the file by no read of its bytes, frames or sound
- **AND** the unrestricted owner still gets it

#### Scenario: The page is open

- **WHEN** every scope selects by path or reference, and no scope withheld from the caller names the page or the file
- **THEN** the caller gets the file

#### Scenario: A page only shares the name

- **WHEN** every scope selects by path or reference, a page beside a file declares a shipped type that no capture has and no field of a stored original, and a scope withheld from the caller names that page
- **THEN** the caller gets the file, and every answer is the one without that page

#### Scenario: A page may describe the file

- **WHEN** a page beside a file is damaged, declares no shipped type or declares the type of a capture, the file is captured material or no Markdown file, and a scope withheld from the caller names that page
- **THEN** the caller does not get the file

#### Scenario: A Markdown note has another note beside it

- **WHEN** a Markdown file lies outside the captured material, and a readable page beside it has no field of a stored original
- **THEN** every answer about the file is the one without that page

#### Scenario: A captured Markdown file is read as a page

- **WHEN** a page describes a captured Markdown file, and a restricted caller gets that page below full disclosure
- **THEN** no read, search or embedded passage gives the caller text of the file
- **AND** the unrestricted owner still reads it

#### Scenario: A read view shows the page

- **WHEN** the scope of a read view selects only one of an original and its page
- **THEN** a caller under that view does not get the original

#### Scenario: A video is withheld

- **WHEN** a scope withheld from a caller names a video or its page
- **THEN** the caller gets no stored picture of its scenes

#### Scenario: An unreadable page under rules by place

- **WHEN** every scope selects by path or reference and the page of an original cannot be read
- **THEN** the unrestricted owner still gets the original

#### Scenario: A scope set of the original stays its own

- **WHEN** a scope selects an original and no scope selects its page
- **THEN** the residual scope holds the page and not the original
- **AND** a caller from whom the residual scope is withheld gets neither

### Requirement: A dataset card is the page of its data file where a scope needs it

A dataset card can lie in another folder than its data file. When the place of the data file leaves open whether a scope selects it by project, tag, type or class, the card SHALL be the page of its data file. Otherwise a card in another folder and the data file SHALL each be decided by their own place.

#### Scenario: A scope selects by tag

- **WHEN** a scope withheld from a caller selects the dataset card by its tag, and names no place
- **THEN** the caller gets no data file

#### Scenario: Every scope selects by place

- **WHEN** a scope withheld from a caller selects the folder of the card and not that of the data file
- **THEN** the caller gets the data file and not the card

### Requirement: Rules name an item by its stored path

A local read of video or audio SHALL resolve the path once, decide on the stored path and open that path. A release decision for a restricted caller SHALL accept the stored path alone. A refusal SHALL read as the one for a missing item.

#### Scenario: A video is asked for by its path

- **WHEN** a restricted caller asks for frames of a withheld video
- **THEN** the answer is that of a missing file

### Requirement: An original leaves only unstripped

A read that hands out the complete bytes, the frames or the sound of an original SHALL require a full release without stripped identities.

#### Scenario: A page is released with a stripped identity

- **WHEN** a caller may read a page only with an identity stripped from it
- **THEN** its file is not handed to that caller
