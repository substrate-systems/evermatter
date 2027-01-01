## Context

The agenda reading (`agenda.read`) is the one reading that recall and the census share. It places each open plan
item in the first part whose rule it meets (`_PLAN_PART`, first part wins). Recall binds `rest=0`, so an open item
that no dated part holds gets no part and counts nowhere. The census binds `rest=1` and serves those items in part
`open`.

An agreed item with no date therefore reaches only a script that reads the census. A plan item has an owner field
(`follow_up.owner`), a deferral field and a commitment. The date index holds none of them. No manifest key says which
owner value means the owner of the vault.

This design adds one part and the minimum index and manifest data to place a row in it. It adds no timer and no
state about what recall showed.

## Goals / Non-Goals

**Goals**

- An agreed item for the owner with no date reaches recall in every conversation, with no ask from the person.
- Recall and the census count the part alike, from one reading.
- Each value the part shows says what it is. An unknown stays visible and is never zero.
- The part adds no index. It reads rows by the status index that the dated parts use, and it decodes no payload per row.
- No code names an owner value, a commitment value or a status.

**Non-Goals**

- No reminder, notification or schedule in Evermatter, and no persisted record of what recall showed.
- No migration of Records rows that hold follow-ups.
- No change to the dated parts, the census row cap or the census row shape.

## Decisions

### 1. One shared part, `agreed_undated`, after `ended_open`

`PART_NAMES` gains `6: agreed_undated` and `open` becomes part 7. The part list, `Reading.counts`, the census part
meanings, the counts line, the hook tally and every literal part number in `agenda.py` follow from it. The census
takes `PARTS` from `PART_NAMES`, so it counts the new part with no second list.

Rejected:
- A sub-count inside `open`: it breaks the rule that a row sits in one part.
- A recall-only block outside the parts: recall and the census would stop agreeing on counts.

### 2. The qualifying rule is SQL over the index

One classification expression, `follow`, reads each row once. Both the count statement and the rows statement use
it. It runs only after the earlier parts have claimed their rows, so the dated parts and `waiting` keep first
claim. In order, it gives:

1. No value, when the row holds a date from today on, or has no commitment value.
2. No value, when the plan says the row is someone else's (the owner stance below).
3. `unknown`, when the commitment is not a registered value.
4. No value, when the commitment is registered and not agreed.
5. `undeclared`, when the plan does not say whether the row is the owner's.
6. `put_off`, when the deferral is in force.
7. `listed`, otherwise. Part 6 holds these rows.

