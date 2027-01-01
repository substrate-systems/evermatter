# Planning, Records, and user action routing

## Planning and Records

Keep the following layers distinct. Sources are externally received raw material. Evidence is proof-bearing
material. Notes are compiled conclusions. Entities are stable reusable identities. Planning is intended future
state: goals, outcomes, initiatives, priorities, horizons and commitments. Records are observed state and event
history: what happened, when, measurements, sessions, transactions and state changes. Review compares Planning
intent with Records reality and feeds explicit decisions back into Planning and Notes. Imported is adoption
staging, not the permanent home of live state.

Planning and Records use separate semantic profiles on one structured-collection substrate. Planning owns durable
intent and prioritisation. Records do not infer goals, completion, medical conclusions or personal judgements. A
collection may hold opaque links between a plan and a bounded Records query, but does not resolve or duplicate the
other side. A resolved workflow contract may declare a companion owner for execution artifacts. Without one,
Planning works standalone. Companion references remain opaque, and governance, tool availability and external
permissions remain separate from the declaration.

Before proactive Planning or Records capture, resolve the current workflow posture when the workflow route is
available, using explicit known-absent scope values where applicable. The active prominence level caps its capture
posture. Inspect the relevant Planning collection before you write: update a matching item before you create
another. Records are observations, not a transition engine. Only an explicit user change of intent may make a
guarded Planning transition. An outcome under a propose-after-outcome posture may only propose that change.

## Simple front door

`query_records`, `add_record` and `edit_record` are the public product tools for Records. `query_plan_items`,
`add_plan_item` and `edit_plan_item` are the ones for Planning. Structure changes go through door operations
(below). Evermatter records durable preferences, feedback and decisions per
[write scope](write-scope.md).

**Recall or correction of an observed event or state.** Inspect Records independently of ordinary Note recall.
Raw Records items do not appear in search.

1. Call `query_records()` to list the admitted collections.
2. Inspect one compatible collection with `inspect_memory(operation="records.inspect", arguments={"collection": <manifest_path>})`,
   using the `manifest_path` that the list returned.
3. Run a bounded `query_records(collection=<manifest_path>, filters=..., limit=...)` for the requested identity or
   declared fields.
4. For recall, return the matching rows. For an authorized correction, call
   `edit_record(collection=..., record=<row id>, changes={...}, why=...)`. Copy the row `id` that `query_records`
   returned into `record`; a record key or a label is not a row id.

For a store collection, these rows carry `changed`, when the row last changed: each row under a reply's `rows`, a
`latest` row, an exact-title match, and each row that recall shows under `records` or `subject_records`. A SQL result,
a timeline and a related row show no age. A title match and a `subject_records` row carry no row id. To correct a row
that shows no id, or to see an age it lacks, query it by the key in its `record_ref` or `ref`:
`filters=[{"column": "record_id", "op": "eq", "value": <key>}]`. `changed_basis: "at_or_before"` marks an imported
row whose time is only an upper bound. For a collection kept in files and for a derived collection, the reply's `row_ages` says once
that ages are unknown. `date_passed` lists each date field whose value passed since the row last changed. It is a
fact about the row, not an outcome: say the date passed and was not confirmed since, never that something renewed or
ended. No write is needed to clear it; revise the row only when a newer note or the person shows what happened.

A flat structured `query_records` page holds at most 32 KiB. When it carries `continuation`, send the same query again with
`more=<continuation>` until it is empty. A plain browse leaves out a collection's long-text columns and reports how many
in `projection.omitted_columns`: name `columns` or pass `options={"detail": "full"}` to read them. A row too large for
one reply arrives as a `fragment` with an empty `rows`: join the `text` of the fragments in order of `start`, then parse
the JSON. The row is its `row` member. Exports, saved views, aggregates, datasets, keyed row-and-body reads and typed
queries keep their own reply formats and bounds.

**A question that spans collections or computes.** Follow a declared link first: a field that declares `references`
names a row of another collection. `query_records(collection=..., options={"query": {"version": 1, "select":
["title", "run.run_key"], "related": ["run"], "where": {"field": "run.run_key", "op": "eq", "value": "r-1"}}})`
filters through it and brings the linked row along; a plain `filters` entry does not follow a link. Use SQL for what
links cannot answer: no declared link, a computed value, a window or a set operation. Send one read-only statement
with no collection: `query_records(options={"query": {"version": 1, "sql": "SELECT ..."}})`. Each collection you can
read is a table named by its title and by `ref:<collection id>`; `{"version": 1, "describe": {}}` in place of `sql`
lists them and the rules. Keep the JSON grammar for paged listing, saved views and telling a null from a missing
field: SQL reads both as NULL. SQL is on for supported personal Linux installs and opt-in elsewhere
(`collections.sql_queries`). If SQL returns `QUERY_UNAVAILABLE`, use the JSON grammar
and explain what it cannot answer. On Windows and macOS one statement can exhaust the service's memory. A result
holds only the rows you may read and cannot show whether others exist: never tell the user that nothing was withheld
or offer a readable row as the one they asked about, and when an entry they ask for does not appear, say it is not
available to you.

