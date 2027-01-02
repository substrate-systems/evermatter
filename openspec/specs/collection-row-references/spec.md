# collection-row-references Specification

## Purpose

Collection row references let a Records or Planning manifest declare that a field's values name rows in one target collection, so a single query can filter and expand across related collections without hand-kept copies. Resolution happens at read time through the target's natural key, so renamed or withheld targets surface as unresolved references rather than stale data, and a maintained `item_references` index answers inverse expansion with exact inbound counts.

## Requirements

### Requirement: A collection field declares a reference to one target collection

A Records or Planning manifest SHALL let a string field, an array of strings, or a string property of objects in an array declare `references: {collection: <collection ref>}`. A scalar field SHALL be single-valued and an array SHALL be many-valued. Code SHALL NOT list relations or branch on a relation name.

#### Scenario: A diary field refers to a sites collection

- **WHEN** an owner revises a diary manifest so that `site` declares `references: {collection: <sites ref>}` and Sites has the natural key `site_id`
- **THEN** the revise commits, and a diary row whose `site` equals a released site's `site_id` reads that site as resolved

#### Scenario: Withheld and missing targets are refused alike

- **WHEN** one revise names a target collection the author cannot read and its twin names one that does not exist
- **THEN** both are refused with the same error, which names nothing about either target

### Requirement: A value resolves only through its declared key

A canonical record or plan row ref SHALL resolve only to its named row in the target collection. Other values for a single-field key SHALL match the target's natural-key field. Comparison SHALL use the target's key normalisation: Unicode NFC for strings, ISO form for dates, case-sensitive, untrimmed. A malformed date SHALL read `unresolved`, never an error. A null, absent or empty value SHALL be no reference. A value repeated in one array SHALL count once.

#### Scenario: Case differs

- **WHEN** a diary row's `site` holds `north-field` and the site's key is `North-Field`
- **THEN** the reference does not resolve

### Requirement: Each reference read is resolved, unresolved or none

Every reference a query names SHALL read `resolved`, `unresolved` or `none` on each returned row; references the query does not name SHALL NOT be resolved. A row whose source field holds no value SHALL read `none`: it names no target, so it SHALL NOT count in `unresolved_rows` or `unresolved_values`. A reference SHALL read `unresolved` when no released target row matches or the target row is withheld. A withheld target row SHALL read exactly as a missing one. A query names a reference when it lists it in `related` or uses a dotted path through it; selecting the raw source value SHALL NOT count as naming it. A query that names a reference to a withheld or missing target collection SHALL be refused with `COLLECTION_NOT_FOUND`. A path, `related` expansion, filter, grouping or inverse expansion that depends on a target's withheld natural-key field SHALL be refused with `QUERY_FIELD_UNAVAILABLE`. A path, `related` expansion, filter or inverse expansion over a source field the caller cannot read SHALL be refused with `QUERY_FIELD_UNAVAILABLE`. `inspect` SHALL compute resolution counts and unresolved values under the caller's view, and SHALL omit inbound declarations whose source field is withheld from the caller; its output for a withheld target collection SHALL equal its output for a missing one.

#### Scenario: Withheld and missing target rows read the same

- **WHEN** one fixture's diary row names a site row the caller cannot read and its twin names a site that does not exist
- **THEN** both rows return with `site` unresolved, and no field, count or diagnostic tells them apart

### Requirement: A row query expands references, filters through them and totals honestly

A row query SHALL accept `related`, naming declared references to expand into each returned row with the target's released fields, bounded per row with an exact count. A dotted path through a single-valued reference SHALL work in select, filter and grouping. Expansion SHALL NOT multiply base rows. Each target collection SHALL pass its own admission and field plan before any of its values are read, and a truncated expansion SHALL say so with its reason. One filter SHALL feed the row page and any aggregate on the same snapshot. The aggregate SHALL report `combined` with `count`, `unresolved_rows` (combined rows where a named reference did not resolve), `excluded_unresolved` (base rows a reference filter excluded only because their reference did not resolve, whatever the cause) and `unresolved_values` (a bounded list of distinct unresolved values with their counts, marked `truncated` with the total distinct count). Every bounded list of unresolved values, including import warnings and `inspect`, SHALL carry `truncated` and the total distinct count. An aggregate SHALL accept its own `where` over the same admitted rows. A filter through a path SHALL use three-valued logic: a row SHALL be excluded and counted in `excluded_unresolved` only when the whole filter is unknown because a reference did not resolve. The row page and its cursor SHALL name the combined rows. A cursor SHALL bind the release-qualified visible-state basis of the source and each target collection, and SHALL refuse once any of them changed; a change to rows hidden from the caller SHALL NOT invalidate it. Grouping by a path SHALL report `unresolved` as a typed state, distinct from any value and from a resolved null. On a two-hop path, a failure at either hop SHALL count as unresolved, and `unresolved_values` SHALL list the source row's own values. A grouped result SHALL report `combined` per group and for the whole result. A group's `combined` SHALL carry `count`, `unresolved_rows` and `unresolved_values` and no `excluded_unresolved`, because an excluded row belongs to no group; only the whole result's `combined` carries it. A time bucket on a path field SHALL be refused with `QUERY_UNSUPPORTED`. Phase 1 SHALL evaluate a path filter, grouping or expansion on the base-row path, within the row-visit budget, and not as SQL joins.

