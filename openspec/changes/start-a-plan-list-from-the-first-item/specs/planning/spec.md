## ADDED Requirements

### Requirement: A stated commitment is saved where the agenda reads it

The served capture rule SHALL tell the agent to save what the person commits to with the commitment `committed`, and to invent no date, horizon or parent. An idea that the person does not commit to SHALL NOT get that value. The hint of an empty plan inventory SHALL tell the agent to declare `follow_up.vault_owner_default: true`, and the date fields `window_start` and `window_end`, in the plan collection that it starts. No release SHALL change the commitment of a stored item.

#### Scenario: A promise in passing reaches the agenda
- **WHEN** a store vault has no plan collection, capture is silent, and the person says "I still owe Iona a call about the keys"
- **THEN** the agent saves the item as a committed candidate in the inbox, with no parent and no date
- **AND** the agenda of a later conversation counts it under `agreed_undated`, and does not count the new plan as one without dates

#### Scenario: An old inbox stays out of the agenda
- **WHEN** a plan holds uncommitted, undated items in the inbox from before this rule
- **THEN** the agenda counts none of them under `agreed_undated`

#### Scenario: An idea stays out of the agenda
- **WHEN** the person asks to keep an idea that they do not commit to
- **THEN** the item keeps the commitment `uncommitted`, and the agenda does not count it under `agreed_undated`

#### Scenario: An existing plan does not say whose items it holds
- **WHEN** the agent saves a stated commitment in an existing plan whose `follow_up` names no owner
- **THEN** the agent leaves the plan's declaration as it is, and the agenda asks the person once whose items the plan holds

#### Scenario: The first plan collection is an explicit create
- **WHEN** an agent creates the vault's first plan collection under silent `proactive_capture`
- **THEN** that call is the explicit `create` that Planning's opt-in requires, and no existing note, task file or Record changes

### Requirement: An empty plan inventory says only what the caller may know

An empty plan inventory SHALL give the hint for the first plan collection, with the state `no_planning_collection`, only to a caller who may read the agenda. It SHALL do so only when every manifest was read. Every other caller SHALL get one fixed text: this connection cannot tell whether a plan collection exists, create none unasked, ask the person. That reply SHALL be the same when a plan is withheld and when none exists.

#### Scenario: The owner's vault has no plan
- **WHEN** the owner with unrestricted access reads the plan inventory of a vault without a plan, and every manifest was read
- **THEN** the reply carries `no_planning_collection` and the hint

#### Scenario: A withheld plan is not disclosed
- **WHEN** a caller with restricted access reads the inventory of a vault whose only plan is withheld from them
- **THEN** the reply carries the fixed text and no hint, and its bytes equal the reply for a vault without a plan

#### Scenario: A manifest could not be read
- **WHEN** the owner reads an inventory that lists no plan and names an unreadable manifest
- **THEN** the reply carries neither `no_planning_collection` nor the hint

### Requirement: A committed inbox item is readable before any text asks for it

The first release that accepts a committed inbox item without a parent SHALL ask for such an item in no served text. A served text SHALL ask for it only in a later release, after the floor has been live. The rollback floor is the first release that accepts both such an item and a completed item with any commitment and horizon: it SHALL query, complete and cancel every item that the later release saves. `docs/release.md` SHALL name that floor and both kinds of item. No release SHALL rewrite stored items for a rollback.

#### Scenario: A rollback to the floor keeps the plan usable
- **WHEN** a later release saved a committed inbox item without a parent, and the service returns to the floor
- **THEN** every query of that plan answers, the agenda counts the item, and one status change completes or cancels it

#### Scenario: The floor asks for no committed inbox item
- **WHEN** an agent reads the capture rule, the delegation envelope or the inventory hint at the floor
- **THEN** none of them asks for a committed item in the inbox, and a Planning refusal names it at most as one of the accepted values

