## ADDED Requirements

### Requirement: A new row may state the date that it holds

A Records collection without value timelines SHALL accept `effective_at` on a new row when a top-level field of that row holds the same value, and SHALL store the row as sent. It SHALL refuse `effective_at` with `TIMELINE_UNAVAILABLE` on a new row that does not hold the value and on every edit, and the refusal SHALL name the accepted form. A refused call SHALL declare no field that its `new_fields` names.

#### Scenario: The row holds the date

- **WHEN** a new row in a file collection has `date: 2026-03-07` and the call states `effective_at: 2026-03-07`
- **THEN** the row is stored with its date

#### Scenario: The row does not hold the date

- **WHEN** a new row in a file collection has no field with the value that `effective_at` states
- **THEN** the call is refused with `TIMELINE_UNAVAILABLE` and nothing is written

#### Scenario: The refused row also adds a field

- **WHEN** a row in a file collection names an undeclared field in `new_fields` and states an `effective_at` that it does not hold
- **THEN** the call is refused with `TIMELINE_UNAVAILABLE` and the collection does not declare the field

### Requirement: An age or a term is measured in calendar units

The measurement-unit vocabulary SHALL hold the week as a unit of time, and the month and the year as units of a quantity of their own in which a year is 12 months. A month or a year SHALL NOT convert to days. The refusal of an unknown unit SHALL compare a symbol as the caller wrote it, or in another case, and SHALL compare only names after folding.

#### Scenario: An age in years

- **WHEN** a new number field takes `{value: 9, unit: years}`
- **THEN** the field declares the year as its unit and stores `9`

#### Scenario: A year named for a field in days

- **WHEN** a field that declares the day takes `{value: 1, unit: year}`
- **THEN** the write is refused and nothing is converted

### Requirement: Money is measured in its own currency

The measurement-unit vocabulary SHALL hold each active ISO 4217 currency as a unit with its code as symbol, and each currency SHALL be its own quantity, so no conversion between two currencies exists. The sign `€` SHALL name the euro, and a sign that several currencies share SHALL name none. A code that ISO 4217 later retires SHALL stay in the vocabulary. A write that names another currency than the field declares SHALL be refused.

#### Scenario: A price in a new field

- **WHEN** a new number field takes `{value: 12.5, unit: EUR}`
- **THEN** the field declares the euro as its unit and stores `12.5`

#### Scenario: Another currency

- **WHEN** a field that declares the euro takes `{value: 10, unit: USD}`
- **THEN** the write is refused and nothing is converted

### Requirement: A growing unit pack keeps a vault's own units

A vault unit that shares a symbol, spelling or name with a shipped unit of another key SHALL stay in force, and both SHALL stay readable by key. A text that both answer to SHALL name the vault's unit, and the registry SHALL report the overlap as a warning. A save SHALL refuse a new overlap and SHALL accept a change or a removal of a saved one. A unit that a removal deprecates SHALL still serve the fields that declare it.

#### Scenario: The pack ships a code that a vault unit has

- **WHEN** the overlay holds `eur` with symbol `EUR`, a field declares `eur`, and the pack gains `euro` with the same symbol
- **THEN** a read shows the field in `EUR`, a write of `{value: 4, unit: EUR}` stores `4`, and inspect reports the overlap as a warning

### Requirement: A vault unit keeps a key that the pack ships later

A vault unit whose key the pack ships SHALL stay in force under that key, and the registry SHALL report it as a warning. `remove` SHALL take the row out of the overlay, the shipped unit SHALL then apply, and the reply SHALL say so. A row that the registry refuses for another reason SHALL leave only itself out and SHALL be an error finding on its key.

#### Scenario: A working week

- **WHEN** the overlay holds a unit `week` of 40 hours, a field declares it and holds `1`, and the pack ships `week`
- **THEN** the field reads as 40 hours, and inspect reports a warning on `week`

#### Scenario: The owner removes the row

- **WHEN** a save removes `week` from the overlay
- **THEN** the shipped week applies, and the reply says that it applies to stored values too

### Requirement: A rate is no unit

A text with a mark beyond the letters, digits, spaces and punctuation of a name SHALL NOT match a unit's name after folding. The refusal of an amount of money for something SHALL name the currency alone, the refusal of any other rate SHALL be that of an unknown unit, and the refusal of a sign that several currencies share SHALL ask for the three-letter code.

#### Scenario: A price for each month

- **WHEN** a new field takes `{value: 12.99, unit: "€/month"}`
- **THEN** the write is refused, stores nothing, and says to send the unit `EUR`

#### Scenario: A speed

- **WHEN** a new field takes `{value: 90, unit: "km/h"}` and no unit has that symbol
- **THEN** the write is refused as an unknown unit, and the refusal does not offer `km`

### Requirement: A symbol that is also another unit's name is refused

A shipped symbol or spelling that is, after folding, a name of another shipped unit or a whole word of one SHALL be refused with `UNIT_AMBIGUOUS` and the key of each unit, and the refusal SHALL say to write the name. In a field that declares one of these units, the text SHALL name that unit. Another case of the text SHALL match names alone. A suggestion SHALL NOT give a symbol that would be refused.

#### Scenario: Kilograms or som

- **WHEN** a new field takes `{value: 80, unit: KGS}`
- **THEN** the write is refused naming `kilogram` and `som`, and `{value: 80, unit: kgs}` is kilograms

#### Scenario: The field settles the meaning

- **WHEN** `{value: 80, unit: KGS}` is written to a field that declares `kilogram`, and to one that declares `som`
- **THEN** each field stores `80` in its own unit
