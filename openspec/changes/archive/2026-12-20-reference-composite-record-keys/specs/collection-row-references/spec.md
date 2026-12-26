## MODIFIED Requirements

### Requirement: A collection field declares a reference to one target collection

A Records or Planning manifest SHALL let a string field, an array of strings, or a string property of objects in an array declare `references: {collection: <collection ref>}`. A scalar field SHALL be single-valued and an array SHALL be many-valued. Code SHALL NOT list relations or branch on a relation name.

#### Scenario: A diary field refers to a sites collection

- **WHEN** an owner revises a diary manifest so that `site` declares `references: {collection: <sites ref>}` and Sites has the natural key `site_id`
- **THEN** the revise commits, and a diary row whose `site` equals a released site's `site_id` reads that site as resolved

#### Scenario: Withheld and missing targets are refused alike

- **WHEN** one revise names a target collection the author cannot read and its twin names one that does not exist
- **THEN** both are refused with the same error, which names nothing about either target

## ADDED Requirements

### Requirement: Create and revise refuse a target that cannot be referenced

For a new or changed declaration, create and revise SHALL refuse a target that is missing, in another vault or not admitted to the author with one generic error, before naming anything about the target. They SHALL then refuse, naming what to change, a declaring field that is not a string, a target key field that it supplies and that is not typed string, date or datetime, and a source or target collection that is not store-backed.

#### Scenario: The source field holds a number

- **WHEN** an owner declares `references` on an integer field of the diary
- **THEN** the revise is refused, and the refusal names the field and the type it needs

### Requirement: A reference to a composite key maps every key field

When the target's natural key has more than one field, a single-valued top-level field SHALL declare `key`, which maps each key field of the target to a top-level, single-valued field of the row. The declaring field SHALL be one of them, and the others SHALL have the type of the key field they supply. A new or changed declaration with a missing, incomplete, unneeded or mistyped `key` SHALL be refused, naming every key field of the target and those without a valid source.

#### Scenario: Loans refer to a catalogue with a two-field key

- **WHEN** Catalogue has the natural key `library` and `shelfmark`, and Loans declares on `item_mark` the reference `{collection: <catalogue ref>, key: {library: lending_library, shelfmark: item_mark}}`
- **THEN** a loan row reads the catalogue row with that library and shelfmark as resolved, and no loan row was rewritten

#### Scenario: The mapping is missing

- **WHEN** the same declaration omits `key`
- **THEN** the revise is refused, and the refusal names `library` and `shelfmark` as the key fields to map

### Requirement: A revise keeps every mapped source field

Every create and revise SHALL refuse a manifest whose `key` names a field that the manifest lacks or that is not top-level and single-valued, also when the declaration is unchanged. A changed type of a mapped field SHALL be checked against the target as a changed declaration is. A target that is later deleted or withheld SHALL NOT block a revise that changes neither.

#### Scenario: A mapped field is removed

- **WHEN** an owner removes `lending_library` from Loans while `item_mark` still maps it
- **THEN** the revise is refused, and the refusal names the field and the reference that uses it

#### Scenario: The catalogue is gone

- **WHEN** Catalogue was deleted and the owner revises an unrelated field of Loans
- **THEN** the revise commits

### Requirement: A composite reference resolves by all its parts

The mapped values SHALL together match the target's natural key. A declaring field that holds a value while another mapped field holds none SHALL read `unresolved`. A canonical row ref in the declaring field SHALL resolve by itself. One function SHALL build the matched key for forward resolution and for the inverse index, and a report of an unresolved composite value SHALL add `key`, the value of each target key field, to the declaring field's value; a row ref has no parts and adds none.

#### Scenario: One part of the key is missing

- **WHEN** a loan row holds an item mark and no lending library
- **THEN** its reference reads `unresolved` and counts in `unresolved_rows`

#### Scenario: The same shelfmark in two libraries

- **WHEN** two libraries hold a book under one shelfmark and a loan names the second library
- **THEN** the loan resolves to the second library's book only

### Requirement: A changed mapping never serves old matches

A revise that changes `key` SHALL reset the inverse index of that reference. An inverse read SHALL report warming until the index is built again, as for a new declaration.

#### Scenario: The library comes from another field

- **WHEN** an owner changes the mapping of `library` from `lending_library` to `owning_library`
- **THEN** an inverse read on a catalogue row reports warming, and then lists only the loans whose owning library matches

### Requirement: A composite reference needs every part to be readable

A query that depends on a composite reference SHALL be refused with `QUERY_FIELD_UNAVAILABLE` when the caller cannot read a mapped source field or any field of the target's natural key. `inspect` SHALL omit an inbound declaration with a mapped source field that is withheld from the caller, and an inverse expansion that names it SHALL be refused with the same code.

#### Scenario: A withheld library field

- **WHEN** a caller who cannot read `lending_library` on Loans asks for the title of each loan's book
- **THEN** the query is refused with `QUERY_FIELD_UNAVAILABLE`

### Requirement: A read that cannot follow a reference refuses a path through it

A plain query, a timeline and the read of one row SHALL refuse a path through a declared reference with `INVALID_RECORD_QUERY_FIELD` before they read rows. A plain query's message SHALL show a typed query call that runs as shown and holds no text of the request, and SHALL say where that query takes the path or the reference. The message SHALL fit in 512 UTF-8 bytes.

#### Scenario: A filter through a reference names the query that follows it

- **WHEN** a plain query filters a collection of renewals on `loan.lending_library`
- **THEN** it is refused, and the message shows a typed query call and the form of `where` that takes the path

#### Scenario: A reference with several values

- **WHEN** a plain query names a path through a reference that holds several values
- **THEN** the message says that `related` lists the linked rows, and that their fields do not filter, sort or select

#### Scenario: A timeline through a reference

- **WHEN** a timeline filters on a path through a reference
- **THEN** the message says to read the linked row in its own collection, and shows no typed query

#### Scenario: A withheld field stays hidden

- **WHEN** the path starts with a field that the caller may not read
- **THEN** the answer is the one for an absent field, and names no reference
