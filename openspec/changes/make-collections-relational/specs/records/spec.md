## MODIFIED Requirements

### Requirement: An automatic collection creation is bounded by the server

`records.create` SHALL accept `automatic: true` for an agent-initiated creation, and without it SHALL behave as before. With it, the server SHALL refuse `AUTOMATIC_CREATION_REFUSED`, naming the failed bound in the details and creating nothing, unless every bound in the scenarios holds. The bounds SHALL be defined once, beside the check, and SHALL hold on a vault with a collection store and on a vault with none.

#### Scenario: Every bound is checked
- **WHEN** an agent creates a collection with `automatic: true`
- **THEN** the server creates it only if the effective `proactive_capture` is `silent`, the manifest uses the Records profile and declares a natural key, the item schema has at most 24 fields that no saved import of the manifest fills and that declare no reference, counting the properties of an object field and of an array's items, the manifest has no key beyond `imports` and those of the minimal manifest (`type`, `exomem_id`, `title`, `semantic_profile`, `collection_version`, `schema_version`, `lifecycle`, `storage` and `item_schema`, whose own keys are `natural_key` and `fields`), each declared reference names an existing store-backed collection that the creator can read, and the vault created fewer than 10 collections automatically in the last 24 hours

#### Scenario: A refusal leaves the confirmed create available
- **WHEN** an automatic creation is refused
- **THEN** the refusal says to propose the collection and create it without the flag after the user confirms, except under `off`, where it says to create it without the flag only if the user asked for it, and in every case the confirmed create stays available

#### Scenario: The receipt and the inventory report the flag
- **WHEN** an automatic creation commits
- **THEN** its receipt records `automatic: true` and the collection inventory reports for each collection whether it was created automatically

#### Scenario: The 24-hour count reads each storage mode's own record
- **WHEN** the server counts the automatic creations in the last 24 hours
- **THEN** a store vault reads the collections' create transactions, a file-only vault reads the marker that an automatic create adds to its activity-log entry, a vault with both counts both, and no count scans all history

#### Scenario: A minimal automatic creation commits under silent capture
- **WHEN** `proactive_capture` is `silent` and an agent creates a Records collection with a natural key and 6 fields with `automatic: true`
- **THEN** the collection exists, the receipt records `automatic: true`, and the inventory reports the collection as created automatically

#### Scenario: A minimal automatic creation commits on a file-only vault
- **WHEN** the vault has enrolled no collection store, `proactive_capture` is `silent`, and an agent creates a Records collection with a natural key and 6 fields with `automatic: true`
- **THEN** the collection exists, the receipt records `automatic: true`, and the inventory reports the collection as created automatically

#### Scenario: Advisory capture refuses an automatic creation
- **WHEN** `proactive_capture` is `advisory` and an agent creates a collection with `automatic: true`
- **THEN** the server refuses `AUTOMATIC_CREATION_REFUSED` naming the disposition, and no collection exists

#### Scenario: Advisory and off capture word the way forward differently
- **WHEN** an agent creates a collection with `automatic: true` under `advisory`, and again under `off`
- **THEN** the first refusal says to propose the collection and create it after the user confirms, and the second says to create it only if the user asked for it

#### Scenario: A schema over the bound is refused
- **WHEN** an agent creates a collection with 25 fields that no saved import fills, or with no natural key, with `automatic: true`
- **THEN** the server refuses `AUTOMATIC_CREATION_REFUSED` naming that bound, and the same manifest without the flag still creates normally

#### Scenario: Nested properties count toward the field bound
- **WHEN** an agent creates a collection with 3 fields, one of them an object that declares 23 properties, with `automatic: true`
- **THEN** the server refuses `AUTOMATIC_CREATION_REFUSED` naming the field bound with 26 fields, and a manifest that totals 24 commits

#### Scenario: A key beyond the minimal manifest is refused
- **WHEN** an agent creates a collection with `automatic: true` whose manifest declares `governance`, `templates`, saved views or a key of `item_schema` beyond `natural_key` and `fields`
- **THEN** the server refuses `AUTOMATIC_CREATION_REFUSED` naming the authored features, and the same manifest without the flag still creates