**A calculation that is asked for again.** Where SQL is on, save it once as a view on the collection it is about:
`manage_memory(operation="records.save_view", arguments={"collection": ..., "name": "cost_per_kg", "sql": "SELECT
... FROM \"ref:<collection id>\"", "description": ...})`, naming every table by its `ref:` alias. Later, read it
with `query_records(collection=..., options={"view": "cost_per_kg"})`, or as the table `"cost_per_kg@<title>"` in
another statement, rather than computing it again: every session then reads the same formula over the current rows.
When recall serves a collection's rows, it lists each saved view with the call that runs it, and the unit of each
value: run that call for the figure, and read each value in its unit.
A view you save unasked carries `"automatic": true`. Under `silent` it is saved; otherwise it is refused with the
view to propose, and after the user confirms you send the save without `automatic`. Where SQL is off, a save is
refused with `QUERY_UNAVAILABLE`: answer the calculation with the JSON grammar each time instead.

An empty ordinary search does not establish that no matching Record exists. If inspection or a query refuses,
report that unavailable boundary, not absence. The server checks the row version and the collection state, and a
stale id refuses with the current one. Preserve provenance and verify the updated row. Do not infer that a
matching row exists, and do not create another collection when the inventory, schema or query does not establish
one.

**Planning recall or change.**

1. Call `query_plan_items()` to list the admitted collections.
2. Copy the chosen `manifest_path` into `collection`. If collection titles repeat, use their separate manifest
   paths.
3. Inspect that collection with `inspect_memory(operation="plans.inspect", arguments={"collection": ...})`, and
   run a bounded `query_plan_items(collection=..., filters=..., limit=...)` for the requested items.
4. For recall, return the matching items. For an authorized change, identify exactly one item, then pass that
   row's `id` as `plan_item` to `edit_plan_item`. The `id` is a returned identity and version, not a filename or
   a value to invent.

The `area` and `parent` fields take `evermatter://plan/<collection-uuid>/<plan-uuid>` references. Query the chosen
collection for `collection_id` and `plan_id` before you write those fields. Display titles do not identify
relationship targets.

`edit_plan_item` takes `status` for a status move, and `changes` and `body` for other fields, in one call when both
move. An explicit intent change is a status move with the same guards and an audit `why`. An explicitly
completed outcome is `edit_plan_item(collection=..., plan_item=..., status="completed", why=...)`. A candidate
becomes planned only with considering or committed intent and a non-inbox horizon. Set `status`, `commitment` and
`horizon` together in one call, for example
`changes={"status": "planned", "commitment": "considering", "horizon": "quarter"}`. Committed work-items and
initiatives also need their declared parent. An item that the person reports done takes one call from any
commitment and horizon, the inbox included: `status="completed", changes={"lifecycle": "archived"}`. Inspect the
collection contract before you choose fields. A Records outcome alone never changes Planning. Never infer a
completion or a horizon change from elapsed time: a stated outcome is evidence, and the clock is not.

**Dates the agenda reads.** `recall_context` carries the owner's agenda: what is dated today, what is waiting on
someone, what is overdue, what comes in the next seven days, and up to three agreed follow-ups with no date. A vault that keeps its plans and records in files
has no agenda: read them with `query_plan_items` and `query_records`. The agenda reads these:

- A plan's `window_start` and `window_end` (a single day sets both) and its deadline. A deadline goes in the
  due field that the plan's `dated` names, otherwise in `window_end` alone. A thing that ends holds two days (below).
- The day until which the person put an item off, in `deferred_until`, or in the field that the plan's `follow_up`
  names for it. No conversation raises the item before that day.
- A Records collection that declares `dated` in its manifest (`starts`, `ends`, `due`, `state`, `closed_states`). A
  booked event that occupies a day or period goes there when a collection fits, and otherwise is a plan item with a
  window.
- A plan item whose `status` the registry marks `awaits` (shipped: `waiting`). Anything awaited from someone else is
  a plan item in `waiting`, and it shows whatever its date.

A write that sets `window_start`, `window_end`, `last_day` or `deferred_until` on a plan without it adds it to the plan
and says so in its reply (`added_fields`). It needs no confirmed `revise`, at any `proactive_capture` setting. Either
window field brings both. `last_day` becomes the plan's due field. In a plan that names another due field, the last day
goes there, and a write with `last_day` and `window_end` puts it there and says so. `deferred_until` brings
`deferral_note`, an empty `owner` field and the `follow_up` that names them, unless
the plan names its own field for the day. A manifest whose `fields` are written in flow style cannot be edited in
place, so the write is refused, naming the fields: add them with `plans.revise`.

**A thing that ends.** A voucher, a ticket, an offer or a trial ends on a day, and the person has to act
before it. Save a plan item for it, so that every app warns in time.

- **The item comes first**, before any picture or note of the thing: the item is the part that warns.
- **It holds two days**, never with a start: the day to act by in `window_end`, and the last day in `last_day`, or in
  the due field that the plan names instead. When nothing has to be booked or asked first, both are the last day.
  Otherwise `window_end` is earlier: a voucher that ends on 30 November and must be booked two weeks ahead has
  16 November as `window_end` and 30 November as `last_day`. A ticket for one day has that day in both, with no earlier
  day made up. In an agenda row, `due` is the day to act by and `ends` is the last day; in a plan, the due field is the
  last day.
