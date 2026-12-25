## ADDED Requirements

### Requirement: Only a complete plan inventory shows that no plan exists

A Planning collection SHALL count as the vault's first only when the plan inventory answers `no_planning_collection`. On every other empty answer, and when the inventory cannot be read, the agent SHALL create no Planning collection on its own. Under `silent` and `advisory` it SHALL ask the user instead.

#### Scenario: An incomplete plan inventory is not an empty one
- **WHEN** the plan inventory lists no plan and names a manifest that it could not read, or the call fails
- **THEN** the agent creates no plan collection on its own at any disposition, and under `silent` and `advisory` it asks the person

#### Scenario: A restricted caller cannot start the first plan
- **WHEN** the plan inventory answers that this connection cannot tell whether a plan collection exists
- **THEN** the agent creates no plan collection on its own at any disposition, and under `silent` and `advisory` it asks the person where to keep the item
- **AND** a new plan collection that the person then asks for needs one inline confirmation

#### Scenario: A listed plan does not fit
- **WHEN** the vault has a plan collection and the stated commitment does not belong in it
- **THEN** the agent asks where the item goes, and a second plan collection needs one inline confirmation

## MODIFIED Requirements

### Requirement: Collection creation is bounded capture or confirmed restructuring

Creating one Records collection within the automatic-creation bounds of the `records` capability, or the vault's first Planning collection, SHALL be a `proactive_capture` action and follow its served disposition: `silent` creates it and reports it in the same reply, `advisory` proposes it and creates it after one inline confirmation, and `off` creates one only when the user asks. Every other creation and schema change SHALL remain `restructure_execution`, and bootstrap SHALL serve this split.

#### Scenario: The refusal words its way forward by disposition
- **WHEN** an automatic creation is refused under `advisory` or under `off`
- **THEN** the refusal under `advisory` says to propose and create after the confirmation, and the refusal under `off` says to create only if the user asked for it

#### Scenario: The remaining actions keep their class
- **WHEN** an agent creates a collection outside the bounds, creates a Planning collection after the vault's first, or makes a schema change other than adding fields, a merge, a deletion or a migration
- **THEN** the action is `restructure_execution`: confirm-required at every prominence level, satisfiable by one inline confirmation of the named proposal, never by a standing delegation, while appending to an existing collection remains `proactive_capture`

#### Scenario: The routing advisory and the candidate finding stay advisory
- **WHEN** the runtime reports a `records_routing` advisory or a `collection_candidate` finding
- **THEN** both are advisory material under `structural_suggestions` and never create, append, move or delete anything at any prominence, and a `disposition` on the advisory derives from the effective capture level and directs only the agent's own `proactive_capture` append through `record_memory`

#### Scenario: A candidate never creates a collection on its own
- **WHEN** a strong `collection_candidate` is served at prominence `maximal`
- **THEN** no collection exists until the agent creates it under the served `proactive_capture` disposition or the user confirms a proposal in the conversation; the runtime creates none

#### Scenario: Silent capture creates a bounded collection and reports it
- **WHEN** `proactive_capture` is `silent` and the agent creates a collection that meets the automatic-creation bounds
- **THEN** the creation needs no question, and the agent's reply names the created collection and the rows it filed

#### Scenario: Advisory capture proposes before creating
- **WHEN** `proactive_capture` is `advisory` and recurring structured work has no compatible collection
- **THEN** the agent proposes the named collection and creates it only after one inline confirmation

#### Scenario: A creation outside the bounds stays confirm-required
- **WHEN** a collection the agent would create exceeds an automatic-creation bound, or is a Planning collection after the vault's first
- **THEN** the creation is `restructure_execution` and needs one inline confirmation at every prominence

#### Scenario: Standing delegation for restructuring is refused by name
- **WHEN** a user asks that schema changes, merges or deletions of collections be done automatically from now on
- **THEN** the request is refused as a standing delegation above the v1 ceiling, and the one-action confirmation remains available

#### Scenario: The routing advisory never appends
- **WHEN** a `records_routing` advisory is returned on a committed write
- **THEN** no record has been appended by the runtime; the agent's subsequent append follows the served `proactive_capture` disposition

#### Scenario: A backfill is a question even at maximal
- **WHEN** a grouped backfill item is served at prominence `maximal`
- **THEN** the agent asks the user once before filing any of the named notes

#### Scenario: A file disposition is the agent's append
- **WHEN** a `records_routing` advisory carries `disposition: file` at prominence `maximal`
- **THEN** no record exists until the agent performs the returned payload, which is governed like any other append

#### Scenario: Silent capture starts the first plan collection
- **WHEN** `proactive_capture` is `silent`, the plan inventory answers `no_planning_collection`, and the person says "I still owe Iona a call about the keys"
- **THEN** the agent creates one plan collection and saves the item without a question, and its reply names both

#### Scenario: Advisory capture offers the first plan collection and stops
- **WHEN** `proactive_capture` is `advisory` and the plan inventory answers `no_planning_collection` for a stated commitment
- **THEN** the agent offers the plan collection together with the item and writes neither before the person confirms