#### Scenario: The daily bound holds
- **WHEN** the vault created 10 collections automatically in the last 24 hours and an agent creates an eleventh with `automatic: true`
- **THEN** the server refuses `AUTOMATIC_CREATION_REFUSED` naming the daily bound

#### Scenario: A reference field does not count toward the field bound
- **WHEN** an agent creates a collection with `automatic: true` whose 24 content fields are joined by one field that declares a reference
- **THEN** the create commits

#### Scenario: Validation refuses what commit refuses
- **WHEN** `records.validate` or a preview checks an automatic manifest whose reference names a target that commit would refuse
- **THEN** it refuses with the same error

#### Scenario: A file-only vault refuses a reference
- **WHEN** an agent on a vault without a collection store creates a collection with `automatic: true` that declares a reference
- **THEN** the create is refused, saying that a reference needs a store collection, and nothing is created

### Requirement: `add_record` creates a minimal collection for its first row

`add_record` SHALL accept `new_collection`, an object with `natural_key`, a non-empty list of field names that the row's `item` carries, and optional `references`, a mapping from a field of the row to a target: the title or ref of an existing collection, or `{collection, key}` for a collection whose natural key has several fields, where `key` maps each of those fields to the field of the row that holds it. When `collection` is a title that names no collection, the server SHALL draft a minimal Records manifest from the row, create it through the automatic create so that every bound of `records.create` with `automatic: true` holds, and append the row, as one governed call with one receipt. The server SHALL resolve each reference target as `query_records` resolves a collection and SHALL declare the reference by the target's id. A target that the caller cannot read SHALL be refused exactly as a missing one, saying how to make a collection readable; a target whose store this process does not serve SHALL get the resolver's unserved reply. Neither SHALL name the target.

#### Scenario: The manifest is drafted from the row
- **WHEN** the server drafts the collection from the row
- **THEN** the title is `collection`, the declared natural key is required, each key of `item` is a field typed from its value's JSON shape (string, number for every JSON number, boolean, or date for an ISO calendar-date string, or from a measured value `{value, unit}`, which types a number field with that `unit`; the row's own `sensitivity` classes type an array of strings), the manifest declares no saved views, rollups or derived rows, and declares a reference on each field that `references` names, and storage is the vault's default

#### Scenario: `new_fields` beside `new_collection` adds nothing
- **WHEN** the call that starts the collection also names fields of the row in `new_fields`
- **THEN** it creates the collection and the row as without them, and `options.references` in that call is refused, saying to put the links in `new_collection.references`

#### Scenario: The receipt names the creation and the row
- **WHEN** the call commits
- **THEN** the receipt names the created collection and the row and records `automatic: true`

#### Scenario: A title with a character that ends a line is refused
- **WHEN** `collection` holds a control character, a line break included, or a Unicode line or paragraph separator
- **THEN** the call is refused with `INVALID_COLLECTION_REFERENCE` and creates nothing

#### Scenario: A title with other spacing or format characters creates its collection
- **WHEN** `collection` holds a no-break space, an ideographic space or a format character such as a right-to-left mark
- **THEN** the collection is created with that title verbatim

#### Scenario: A row that the drafted collection would refuse creates nothing
- **WHEN** the row lacks a natural-key field or holds a null key, or fails the drafted schema
- **THEN** the call is refused with the append's own validation code before anything is created

#### Scenario: A refused bound returns the confirmed create
- **WHEN** a bound refuses the automatic creation
- **THEN** nothing is created and the refusal carries the confirmed create call with the manifest the server would have created, so the agent can propose exactly that collection

#### Scenario: One call creates the collection and adds the row on a file-only vault
- **WHEN** the vault has no collection store, `proactive_capture` is `silent`, and an agent calls `add_record` with a title that names no collection, a row and `new_collection`
- **THEN** the collection exists with the row, the receipt records `automatic: true` and names the created collection, and the inventory reports the collection as created automatically