- **A day that you chose.** When it has to be booked and nothing says how early, set `window_end` at least two weeks
  before the end, or today when that day has passed. Say in your answer and in the item's text that you chose the day.
- **Its title** names the thing in the person's words, its true last day, and, for a gift, that it is a gift and who
  gave it. A later question finds the item by its title, not by its text.
- **Its text** says how long before the end the person has to act, and where that comes from: the thing itself, the
  person, or you.
- **A connected calendar** gets an entry on the item's date as well, never in place of the item. Do not name the calendar as
  the thing that warns. When no calendar is connected, do not ask for one.

When a part of the save fails, say so in the same conversation. If the picture is not kept, say it in your answer and in the
item's text, and say that the person has to send the picture again; the item still warns. If the item is refused,
correct it and send it again. If it still fails, say that nothing warns yet, and name the last day.

Write what the person says about it, in the turn where they say it. Read the item first when you change its text,
because an update replaces the whole text: send the old text with the new line.

- Used: a status of the `done` class. Not wanted: a status of the `dropped` class (shipped: `completed` or `cancelled`).
- An extension was asked for: a status that the registry marks `awaits` (shipped: `waiting`).
- An extension was given: one update puts the new last day in the title and in the due field, also where the item had none
  there, moves `window_end`, and opens the status again when it was `waiting`. The new day to act by is as many days
  before the new last day as the text names; when it names none, as many as the old one was before the old last day. A booking
  due on 16 November for a voucher that ended on 30 November moves to 17 January when the voucher now ends on 31 January.
  The text keeps the old text and the old last day.
- Put off to a day: write that day to `deferred_until`, and leave the item's own days as they are. Never write a start date
  for it. "Not now" with no day writes nothing.
- The day to act by has passed and the person keeps the item: leave both days, and the agenda warns again before the last day.
  An item that has its last day only in the title gets it in the due field now.

Never settle such an item from its date. When its last day has passed and the person said nothing, it keeps its status
and stays in the agenda.

**Items to raise.** The agenda marks up to three dated plan items with `raise`: the two whose days are nearest, and one
that changes each day, drawn first from the things that end soon. When a marked item has no room for its row, the line in
`raise` names it. Its `raise_rule` says how to raise them. Name the marked items once in a conversation with the
person, together in one line, whatever the first topic is. Never do so in a crisis turn, or in an autonomous or
agent-only session. When the agenda also lists agreed follow-ups, name three items at most, the marked ones first.

