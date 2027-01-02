## MODIFIED Requirements

### Requirement: A labelled row declares the label field

A row that starts a collection with `new_collection` SHALL declare the `sensitivity` array of strings from its own list, and `new_fields` SHALL add that field to a collection that lacks it. The field SHALL NOT count toward the field bound of an automatic collection. A class that the registry does not hold SHALL be refused before a collection or field is declared, and that refusal SHALL also say to give the column another name if the value is no privacy label.

#### Scenario: The first row of a new collection names a class

- **WHEN** `add_record` carries `new_collection` and the registered class `health`
- **THEN** the created collection declares the `sensitivity` field and the row stores `health`

#### Scenario: A later row names a class in a collection without the field

- **WHEN** a row names `health` inside its `item` in a collection that declares no `sensitivity` field
- **THEN** the refusal carries a retry with `new_fields`, and that retry stores the row with `health`

#### Scenario: The first row names an unknown class

- **WHEN** `add_record` carries `new_collection` and a class that the registry does not hold
- **THEN** the write is refused with the registered classes and the advice on the column's name, and no collection exists afterwards

## ADDED Requirements

### Requirement: The label argument of a row adds its own field

The `sensitivity` argument of `add_record` SHALL ask for the label field by itself: on a collection that lacks the field, the call adds it under the bounds of `new_fields` and saves the row with its label. Where the server may not add the field, the row SHALL be refused and held with the proposed `revise`. A `sensitivity` field of another type SHALL keep its declaration, and SHALL judge the label. A row SHALL NOT be saved without a label that its call carries.

#### Scenario: A later row carries the argument in a collection without the field

- **WHEN** capture is silent and `add_record` carries `sensitivity: [health]` for a collection that declares no `sensitivity` field
- **THEN** the same call adds the field and stores the row with `health`

#### Scenario: A labelled row waits in the queue

- **WHEN** that call is queued behind another save and is applied later
- **THEN** its replay adds the field and stores the row with `health`

#### Scenario: Capture is not silent

- **WHEN** `proactive_capture` is `advisory` and `add_record` carries `sensitivity: [health]` for a collection that declares no `sensitivity` field
- **THEN** nothing is saved, the row is held, and the refusal carries the `revise` that adds the field

#### Scenario: The collection has a sensitivity field of its own

- **WHEN** `add_record` carries `sensitivity: [health]` for a collection whose `sensitivity` field is a number
- **THEN** the row is refused and the field keeps its declaration