#### Scenario: One call creates the collection and adds the row on a store vault
- **WHEN** the vault has a collection store that a running service serves, `proactive_capture` is `silent`, and an agent makes the same call to that service
- **THEN** the service creates the collection in the store and appends the row on its store thread, the receipt records `automatic: true`, and the inventory reports the collection as created automatically

#### Scenario: Advisory capture refuses and returns the collection it would have created
- **WHEN** `proactive_capture` is `advisory` and an agent calls `add_record` with `new_collection`
- **THEN** the server refuses `AUTOMATIC_CREATION_REFUSED`, no collection or row exists, and the refusal carries the create call with the drafted manifest, which creates the collection when the user confirms

#### Scenario: A row without its natural key creates nothing
- **WHEN** an agent calls `add_record` with `new_collection` and a row that lacks a natural-key field
- **THEN** the server refuses with the append's validation code naming the field, and no collection exists

#### Scenario: An existing title appends without creating
- **WHEN** `collection` names an existing collection and the call carries `new_collection`
- **THEN** the call is a plain append, no collection is created, and the receipt does not say that it created one

#### Scenario: A repeated call creates once
- **WHEN** an agent repeats the same `add_record` call that created a collection, under the same idempotency key or a new one
- **THEN** the call returns the recorded result or a replay of the row, and the vault holds one collection

#### Scenario: A child collection links to its parent in the call that creates it
- **WHEN** an agent appends a row to a new title with `new_collection: {natural_key: [batch], references: {batch: "Drying runs"}}`, and "Drying runs" is a readable store collection keyed on one string field
- **THEN** the collection is created with `batch` referencing "Drying runs", the row commits, and a query that names `batch` reads it as resolved

#### Scenario: A child links to a parent that several fields identify
- **WHEN** an agent appends a row to a new title with `references: {batch: {collection: "Batches", key: {fruit: fruit, batch: batch}}}`, and "Batches" is a readable store collection keyed on `fruit` and `batch`
- **THEN** the collection is created with that reference, the row commits, and a query that names `batch` reads the parent row that both values name

#### Scenario: A target named without its whole key is refused with a proposed key
- **WHEN** a readable target's natural key has several fields and the call gives its title alone, or a `key` that leaves one of them out
- **THEN** the call is refused with `UNSUPPORTED_REFERENCE_TARGET`, nothing is created, and the message names the target's key fields and proposes a `key` that maps each of them to the field of the collection that has its name and type, and leaves any other place open
- **AND** the message says which places were filled by name alone and must be checked, and the reply offers no finished call
- **AND** when the collection's natural key holds some of the mapped fields but not all, the message says that rows of two parents can share one identity

#### Scenario: A target that no reference can match is refused as such
- **WHEN** a readable target's natural key has several fields and one of them is a number
- **THEN** the refusal says that a key field must be a string, date or datetime, and proposes no `key`

#### Scenario: A link that would be refused is refused before the person is asked
- **WHEN** `proactive_capture` is `advisory` and `new_collection.references`, or `options.references` with `new_fields`, names such a target without its whole key
- **THEN** the call is refused for the link, and not with `AUTOMATIC_CREATION_REFUSED` or `AUTOMATIC_FIELDS_REFUSED` and a change that would fail once it is confirmed

#### Scenario: A withheld target is refused as a missing one
- **WHEN** one call names a reference target that the agent cannot read and its twin names a title that does not exist
- **THEN** both are refused with the same error, which names neither target, and no collection is created

#### Scenario: A measured value that is still unknown types its field
- **WHEN** the first row carries `final_mass: {value: null, unit: "g"}`
- **THEN** the field is declared as a number with unit `gram` and the row stores null in it

### Requirement: `new_fields` adds the fields of a row to its collection

`add_record` and `edit_record` SHALL accept `new_fields`, a list of distinct field names that the call's `item` (append) or `changes` (update) carries and that the collection may not declare yet, and optional `options.references`, a mapping from some of the named fields to a target, in the two forms that `new_collection.references` takes. Under silent `proactive_capture` the server SHALL add each undeclared field to a Records collection's manifest through the manifest revision and its audit event, typed from the value's JSON shape (every JSON number is `number`) or from a measured value `{value, unit}`, and declaring the reference where `options.references` names one, then write the row in one call that names them in `added_fields`.

