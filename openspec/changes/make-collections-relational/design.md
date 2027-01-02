# Design

## Context

Records already have typed fields, natural keys, references to other collections (single, composite and many-valued), reference resolution in reads, JSON saved views and governed SQL (`query_records options.query = {"version": 1, "sql": ...}`). Governed SQL allows math and window functions and joins a child to its parent through `<field>__ref`. Three pieces are missing for an agent to keep relational data without the user designing it: references on the silent create path, units that mean something and saved formulas. Declared reference integrity is the subject of `enforce-collection-references`.

## Goals and non-goals

Goals:
- An agent links a new child collection to an existing parent in the same call that creates it.
- A measured value is stored once, in one canonical unit, and every reply says which unit.
- A formula lives in one place and every agent reads the same answer from it.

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

A title alone cannot say which row is the parent when several fields together identify a row. Both `references` mappings therefore also take `{collection, key: {<the parent's key field>: <field of this row>}}`. A manifest declares such a link in the same shape, but there `collection` takes only an id or ref, while a row's own call also takes a title.

The server never stores a key that the caller did not send. It refuses the title alone, and the refusal proposes a key: a key field takes the field of the new collection that has its name and type, and any other place stays open. It names the parent by its id, which every route takes. Equal names are no proof of equal meaning, because two fields of one name can hold different things and a wrong link reads as a right one. The refusal therefore says which places it filled by name alone and asks the agent to check them, and no reply offers the proposal as a finished call. An agent can still send a wrong guess; the text lowers that risk and does not remove it.

- The first call of an agent that sends only a title is refused, so linking to such a parent costs at least one more call. The tool description shows only the title form, because it has no room to spare. Showing both forms there is a change to every session's text and needs its own model runs.
- One refusal covers one link. A row with two such parents can be refused once for each.
- A parent that no link can match, such as one whose key holds a number, is refused as that, before any key is proposed.
- The proposal comes from the check that create and revise already run, after that check has found the target readable, so it shows no key field of a withheld collection. `records.create`, `records.revise` and `records.validate` give the same proposal.
- When the owner's setting or a bound stops a `new_collection` or a `new_fields` call, the link is checked first. The change that the person is asked to confirm then does not fail on its link. `records.create` with `automatic: true` does not check the link first: there the confirmed create refuses a wrong link and proposes the key.
- A link that maps several fields needs a value in each of them. A row without one keeps a link that finds no parent, and a query reports it as unresolved.

A field that declares a reference does not count toward `MAX_FIELDS`. The cap bounds content that every later row must carry. A link to a parent is structure, and a child table needs it in addition to its content. Only the declaring field is exempt: the other fields that a link by several fields maps do count.

`MAX_FIELDS` rises from 12 to 24 content fields. One measured process, such as a drying batch with its inputs, masses, temperatures and timings, can need more than 12 fields. At 12, the cap can refuse a correction that needs one more field, and the correction is lost. 24 leaves room for one measured process. The daily create count still stops sprawl. At the bound, the refusal also names what the agent can still do in its next call: save the rest of the row without the new field, and tell the person which field was not added and its value. The value then reaches the person instead of disappearing, and it does not go into another field, which the capture rules forbid. A higher cap moves the failure to a later field; this wording keeps a correction from being lost silently when the cap is reached.

`capture-structured-work-automatically` keeps an automatic create free of references, because "views, rollups, derived rows ... are authoring decisions, not capture". A reference to an existing, readable collection does not invent structure: the agent recognises that the new rows belong to rows that already exist. The other bounds stay: `proactive_capture` silent, a natural key, the daily create count and the content field cap. Views stay outside the automatic create allowlist. `records.save_view` adds them later through a revise.

A child whose natural key is its reference field holds at most one row for each stored value of that field. The natural key compares stored text, so a canonical row ref and the parent's key string are two values that can name one parent. This change therefore gives one-to-one per stored value only. For a link that maps several fields, the same holds only when the child's natural key contains every mapped field: a child keyed on `batch` alone keeps one row for batch A of all fruits together. The refusal that proposes a key says so when the child's natural key holds some of the mapped fields and not all. A child with an identity of its own, such as a reading number, holds none of them and gets no such text. The `unique` option of `enforce-collection-references` compares normalised values and closes that gap.

