## ADDED Requirements

### Requirement: An exact scalar mismatch is repaired, not refused

A Records or Planning append or update SHALL convert a value whose JSON type differs from the field's declared type when converting it back gives exactly the supplied value. The allowed conversions SHALL be a non-boolean integer to a string, canonical integer text to an integer, an integral number up to 2^53 to an integer, JSON-number text to a number, and a scalar to a one-item array. The reply SHALL report each conversion as `coerced` with the field, the supplied value and the stored value.

#### Scenario: An integer for a string field is stored as text

- **WHEN** the owner appends an item with the integer 42 for a field declared `string`
- **THEN** the item commits with the value "42"
- **AND** the reply reports `coerced` with the field, 42 and "42"

#### Scenario: Canonical integer text for an integer field is stored as a number

- **WHEN** an update sends "42" for a field declared `integer`
- **THEN** the item commits with 42 and the reply reports the conversion

#### Scenario: A single value for an array field becomes a one-item array

- **WHEN** an append sends "red" for a field declared `array` of strings
- **THEN** the item commits with ["red"] and the reply reports the conversion

#### Scenario: A Planning item is repaired the same way

- **WHEN** an `add_plan_item` call sends the integer 3 for a string field of the plan's collection
- **THEN** the item commits with "3" and the reply reports the conversion

### Requirement: Only a write's own fields are repaired

The conversion SHALL apply only to the fields that an append or update writes. Enum values SHALL NOT be case-folded, and every other mismatch SHALL stay refused. Revalidation of stored values, a manifest revision included, SHALL NOT convert.

#### Scenario: A conversion that is not exact is refused

- **WHEN** an append sends "042" or 3.5 for a field declared `integer`
- **THEN** the call is refused with the field's type error
- **AND** nothing is converted

#### Scenario: A boolean for a string field is refused

- **WHEN** an append sends true for a field declared `string`
- **THEN** the call is refused with the field's type error

#### Scenario: An enum value keeps its case

- **WHEN** an append sends "Open" for an enum field that declares "open"
- **THEN** the call is refused as an undeclared value

#### Scenario: A manifest revision does not repair stored values

- **WHEN** a revision changes a field from `integer` to `string`
- **AND** stored items hold integers in that field
- **THEN** revalidation converts none of the stored values
