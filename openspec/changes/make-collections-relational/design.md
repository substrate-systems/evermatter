# Design

## Context

Records already have typed fields, natural keys, references to other collections (single, composite and many-valued), reference resolution in reads, JSON saved views and governed SQL (`query_records options.query = {"version": 1, "sql": ...}`). Governed SQL allows math and window functions and joins a child to its parent through `<field>__ref`. Four pieces are missing for an agent to keep relational data without the user designing it: references on the silent create path, units that mean something, saved formulas and declared integrity.

## Goals and non-goals

Goals:
- An agent links a new child collection to an existing parent in the same call that creates it.
- A measured value is stored once, in one canonical unit, and every reply says which unit.
- A formula lives in one place and every agent reads the same answer from it.
- An owner can declare one-to-one and "keep rows that others depend on".

Non-goals:
- DDL, write SQL, triggers and roles.
- Changing a declared unit on a populated field, which would rewrite stored data.
- Currency conversion, which has no fixed factor.
- A unit per row in a long-format table. A row keeps its unit as a string field, as today.
- Reusable sub-schemas.
- Graph traversal over rows.

## Decisions

### 1. The silent path declares references to existing collections

`add_record` `new_collection` takes `references: {<field>: <collection title or ref>}`. `add_record` and `edit_record` with `options.new_fields` take `options.references` for the fields they add. The server resolves each target with the same resolver that `query_records` uses, so a withheld collection reads as missing. It writes `references: {collection: <id>}` into the drafted declaration. The ordinary create and revise reference validation then runs unchanged. The target must exist, be readable, be store-backed and have a natural key of a referenceable type.

A field that declares a reference does not count toward `MAX_FIELDS`. The cap bounds content that every later row must carry. A link to a parent is structure, and a child table needs it in addition to its content.

`MAX_FIELDS` rises from 12 to 24 content fields. One measured process, such as a drying batch with its inputs, masses, temperatures and timings, can need more than 12 fields. At 12, the cap can refuse a correction that needs one more field, and the correction is lost. 24 leaves room for one measured process. The daily create count still stops sprawl. At the bound, the refusal also names what the agent can still do in its next call: save the rest of the row without the new field, and tell the person which field was not added and its value. The value then reaches the person instead of disappearing, and it does not go into another field, which the capture rules forbid. A higher cap moves the failure to a later field; this wording keeps a correction from being lost silently when the cap is reached.

`capture-structured-work-automatically` keeps an automatic create free of references, because "views, rollups, derived rows ... are authoring decisions, not capture". A reference to an existing, readable collection does not invent structure: the agent recognises that the new rows belong to rows that already exist. The other bounds stay: `proactive_capture` silent, a natural key, the daily create count and the content field cap. Views stay outside the automatic create allowlist. `records.save_view` adds them later through a revise.

A one-to-one relation needs no new mechanism. A child whose natural key is its reference field holds at most one row for each parent.

Alternative considered: keep the bound and let the agent ask for a confirmed create. Rejected, because the owner's rule is that the user should not have to design or manage these structures.

### 2. Units are a vocabulary registry

The core pack gains `measurement-units.yaml`. Each entry is keyed by a name (`gram`, `degree-celsius`, `percent`), because registry keys are casefolded and folded to `[a-z0-9-]`, so symbols such as `°C`, `%`, `µg` and `Mg` cannot be keys. Each entry carries attributes:

- `symbol`: the exact, case-sensitive symbol. The registry adapter refuses two entries with one symbol.
- `spellings`: other exact, case-sensitive forms of the symbol, such as `mL` beside `ml`. No two entries share a symbol or spelling.
- `quantity`: the quantity that the unit measures, such as `mass`.
- `factor` and `offset`: the conversion to the quantity's reference unit, as rational strings (`"1/1000"`, `"5/9"`, `"45967/180"`). A reference unit has factor 1 and offset 0.

`symbol`, `quantity`, `factor` and `offset` are immutable once an entry exists, because stored values depend on them. A vault adds units through the vocabulary overlay. Code knows no unit and no quantity name: it compares `quantity` values for equality and applies the arithmetic.

An input unit resolves in this order:
1. An exact match of a symbol or spelling.
2. A match of the key, the label or an alias, after the registry's own token folding.
3. Otherwise the write is refused. A token that folds onto two units is refused with both. An unknown unit is refused with the units whose names come closest and with how to add one to the vault overlay.