#### Scenario: The reply records the addition and leaves earlier data untouched
- **WHEN** fields are added
- **THEN** the reply records `automatic: true`, existing fields and rows stay untouched, and an existing row holds no value for a new field

#### Scenario: The create record decides the field-count bound
- **WHEN** an addition would pass 24 fields that no saved import of the collection fills
- **THEN** a collection that the owner made, or that a confirmed create made, takes the fields with no field-count bound; the server decides that from the collection's own create record, a store collection's create transaction or a file collection's create line in the activity log, and treats a collection whose create record it cannot read in full as not created automatically

#### Scenario: A refusal changes nothing and carries the proposal
- **WHEN** the effective `proactive_capture` is not `silent`, or a collection created automatically would declare more than 24 item fields that no saved import fills
- **THEN** the server refuses `AUTOMATIC_FIELDS_REFUSED` naming the failed bound and changes nothing; the refusal carries the proposal and the confirmed `revise`, keeps the proposal and names why in `retry_unavailable` when that revise cannot be drafted, and under `off` says to make the change only if the user asked for it; at the field bound it also says to save the rest of the row now without the new fields and to tell the user each field that was not added and its value

#### Scenario: The revise edits only the fields
- **WHEN** the confirmed `revise` is drafted
- **THEN** it adds each field at the end of the fields mapping, leaves every other byte, and refuses, writing nothing, an edit that would change anything but the fields

#### Scenario: An undeclared field without new_fields keeps its refusal
- **WHEN** a write names an undeclared field without `new_fields`
- **THEN** it keeps refusing `SCHEMA_UNKNOWN_FIELD`; when every issue is an undeclared field, the refusal carries the call that adds them under silent capture and otherwise the proposal and the confirmed `revise`, and renaming, retyping or removing a field stays the confirmed `revise`

#### Scenario: Silent capture adds the fields and writes the row on a file-only vault
- **WHEN** the vault has no collection store, `proactive_capture` is `silent`, and an agent calls `add_record` with a row that carries two fields the collection does not declare, named in `new_fields`
- **THEN** the collection declares both fields, typed from the values, the row is written, the earlier rows hold no value for them, and the reply records `automatic: true` and names them in `added_fields`

#### Scenario: Silent capture adds the field and writes the row on a store vault
- **WHEN** the vault has a collection store that a running service serves, `proactive_capture` is `silent`, and an agent makes the same call for a store collection to that service
- **THEN** the service revises the store collection's manifest and appends the row on its store thread, and the reply names the added field

#### Scenario: A file collection of a served store vault takes the field in process
- **WHEN** the vault is served by a running service and the call names a file collection
- **THEN** the field is added to that collection and the row is written, as on a file-only vault

#### Scenario: A capture that is not silent refuses and returns the proposal
- **WHEN** `proactive_capture` is `advisory` or `off` and an agent calls `add_record` with `new_fields`
- **THEN** the server refuses `AUTOMATIC_FIELDS_REFUSED` naming the disposition, nothing is added or written, and the refusal carries the proposed fields and the confirmed `revise`, after which the row fits the collection

#### Scenario: An undeclared field is refused with the call that adds it
- **WHEN** `proactive_capture` is `silent` and an agent writes a row with an undeclared field and no `new_fields`
- **THEN** the server refuses `SCHEMA_UNKNOWN_FIELD`, holds the candidate, and the refusal carries the call with `new_fields` that resumes it

#### Scenario: An undeclared field under advisory capture is refused with the proposal
- **WHEN** `proactive_capture` is `advisory` and an agent writes a row with an undeclared field and no `new_fields`
- **THEN** the refusal says to propose the field to the user and carries the confirmed `revise`, and carries no call with `new_fields`

#### Scenario: Another refusal beside an undeclared field carries no retry with `new_fields`
- **WHEN** a row has an undeclared field and a value that fails another field's type
- **THEN** the refusal carries no call with `new_fields`

