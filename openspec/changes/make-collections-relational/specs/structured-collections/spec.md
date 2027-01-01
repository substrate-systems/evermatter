## MODIFIED Requirements

### Requirement: Minimal typed item schemas
Collection schemas SHALL support required and optional open-vocabulary fields with bounded primitive types, enums, arrays, objects, date or datetime values, a declared measurement unit, and link fields. A schema SHALL NOT declare a schema-excluded frontmatter field name. Only identity and schema-version mechanics SHALL apply to every schema; every other concern SHALL be present only when the schema makes it meaningful. A field's `units` list SHALL be descriptive metadata that no write checks.

#### Scenario: Domain fields validate before publication
- **WHEN** an item violates a required field, type, enum, identifier, or declared `unit`
- **THEN** append or update refuses before any canonical file or history entry is published

#### Scenario: Uncertainty is never a numeric confidence field
- **WHEN** a schema declares a field for uncertainty
- **THEN** it cannot be named as a numeric confidence field, because the schema-excluded set forbids that name

#### Scenario: Optional schema inference is advisory
- **WHEN** Exomem infers a candidate schema from existing human-authored items
- **THEN** it returns a bounded proposal with provenance and does not make that proposal binding or rewrite historical items without explicit adoption

#### Scenario: A schema-excluded field name cannot be declared
- **WHEN** a manifest declares a schema-excluded name among its item schema fields or as its Markdown-log note field
- **THEN** collection create and revise refuse before any bytes are published, and the projected manifest authoring contract discloses the excluded names so a client authoring from the contract alone never has to guess one

#### Scenario: A schema declaring one before this contract stays parseable
- **WHEN** a manifest written before this contract declares a schema-excluded name
- **THEN** parsing, loading, discovery, resolution, and query continue to behave exactly as before, because the refusal lives at the write entry points and never in the parser

## ADDED Requirements

### Requirement: Measurement units are vocabulary

The shipped vocabulary SHALL include a `measurement-units` registry whose entries are keyed by name and carry a case-sensitive `symbol` and `spellings`, a `quantity`, and a `factor` and `offset` to the quantity's reference unit as rational strings. A vault SHALL add units in its overlay. The registry SHALL refuse two entries of one origin with one symbol or spelling, and SHALL keep `symbol`, `quantity`, `factor` and `offset` fixed once an entry exists. Code SHALL NOT name a unit or a quantity.

#### Scenario: A vault adds a unit
- **WHEN** an owner adds `stone` with symbol `st`, quantity `mass` and factor `635029318/100000000` to the overlay
- **THEN** a field with unit `kilogram` stores 12.7 for `{value: 2, unit: "st"}`

#### Scenario: A symbol cannot be taken twice
- **WHEN** a save adds an overlay entry with a symbol that another entry already has
- **THEN** the save is refused naming the other entry

### Requirement: A written unit never reaches a unit its writer did not name

A written unit SHALL match a symbol or spelling exactly, and a key, label or alias after case folding. The registry SHALL refuse an alias that folds onto its own entry's symbol or spelling, and a vault name that folds onto a symbol or spelling of another vault entry. A name that matches two shipped units, or two vault units, SHALL be refused with both. A measure whose size differs by country SHALL be keyed by its country, so that a bare name for it is refused with the closest known units.

#### Scenario: A case variant of a symbol is not another unit
- **WHEN** a row writes `{value: 2, unit: "ML"}` and no unit has the symbol or spelling `ML`
- **THEN** the write is refused, and `ML` is never stored as millilitres

#### Scenario: A measure that differs by country is not guessed
- **WHEN** a row writes `{value: 1, unit: "cup"}`
- **THEN** the write is refused and the refusal names `us-cup` among the closest known units

### Requirement: A quantity has one reference unit

The reference unit of a quantity SHALL be its unit with factor 1 and offset 0, and every factor and offset SHALL convert to it.

#### Scenario: Kilogram is the reference of mass
- **WHEN** the shipped pack is loaded
- **THEN** `kilogram` has factor 1 and offset 0, and `gram` has factor 1/1000

### Requirement: A number field converts to its declared unit