Step 2 folds case, so a folded name must never stand for a symbol: an alias `mL` would take `ML`, a megalitre, as millilitres. The adapter therefore refuses any alias that folds onto a symbol or spelling, its own or another entry's, and any key or label that folds onto another entry's. A case variant of a symbol goes in `spellings`, which match exactly. Measures whose size differs by country (cup, tablespoon, teaspoon, fluid ounce, gallon) are keyed by country, such as `us-cup` with symbol `US cup`, and the pack has no bare alias for them. A bare `cup` is then refused, and the refusal names `us-cup` among the closest known units; a vault that means another country's cup adds that unit. `Calorie` is not an alias of kilocalorie, because a calorie is a thousandth of one.

A top-level number or integer field declares `unit: <key>`, its canonical unit. An author may write the unit's exact symbol or spelling instead (`unit: mm`); create, validate and revise store the key it names. Only an exact symbol or spelling is taken, because the registry keeps them unique; a folded name stays refused with the key it names. A real-model run showed the cost of refusing the symbol: the agent dropped units from every field. The reference unit of a quantity is its unit with factor 1 and offset 0. Conversion runs where `add_record` and `edit_record` (and `change_records` append and update) reach the Records facade; an import or bulk upsert takes bare numbers in the declared unit. The legacy `units` list keeps its current role as descriptive text. Describe shows `unit` and omits `units` when both are present, so an agent sees one key.

### 3. One rounding rule for every conversion

`value_in_target = (value × f_source + o_source − o_target) / f_target`, computed with `fractions.Fraction`. The source's last written digit has a step (1.713 steps by 0.001). That step, converted into the target unit (`step × f_source / f_target`), sets the precision: the result is rounded half-even to two digits below the step's order of magnitude. Examples: 1.713 kg → 1713 g; 0.5 lb → 226.8 g; 350 °F → 176.667 °C; 0 °C → 273.15 K. Significant digits would be wrong for an offset: 0 °C has one significant digit, but 273 K loses the source's precision.

FastMCP parses tool arguments before the server sees them, so the raw JSON text is not available. The source digits come from a decimal string, when the agent sends `value` as a string, or else from the shortest `repr` of the float. The `repr` loses only trailing zeros. A float becomes a `Decimal` through its `repr`, never through `Fraction(float)`, which would carry binary noise.

An integer field refuses a converted value that still has a fraction after rounding. A bare number is in the field's unit and is not rounded. The receipt names each conversion, such as `stored 1713 g from 1.713 kg`, so the source value stays traceable.

On the silent path, a first value `{value, unit}` types the new field as `number` with that `unit`. `{value: null, unit}` types it and stores null. A plain null still cannot type a field.

A revise adds, changes or removes a field's `unit` only while the field stores no value. On a populated field each is refused with `UNIT_CHANGE_REFUSED`, and the refusal says to add a new field. A removal counts too: otherwise one revise could drop `unit: gram` and a second could add `kilogram`, and 5 g would read as 5 kg. The legacy `units` list does not vouch for stored values, because any revise rewrites it. A file collection cannot tell cheaply whether a field stores values, so its fields count as populated.

A reply's `units` map names the unit of each returned field, aggregate or SQL column that keeps one. SQLite reports a declared type only for a bare column, and it gives a compound SELECT's column the declared type of one arm. Neither the authorizer nor the compiled program tells a compound SELECT from a subquery. So in a statement of more than one SELECT, a column keeps its unit only when every number field that the statement reads is in that one unit. Grams beside kilograms, millimetres or a plain number then name no unit: a gap, never one arm's unit on another arm's rows. A constant in another arm (`UNION ALL SELECT 5`) reads no field, so this rule does not see it; the statement's author wrote that number into the column.

### 4. A formula is a saved SQL view on its host collection

`manage_memory` `records.save_view` takes `{collection, name, sql, description, automatic?}`. A save the user asked for proceeds under every `proactive_capture` setting. A save the agent starts unasked carries `automatic: true` and follows the disposition that `new_fields` follows, as an automatic create does: under `silent` it saves; under `advisory` or `off` it is refused before anything compiles, and the refusal carries the proposed view so the agent can show it to the user. The server works in this order:

1. Run governed SQL discovery on the statement, under the saver's admission. A statement that does not compile is refused with governed SQL's own repair.
2. Refuse a statement that names any relation by title. The repair lists the `ref:<collection id>` alias that discovery found for each title. Nothing parses or rewrites the SQL text: the catalogue already knows which names resolved by title.
3. Record the read set: the collection ids and the columns that discovery saw.
4. Write `views.<name>: {sql, description, reads}` into the host manifest through the ordinary revise, with its audit event.

The stored read set lets manifest load validate a SQL view without the SQL worker. A revise that drops a field that a view reads is refused, and a view in another collection reads as stale, as for JSON views.