#### Scenario: An automatic collection at the field bound refuses one more field
- **WHEN** a collection on a file-only vault that was created automatically declares 23 fields, none of them filled by a saved import, and an agent adds one field and then a second
- **THEN** the first call adds the 24th field and the second is refused `AUTOMATIC_FIELDS_REFUSED` naming the field bound, with no field added and no row written

#### Scenario: An automatic store collection at the field bound refuses one more field
- **WHEN** a store collection that was created automatically declares 24 fields that no saved import fills and an agent adds a field
- **THEN** the call is refused `AUTOMATIC_FIELDS_REFUSED` naming the field bound, with no field added and no row written

#### Scenario: A collection the owner made takes a field past 24 on a file-only vault
- **WHEN** `proactive_capture` is `silent` and a collection that was created without `automatic` declares 24 fields, and an agent adds a field
- **THEN** the call adds the 25th field and writes the row, and the reply names the added field

#### Scenario: A collection the owner made takes a field past 24 on a store vault
- **WHEN** `proactive_capture` is `silent` and a store collection that was created without `automatic` declares 24 fields, and an agent adds a field
- **THEN** the call adds the 25th field and writes the row, and the reply names the added field

#### Scenario: A create record that cannot be read does not refuse the write
- **WHEN** the activity log cannot be read in full and a collection with 24 fields has no create line that the read found
- **THEN** the server treats the collection as not created automatically, adds the field and writes the row

#### Scenario: A declared field adds nothing and its value is judged by the row
- **WHEN** `new_fields` names a field that the collection declares as a string, with a value that is a date-shaped string or a number
- **THEN** the first call writes only the row and reports no added field, and the second is refused by the row's own type validation

#### Scenario: A whole number then a fraction
- **WHEN** a first row adds a field with `new_fields` and the value `4`, and a later row carries `4.5` for it
- **THEN** the field is declared as a number and both rows commit

#### Scenario: A field that cannot be typed from one row is refused
- **WHEN** `new_fields` names an undeclared field whose value is null, a list other than the row's own `sensitivity` classes, or an object other than a measured value
- **THEN** the call is refused naming the field type and the collection is unchanged

#### Scenario: A field is added after a last field written as a block
- **WHEN** a collection's last field declares a block-style enum or a block scalar and a key follows its fields, and an agent adds a field
- **THEN** the field lands at the end of the fields mapping, the manifest stays valid and every other key and value is unchanged

#### Scenario: A refused field keeps its proposal when the revise cannot be drafted
- **WHEN** a collection's fields are written in flow style and an agent writes an undeclared field under `advisory`
- **THEN** the refusal carries the proposal and names why no revise is ready in `retry_unavailable`

#### Scenario: No new_fields retry is offered that cannot succeed
- **WHEN** a collection's fields are written in flow style and an agent writes an undeclared field under `silent`
- **THEN** the refusal carries no `new_fields` retry, and it carries the proposal and names why in `retry_unavailable`

#### Scenario: A Planning collection is refused
- **WHEN** `new_fields` names a field for a Planning collection
- **THEN** the server refuses with `RECORDS_PROFILE_REQUIRED` and the collection is unchanged

#### Scenario: A repeated call adds each field once
- **WHEN** an agent repeats a call that added a field, under the same idempotency key or a new one
- **THEN** the call returns the recorded result or a replay of the row, and the collection's manifest holds the field once

#### Scenario: Update adds the field its changes name
- **WHEN** an agent updates a row with `changes` that carry an undeclared field and name it in `new_fields`
- **THEN** the field is added and the row is updated, and the reply names the added field

#### Scenario: A call names only fields it carries
- **WHEN** `new_fields` names a field that the call's `item` does not carry
- **THEN** the call is refused as invalid and the collection is unchanged

#### Scenario: A measured value types a new field
- **WHEN** `new_fields` names `final_mass` and the row carries `final_mass: {value: null, unit: "g"}`
- **THEN** the field is declared as a number with unit `gram` and the row stores null in it

