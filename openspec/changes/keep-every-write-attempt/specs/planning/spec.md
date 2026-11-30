## ADDED Requirements

### Requirement: A plan item reference sent as JSON object text with its version binds as the versioned item id

`edit_plan_item.plan_item` SHALL stay a string. A `plan_item` string that names no item and is JSON text of an object with exactly the Planning profile's item id key and the `item_version` key SHALL bind as the versioned item id that the two name, under its strict guard. Text with the id key alone SHALL be read as that `plan_id`. JSON text with any other key, and a non-string `plan_item`, SHALL be refused with `INVALID_ARGUMENT`, name the versioned item id as the accepted form and be kept.

#### Scenario: JSON text naming a plan id and its version binds that version

- **WHEN** an `edit_plan_item` whose `plan_item` is the text `{"plan_id": ..., "item_version": ...}` queued behind a store hold that ends inside W
- **AND** no other save changed the item before the replay
- **THEN** the replay commits the edit on that version of the item, and the call answers applied

#### Scenario: JSON text with another key is refused with the accepted form

- **WHEN** the agent sends `edit_plan_item` with `plan_item` set to the text `{"plan_id": ..., "status": ...}`
- **THEN** the call is refused with `INVALID_ARGUMENT`, names a versioned item id as the accepted form, and the save is kept