The read set decides who sees a statement, what goes stale and which revise is refused, so it is only ever the one that discovery computed. `records.save_view` is the only write that adds a SQL view or changes its `sql` or `reads`. It marks the view it compiled for the revise it sends, and the revise's own validation accepts that view only with that exact statement and read set. Every other write path refuses `INVALID_SAVED_VIEW` for an added or changed statement or read set: a revise or create (with their validations), a field edit of `views`, a manifest page write or new manifest page, and edit-back, which holds the edit. Those paths may keep a view as stored, change its description or remove it. A file collection holds no SQL view, because governed SQL reads only store collections. Since `records.save_view` is refused while governed SQL is off, no write stores a statement then.

In any governed SQL statement, a saved view is the relation `<view>@<host title>` or `<view>@ref:<host id>`, split at the first `@`. A view name is an identifier. A relation name with `@` resolves only to a view, so no title can shadow one, and near-match candidates never list a view. Discovery resolves an unknown relation name to a saved view and compiles its body as a `TEMP VIEW` through the sandbox authorizer and limits, never through the trusted DDL channel. The view's own relations then resolve in the same loop. A view therefore runs under the caller's admission and never grants a row or a field. Views can stack up to four deep, and a cycle is refused. The call's shared worker deadline bounds the loop. Resolution is not cached: each call reads the view text from its own snapshot. `query_records collection=<host> options.view=<name>` runs a SQL view through its own route, because governed SQL refuses `sql` with `collection`. It pages like any other query: `limit` caps the rows of a reply, and `continuation` reads the next rows of the same view.

A hidden part reads as absent. A failure inside a view body reads exactly as an unknown view: a withheld relation or column, a missing one, or a compile error. The reply carries no SQLite message and no near match. The read set is checked against what the caller reads before anything is checked against the store: a caller from whom anything is withheld gets the unknown-view reply unless it reads every collection in the read set and every column named there, or that collection whole. Otherwise a staleness check over the whole stored manifest would tell it whether a withheld field exists.

A view's `sql` and read set are shown, by inspect, a manifest page read or manifest text a reply hands back, only to a caller from whom nothing in the vault is withheld, or one that reads the host and every collection in the read set with every field each declares. A statement can name what a withheld collection holds, so any other caller sees the view's name, relation and description. The same rule decides a replacement: `records.save_view` replaces a view only when the saver is shown its statement and the view compiles for the saver or is stale to it, and a revise, field edit or page write carries a view whose statement is withheld from the writer only as stored or as a page read shows it. A view whose read set lost a column or collection does not run; a caller from whom nothing surviving in the host or the read set is withheld sees it as stale. Its diagnostics name only what that caller can read, and a deleted collection is named only to a caller from whom nothing in the vault is withheld, since what it withheld is no longer known.

Saved SQL views follow the governed SQL setting. They are off on Cloud and Hosted until that setting is on there. JSON views stay available everywhere.

Alternative considered: a JSON expression grammar in the typed query. Rejected. The JSON grammar's joins and `having` do not execute today, and governed SQL already computes every formula that the use case needs.

### 5. Integrity options on a reference

`references: {collection, key?, unique?: true, on_retract?: "refuse"}`. Without them, behaviour is unchanged.

**`unique`.** At most one current row holds a given normalised value. Normalisation turns a canonical row ref that resolves into the target row's natural key, so a row ref and a key string that name one parent conflict. A row ref that resolves to nothing compares as stored. The check does not depend on resolution, because a write with an unresolved value commits. The check reads all rows, as the natural-key conflict check in the store writer does. A writer who cannot read the conflicting row gets the same refusal, which names no row. While the reference index warms, the check scans the source collection, which its row cap bounds. A revise that adds `unique` over existing duplicates is refused with their count.

**`on_retract: "refuse"`.** Declaring it needs write authority on the target collection, because it limits what the target's writers can do. Read access is not enough. A retract of a target row that current rows resolve to is refused. The refusal names the referring collections that the writer can read, and says that others exist without a count. An update that changes the natural-key value of a referred-to row is refused the same way.

## Risks and trade-offs

- **The silent path makes more structure without a question.** The daily create bound and the content field cap stay, and every create is in the inventory for review.
- **Rounding keeps two digits below the source's last-digit step, converted into the target unit; finer digits are lost.** The receipt shows the source value, and the bare canonical unit is never rounded.
- **A `unique` refusal tells a writer that some row holds the value.** The natural-key upsert already tells the same.
- **Saved views are unavailable where governed SQL is off.** The reply says so with governed SQL's own setting message.

## Migration

No stored data changes. Existing manifests keep their `units` lists and their references. A collection gains `unit`, views and integrity options only through a create or a revise.