A top-level `number` or `integer` field MAY declare `unit`, a key of the `measurement-units` registry. A row write through `add_record`, `edit_record` or `change_records` append or update SHALL take a bare number in that unit, or `{value, unit}` naming a unit of the same quantity, and store the converted value; its receipt SHALL name each conversion. An import or bulk upsert SHALL take bare numbers in the declared unit.

#### Scenario: Kilograms into a gram field
- **WHEN** a row writes `{value: 1.713, unit: "kg"}` to a field with unit `gram`
- **THEN** the row stores 1713 and the receipt says it stored 1713 g from 1.713 kg

#### Scenario: A conversion that does not terminate is rounded once
- **WHEN** a row writes `{value: 350, unit: "°F"}` to a field with unit `degree-celsius`
- **THEN** the row stores 176.667

#### Scenario: Another quantity is refused
- **WHEN** a row writes `{value: 27, unit: "ml"}` to a field with unit `gram`
- **THEN** the write is refused, naming `gram` as the field's unit and mass as its quantity

### Requirement: A declared unit may be written as its exact symbol
A field's `unit` MAY name a unit by its exact registry symbol or spelling instead of its key. Create, validate and revise SHALL store the key that the symbol names. A folded name or an alias SHALL be refused with the key it names, and a symbol that names two units SHALL be refused with both keys.

#### Scenario: A unit declared by its exact symbol is stored as its key
- **WHEN** a manifest declares a number field with `unit: g`
- **THEN** create stores `unit: gram`, and a later `{value: 1.2, unit: "kg"}` stores 1200

#### Scenario: A unit's name is refused with its key
- **WHEN** a manifest declares a number field with `unit: grams`
- **THEN** validate refuses `UNKNOWN_MEASUREMENT_UNIT` and names `gram`

### Requirement: A conversion is rounded once, by one rule

A conversion SHALL be exact rational arithmetic, rounded half-even to two digits below the order of the source's last-digit step converted into the declared unit. The source digits SHALL come from `value` as a decimal string when sent, or else from the number's shortest representation. A bare number in the declared unit SHALL be stored unchanged. An `integer` field SHALL check for a fraction after rounding.

#### Scenario: Pounds into a gram field
- **WHEN** a row writes `{value: 0.5, unit: "lb"}` to a field with unit `gram`
- **THEN** the row stores 226.8

#### Scenario: An offset keeps the source's precision
- **WHEN** a row writes `{value: 0, unit: "°C"}` to a field with unit `kelvin`
- **THEN** the row stores 273.15

#### Scenario: A decimal string keeps its trailing zeros
- **WHEN** a row writes `{value: "1.50", unit: "kg"}` to a field with unit `gram`
- **THEN** the row stores 1500 and the receipt names 1.50 kg as the source

### Requirement: A unit that does not fit is refused with the fix

A write SHALL be refused when its unit measures another quantity, is unknown, is ambiguous, or gives a fraction for an `integer` field. The refusal SHALL name the field's declared unit and its quantity, and for an unknown unit SHALL say how to add one to the vocabulary overlay.

#### Scenario: An unknown unit
- **WHEN** a row writes `{value: 3, unit: "smidgen"}` to a field with unit `gram`
- **THEN** the write is refused, naming `gram` and how to add a unit

#### Scenario: A unit on a field that declares none
- **WHEN** a row writes `{value: 3, unit: "g"}` to a populated number field without a `unit`
- **THEN** the write is refused, and the refusal says to add a new field for the value with its unit

### Requirement: Units stay with the values that a reply returns

A query reply SHALL carry a `units` map from each returned field, SQL column or aggregate that keeps a declared `unit` to that unit's symbol. Sum, average, minimum, maximum and latest keep the field's unit; a count does not. Describe and SQL describe SHALL show each field's `unit`, and describe SHALL omit `units` when both exist. A computed SQL column SHALL carry no unit.

#### Scenario: A row read carries its units
- **WHEN** an agent queries a collection whose `salted_gross` field has unit `gram`
- **THEN** the reply's `units` map gives `salted_gross` the symbol `g`

#### Scenario: A total keeps its unit and a count does not
- **WHEN** an agent groups rows and asks for the sum of `salted_gross` and the count of rows
- **THEN** the `units` map gives the sum the symbol `g` and gives the count no unit

### Requirement: A statement that combines SELECTs names no unit