Alternative considered: keep the bound and let the agent ask for a confirmed create. Rejected, because the owner's rule is that the user should not have to design or manage these structures.

### 2. Units are a vocabulary registry

The core pack gains `measurement-units.yaml`. Each entry is keyed by a name (`gram`, `degree-celsius`, `percent`), because registry keys are casefolded and folded to `[a-z0-9-]`, so symbols such as `°C`, `%`, `µg` and `Mg` cannot be keys. Each entry carries attributes:

- `symbol`: the exact, case-sensitive symbol. The registry adapter refuses two shipped entries, or two vault entries, with one symbol; `land-first-saves` D5 covers a vault entry beside a shipped one.
- `spellings`: other exact, case-sensitive forms of the symbol, such as `mL` beside `ml`. No two shipped entries share a symbol or spelling.
- `quantity`: the quantity that the unit measures, such as `mass`.
- `factor` and `offset`: the conversion to the quantity's reference unit, as rational strings (`"1/1000"`, `"5/9"`, `"45967/180"`). A reference unit has factor 1 and offset 0.

`symbol`, `quantity`, `factor` and `offset` are immutable once an entry exists, because stored values depend on them. A vault adds units through the vocabulary overlay. Code knows no unit and no quantity name: it compares `quantity` values for equality and applies the arithmetic.

An input unit resolves in this order:
1. An exact match of a symbol or spelling.
2. A match of the key, the label or an alias, after the registry's own token folding.
3. Otherwise the write is refused. A token that folds onto two units is refused with both. An unknown unit is refused with the units whose names come closest and with how to add one to the vault overlay.

Step 2 folds case and the marks of a name, and takes no text with another sign (`land-first-saves` D6). So a folded name must never stand for a symbol: an alias `mL` would take `ML`, a megalitre, as millilitres. The adapter therefore refuses any alias that folds onto its own symbol or spelling, and the resolver refuses a shipped symbol that is also another unit's name (`land-first-saves` D6). A case variant of a symbol goes in `spellings`, which match exactly. Measures whose size differs by country (cup, tablespoon, teaspoon, fluid ounce, gallon) are keyed by country, such as `us-cup` with symbol `US cup`, and the pack has no bare alias for them. A bare `cup` is then refused, and the refusal names `us-cup` among the closest known units; a vault that means another country's cup adds that unit. `Calorie` is not an alias of kilocalorie, because a calorie is a thousandth of one.

A top-level number or integer field declares `unit: <key>`, its canonical unit. An author may write the unit's exact symbol or spelling instead (`unit: mm`); create, validate and revise store the key it names. Only an exact symbol or spelling that names one unit is taken; a folded name stays refused with the key it names. A real-model run showed the cost of refusing the symbol: the agent dropped units from every field. The reference unit of a quantity is its unit with factor 1 and offset 0. Conversion runs where `add_record` and `edit_record` (and `change_records` append and update) reach the Records facade; an import or bulk upsert takes bare numbers in the declared unit. The legacy `units` list keeps its current role as descriptive text. Describe shows `unit` and omits `units` when both are present, so an agent sees one key.

### 3. One rounding rule for every conversion

`value_in_target = (value × f_source + o_source − o_target) / f_target`, computed with `fractions.Fraction`. The source's last written digit has a step (1.713 steps by 0.001). That step, converted into the target unit (`step × f_source / f_target`), sets the precision: the result is rounded half-even to two digits below the step's order of magnitude. Examples: 1.713 kg → 1713 g; 0.5 lb → 226.8 g; 350 °F → 176.667 °C; 0 °C → 273.15 K. Significant digits would be wrong for an offset: 0 °C has one significant digit, but 273 K loses the source's precision.

