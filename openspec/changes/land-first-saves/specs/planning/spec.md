## MODIFIED Requirements

### Requirement: Explicit lifecycle and horizon semantics
Horizon SHALL be an authored planning bucket, not an automatically moving time calculation. Named horizon views SHALL select exact authored values and SHALL label that provenance; `week` SHALL NOT claim calendar freshness. Optional `window_start` and `window_end` SHALL be ISO dates and SHALL be independently filterable; when both exist, start SHALL NOT be after end.

An area SHALL use lifecycle alone and MAY be archived directly. A candidate deliverable SHALL be active-lifecycle, uncommitted or committed, and inbox. A planned deliverable SHALL be active-lifecycle, considering or committed, and outside inbox. An active or blocked deliverable SHALL be active-lifecycle, committed, and outside inbox. Only deliverables whose status has planning class `done` or `dropped` MAY be archived; shipped `completed` is `done` and shipped `cancelled` is `dropped`. A completed or cancelled deliverable MAY use any declared priority, commitment, and horizon combination, including an uncommitted item in inbox, because those fields are explicit final state rather than inferred prior state. Reopening or changing any state SHALL be explicit and SHALL validate the complete final combination. The candidate, planned, active, and blocked rules name shipped statuses; a vault status takes only its planning-class rule. No automatic transition exists.

#### Scenario: Time passage does not rebucket intent
- **WHEN** an item remains in the `week` horizon after the authored week passes
- **THEN** Exomem leaves the item unchanged, labels it as authored bucket state rather than calendar fact, and waits for explicit triage

#### Scenario: Invalid date window refuses mutation
- **WHEN** an add, update, or triage request makes `window_start` later than `window_end`
- **THEN** validation refuses before canonical publication

#### Scenario: Archive preserves completed status
- **WHEN** a completed item is explicitly archived
- **THEN** lifecycle becomes archived, status remains completed, and audit history preserves the transition

#### Scenario: Archived candidate refuses
- **WHEN** an update attempts to archive a candidate, planned, active, or blocked deliverable
- **THEN** validation refuses until the same guarded update supplies a coherent completed or cancelled terminal state

#### Scenario: Record changes do not change plan status
- **WHEN** linked Records receive new rows that appear relevant to a plan
- **THEN** Planning status, health, commitment, and horizon remain exactly as authored

#### Scenario: A promise is committed in the inbox
- **WHEN** an add gives `commitment: committed` and leaves status and horizon out
- **THEN** the item is saved as a committed candidate in the inbox

#### Scenario: A considering candidate refuses
- **WHEN** an add or update gives a candidate the commitment `considering`
- **THEN** validation refuses and names the commitments that a candidate may have

#### Scenario: A promise in the inbox is done
- **WHEN** an update sets a committed inbox candidate to `completed` and changes no other field
- **THEN** the update succeeds and the horizon stays `inbox`

#### Scenario: A finished inbox item closes in one call
- **WHEN** an uncommitted inbox item without a parent is updated with status `completed` and lifecycle `archived`
- **THEN** the update commits and its commitment and horizon remain as authored

## ADDED Requirements

### Requirement: A new inbox view leaves out settled items

The `inbox` view that a new Planning collection declares SHALL leave out items whose status is the shipped `completed` or `cancelled`. The other horizon views SHALL show every active-lifecycle item of their horizon. An existing collection SHALL keep the views that it declares.

#### Scenario: An item is finished by its status alone

- **WHEN** an inbox item is updated with status `completed` and nothing else
- **THEN** the `inbox` view no longer returns it, and a query without a view still does
