# Design

## Context

Recall builds its packet from what the turn resolves, from recent activity and from reserved carriers such as the
owner's page. An untopical turn such as "What do I have on today?" resolves no anchor, so the packet fills with
recently active work. See proposal.md for the gap.

## Goals / Non-Goals

Goals:
- Carry the owner's dated commitments on every recall of a store vault, bounded and honest about what it could not check.
- Keep commitment dates as user data: a declaration, never field names or status keys in code.
- Keep recall cheap: a few store statements over the index per recall, with no projection load and no decoding
  beyond the rows served.

Non-goals:
- No notification, reminder or scheduling service.
- No review items: a commitment is never dismissed or snoozed.
- No change to the due projection or its families.
- No parsing of the turn for dates.

## Decisions

### Where the dated items live
The collection store keeps `item_dates`. A state row per collection records `ready` and `built_through`, as
`collection_store/reference_index.py` does for row references. The table is maintained in four ways:
- **Write.** `maintain` runs in the row's write transaction.
- **Retract.** `forget` removes the entry.
- **Declaration change.** `revise` resets the collection to warming.
- **Backfill.** Batches advance it, and `ready=0` reads as warming, never as empty.

Each entry holds the collection, row id, family (Planning or Records), start, end, due and state.
The date fields record their kind (`date` or `datetime`). Planning uses the status index to find open entries.
Records uses indexed start and due ranges for today through the next seven days.
For each Records window with both endpoints, the index stores the split of the smallest binary day range containing both.
Endpoints on the same day use that day as the split.
Ongoing windows can contain the local date or the UTC date of local midnight, so the reader checks both split paths.
At each split, the reader seeks by collection, split, kind and one exact endpoint bound.
It seeks by finish for splits on or before the finish boundary's date and by start for later splits.
It checks the other exact bound on the rows it finds. Counts include all qualifying rows.
The table stores no titles. The reader decodes titles only for the bounded list selected before final trimming.

Rejected options:
- **A due-state family.** Its entries are review items that can be dismissed, and its serve path skips future
  dates.
- **A side index in the due projection.** Nothing refreshes it on retract or by schedule, and untopical recalls
  would load the whole projection file.
- **A query per recall across collections.** It decodes rows on every call and grows with history.

### What decides which dates count
- A manifest declares `dated`. It needs at least `starts` or `due`, so a deadline-only collection such as bills
  is allowed. `starts`, `ends` and `due` must name date or datetime fields, checked like the `subject`
  declaration. A derived collection cannot declare it, as it cannot declare a `subject`.
- `state` names the field whose value a Records row shows, and `closed_states` lists the values that close a row.
  Both are user data. The values are checked against the field's declared choices only when the field has some.
- Planning collections whose schema has `window_start` get `{starts: window_start}`, plus `ends: window_end`
  when the schema has it, unless their manifest declares otherwise. A manifest may add `due`. A deadline goes in `due` when the plan
  declares it, otherwise in `window_end` alone.
- Every Planning row is indexed, dated or not, so undated awaited items still reach the waiting list.
- There is one waiting mechanism: a Planning status with `awaits: true`. A pending approval is a plan item in
  `waiting`, not a Records state.

### What decides "waiting" and "open"
- Code reads the registry. The open-class status values and the values with `awaits: true` go into the queries
  as `IN` lists. A status class is fixed once saved, and `awaits` is a separate boolean attribute. Every Planning
  list needs an open class; a status with no readable class is left out and named as unchecked. A Records row
  counts unless its state is in `closed_states`.
- **Pack growth.** Shipping `status.waiting` could collide with a vault that already defines it, so the overlay
  parser changes. A vault entry whose key a later pack ships no longer refuses the whole overlay:
  - an entry with the shipped class and parents, and no editable attribute set to another value, is redundant,
    and the shipped one applies, so a saved `waiting` gains `awaits`;
  - any other entry keeps its own meaning in that vault, so no stored item changes class;
  - each case is a warning finding, and only an error finding makes the overlay unavailable;
  - stored items keep their bare value.

### The lists
"Today" is the owner's local date in `time_zone`. Without a zone it is the UTC date, and the block says so. Date-kind
values compare with the local date strings. Datetime-kind values compare as UTC instants against the bounds of
the local day, and a datetime without an offset reads as UTC. The index stores each value's kind, so the
comparison needs no field lookup. A date-only row dated the 12th is therefore not on the 11th for a zone behind
UTC.