A column of a SQL statement that combines SELECTs, with `UNION`, `INTERSECT`, `EXCEPT` or a recursive common table expression, in the statement itself or in a saved view that it reads, SHALL carry no unit, because SQLite types such a column from one SELECT only and the engine cannot see what the others compute.

#### Scenario: A union names no unit
- **WHEN** a SQL statement selects a field in `gram` and, with `UNION ALL`, a field in `kilogram`, a field with no unit, or a computed value such as `salted_gross * 1000`, `count(*)` or `length(run)` into the same column
- **THEN** the `units` map gives that column no unit

### Requirement: A declared unit is fixed once a value was stored

A revise SHALL add, change or remove a field's `unit`, or give a unit to a field it adds, only while no current, retracted or earlier version of a row has stored a value under that field's name, because history reads those values in the current unit. Otherwise it SHALL be refused with `UNIT_CHANGE_REFUSED`, saying to add a new field. A `units` list SHALL NOT vouch for stored values. Where a writer cannot tell cheaply, a field SHALL count as having stored values.

#### Scenario: A populated field without a unit
- **WHEN** a revise adds unit `gram` to a field that stores values, whether or not its `units` list holds `g`
- **THEN** the revise is refused, and the refusal says to add a new field with that unit

#### Scenario: A populated field's unit is removed
- **WHEN** a revise removes unit `gram` from a field that stores values
- **THEN** the revise is refused, and the refusal says to add a new field

#### Scenario: A unit removed and then added back in two revises
- **WHEN** one revise removes unit `gram` from a field that stores 5 and sets its `units` list to `[kg]`, and a second revise declares unit `kilogram`
- **THEN** both revises are refused, and the field still reads 5 g

#### Scenario: Only history holds the value
- **WHEN** a field in `gram` stored 5 in a row that was then retracted, or whose value was later cleared, and a revise declares unit `kilogram`
- **THEN** the revise is refused, and history still reads 5 g

#### Scenario: A field added under an earlier field's name
- **WHEN** the only row that stored 5 in `count` was retracted, a revise removed `count`, and a later revise adds `count` with unit `kilogram`
- **THEN** the revise is refused, and the refusal says to give the new field another name

#### Scenario: An empty field takes a unit
- **WHEN** a revise adds unit `gram` to a field that never stored a value
- **THEN** the revise is stored, and a later `{value: 0.002, unit: "kg"}` stores 2

### Requirement: An ordered filter leaves out a row without a value

A `filters` predicate `gt`, `gte`, `lt` or `lte`, and a `date_from` or `date_to` bound on the date column that the query uses, SHALL NOT match a row whose field is missing, null or empty text. `missing` SHALL still select such a row. The Python and the native reader SHALL answer alike.

#### Scenario: What is due by a day
- **WHEN** a query asks for rows with `due` at most `2026-03-01`, and one row has that date, one a later date and one no date
- **THEN** only the row with that date is returned
- **AND** `missing` on `due` returns only the row without a date

### Requirement: Date bounds read the declared date field

`date_from` and `date_to` without a `date_column` SHALL read the field `date` where the schema that the caller may read declares it, whichever rows hold a value, and else its only field of type `date`. The reply SHALL name the chosen field. Where no field is settled, the query SHALL be refused before a row is read, and the refusal SHALL name the `date` and `datetime` fields that `date_column` can take, or say that there is none. The Python and the native reader SHALL answer alike.

#### Scenario: The first rows hold no date
- **WHEN** a list declares `date`, its first 600 rows hold none, three later rows do, and a query sends `date_to` alone
- **THEN** only the later rows up to that day are returned

#### Scenario: The date field has another name
- **WHEN** a list declares `seen_on` as its only `date` field, and a query sends `date_from` without `date_column`
- **THEN** only the rows with `seen_on` from that day on are returned, and the reply names `seen_on`

#### Scenario: No single date field
- **WHEN** a list declares two `date` fields under other names than `date`, or none, and a query sends `date_from` without `date_column`
- **THEN** the query is refused, and the refusal names both fields, or says that the list declares none

#### Scenario: A derived collection
- **WHEN** a query sends `date_from` without `date_column` to a collection derived from files
- **THEN** it is refused as before, and the refusal names the typed query
