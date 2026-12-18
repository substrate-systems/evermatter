## ADDED Requirements

### Requirement: An unrestricted full release of an ordinary path writes no receipt row under an empty policy

In a vault whose collection store routes at least one path, under an empty policy, in a deployment with no API placement, a receipt-ordinary path that a request releases in full to an unrestricted principal SHALL NOT append a decision outcome row or have its bytes read for one. The principal is the one the decision is made for. A receipt-ordinary path is not RAW-marked, not in a payload tree, not in a collection layer and not read under a bound writer. No other row is dropped.

#### Scenario: A cold and a warm request write no row for an ordinary path

- **WHEN** an unrestricted caller in a vault whose collection store routes at least one path, under an empty policy, runs a request that releases ordinary Markdown pages and ordinary binaries in full, once with every cache cleared and once again warm
- **THEN** neither request appends an outcome row for an ordinary path decided for the unrestricted principal, including a page that the request serves
- **AND** neither request reads an ordinary path to hash it for a receipt

#### Scenario: Rows that the decision recorder does not write are unchanged

- **WHEN** an unrestricted caller's request, in a vault whose collection store routes at least one path, under an empty policy, records an episode direct-text release (`record_direct_text_release`) or a canonical subject notice (`canonical_subject_notices`)
- **THEN** that row is recorded as before, because the rule covers only the decision outcome rows that `_outcome_for_decision` writes

#### Scenario: The admitted set and the verdicts do not change

- **WHEN** the same request runs with the rule and without it, with every cache cleared between the two runs
- **THEN** the admitted set and the verdict of every served unit are equal

#### Scenario: A path that needs a live decision still records

- **WHEN** an unrestricted caller in a vault whose collection store routes at least one path, under an empty policy, decides a collection-layer page, a RAW-marked page or a payload-tree page
- **THEN** its outcome is recorded with its refs, hashes, sizes and level as before

#### Scenario: A bound writer still records

- **WHEN** a request under a bound writer, in a vault whose collection store routes at least one path, decides an ordinary path under an empty policy
- **THEN** its outcome is recorded as before

#### Scenario: A restricted principal keeps every row

- **WHEN** a principal other than the owner, in a vault whose collection store routes at least one path, receives an ordinary path in full under an empty policy
- **THEN** its full-release outcome row is recorded as before

#### Scenario: Under an API placement every row records

- **WHEN** the deployment's context-fit or method-fit configuration selects the `api` placement, and an owner's request in a vault whose collection store routes at least one path, under an empty policy, sends candidate pages to the provider
- **THEN** each candidate page sent has a recorded outcome row
- **AND** the request records the same rows and reads the same bytes for them as before

#### Scenario: A failed restriction check keeps the row

- **WHEN** the check of whether the decided principal is restricted cannot complete
- **THEN** the principal is treated as restricted for the rest of the request, so the outcome row is recorded as before and the check is not tried again
- **AND** the request is not refused for the failed check

#### Scenario: A withheld row still records

- **WHEN** a caller, in a vault whose collection store routes at least one path, under an empty policy, is refused an ordinary path by a content floor, such as a read view that the empty policy does not serve
- **THEN** a withheld outcome row is recorded for it

#### Scenario: Only a released outcome at the full level skips

- **WHEN** an unrestricted owner principal, in a vault whose collection store routes at least one path, under an empty policy, has an ordinary path decided with a withheld decision and outcome `withheld`, again with a full decision and outcome `release_authorized`, and again with outcome `released` and a decision below the full level
- **THEN** each decision records its outcome row

#### Scenario: An unavailable read stays visible

- **WHEN** a decision for an ordinary path is unavailable under an empty policy, as for a tombstoned path, in a vault whose collection store routes at least one path
- **THEN** a withheld outcome row is recorded for it

#### Scenario: A request that recorded nothing appends no receipt

- **WHEN** an unrestricted caller's request, in a vault whose collection store routes at least one path, releases only ordinary paths in full under an empty policy, and the receipt store fails
- **THEN** the request is not refused for the receipt failure

#### Scenario: The first policy file restores the rows

- **WHEN** a policy file is added to a vault whose collection store routes at least one path and that had an empty policy
- **THEN** the next request records an outcome row for each decided ordinary path again

#### Scenario: A vault whose store routes no path keeps its existing skip

- **WHEN** a path is decided under an empty policy in a vault whose collection store routes no path
- **THEN** the existing whole-vault skip applies as before, and this requirement does not change it

#### Scenario: A principal is unrestricted when nothing can be withheld from it

- **WHEN** `caller_restricted` reports, for the principal being decided for, that nothing, RAW included, can be withheld from it
- **THEN** the principal is unrestricted, and any other principal is restricted

## MODIFIED Requirements

### Requirement: Proportional plaintext-free receipts

Governed egress, withhold-token lifecycle, and governed content lifecycle events
SHALL be recorded as receipts, while ordinary ungoverned L6 recall SHALL produce
no receipt. A credential block from the always-on scrubber SHALL count as a
governed decision even without policy files and MAY create only the reserved
events subtree and sidecar while policy remains disabled.

Every record SHALL use a versioned event-type schema. The common envelope SHALL
require `schema`, stable `event_id`, `event_type`, `phase`, timestamp, machine
instance, sequence, `prev`, and `hash`. A critical event id SHALL be
deterministic from its operation identity. A read boundary SHALL mint a fresh id
once per top-level invocation and retain it only for internal append retries.
Required payloads SHALL be:

- disclosure: top-level boundary id/type plus an `outcomes` array whose typed
  members carry only applicable refs/content hashes/byte sizes, decision or
  level, redaction/count summaries, principal/audience/purpose, policy
  fingerprint, confirmation type, and scope ids/keyed label digests;
- credential block: boundary metadata, principal/audience when known, and
  redaction/count summaries, with policy/scope fields optional because no policy
  need exist;
- token mint/redeem: token-id digest, bounds fingerprint, and causation id, never
  token bytes;
- deletion/recovery: manifest digest, affected refs/content hashes, exact-state
  digest, and causation id; and
- critical intent/terminal: operation, prior and final-target composite digests,
  an exact prepared digest when the caller uses staged activation, affected
  content-free ids, and outcome.

Mixed-level or aggregate responses SHALL use multiple typed `outcomes` in the
one boundary event, not fabricate a single level. No schema SHALL permit
released content, credentials, human scope labels, or plaintext logging.

#### Scenario: Ungoverned recall writes nothing

- **WHEN** an unrestricted caller's query runs at L6 on a vault with no policy,
  releases in full every path that it decides, each a receipt-ordinary path,
  the credential scrubber does not intervene, and no context-fit or method-fit
  configuration selects the `api` placement
- **THEN** no receipt is written

#### Scenario: Governed release is receipted without plaintext

- **WHEN** an item is released below full to an audience
- **THEN** a receipt records the refs, hashes, sizes, level, audience, and policy
  fingerprint, and contains neither the released text nor the scope's label text

#### Scenario: Credential blocking is receipted without policy

- **WHEN** the always-on scrubber blocks a credential-shaped value in an
  otherwise ungoverned vault
- **THEN** the block is receipted without recording the credential or released
  plaintext
