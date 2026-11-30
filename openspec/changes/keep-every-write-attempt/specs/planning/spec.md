## ADDED Requirements

### Requirement: A plan item edit names its item by item id, plan id or natural key

`edit_plan_item.plan_item` SHALL take a versioned item id, the item's `plan_id` or a single-field natural key value, tried in that order. A versioned item id SHALL keep its strict guard: a stale one is refused with `STALE_ITEM` and the current id. A `plan_id` or a natural key value SHALL bind the item's current version. A natural key value that two items share SHALL be refused, naming both ids.

#### Scenario: An edit by plan id binds the current version

- **WHEN** another save changed a plan item after the agent read it
- **AND** the agent sends `edit_plan_item` naming the item by its `plan_id`
- **THEN** the edit commits on the current version of the item

#### Scenario: A stale versioned item id keeps its guard

- **WHEN** the agent sends `edit_plan_item` with a versioned item id after another save changed the item
- **THEN** the call is refused with `STALE_ITEM` and the item's current id

### Requirement: Plan item edits bound by a stable identity land field by field

An edit by `plan_id` or natural key SHALL carry no item-version or container-hash guard. The writer SHALL bind the current item inside its commit, under the vault mutation boundary, and apply the sent fields, with no retry. A status move SHALL pass the transition rule against that item. Unsent fields SHALL keep their values. Two edits of one field SHALL land in commit order, the later winning. A list sent whole SHALL replace the stored one.

#### Scenario: A status move and a field edit both land

- **WHEN** one agent moves a plan item's status while another edits its `health`, both by its `plan_id`
- **THEN** the item holds the new status and the new health

#### Scenario: A status move is checked against the newer item

- **WHEN** an agent sends `edit_plan_item` by `plan_id` to move an item's status
- **AND** another save moved the item first to a status from which that move is not allowed
- **THEN** the edit is refused by the transition rule
- **AND** the item keeps the other save's status, and the refused edit is kept

#### Scenario: A whole list replaces the stored list

- **WHEN** an edit by `plan_id` sends a list field
- **THEN** the item holds exactly the sent list

### Requirement: Plan item replies carry the plan id and the item id

The replies of `add_plan_item` and `edit_plan_item` SHALL carry `plan_id` and `id`, the item's versioned id after the write, so an agent can name the item in a later edit without a query.

#### Scenario: An added plan item can be edited by the id its reply gave

- **WHEN** the agent adds a plan item and then edits it by the `plan_id` that the add's reply carried
- **THEN** the edit commits on that item