FastMCP parses tool arguments before the server sees them, so the raw JSON text is not available. The source digits come from a decimal string, when the agent sends `value` as a string, or else from the shortest `repr` of the float. The `repr` loses only trailing zeros. A float becomes a `Decimal` through its `repr`, never through `Fraction(float)`, which would carry binary noise.

An integer field refuses a converted value that still has a fraction after rounding. A bare number is in the field's unit and is not rounded. The receipt names each conversion, such as `stored 1713 g from 1.713 kg`, so the source value stays traceable.

On the silent path, a first value `{value, unit}` types the new field as `number` with that `unit`. `{value: null, unit}` types it and stores null. A plain null still cannot type a field.

A revise adds, changes or removes a field's `unit` only while no current, retracted or earlier version of any row has stored a value under the field's name. Otherwise each is refused with `UNIT_CHANGE_REFUSED`, and the refusal says to add a new field. History counts because it keeps the old numbers and reads them in the field's current unit: a retracted or cleared 5 g would read as 5 kg. A removal counts too: otherwise one revise could drop `unit: gram` and a second could add `kilogram`. For the same reason a revise that adds a field under the name of a removed field whose values history still holds is refused a unit. History that cannot be read counts as stored. The store reads every version once, and only when a revise touches a unit. The legacy `units` list does not vouch for stored values, because any revise rewrites it. A file collection keeps no row history to read, so its existing fields count as populated.

A reply's `units` map names the unit of each returned field, aggregate or SQL column that keeps one. SQLite reports a declared type only for a bare column, and it gives a compound SELECT's column the declared type of one arm. No arm's own expressions are visible without a SQL parser, so an arm that computes its value (`mass * 1000`, `count(*)`) cannot be told from a bare read. Any statement that SQLite plans as compound therefore names no unit for any column: UNION, INTERSECT and EXCEPT, a compound in a subquery or a saved view, and a recursive common table expression. The SQL worker reads this from the statement's query plan when it compiles the statement, and a plan it cannot read counts as compound. The result is a gap, never one arm's unit on another arm's values, and a union of two bare gram reads loses its unit too. A subquery or common table expression that SQLite flattens is not compound and keeps its units.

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

Recall serves the views beside the rows they compute over, because a later session that held only the rows recomputed a saved formula by hand or guessed a unit. When the `records` block or a `subject_records` ledger serves a collection's rows, its entry carries:

- the unit of each value it serves;
- at most five SQL views whose statement the caller is shown, each with its description, cut at 200 characters, and the `query_records` call that runs it;
- `views_left`, the count of the rest;
- a summary sentence that names the views and says to run one rather than compute its figure again.

The rows are the answer, so recall places every entry's rows first, exactly as it would with no saved view, across the whole block. Saved views then take only the room left, in lead order: their fullest form, else without descriptions, else names with the first view's call. A view never costs a row, in its own entry or another's. Every entry still carries `views_left`, the count of its saved views, since an entry that dropped them silently reads as one with none saved; the count costs about twenty characters, as the count of rows left out does. A tight block can name no view; a turn that names one collection usually leaves room. Recall lists only views whose statement the caller is shown, the same rule inspect follows, and no view while governed SQL is off. JSON views have no description and are not listed.

Saved SQL views follow the governed SQL setting. By default, that setting is on for a personal store on Linux with Python 3.12 or later, and for a Cloud cell. Elsewhere, Hosted included, saved SQL views are off until the setting is on. JSON views stay available everywhere.

Alternative considered: a JSON expression grammar in the typed query. Rejected. The JSON grammar's joins and `having` do not execute today, and governed SQL already computes every formula that the use case needs.

## Risks and trade-offs

- **The silent path makes more structure without a question.** The daily create bound and the content field cap stay, and every create is in the inventory for review.
- **Rounding keeps two digits below the source's last-digit step, converted into the target unit; finer digits are lost.** The receipt shows the source value, and the bare canonical unit is never rounded.
- **Saved views are unavailable where governed SQL is off.** The reply says so with governed SQL's own setting message.

## Migration

No stored data changes. Existing manifests keep their `units` lists and their references. A collection gains `unit` and views only through a create or a revise.
