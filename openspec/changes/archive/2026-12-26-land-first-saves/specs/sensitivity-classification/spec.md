## MODIFIED Requirements

### Requirement: A row keeps its declared classes

`add_record` SHALL accept an optional list of classes. A store row SHALL store the union of its own classes and the collection's floor in its governance metadata. A file collection SHALL keep its declared classes on the row.

#### Scenario: A file row names a class

- **WHEN** a row in a file collection declares the registered class `financial`
- **THEN** the row stores `financial` and reports `declared` as the basis

## ADDED Requirements

### Requirement: A labelled row declares the label field

A row that starts a collection with `new_collection` SHALL declare the `sensitivity` array of strings from its own list, and `new_fields` SHALL add that field to a collection that lacks it. The field SHALL NOT count toward the field bound of an automatic collection. A class that the registry does not hold SHALL be refused before a collection or field is declared, and that refusal SHALL also say to give the column another name if the value is no privacy label.

#### Scenario: The first row of a new collection names a class

- **WHEN** `add_record` carries `new_collection` and the registered class `health`
- **THEN** the created collection declares the `sensitivity` field and the row stores `health`

#### Scenario: A later row names a class in a collection without the field

- **WHEN** a row names `health` in a collection that declares no `sensitivity` field
- **THEN** the refusal carries a retry with `new_fields`, and that retry stores the row with `health`

#### Scenario: The first row names an unknown class

- **WHEN** `add_record` carries `new_collection` and a class that the registry does not hold
- **THEN** the write is refused with the registered classes and the advice on the column's name, and no collection exists afterwards

### Requirement: A class written as one string is a list of one

`add_record` and `edit_record` SHALL read a `sensitivity` value that is one string as a list of one class, in the call that declares the field and in a field that is an array of strings. A collection that declares its own `sensitivity` field as a string SHALL keep the text, which is no class.

#### Scenario: The first row writes its class as one string

- **WHEN** `add_record` carries `new_collection` and an `item` with `sensitivity: health`
- **THEN** the created collection declares an array of strings and the row stores the class `health`

#### Scenario: A column of the same name holds text

- **WHEN** a collection declares `sensitivity` as a string and a row writes `ISO 400` in it
- **THEN** the row stores the text and carries no class