**Who follows up a row.** A plan or Records collection may declare `follow_up` in its manifest, beside `dated`.
`owner` names the `string` or `enum` field that says who acts on a row. `deferred_until` names a
`date` or `datetime` field that says until when the row is put off. `deferral_note` names a `string` field that
says why, and needs `deferred_until`. For example: `follow_up: {owner: assignee, deferred_until: snooze_until}`.
A derived collection declares none, and no collection type supplies one. Except for a put-off in a plan ("Dates the
agenda reads" above), add it with `plans.revise` or `records.revise`; the revise rewrites no row. A create or revise that names a missing field, a `link` field or a
field of the wrong type is refused, naming what to change.

**Agreed follow-ups.** The agenda part `agreed_undated` holds the owner's agreed plan items that have no date from
today on and are not put off. A plan says whose items are the owner's with two `follow_up` keys:

- `vault_owner` lists the owner values that name the vault owner, for example
  `follow_up: {owner: assignee, vault_owner: [me]}`. Each value is a choice of the owner field.
- `vault_owner_default: true` counts an item with no owner value as the owner's. It needs no `owner` field.
- `vault_owner: []` says that the plan holds none of the owner's follow-ups. It needs no `owner` field either.

A plan that declares none of these keys lists no follow-ups: the agenda counts its agreed items under
`gaps.owner_not_declared`, and the part's `declare` line asks you to settle it. Ask the person once, never in a
crisis turn or an autonomous or agent-only session, which of those plans hold their own items and which owner values
mean them. Then revise each plan's `follow_up`: `vault_owner` for those values, `vault_owner_default: true` for items
with no owner value, or `vault_owner: []` for a plan that holds none of theirs. Never decide it for them. Records collections take neither key. Keep a follow-up in a plan item, not in a Records
row. When you save an agreed item in a plan that has an owner field, set the owner value, so that the plan's list
or default can place the item. An owner value matches the plan's list exactly, so "Me" is not "me": prefer an
`enum` owner field, and write the value as the list spells it.

Raise the served follow-ups once in a conversation with the person, whatever the first topic is. Never raise them in
a crisis turn, or in an autonomous or agent-only session. When the person says "not now" and names no date or period, stop the
reminders for that conversation and write nothing. When the person asks you to stop the reminders, ask whether the
item is done, dropped, or put off to a date or period. When they name neither, or it is unclear which they chose, write nothing,
not even a far-off placeholder date, and say that the item may come up in a later conversation. Record what the
person decides:

- Done or dropped: set a status of the `done` or `dropped` class (shipped: `completed` or `cancelled`).
- Put off to a date or a period: write the date, or the period's first day, to `deferred_until`, and the person's words
  to `deferral_note`, or to the fields that the plan's `follow_up` names for them. "Next month" is the first of that
  month. Set no start or end for it.
- The product refuses the write: change what the refusal names, or tell the person that the item is not put off.

Never invent a date. A date or period comes from the person, with one exception: the day to act by that you choose for a
thing that has to be booked and does not say how early ("A thing that ends" above).

Update the item or row in the turn where the person says they did, dropped or moved it. When the agenda lists
overdue or ended items, ask once per conversation whether they happened. The date prompts the question and the
person gives the fact: never infer a completion from the clock.

A stale-guard refusal on a plan write means the collection or the item changed. Inspect and query again,
reconsider the intended change against the current state, and retry with the new returned guards. Never drop
guards, and never replay an obsolete intent blindly.

**Structure.** A plan or Records collection's UUID is its durable identity, not its filename.

- Read: `plans.inspect`, `plans.validate`, `plans.history` on `inspect_memory`. For Records, `records.describe`,
  `records.validate`, `records.inspect`, `records.history`.
- Write plans: `manage_memory` with `plans.create`, `plans.revise` or `plans.rebaseline`.
- Write Records: `records.create`, `records.revise`, `records.rebaseline`, `records.retract`, `records.discard`,
  `records.bulk_upsert` and `records.import`.
- Connected sources: `records.refresh_source` saves a source's new items into its collection, and
  `records.deliver_list` hands a list to a destination and returns its link. `read_instructions(topic=<operation>)` names
  the providers this service offers.
- `plans.rebaseline` and `records.rebaseline` take the exact inspect-reported codes as `acknowledged_gap_codes`.
- Renaming, retyping or removing a field, a merge, a deletion and a migration of a collection are confirmed
  `revise` or `rebaseline` calls.

**Authoring a Planning manifest.** `records.describe` carries a known-good example under
`examples.planning_work`. A Planning manifest declares `semantic_profile: planning` and eight core
`item_schema.fields`: a required `title` plus `kind`, `status`, `lifecycle`, `priority`, `commitment`,
`horizon`, and `health`, each `type: string`. The vault's planning-values registry governs the values of
all but `title` and `lifecycle`, a fixed `active`/`archived` set. A `commitment` value may carry the attribute
`agreed`, `true` or `false`, which marks work agreed with someone; no other value takes it. The shipped `committed`
is agreed, and `considering` and `uncommitted` are not. Planning validation still checks the literal `committed`,
so an item whose commitment is a vault value marked `agreed: true` can hold only the status `waiting`,
`cancelled` or a status the vault adds. `scaffold: true`, the create and validate
default, supplies any of the eight a draft omits and lists them in a warning; it rebuilds the frontmatter, so
comments in it are not kept. Validate it with `plans.validate`, create it with `plans.create`, never the
`records.*` route.

**Linking a page to its collection.** When a page's subject has its entries in a Records or Planning collection,
name the collection under `## Relations`: `- recorded_in [[<manifest_path>]]`. Copy `manifest_path` from
`query_records()` or `query_plan_items()`, because a title does not identify a collection. `recorded_in` is the only
relation that may target a collection. A plain link or another relation to a collection is not the page's typed
relation. When a write refuses a generic edge to a collection, its menu lists `recorded_in` first: retry with it.

**A saved file that holds tables.** When a save reply lists `tables`, the capture setting in force
says which tables to keep. Apply only its own line:

- Capture is silent: keep each table the person will likely ask about or refresh now, without asking, and tell them in one sentence. Leave lookup lists and settings alone. Keep no rows only when the person said not to file or enter anything from the file; a request to keep or save the file is not that.
- Capture is advisory: propose keeping the tables the person will likely ask about or refresh, and send the calls after they confirm. Leave lookup lists and settings alone.
- Capture is off: keep a table as Records only when the person asks.

Capture scopes outrank this for a table in a subject the owner lowered: follow them there. To keep one, send the table's `preview`, then the
calls that the draft's `next` names: its `create` and `start`, or the call of a collection that already holds these
rows.

**Migrating a Markdown table into Records.** A page that holds a table of past entries, such as a ledger,
imports as rows without retyping a cell. `read_instructions(topic="records.import")` gives the full contract.

1. Save the page's text with `save_evidence`. The Evidence is your copy of the page, not the page: nothing in
   the product turns a note page into a source, so the copy can drift from the page. A note page, pasted text and
   a URL are not sources, and `records.import` refuses them.
2. Preview with the request below. The `columns` count shows each mapped column's parsed, missing, unparsed and
   rejected cells and malformed rows, which add up to the rows read. `would_reject` names the row, column and
   original text of each refused cell. `unparsed_cells` lists the dates that were left missing. `check_sum` gives
   the total; a group with no number reports a null sum, never 0. Compare the total and the row count with the
   page: a match shows the summed column and the row count agree, not that every name, date or reference matches.
3. Read the preview to the person before you start. An unparseable number rejects its row and is never stored as
   null. A leading `+` or `-` is a sign; a currency symbol, a thousands separator or parentheses reject the row.
   A date such as `2025-??-??` leaves the date field missing, and a second field mapped to the same column keeps
   the original text.
4. Start the same request without `check_sum`, then poll `mode: "status"` until the job is complete. Its
   `columns` give the same counts as the preview.
5. A page over 256 KiB, or with too many cells, is refused as `IMPORT_SOURCE_TOO_LARGE`. Save the table as csv
   and import that.
6. When the preview's `coverage` is `partial`, `columns`, `unparsed_cells` and `check_sum` are null. Split the page
   into smaller tables, or export it as csv, then preview again.
7. A derived collection refuses `markdown-table`. Use csv or ndjson with `members` for it.
8. When the import job is complete, add `- recorded_in [[<manifest_path>]]` under `## Relations` on the note page
   that held the table. Take the path from `query_records()`. An edge that you write before the job completes may
   not resolve yet.

```json
{"mode": "preview", "source_ref": "<the Evidence path save_evidence returned>", "format": "markdown-table",
 "mapping": {"table": 0, "on_invalid": "skip",
   "fields": {"ref": "Ref", "entry_date": {"from": "Date", "type": "date"}, "entry_date_text": "Date",
              "counterparty": "Counterparty", "amount": {"from": "Amount", "type": "number"}},
   "coverage": {"Ref": {"classification": null}, "Date": {"classification": null},
                "Counterparty": {"classification": null}, "Amount": {"classification": null}}},
 "check_sum": {"field": "amount", "group_by": "counterparty"}}
```

The page behind it:

```
| Ref  | Date       | Counterparty | Amount |
|------|------------|--------------|-------:|
| L-01 | 2025-01-15 | Ada Quill    | 120.50 |
| L-02 | 2025-??-?? | Ada Quill    |  80.00 |
```

Speak to users in simple actions first. Do not ask the user to choose `Sources`, `Notes`, `Entities`, `Evidence`,
graph sidecars, schema blocks or supersession internals, unless that detail changes what will happen.

| Simple action | User phrasing | Product route |
|---|---|---|
| `ask` | "what do I know," "find what I concluded," "show the context" | Reuse turn context; `search_memory` for gaps, then `read_page` or `search_memory(deep=true)` as needed ([recall](recall.md)) |
| `create_note` | "remember this," "save this conclusion," "write this decision" | `create_note`; use `supersede_note` when it supersedes old knowledge |
| `capture` | "save this article/source/transcript," "keep this receipt/record/proof" | Pick the lane first, then the transport. Raw material -> `save_source` (`content` for text, `files` for attachments). Proof-bearing -> `save_evidence` (`text` with `name` for text, `files` for attachments). A file with no handle: [the upload-block reference](upload-block.md) |
| `plan` | "save this feature idea," "file this bug for later," "what matters this week" | `query_plan_items` or `add_plan_item` for intended future state in a configured Planning collection |
| `record` | "a dated measurement," "a completed session," "a transaction," "the current mileage" | `query_records` or `add_record` for observed state in a configured Record collection |
| `review` | "review stale knowledge," "what needs attention," "what sources are unprocessed" | `list_review_items` and `decide_review_item`; explicit dismiss, snooze or reopen through `decide_review_item` |
| `relations` | "review suggested relations," "pay down relation debt," "accept/reject suggested links" | `list_review_items(queue='relation_suggestions')` for the batched read. Accept one reviewed candidate with `decide_review_item(review_item=..., decision="accept", why=...)`. An item that offers options also needs one as `relation=<option key>`; [vocabulary](vocabulary.md) covers a relation the item lacks. Reject with `decision="dismiss"` |
| `connect` | "connect these ideas," "suggest relations," "show the surrounding context" | `inspect_memory(operation="connections.context")` for bounded graph, provenance, evidence and history; `connections.suggest_links`, `connections.suggest_relations` |
| `adopt` | "what does this existing vault contain," "import/adopt this vault safely" | `inspect_memory(operation="imports.scan")` first; then the explicit write operations ([vault care](vault-care.md)) |
| `maintain` | "check vault health," "fix safe drift," "make Planning/Records files readable" | `inspect_memory(operation="maintenance.audit")`, or a preview of one collection with `maintenance.structured_files`. A structured-file apply needs its exact preview plan. `maintenance.fix`, `backfill_ids` and `reconcile` writes run as maintenance jobs that start from a preview's `plan_id` and a `why` ([vault care](vault-care.md)) |
| `schema` | "what structure or relation vocabulary recurs," "validate this graph lens" | `schema.*` operations on `inspect_memory` and `manage_memory`; `schema.infer` before you save, and keep governance optional ([vocabulary](vocabulary.md)) |

Records routing is semantic: use it for durable observed events, current state and recurring structured work
without waiting for a magic verb. When exactly one compatible existing collection accepts a sufficiently
identified observation, the active engagement policy may append or update it, and the agent reports the mutation.
Ask one focused question when collections compete, or when identity, date, provenance, ownership, type or scope is
unclear in a way that changes the action.

**Recurring structured work** is stable identities that recur, repeated observations or evaluations of the same
items, comparisons, state that changes, or a need to query exactly. You judge it from the meaning of the
conversation: no repeat count and no word list decides it. One passing mention of an item is not recurrence and
gets no collection. Narrative and synthesis stay in Notes.

1. Recognise the structured work in the conversation.
2. List the collections and their fields: `query_records()` with no `collection`.
3. Reuse a compatible collection, judged by meaning and schema. A repeated item updates the row its natural key
   names.
4. If none fits and the identity, type and scope are clear, call `add_record` with `new_collection`. It creates a
   minimal collection and adds the first row in one call, under the served `proactive_capture` disposition
   (below).
5. Backfill the items the conversation already established, each with its date and who said what.
6. Report the collection and the rows in your reply.

A minimal collection is a Records collection with a declared natural key, a short list of fields, references only
to collections that already exist, and no saved views or rollups. You author no schema for it:

- `silent`: call `add_record` with the collection's title in `collection`, the first row in `item` and
  `new_collection={"natural_key": [<the item fields that identify a row>]}`. The server makes one field per key of
  `item`, typed from its value (a string, number, boolean or ISO date), creates the collection and adds the row.
  Report both in the same reply. Give every field a plain value: a null, list or object cannot be typed from one
  row. Write a measurement as `{"value": 3.92, "unit": "kg"}`: its field becomes a number in that unit, and
  `{"value": null, "unit": "g"}` declares a measurement that is still to come. When a row belongs to a row of an
  existing collection (a batch of a recipe run), add `"references": {<field>: <that collection's title>}` to
  `new_collection`, and give the parent row's key as the field's value. When several fields together identify the
  parent row, such as a fruit and a batch, name the field of your row that holds each:
  `"references": {"batch": {"collection": <title>, "key": {"fruit": "fruit", "batch": "batch"}}}`.
  `records.describe` with that `collection` returns this value as `link`, with the places for you to fill. When
  one of those fields is in `natural_key`, put them all there. A title alone is refused for such a parent, nothing is saved, and the refusal
  proposes a `key`: check that each field it fills in holds the same thing before you send it.
- `advisory`: propose the named collection in the user's own terms. After one inline confirmation, create it with
  `manage_memory(operation="records.create", arguments={...})` (no `automatic`), then call `add_record`.
- `off`: initiate nothing. A creation the user asks for is served as before.

A title that already names a collection makes `add_record` a plain append, so look at the inventory first: a
mistyped title would start a new collection. With `new_collection`, the server refuses with
`AUTOMATIC_CREATION_REFUSED` and creates nothing when the vault is not in `silent` capture, the schema is outside
the bounds, or the vault already created its daily share of automatic collections. The refusal names the failed
bound and carries the create call with the manifest it would have made. Propose that collection, and make that
call after the user confirms. `records.create` with `automatic=true` is the same bounded create for a manifest you
wrote yourself. Any other creation is a confirmed `restructure_execution`, and so is every schema change other than
adding fields, and every merge, deletion and migration of a collection. A Planning collection never takes
`automatic`. The inventory shows `created_automatically` for each collection, so the owner can review what you
created.

A collection is never complete at its first row. When a later fact has no field (an outside claim that arrives on a
later turn, a date, a measurement), add the field in the same call: `add_record` or `edit_record` with
`options={"new_fields": [<the fields of item or changes that the collection does not declare>]}`. Under `silent`,
the server adds each field, typed from its value, and writes the row, and the reply names the fields it added. A
measurement `{value, unit}` types a number field in that unit, and `options.references` maps an added field to an
existing collection it links to. A later value in another unit of the same quantity is converted to the field's
unit, and the reply's `conversions` says so; a unit of another quantity is refused.
Never put the fact into another field, such as a status: that mixes who said what. Under `advisory`, or when an
automatic collection would pass 24 fields that no saved import fills, the call is refused with the proposal and the confirmed `revise` that
adds the fields. Propose them, make that call after the user confirms, then write the row or resume its held
candidate. At the field bound, also save the rest of the row now and tell the user each field that was not added
and its value, so a correction never disappears. A write that names an undeclared field without `new_fields` is refused with the same next step.

Keep who said what in separate fields: the user's own feedback, your proposals, and findings from outside sources.
When the user has not resolved whether two names are the same item, keep two rows and record the ambiguity. Never
merge them.

A refused Record write is held rather than lost. The response names the failing field and returns a `held`
reference. Fix the named field and resume with `add_record(..., held=<reference>)` or
`edit_record(..., held=<reference>)`, or discard it with
`manage_memory(operation="records.discard", arguments={"collection": ..., "held": <reference>, "why": ...})`. Do not
loop, and do not preserve diagnostic breadcrumbs as Evidence. A resumed call's `item` or `changes` override the held
values, and a null removes a field. Pass `hold=false` to refuse instead of holding.

A committed Note or Evidence write may return `records_routing` when the page fits what one Records collection
declares. Read the observation before you append under the active capture disposition, and resume a returned
held candidate when needed. The advisory never writes a record by itself. A strong `collection_candidate` is
likewise a proposal. Under `silent` capture, create it with `add_record` and `new_collection`. When a bound
refuses, or under `advisory` capture, ask one question in the user's domain language and create only after that
inline confirmation. Backfill only exactly dated evidence units, citing each unit or artifact in `sources`. Prose
notes stay where they are.

A Records collection says what belongs in it through its manifest's `claims` block. `match` declares which saved
pages belong, by their frontmatter. `tags` and `terms` name the collection's vocabulary, which helps a turn find it.
On a saved page, shared words alone never suggest a collection.

```yaml
claims:
  tags: [example-product, incidents, regressions]
  terms: [sync, login]
  match:
    type: [failure]
    project: [example-product]
```

When pages will feed a collection, declare `match` with the `type`, `category`, `project` or page `tags` that those
pages carry. One distinctive tag is often enough. `tags` reads only the page's own tags, not the tags of its units.
When only units carry the topic, declare a page tag, the project or a unit category: `category` also reads the
page's unit categories.

Every key under `match` must hold on the page, and any value listed under a key may match. Such a route is `strong`
and lists its `matched_predicates`. When several collections' whole `match` holds, the one holding the most keys
wins, then the one sharing more claim words. A full tie stays silent.

A page that lost a field can still reach its collection as `moderate`. It holds at least one declared key, states no
value for any other declared key, and shares two words with the manifest's `tags` and `terms`. A page that states
another project, category, type or tag does not belong. An Evidence page's `type: source` counts as no type, unless
the declaration lists `source`. Words come from the title, the tags and an artifact's description, compared in a
folded form, so `failure`/`failures` and `regression`/`regressions` meet. Function words such as "not" or "after"
never count.

An automatic create refuses `claims`, because a declaration is the owner's choice. After one, when pages feed the
collection, propose its `match` to the owner, and write it with `records.revise` after they confirm it once. Do the
same for any collection that pages feed and that declares none. Until then `records.inspect` reads its coverage as
`unknown` with the reason `no_declaration` and null counts: no page is compared with it, so never call it complete.
The reason `incomplete` means that the next recompute ends it, and needs no action.

A collection may also name how to capture into it:

```yaml
capture:
  method: "evermatter://memory/<uuid of the page>"
```

`method` is one vault page of any kind: a procedure, a pattern, a skill. Prefer its `evermatter://memory/<uuid>` ref,
which survives a rename or a move and needs no link resolver. A quoted wiki link such as
`"[[Incident capture method]]"` also works, but the vault's link resolver resolves a title, so a turn may not
serve it until that resolver is warm. A write resolves it as it runs. Routing never depends on it. When a write
routes to the collection, its `records_routing` carries `method` (a `title` and a `read_ref`) and, where the
advisory asks you to act, tells you to follow it. When a turn routes to the collection, the page is served as a
method to read. A method the caller cannot read, or that names no page, is left out, and
`inspect_memory(operation="records.inspect")` reports one finding for it.

A Records collection whose rows name a page through a `link` field can say how those rows add up for that page:

```yaml
subject:
  field: member      # the link field that names the page
  measure: cost      # an integer or number field to sum
  state: status      # optional: split the sums by this field's values
  order: spent_on    # optional: a date or datetime that ranks the newest rows
  show: [what]       # optional: up to four more fields for each newest row, none a link
  recent: 3          # optional: how many newest rows to list, 0 to 10
```

Give the measure a `description` that says what its sign or unit means, such as
`cost: {type: number, description: "Positive: the member owes the club."}`. When a turn names that page by its
title or alias and touches the collection's claims, `recall_context` carries a `subject_records` entry. A `ready`
entry leads with a `summary` sentence, then the sums by state and in total, how many rows have no amount or no date,
and the newest rows. The total adds every state; the collection's method says which states count toward what is
owed. Report an unknown count as unknown, never as zero. A `warming`, `unavailable` or `omitted` entry has no
numbers and leads with its `reason`: say the total is not available here, and query the collection if the user
needs it now. When `subject_records` itself leads with a `reason` and a `state`, its sums could not be read this
time, or a collection is still indexing: say so the same way.

A turn that reaches a Records collection also carries a `records` block. Each entry names the `collection`, how the
turn `reached_by` it, and a `summary` sentence to repeat as it stands: how many rows, of how many, in what order, read
at what time, and the call that reads them again. A `ready` or `partial` entry holds the newest rows, newest first,
with their key, plain values and `changed`, when the row last changed. A row carries its `id` only when the owner
reads it on a connection that no connector limits; to edit another row, take its `id` from `query_records` first. A
dataset row has no `id` anywhere: it cannot be edited. A `partial` entry has no total: say so. When rows were cut,
`next_action` names the `query_records` call that returns them: run it before you answer about the whole collection.
A row shows the fields the caller may read, not its links, and a count of rows or fields left out. Treat the rows as
true as of the read time. An entry with state `header`, `unavailable`, `omitted` or `no_room`
holds no rows: its `summary` says why and gives the `query_records` call that reads the collection. Run that call
before you say what the person has, and report a total that is not given as unknown, never as zero. A collection
reached only loosely, such as a partial or ambiguous match, always has a header.

A route that lists `matched_predicates` carries a `disposition`, whatever the note's type, set by the user's
prominence. Any other route is only a hint:

- `file`: perform the ready `add_record` call without asking.
- `append_occurrence`: perform the ready update payload, which adds the note to the existing item it recurs.
- `ask`: put the one precomposed question once, and act only on yes.
- `hold`: leave it for review.

Editing a note that is already filed raises none of these again. Declaring a `match`, or changing the claims beside
it, raises one grouped item naming the existing notes that satisfy it. Ask the user about it once, at any prominence,
and file nothing from it without a yes.

For a Planning or Records collection stored as Markdown items, YAML frontmatter is the sole canonical value source
and the UUID remains the durable identity. A manifest may declare `item_filename` and `item_presentation` (or the
compatible Records presentation recipe), so the file tree and page read naturally. Prefer stable descriptive fields
such as title for filenames. Keep status, priority, horizon and other mutable state in frontmatter, so ordinary
updates do not cause renames. Treat every managed body block as derived: never edit it as data or read values back
from it. A guarded item update can refresh one block. For an existing UUID-named collection, preview every
rename, body change, collision and inbound-link blocker with
`inspect_memory(operation="maintenance.structured_files", arguments={"collection": ...})`. Apply only with the
returned `plan_id`, `source_snapshot` and reason. Query a declared Records child table with
`query_records(..., options={"expand_child": <child>})`, and use `options={"expand_children": true}` only when the
collection has one unambiguous child container.

Examples:

- "Remember this decision" -> write a concise compiled note and relay `user_summary`, including the vault name.
- "What did I conclude about onboarding?" -> reuse current context, search the remaining gaps with `search_memory`,
  cite hits, and retry with adjacent terms before you treat a miss as meaningful.
- "Save this article" -> `save_source` with provenance. Ask about compiling only if a conclusion is present.
- "Here's the transcript/screenshot from that session" -> an attachment is raw material, so
  `save_source(files=[...])`, classified on both axes. Do not reach for `save_evidence` because the file handle was
  convenient. The lane is what the artifact is for. A Source can be promoted to Evidence later when it turns out to
  be proof, while the reverse is refused.
- "Keep this receipt for the warranty case" -> `save_evidence` (for a file with no
  handle, see [the upload-block reference](upload-block.md)), not a general note.
- "I completed a dated training session" -> resolve exactly one compatible collection before `add_record(...)`.
  Keep the session as an observed Record, not a compiled conclusion. If none fits, `add_record` with
  `new_collection` creates a minimal collection under the served capture disposition, as above.
- "Show my last three months" -> `query_records(...)` with a bounded date or filter shape. Use a compiled Note only
  for an explicit conclusion from that history.
- "The second one is done, the rest can wait" -> one landing, two consequences: `add_record(...)` for the produced
  deliverable, then `edit_plan_item(..., status="completed")` to complete that work item. The others stay queued and
  nothing else moves. Report it once: "<deliverable> is done and logged; the rest stay queued." When no collection
  is named, list them with `query_plan_items()`. Inspect that exact collection, then resolve the item with
  `query_plan_items(collection=..., filters=...)` on the title or a natural-key field, adding
  `options={"lifecycle": ...}` as needed, and read its `status`.
- "Save this feature idea" -> `add_plan_item(...)`. Use an explicit `edit_plan_item` for a horizon or hierarchy
  change.
- "Compile these three sources" -> ensure the three originals are already captured as Source or Evidence pages
  (capture any missing originals first), then draft a sourced note with
  `create_note(suggest_links=true, detail="full")` link suggestions, then write after the applicable approval rule.
- "Show stale conclusions" -> run the review path and present candidates for keep, edit, supersede or archive.
- "This new strategy replaces the old one" -> use supersession, so history stays visible.

## Parameter notes

- `add_plan_item` only adds an item. `edit_plan_item` changes one. `plans.create`, `plans.revise` and
  `plans.rebaseline` change structure.
- `query_records`, `add_record` and `edit_record`: `record` is the row id that `query_records` returned. It is
  required for `edit_record`. On `add_record`, identity derives from the collection's declared natural key. The
  server binds the collection state itself.
- `options={"delivery": ...}` on `add_record` is a receipt-gated artifact-delivery envelope for append only. Its
  field mappings are vault-schema-neutral, and they never set item values or create or loosen a collection.
- `held` resumes a held candidate on append or update, or names the one to remove through `records.discard`.
- `records.retract` takes one store-backed summary or log row out of current state. Name the row by the `item_id`
  that `query_records` returned, and give a `why`. The row keeps its history. Appending the same natural key later
  brings the same row back. A per-row-view or file-canonical collection refuses it.
- `effective_at` on `add_record` or `edit_record` says when the values took effect: a date such as 2026-03-07, or
  an RFC 3339 instant with its offset, no later than now. Without it, they take effect when written. An edit
  earlier than a field's latest point records a past value and keeps the current one; an add refuses it with
  `EFFECTIVE_BEFORE_CURRENT`. To fix a recorded change, edit with `options={"corrects": <that write's
  timeline.transition_id>}` and the corrected values or `effective_at`; the history keeps both writes.
- `query_records(timeline={field, value?, at? or from?/to?, changes?})` answers what one field held at a time or
  over a period, as spans with the times each value held from and to. On `TIMELINE_WARMING`, retry after
  `retry_after_ms` or narrow the rows with `filters`. File-canonical, dataset and derived collections refuse
  these arguments with `TIMELINE_UNAVAILABLE`. There, keep the date in a field of the row: a new row that holds it
  takes the same `effective_at` too.