#### Scenario: A new field links to an existing collection
- **WHEN** `new_fields` names `batch` and `options.references` maps `batch` to a readable store collection
- **THEN** the field is added with that reference and the row commits

#### Scenario: A new field links to a parent that several fields identify
- **WHEN** `new_fields` names `batch` and `options.references` maps it to `{collection, key}` for a readable store collection whose natural key has several fields
- **THEN** the field is added with that reference and the row commits; with the title alone the call is refused with a proposed `key`, and the collection and its fields are unchanged

#### Scenario: A reference field does not count toward the field bound of a new field
- **WHEN** an automatic collection declares 24 content fields and `new_fields` adds one field that `options.references` maps to a readable store collection
- **THEN** the field is added and the row commits

### Requirement: Records authoring is self-describing and safely preflightable

The Records product command SHALL expose `describe` and `validate` actions in addition to collection inspection and mutation. Without a `collection`, `describe` SHALL be content-free and SHALL return the complete supported manifest contract, all closed enum values, exact open constraints, and generic minimal and nested-measurement examples. It SHALL state that `item_key` is the internal UUID identity and that item identity derives from the declared natural key when `item_key` is omitted.

#### Scenario: Generic client creates the first collection without guessing
- **GIVEN** an empty sample vault and a client with no repository, skill, or fixture-manifest access
- **WHEN** the client calls `describe`, authors a manifest only from that response, and calls `validate`
- **THEN** validation succeeds without any guessed field name or enum value
- **AND** the same manifest can be created, inspected, and appended through the public command

#### Scenario: Laboratory example teaches nested observed measurements
- **WHEN** a client requests the Records authoring contract
- **THEN** the complete example shows a panel date, provenance link, and child analytes with values, inequalities, units, ranges, cancellation, and specimen qualifiers
- **AND** it contains no diagnosis, interpretation, private identity, or domain-specific storage engine

#### Scenario: Validation performs no mutation
- **WHEN** a valid or invalid manifest is submitted to `validate`
- **THEN** no manifest, source, directory scaffold, activity event, governance receipt, or writer-lease mutation is produced

#### Scenario: Refusal names every failing field
- **WHEN** an append supplies two schema-invalid values and one undeclared field
- **THEN** one refusal lists all three field paths, each with its reason and received value class

#### Scenario: Natural-key value supplied as item key
- **WHEN** `item_key` carries a value equal to one of the candidate's natural-key field values, or any non-UUID while the candidate's natural key is complete
- **THEN** the refusal keeps `INVALID_RECORD_ID`, and its details name the declared natural key, state that `item_key` is the internal UUID, and say to omit it

## ADDED Requirements

### Requirement: Records validation is a complete check without effects

`validate` SHALL return no stored item value, and SHALL run the binding parser, Records-profile rule, safe-path rules, create-only checks, and scaffold checks without requiring a mutation reason, acquiring writer authority, writing an audit event, or changing the vault. Item validation refusals SHALL name every failing field path with its reason and received value class in one response.

#### Scenario: A manifest is checked before a create
- **WHEN** a manifest that `create` would refuse is sent to `validate` without a reason
- **THEN** `validate` refuses it and the vault is unchanged

### Requirement: A described collection shows how to link to it

`describe` SHALL accept an optional `collection` and then answer exactly as `inspect` for it. The inspection of a Records collection SHALL show, from what the caller may read, its `natural_key`, its `fields` with their types, and `link`, the value that a `references` argument takes. It SHALL leave out a natural key that is partly withheld, and SHALL leave out `link` where no reference can match the collection.

#### Scenario: A parent that several fields identify
- **WHEN** an agent describes a store collection whose natural key has two text fields
- **THEN** the reply shows both, and `link` holds the collection's id and a `key` with an open place for each field; with the places filled, `add_record` with `new_collection` accepts it

#### Scenario: A parent that no reference can match
- **WHEN** a natural-key field is a number, or the collection is derived, is a file collection or is a Planning collection
- **THEN** the reply has no `link`

#### Scenario: A withheld key field
- **WHEN** the caller may not read one natural-key field
- **THEN** the reply has no `natural_key` and no `link`, and does not name that field