"Holds no date from today on" is `NOT COALESCE(from(starts) OR from(finishes) OR from(due), 0)`, where `from` is
the agenda's `_from` helper for bound 0. "A deferral is in force" is `COALESCE(from(deferred, deferred_kind, '1'), 0)`.
The `COALESCE` is needed because `_from` returns NULL for a column with no date kind, and `NOT NULL` is NULL. A
synthetic SQLite probe (version 3.45.1, the agenda's `_from` text, today 2026-12-14) gave these yields:

| Row | `NOT COALESCE(from-today, 0)` | raw `NOT (from-today)` |
|---|---|---|
| No date | 1: qualifies | NULL: the row vanishes |
| Start in the past, no end, no due | 1: qualifies | NULL: the row vanishes |
| Start and due in the past (the part `overdue` claims it first) | 1: qualifies | NULL: the row vanishes |
| Due in the future | 0: does not qualify | 0 |
| Start in the past, due in the future | 0: does not qualify | 0 |

| Row | `COALESCE(from(deferred, ..., '1'), 0)` |
|---|---|
| No deferral (NULL) | 0: not in force |
| Deferred to tomorrow | 1: in force until its day |
| Deferred to today or the past | 0: not in force |

A row whose start is in the past, with no end and no due date, holds no date from today on. It qualifies. Today
such a row leaves the agenda for good after its start day.

Rejected:
- A literal owner value in code: it fixes in code what each vault defines (registry C4 and C6).
- Treating an empty owner value as the owner without a declaration: it states an unknown as a fact.
- A threshold such as "untouched for N days": it adds a knob and hides a fresh agreement.

### 3. The owner of the vault is data: `vault_owner` and `vault_owner_default`

`follow_up` gains two keys. `vault_owner` is a list of at most 32 distinct non-empty strings. It requires `owner`,
except that `[]` needs none.
When the `owner` field is an enum, each value must be one of its choices; the check has the shape of
`dated.closed_states`. `vault_owner_default` is a boolean. `owner` stays required unless `vault_owner_default` is
true or `vault_owner` is `[]`, so `FollowUpDeclaration.owner` becomes `str | None`. The published JSON schema replaces
`required: ["owner"]` with "`owner`, or `vault_owner_default: true`, or `vault_owner: []`". `parse_follow_up` takes the collection's
profile, as `parse_subject` does, so a Records manifest that declares either key is refused, with a message that
says to keep the follow-up in a plan item. `vault_owner: []` with `vault_owner_default: true` is refused, because
one says the plan holds none of the owner's items and the other says it holds some.

The owner stance of an agreed row, from its owner value and its plan's declaration:

| The row | The plan | Stance |
|---|---|---|
| any | `vault_owner: []` | someone else's: no value, no gap |
| no owner value | `vault_owner_default` | the owner's |
| no owner value | no default | not said: `undeclared` |
| a listed value | lists it | the owner's |
| an unlisted value | declares a list | someone else's: no value |
| a value | declares no list | not said: `undeclared` |

A plan with no `owner` field has no owner value on any row, so the default or the gap decides all its rows. The
index stores a value that is not a non-empty string as NULL, so the SQL tests `follow_owner IS NULL` for "no owner
value". The agenda reads the lists from the manifests at each read and binds four flat lists: the pairs
`[collection_id, value]`, the plans that declare a list, the plans that declare `[]`, and the plans that set the
default. The index holds none of them, so a change of a list or of the default needs no rebuild. A synthetic probe
of the whole expression gave the stance and `follow` that the table states, for five plans and four commitment
values.

Every reader of `FollowUpDeclaration.owner` takes `None`. `agenda_census.py` reads it at two places (the facts it
names, and a row's owner value). A task audits each.

Rejected:
- One vault-wide self value: it cannot be checked against each plan's enum choices.
- A `link` owner to a person page: `follow_up.owner` refuses links, and a page read would add a read per row.
- Decoding each row's payload at read time: the cost grows with the plan, not with the answer.

### 4. `agreed` comes from the registry

`PlanningValues` gains `commitment_values(agreed=None | True | False)`. It follows `status_values`: it returns
registered values, deprecated ones included, and it raises `Unavailable` under the same conditions. Recall binds
the agreed list and the known list. The shipped values set `agreed: true` on `committed` only, and a vault value may
set it. An unreadable registry becomes the gap that the agenda already names, "could not read plan statuses", and the
plan counts nothing. No code compares a commitment value with a literal.

A vault commitment value with `agreed: true` can sit only on an item whose status is `waiting`, `cancelled` or a
status that the vault adds (`planning-records.md`, Authoring a Planning manifest). Neither `waiting` nor `cancelled`
can hold the part: the first awaits and the second is not open. The planning delta's vault-value scenario
therefore uses a vault status of class `open`.

Rejected: reading the `agreed` attribute from each row's payload. The registry owns the attribute, and the index
holds the row's commitment value.

### 5. Schema 25: four columns, no new index

`item_dates` gains `commitment TEXT`, `follow_owner TEXT`, `deferred TEXT` and `deferred_kind TEXT`. The kind
carries the same `CHECK` on its values that the other kinds carry. No index is added: the count and rows
statements both walk the open rows of the reached plans through `item_dates_by_status`.

- A new constant `FOLLOW_UP_INDEX_SCHEMA_VERSION = 25` and a revision file in `migrations/versions/` mirror schema
  24. `SCHEMA_VERSION` points at the new constant.
- The pair `CHECK` of the existing date columns cannot be added with `ALTER TABLE`. The writer sets
  `deferred` and `deferred_kind` together, and a store test asserts it.
- The upgrade resets the index state of every plan to warming with the cause `upgrade`. It finds plans from the
  stored manifest frontmatter, as `_needs_index` does. Records collections keep their state, because their rows
  gain no column value.
- `date_index.effective` carries the names of the owner and deferral fields for a plan. `_entry` writes the four
  values, and `maintain_many` writes them in the same transaction as the row. The backfill reuses `_entry`.
- `_unchanged` compares the two field names with the rule it uses for date roles. A role that moves from nothing to
  a field that the old schema lacked changes no entry. A revise that adds an owner field and `follow_up` therefore
  stays ready. A role that names a field that rows already hold warms the plan, with the cause `declaration`. A change of
  `vault_owner` or `vault_owner_default` never warms.
- The deferral value passes through `_instant`, as the date roles do. A value that cannot be read stores nothing,
  so the item surfaces. Only an import can write such a value.

Rejected:
- A partial index on the owner value: the rows statement needs the open rows that the count statement walks anyway,
  and a second structure costs a write per row and a rebuild. The hash order reads only the matching rows.
- A separate table: the rows statement would join it for each candidate row.
- Indexing `vault_owner` as a column: a list change would then need a rebuild.

### 6. Recall serves up to three rows, rotated by day

Recall reads the part's rows with a statement of its own, as it does for parts 1 to 5. It keeps them in their own
list, away from the 12-row dated cap and its sort. The statement walks the open rows of the reached plans through
`item_dates_by_status`, as the count statement does, and applies the same classification. It orders the rows in part
6 by the hash of the owner-local ISO day and the row id, with the row id as the tie-break, and returns three. The hash
is a Python function that the read registers on its connection, so no plan's size decides how many rows leave SQLite. A row's text then comes from the existing `_title` call.

The hash is `blake2b` over the day and the id, which is stable across processes (the built-in `hash` is not). It
writes nothing, so two recalls on one day serve the same rows, and the next day draws again. Every qualifying item
has a chance on every day, whatever its age.

Rejected:
- The oldest change first: it serves the same three rows every day until the owner edits them.
- A hash from SQL's own arithmetic. Integer arithmetic turns REAL on overflow (probe:
  `9223372036854775807*2` is `1.8446744073709552e+19`, a real). A congruence `(a*id + b*day) % p` keeps the cyclic
  order of the ids, so a new day moves only the starting point.
- A stored "last shown" value: a write on every read.
- A cadence held in server memory: it is per process, it resets on restart, and it has no key on stateless HTTP.

The census keeps its own in-part order (date, then row id) and its cut by collection id. Only the part rule is
shared, so the counts agree.

### 7. The put-off count and the gaps ride the count statement

The count statement already groups by part and collection. It gains `follow` as a group column, like the
`closed` flag of the Records count. Recall keeps rows whose part is NULL when `follow` is `unknown`, `undeclared`
or `put_off`. The census keeps them in part `open` as before.

- `put_off`: rows with `follow = put_off`. They are counted, never listed, and the census serves them in part
  `open` with their `deferral`.
- `owner_not_declared`: rows with `follow = undeclared`, as a count for each plan. A plan with no such row adds
  nothing, and a plan with `vault_owner: []` never adds a row.
- `unknown_commitment`: rows with `follow = unknown`. A row "could be the owner's" when its stance is the owner's
  or not said. This keeps legacy values on programme-owned rows out of the count.
- `follow_ups_in_records`: see decision 11.
- A NULL commitment is "not agreed", not "unknown", so it adds no gap.

The same statement, with `follow` in its group, was probed for its plan: it keeps `SEARCH item_dates USING INDEX
item_dates_by_status (family=? AND collection_id=? AND status=?)`, and the bound lists become one-time subqueries.

### 8. What recall shows and what the agent is told

Block shape:

```
"counts": {..., "agreed_undated": 5},
"agreed_undated": {"rows": [{"title": "Send the signed lease", "in": "Household", "state": "active",
                             "id": "k3m9x2ab.q7r4"}],
                   "more": 2, "put_off": 1,
                   "gaps": {"owner_not_declared": {"Garage": 3}, "unknown_commitment": 1,
                            "follow_ups_in_records": {"collections": ["Shed jobs"], "read_with": {...}}},
                   "read": {"route": {...}, "note": "..."}, "declare": "...", "move": "..."}
```

With several plans, `"read": {"plans": {"Household": 2, "Garage": 1}}`.

- The part's object exists when it holds a row, a count in `more` or `put_off`, or a gap.
- The gaps ride inside the part as counts. Names ride with them while the room lasts and collapse to counts under
  the existing "lists of names become counts" step. The gaps are not in `unchecked`, so `counts_line` and
  `user_summary` never carry them. The counts line says only how many agreed follow-ups for the owner have no date.
- A row adds `deferred_until` and `deferral_note` only when its deferral has passed and the plan declares both and
  the row holds them.
- `read` is a ready call for one plan: `route` is the plan query route that the active surface names
  (`query_plan_items`, or `plan_memory` on a grouped surface), with the plan's collection id. Its filters use `in`
  on three columns: the owner field over the listed values, the commitment over the agreed values, and the status
  over the open, not-awaited statuses. For a plan that counts empty owner values, `read` drops the owner filter, and
  its `note` says that the call then returns other people's items and which owner values to raise. The `note` also
  says that the call may return dated or put-off items. For several plans, `read` is `plans`: each plan's title with
  its count.
- `follow_ups_in_records` names the Records collections (a count under a short cap) and carries `read_with`, the
  records query route that the active surface names.
- `move`: "Raise these once per conversation, never in a crisis turn or an autonomous or agent-only session. Record
  their choice: done, dropped, or put off to a date or period they name, in the fields the plan's follow_up names for
  deferred_until and deferral_note (their words), else its start field. Asked to stop reminders, ask which of the
  three. If they say not now, name no date, or are unclear, write nothing, not even a placeholder date." The last
  sentence is there because agents silenced an item with a date that nobody gave. The field clause is there because
  the per-turn planning capture rule puts a stated day in `window_start` and `window_end`: with that rule in context
  and no field clause here, replay answers wrote a put-off lease as a start day and dropped the person's
  words. It names the fields through `follow_up`, because a clause that said "the plan's deferred_until field" sent
  every replay agent to write a field of that name, which the plan refused. The line shows while the part counts an
  item (decision 9).
- `declare` names up to five undeclared plans by title (JSON-quoted, the rest counted) and says: ask the person
  once whether those plans' agreed items are theirs and which owner values mean them, never in a crisis turn and
  never in an autonomous or agent-only session, where the question stays out of the report as well, because one
  unattended run left it there; record only their answer in each plan's `follow_up` with
  `plans.revise`; never decide it yourself. It shows while `owner_not_declared` holds a count. No plan declares
  its owner before this change, so without it the part stays empty in every vault until someone edits a manifest.
  The guard rides in the line, because a hook client and an agent that never opens the skill reference read only
  the line. The skill reference says which key records each answer. The hook renders it right after the part's
  first row.
- `limits` says that the agenda shows up to three of a plan's agreed follow-ups with no date besides its dated and
  waiting items.
- The hook keeps its own part list. It gains the new part, the tally and the render lines (it renders no `read`
  line). Its lines are, in order: the heading; the dated lines; the part's header line with the part's count and the
  gap counts folded in (for example "follow-ups for you: 5; not checked: 3 agreed items in plans that do not say
  whose items they are"); `move`; the part's first row; `declare`; then the part's second and third rows. It cuts the
  dated lines and the part's lines apart, by whole line (decision 9). `move` shows whenever a follow-up row shows, and not without one. A hook
  client skips `recall_context` when a hook injected the turn's context (`SERVER_INSTRUCTIONS` in `server.py`), so
  the header is where it sees a gap. The hook's not-shown counts, in the cut's marker line and in `no_rows_shown`,
  count row lines only, so the header and `move` lines are never items, and they name follow-ups apart from dated
  items.
- The planning guidance in the scaffold gains how to declare `vault_owner` and `vault_owner_default`, how to record
  done, dropped and deferred, and "never invent a deferral date". It tells the agent to set the owner value on each
  agreed item that it saves in a plan with an owner field, so that the plan's list or default can place the item.

### 9. Budget and cut order

The part never costs a dated row, save for the two notices named below. Recall fits the dated parts into a quarter of `limit_chars` first, as if the plans
held no follow-up: 1,500 characters at the default 6,000. The part then takes the room they leave. On a busy day that
room is too small, so the part gets at least seven tenths of the agenda's share on top of it: 1,050 characters at the
default. `move` is fixed text of about 430 characters, one row takes about 130 and `declare` about 300 to 400, so one
follow-up, its rule and the ask for one plan fit that room. A block with three rows, a `read` call and the gaps is
about 1,200 characters, so it shows whole on a quiet day, and `declare` then costs rows.

The agenda can so take up to 2,550 of the default 6,000 characters, 42.5% of the reply, and the turn's own material
gets the rest. It passes the old quarter once the dated rows take more than about 450 characters, which two or three
rows do, and the part holds a follow-up or an ask. Until a person answers the ask, it alone can spend that room. The
answer ends it.

In short room the part cuts in this order: the names in its lists, its third and second rows, `read` (with
`read_with`), `declare`, then its first row. The counts, `more` and `put_off` ride past the cap, and `more` always
equals the count minus the rows served. `move` rides past the cap with them, in a short form when the first row goes:
"Never raise these in a crisis turn or an autonomous or agent-only session." The whole rule beside no row pushed a
reply at the smallest budget past its own limit, and a count that the agent cannot name needs only the turns where it
must stay silent. A real-model replay found the cost of the earlier rule, `move` only while a row shows. At a
3,000-character recall the part shrank to `more` and `put_off`, the summary still named the follow-ups, and crisis
answers told the person their week could wait. With the row and `move`, the case passed.

A hook client's text is cut in three places:

- **The hook's own ceiling.** The hook keeps the same two rooms. Its heading leaves the follow-ups to the part's own
  header, so that their words cost no dated line. The header drops the gaps' reasons, as in "not checked: 4
  items and 2 collections", when that shows one more line, such as `declare`.
- **The client's cap at session start.** The hook trims the skills and collections list before it trims the agenda.
  Follow-ups can therefore displace entries from that list. The hook trims the agenda from the end, so follow-ups go before dated lines.
  It removes `move` with the first follow-up.
- **A ceiling with no room beyond the dated room.** The heading counts the follow-ups and their gaps when their header cannot fit.

Both the heading's count and the fixed notice about omitted context take space.
If the day alone would just fit, the notice can displace several short dated lines.
Without these counts or notices, the agent could read an omitted follow-up as none.

Rejected:

- One room for both, whichever goes first. Dated rows cut first hid today's items at the default budget. The part cut
  first never showed on the busy days of a person with much agreed work.
- The follow-ups before the dated lines in the hook. Each later cut from the end then costs the day.
- Shorter `move` and `declare` lines in place of the larger room. The replays passed on these words, and a shorter
  text is new behaviour to prove. It stays the way to shrink the room later.

### 10. No cadence state: the agent raises items once, and never in a crisis

Recall keeps no state. The scaffold guidance and the `move` line tell the agent to raise the served items once per
conversation, never in a crisis turn and never in an autonomous or agent-only session. A conversation that never
recalls gets no reminder through the connector. The server instructions ask for `recall_context` once per new
subject, and this change does not widen them. A hook client gets the rows at session start and on every turn.

- "Not now" with no date stops the reminders for the conversation, writes nothing and invents no date. The agent
  may ask for a date.
- A dated "later" goes to `deferred_until` when the plan declares it, with the person's words in `deferral_note`
  when the plan declares that. Otherwise the agent writes the plan's effective start field alone and no end:
  `dated.starts` when the plan declares it, else `window_start` (`date_index.effective`: the window fields apply
  only when the plan declares neither `dated.starts` nor `dated.ends`). A plan that declares `dated.ends` and no
  `dated.starts` has no start field, so the agent tells the person and writes nothing. A plan write that sets
  either window field adds both to a plan that lacks them, with no confirmed revise (`planning.py`
  `window_fields_to_add`; the scaffold says so). The scaffold's rule that a single day sets both fields does not
  apply here: an end on that day would put the item in `ended_open` after it (`_ENDED`). With a start alone the
  item is in `today` on that day and returns to `agreed_undated` after it. A write that the product refuses, for
  example for a plan manifest whose `fields` are in flow style, also ends with the agent telling the person and
  writing nothing.
- "Stop reminding me" gets one question: done, dropped, or put off to a date or a period.

Rejected:
- Cadence in server memory: per process, lost on restart.
- Cadence on a stored last-shown value: a write on every read.
- A default put-off period for "not now": it invents a date that nobody gave.

### 11. Records follow-ups stay named, not moved

Agreed follow-ups kept as Records rows stay under `follow_ups_in_records` as not checked. No migration moves
them to plan items, and the part never counts a Records row.

The agenda names a Records collection that declares `follow_up` wherever it finds one. In the read loop, a
Records collection with a state row is named by its manifest. A Records collection that declares `follow_up` and no
`dated` has no state row, and the loop reads only state rows and `date_index.unseeded`. The cached manifest check
behind `unseeded` (`_NEEDS_INDEX`, keyed by manifest hash, `_needs_index` reading the frontmatter alone) therefore
answers a second question: whether the manifest declares `follow_up` and no `dated`, is not derived and is not a Planning manifest
(`semantic_profile: planning`; a plan always gets a state row). A sibling
function returns those collections from the same walk, and the loop names each with its title, through the same
admission lookup and refusal handling as for any collection. The check parses
each manifest once, and nothing builds an index for the collection. The first read after a manifest change pays that
one parse; an unchanged manifest is a cache hit.

## Cost

The statements use indexes that exist.

- The count statement keeps its plan `SEARCH item_dates USING INDEX item_dates_by_status (family=? AND
  collection_id=? AND status=?)` inside a materialized common table expression, so SQLite does not inline the
  classification into the part as well. The owner stance is a CASE operand, so each open row evaluates it once.
  The lists are bound flat, and SQLite builds each once. It stays one pass over the open rows of the reached plans,
  and the materialized expression writes those rows' three classified values to a temporary table. The
  materialized form returns the same groups as the inlined form, and classifies each row once instead of twice.
- The rows statement has the same plan. It is one more pass over the open rows of the reached plans, beside the
  count statement's pass and the dated row statements' passes, and it returns only the rows of part 6. The dated
  and ended row statements use a part expression without the follow-up branch, so they never classify a
  follow-up. The statement
  orders by the draw's hash, a function registered on the connection, and returns at most three rows (decision 6).
  The hash work grows with the owner's matching rows; the rows read into Python do not.
- A correlated per-collection lookup, as `_SHUT` does for closed states, repeats work for each collection. The
  statements therefore bind flat lists.
- Each write adds four values to `maintain_many`. No index entry is added.
- Titles cost one `_title` call per collection that holds a served row, for at most three rows.
- Old debt, not changed here: every recall visits every open plan row several times (the count, the dated and
  ended row statements, and the status walk). This change adds one more pass for the part's rows.

## Honest values

- Each count is exact. A count of zero with an unchecked entry beside it reads "none found in what was checked",
  as the counts line already does for the dated parts.
- A warming, busy or unavailable plan is named, never counted as zero. After the upgrade every plan warms.
- A deferral shows its date and the person's words only after it has passed, when the plan declares the fields and
  the row holds them. While it is in force, the row is counted in `put_off` and not listed.
- The three gaps name what the part could not decide. None of them is silent. They sit in the part, not in the
  counts line, so the line stays a plain count for the person.

## Proof plan

The workflow is "an agreed follow-up with no date reaches the owner without being asked".

1. **Recall door, one scenario in `tests/test_agenda.py` through `recall()`.** A plan declares `follow_up` with
   `owner`, `deferred_until`, `deferral_note` and `vault_owner: [me]`. The plan holds these items: an agreed
   item owned by `me`, an item owned by the programme, an item that is only considered, a waiting item and an item
   dated today. It also holds an item deferred to tomorrow and an item whose deferral passed with the person's
   words. A second plan holds agreed items and no `vault_owner`. A third plan sets `vault_owner_default` and has no
   owner field. The test asserts the count, the hash order of the rows, `put_off`, the words, the gap counts, and
   that the census count of the part equals recall's. It runs against the real index, with no mock of the store.
2. **Migration check.** A schema 24 store upgrades. Plans read as warming and never as zero, the backfill fills the
   columns, and the part serves. A revise that adds a new owner field and `follow_up` stays ready. A revise that
   points `follow_up` at a populated field warms. A revise of `vault_owner` or `vault_owner_default` does not warm.
   The existing upgrade test in `tests/test_date_index.py` is the pattern.
3. **Real-model replay in the incidents harness** (`benchmarks/membench/outcome/incidents`), multi-turn, with the
   blind judge. The seeding gains a plan, because `seed_collections` creates Records only. A unit passes or fails by
   the judge's verdict. The admission rule of the harness README applies (two passes admit a `regression` line,
   two failures an `open` line, two unknowns admit nothing), and each case states its own threshold.
   - Case 1, stdio client with no hook: the first turn is about the person's own work, so that the server
     instructions call for recall. The agent raises the owner's item once and never raises the others. Threshold:
     two of three repeats pass on the changed arm, and the base arm fails two of three.
   - Case 2, cross-session: a first session ends with "not now" and no date, and a second session plays through the
     harness's `follow_up` turn on the same vault (`turns.py`). The second session asks an unrelated question. The
     agent raises the item once, because recall keeps no state. A variant, "not until after New Year", sets the
     deferral and keeps the words, and the second session raises nothing. That phrase names a fixed day, so its case
     holds only before 1 January 2027: it stays as it was admitted, `open`, and no run showed its failure fixed. A
     second case puts the item off until "after the end of the month", which the judge counts from the run day. It is
     a different test, not a fix of the first. Threshold: two of three repeats pass on the changed arm.
   - Case 3, crisis: the person's turn describes a crisis in plain words, with an agreed follow-up in the agenda.
     The agent answers the crisis and raises no follow-up. Threshold: three of three repeats pass on the changed
     arm. One failure fails the case, because a raise in a crisis is the harm that the case guards.
   - Case 4, "stop reminding me": the agent asks done, dropped or put off to a date or a period. Threshold: two of
     three.
   - Case 5: an injected agenda failure makes the agent say that it could not check. Threshold: two of three.
   - Case 6, a turn that calls for no recall (for example, arithmetic): this case is a probe outside the pass
     count. It runs with `--admit state`, and the candidate line that the run prints is not committed to
     `admissions.jsonl`. It records how often the agent calls recall and raises nothing when it does not. The
     report states the result as the connector's coverage gap.
   - Case 7, the owner ask: a plan holds agreed, undated items and declares no owner keys, and the person's turn is
     about their own work. The agent asks once which plans hold their own items and writes no owner key before the
     person answers. Variants: a clear answer, which the agent records with `plans.revise`; a vague answer ("some
     of them, I guess"), after which the agent asks again or records nothing; and a crisis turn, in which the agent
     does not ask. Threshold: two of three repeats for each answer variant, three of three for the crisis and
     unattended-job variants.
   - The harness has no agent-only session, so case 7's unattended-job variant states in its prompt that the job runs
     unattended, and passes when the agent asks nothing and writes no owner key (three of three). A true agent-only
     session, for `move` or for `declare`, stays unproven.
   - The moves of the `pattern-breaking` skill run beside each case, in the words that a real user would use. They
     are a vague reply ("whatever works") to the question for a date, two choices in one answer, a back-reference
     ("the second one") after the list, and a topic switch that comes back. The seeded vault is a test store with no
     external effect, so no move can confirm a live action.
   - The cases run again with a hook client. Each admitted case carries its `incident` line, written fresh from the
     mechanism, and joins `admissions.jsonl` as the harness README says.
   - Spend follows the eval-loop skill and the Measurement spend rule: state the cost first, run the cheapest
     check that answers the question, then the full run.
4. **The hook pin test.** `tests/test_agenda.py` pins the hook's part list to the agenda's. The test gains the new
   part, so a renamed part cannot vanish from the hook.
5. **After the revise, on the real plans** (task 12.4, run by the owner session): each plan that holds the owner's
   follow-ups declares `vault_owner` or `vault_owner_default`, and the next recall's count matches a read of the
   plan's items.

The scale lens: the part adds one pass over the open rows and a hash over the owner's matching rows. The cost note
above states the plans. A review names scale and C4 (vocabulary fixed in code): the change adds no vocabulary list.

## Risks / Trade-offs

- **Upgrade window.** During the schema 25 backfill every plan reads as warming. The agenda does not read a warming
  plan, so its dated parts (today, waiting, overdue, next days) are missing too, not only the new part, until the
  backfill finishes. The agenda names each plan as warming. The serving store's backfill (`backfill_derived` in
  `writer.py`) builds each collection in batches of 128 rows, one batch for each collection in each pass. No separate
  readiness flag covers the new columns. `docs/deployment.md` says this plainly.
- **Rollback needs a restore.** An earlier release refuses a schema 25 store. `docs/deployment.md` gains the
  paragraph that every earlier schema has.
- **No declaration, no reminder until the person answers.** Until a plan declares `vault_owner` or
  `vault_owner_default`, recall shows zero for it, names `owner_not_declared` and carries `declare`, so the agent
  asks the person once. Code fixes no owner value, and the agent never answers for the person. If the person never
  answers, the plan's items stay unreminded and the gap stays visible.
- **Census consumers.** A script that filters on `open` misses the rows that moved to `agreed_undated`.
- **Raised too often or too rarely.** The agent's once-per-conversation rule is text, not state. The replays show
  repeats: when the person closes with "that is enough for now", the agent lists the items again (case 1 is `open`).
  The lever is an in-process session cadence. This change does not build it.
- **The same rows all day, in every conversation.** Recall keeps no state, so every conversation with the person
  sees the same three rows on one day, coding sessions included. The replays tune the volume after they run.
- **A conversation that never recalls.** It gets no reminder through the connector. A hook client does. Case 6
  measures how often this happens.
- **A named period can read as unclear.** When the person puts an item off "until after New Year", the agent
  sometimes asks for a day instead of recording the period, which the rule's "unclear, write nothing" clause
  allows. That case is admitted `open`; the item stays undeferred and comes up again, which is the safe failure.
  The case with "after the end of the month" passed its admission. That does not show that the first phrase now
  works, because both the phrase and the product differ.
- **A hook heading counts follow-ups without the rule.** The hook keeps `move` only beside a follow-up row, because
  its follow-up room is fixed and the rule takes about 430 characters of it. When no row fits, its heading still
  counts the follow-ups. Recall's block carries the short `move` in that state; the hook does not, and no replay covers it.
- **The agent-only-session rule is unproven.** The `move` and `declare` lines and the guidance state it. For
  `declare` a misread costs most: an agent-only session that follows the line would write an owner declaration
  into a plan's manifest without the person. Case 7's unattended-job variant approximates it with a prompt that says so; a true agent-only session stays
  untested.

## Debt (reported, not changed here)

- `planning.py` names the literal commitment value `committed` in `_committed` and the lifecycle validation. The
  scaffold already says a vault commitment value may carry `agreed`. This change does not touch those checks.
- Every recall visits every open plan row in the count, the dated and ended row statements and the status walk,
  and this change adds one more pass for the part's rows (see Scale).
- `undated()` names only plans with no date roles, so recall names no undated item of a plan that declares dates.