#### Scenario: An operator plans a rollback below the floor
- **WHEN** an operator reads `docs/release.md` before a rollback below the floor
- **THEN** it says that queries of a plan with a committed inbox item, or with a completed item that is uncommitted or in the inbox, fail there, and that the remedy is to upgrade the service again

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

### Requirement: Outcomes above initiatives and work items
Planning SHALL keep ongoing area membership separate from the desired-outcome hierarchy. A kind's registered `parents` SHALL name the kinds its parent may have; an empty list SHALL mean the kind takes no parent. Writes SHALL enforce registered `parents` as the `planning-values` requirement states; stored items otherwise keep the shipped kind rules. Shipped outcomes SHALL take no parent, an initiative MAY name exactly one outcome parent, and a work item MAY name exactly one initiative parent. A committed item of a kind with parents must have one while active-lifecycle and outside inbox; archived deliverables MAY retain their last valid hierarchy. An area SHALL NOT have a parent and MAY be referenced by an outcome, initiative, or work item through the separate `area` property. Inbox and considering items MAY omit parent and area. Parent and area values SHALL be canonical same-collection `exomem://plan/<collection-uuid>/<plan-uuid>` references to authorized items of the required kind. An active-lifecycle source item SHALL reference only active-lifecycle targets; an archived source item MAY retain correctly typed links to active or archived targets. Missing, withheld, or structurally invalid targets SHALL refuse with the same bounded relation error. If child and parent both declare area, both references SHALL match; absent area SHALL stay absent, never copied or inferred.

#### Scenario: Valid planning chain is queryable
- **WHEN** an outcome contains an initiative that contains a work item and all three reference one area
- **THEN** bounded hierarchy output preserves outcome above initiative above work item while reporting area as a container rather than another goal level

#### Scenario: Inbox capture requires no premature hierarchy
- **WHEN** a candidate work item is captured before its outcome or initiative is known
- **THEN** add succeeds without a parent and triage can assign the relationship later with current stale-write guards

#### Scenario: Invalid parent kind refuses
- **WHEN** a work item names an outcome or area as its parent
- **THEN** mutation refuses without rewriting either item

#### Scenario: Hierarchy cycle refuses
- **WHEN** an update or triage operation would introduce a direct or transitive parent cycle
- **THEN** it refuses before publication and returns no hidden target content

#### Scenario: Archiving a live parent with active children refuses
- **WHEN** update would archive an outcome or initiative that still has active-lifecycle children
- **THEN** it refuses and requires the children to be moved or archived explicitly

#### Scenario: Archiving an area with active members refuses
- **WHEN** update would archive an area still referenced by an active-lifecycle outcome, initiative, or work item
- **THEN** it refuses and requires those memberships to be moved, cleared, or archived explicitly

#### Scenario: A committed inbox item needs no parent
- **WHEN** a committed candidate work item is added without a parent
- **THEN** add succeeds, and the reply gives the item without a parent

#### Scenario: Leaving the inbox requires the parent
- **WHEN** triage moves a committed work item without a parent out of the inbox
- **THEN** it refuses and names the kind of parent that the item needs

### Requirement: A Planning write enforces registry parents
A write SHALL enforce registry `parents` on the item it changes when the change can tighten them (a new item, a new kind or parent, a commitment that becomes `committed`, a committed item's horizon that leaves `inbox`, or a lifecycle that becomes `active`), and, when it changes an item's kind, on each direct child, refusing only a violation it introduces. Every other item SHALL keep the shipped kind rules, so a read never depends on the registry.

#### Scenario: A new item is checked against its kind's parents
- **WHEN** a write creates an item whose parent kind the registry does not allow
- **THEN** the write refuses and changes nothing

#### Scenario: A vault's own kind leaves the inbox
- **WHEN** the vault added a kind that takes a parent, and a write moves a committed item of that kind without a parent out of the inbox
- **THEN** the write refuses, names the kinds that the parent may have, and changes nothing

#### Scenario: A loose idea leaves the inbox
- **WHEN** a write moves an uncommitted item out of the inbox, also when the vault no longer registers its kind
- **THEN** the write succeeds as it did before