#### Scenario: One call answers a question across three collections

- **WHEN** an agent queries the diary with a filter on `site.name`, `related: [site, skills.skill_id]`, a sum of `hours`, and a count whose own `where` keeps entries whose leave-day field is true
- **THEN** the reply lists each matching entry with its site and skills expanded, and the totals combine exactly those entries

#### Scenario: A row with an unresolved site still matches another branch

- **WHEN** an agent filters the diary on `any: [site.name = X, hours > 5]`, and one row with 6 hours names a site that does not exist
- **THEN** that row matches, and it is not counted in `excluded_unresolved`

#### Scenario: A renamed site is not a silent zero

- **WHEN** a site's key was renamed so that three diary rows still hold the old key, no other diary row holds an unresolved site, and an agent totals hours filtered on that site's name
- **THEN** `combined.count` counts only the rows that resolve, `excluded_unresolved` is 3, and `unresolved_values` lists the old key with count 3

#### Scenario: A combined row with an unresolved skill

- **WHEN** an agent totals hours over diary rows filtered on a site, expands `skills.skill_id`, and one matching row names a skill that does not exist
- **THEN** that row is combined, and `unresolved_rows` is 1

### Requirement: A write warns, under the writer's own view, and never refuses for an unresolved value

A create, append, update or import that stores a value which does not resolve for the writer SHALL commit and return a warning naming the field and value, computed under the writer's admission and field plan. An import SHALL report the count and a bounded list of distinct unresolved values.

#### Scenario: An entry written before its site exists

- **WHEN** an owner appends a diary row whose `site` names a site not yet recorded
- **THEN** the row commits, and the reply warns that `site` does not resolve

#### Scenario: Withheld and missing sites warn alike

- **WHEN** a writer who cannot read one site appends a row naming it, and its twin appends a row naming a site that does not exist
- **THEN** both rows commit with the same warning

### Requirement: Reverse expansion is bounded and never reveals a hidden collection

A row query on a target collection SHALL accept `related: [{inverse: {collection: <source ref>, field: <field path>}, limit}]`, listing the admitted source rows that refer to each returned row, capped per row, with an exact count. Only declarations of collections admitted to the caller SHALL be consulted, and `inspect` SHALL list those inbound declarations. Until the reference index is built, an inverse read SHALL report warming, never an empty list.

#### Scenario: The entries that practised a skill

- **WHEN** an agent queries a skill with the inverse of the diary's `skills.skill_id`
- **THEN** each skill row lists the diary entries that name it and how many there are

#### Scenario: A hidden source collection stays hidden

- **WHEN** a collection the caller cannot read declares a reference to the queried collection
- **THEN** an inverse expansion naming it is refused exactly as for a collection that does not exist, and `inspect` does not list it

### Requirement: Declarations change without breaking unrelated work

A revise that removes a declaration still used by a saved view in the same manifest SHALL be refused, naming the view. A saved view in another collection that depends on a removed declaration SHALL report a stale state at read time. Removing a declaration SHALL drop its index rows. A target that is later deleted, or withheld from the author, SHALL NOT block revises that leave the declaration unchanged.

#### Scenario: A declaration is removed under its own saved view

- **WHEN** an owner removes `references` from `site` while a saved view in the same manifest filters on `site.name`
- **THEN** the revise is refused, naming that view

#### Scenario: A target disappears

- **WHEN** the target of `site` is deleted and the owner revises an unrelated field of the diary
- **THEN** the revise commits, and a query naming `site` is refused with `COLLECTION_NOT_FOUND`

### Requirement: A reference never changes Planning state

A resolved reference between a Records row and a plan item SHALL be reported as evidence only. No status, health, progress or completion SHALL be derived from it.

#### Scenario: Records that name a plan item

- **WHEN** diary rows refer to a planned placement item
- **THEN** the plan item's status and health are unchanged, and the diary rows are reported only as related evidence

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

### Requirement: A cut list of unresolved values names the way to the rest

Every truncated list of unresolved values SHALL say in `omitted` how many distinct values it left out. Outside one group of a grouped result, and where the source is a Records collection, it SHALL also carry `rest`: for each reference that lost a value, the row query that reads the rows of every unresolved value in the collection. For a single-valued reference that query SHALL order the unresolved rows before all others. For a many-valued one it SHALL expand the reference in each row.

#### Scenario: The named call gives the values that were left out

- **WHEN** a collection holds more unresolved values of one reference than a reply lists, and the caller sends the call in `rest` and follows its cursor
- **THEN** the returned rows hold every unresolved value of that reference