| List | Rows |
|---|---|
| Today | open items whose window covers today, open items due today, items and rows starting today |
| Waiting | open items whose status has `awaits`, whatever their dates |
| Overdue | open items whose `due` date, or the end of a window with no start, has passed |
| Next 7 days | items and rows starting or due in the next seven days |
| Ended but still open | a count with up to three titles: open items whose window, with a start, has ended; they are not overdue |

A row appears in the first part, in that order, whose rule it meets, so the counts add up. An open-ended window is
dated by its start day alone and never counts as ended. A window with only an end is a due date: it is
listed in the seven days before and on its end day, and is overdue after it, with its id. Records rows never count as overdue. Closed rows are left out of the
lists, and the block counts them.

### Budget, place and gate
- The lists are read in a store read slot before the packet body is built. Their size is reserved before the
  body, as the later-turns and ledger reserves are, so a full map cannot starve them.
- The reserve is capped at a quarter of `limit_chars`, measured in serialized JSON characters of the block. A
  separate cap holds at most 12 rows.
  - Each list's count is always exact.
  - Rows are kept in the order today, waiting, overdue, next seven days, so the next seven days is cut first.
    The block says how many rows were cut and in which collections.
  - When room is short, every list of names collapses to a count.
- The block follows `positions` and precedes every other block. Placed mid-packet, `positions` was passed over;
  placed first, it was read. `user_summary` gains one line of counts.
- The owner always receives the block, unless the vault keeps its collections in files (see "Vaults that keep
  collections in files"). When the owner's connector has a ceiling, or the boundary read fails, the
  block says `available: false` with the reason. Callers who are not the owner receive no block, and the final
  egress filter applies.
- On a store vault, the block rides every recall that is not withheld. It is state, not a notice: a once-per-session delivery
  would lose it when a client compacts its context.

### Missing window fields
Some writes set `window_start` or `window_end` on a plan whose schema lacks either. The Planning write adds both
fields, with their fixed Planning definitions, through the existing manifest revision helper, and the reply says
so. The `plan_revise` audit event records the revision, and the canonical "guarded revision" requirement states
this one exception.
- **Authority.** The addition rides the authority of the write it serves. At every capture level the write is
  allowed or refused as before. The two fields are a closed, purely additive set.
- **No editable layout.** Where the helper cannot edit the manifest, such as a flow-style `fields` mapping, the
  write is refused as before, and the message names the fields to add.
- **Curation steps.** A sealed curation step binds the plan's manifest, so it cannot add the fields. The step is
  refused, and the message names `add_plan_item` and `edit_plan_item`, which add them.
- **Other fields.** Any other undeclared field is still refused.

### Time zone
`memory_settings` gains `time_zone`. Valid values are the zone names in the pinned tzdata. The value lives in its
own small file in the vault state directory, scoped to the owner's identity, so every owner client shares it.
`reset` removes the file, and readers then use the UTC date and say so. It is not a prominence preference.

### Lifecycle
A booked event that occupies a day or period goes in a dated Records collection when one fits, and otherwise is a
plan item with a window. Intended actions are plan items, and anything awaited from someone else is a plan item in
`waiting`. The guidance closes the loop: the agent updates an item or row when the person reports doing, dropping
or moving it. When the agenda shows overdue or ended items, the agent asks once per conversation whether they
happened. The agenda gives the agent the prompt, and the person
gives the fact; nothing infers completion from time.

### Vaults that keep collections in files
A vault that keeps its collections in files has no `item_dates`, permanently. It gets no agenda block, because a
notice on every recall would spend each reply's room on a setting: at small budgets it pushed map entries and the
next move out. The planning reference tells the agent to read such plans with `query_plan_items`. A store vault
whose store file is missing gets an unavailable block, because that is a fault.

### Limits and hook sessions
- The `limits` sentence "Planning items were not read for <names>" must agree with the agenda. A plan that the
  agenda read gets "The agenda shows only the dated and waiting items of <names>" instead, followed by the route to
  its other items, because the agenda reads only those items of a plan. Do not suppress that sentence.
- The retrieve hook renders only the blocks it names, and hook sessions skip `recall_context`. The hook renders
  the agenda's counts line and its rows within its own ceiling.

## Risks / Trade-offs

- **The store migration is one-way.** Older releases refuse a newer store schema, so a rollback needs a store
  restore. Installs take a verified backup first.
- **Every recall carries the block, up to a quarter of its room.** Engineering turns are measured before and
  after. If they lose leads, the cap drops, or rows ride only on turns that resolve no anchor; the counts stay.
- **Capture may not use windows.** The block is then honest but empty. Guidance, tool descriptions and the
  automatic field addition make windowed capture the easy path. A real-model capture-then-ask check proves it
  before merge.
