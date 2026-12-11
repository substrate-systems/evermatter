# Design

## Context

Recall builds its packet from what the turn resolves, from recent activity and from reserved carriers such as the
owner's page. An untopical turn such as "What's on my hands today?" resolves no anchor, so the packet fills with
recently active work. See proposal.md for the gap.

## Goals / Non-Goals

Goals:
- Carry the owner's dated commitments on every recall, bounded and honest about what it could not check.
- Keep commitment dates as user data: a declaration, never field names or status keys in code.
- Keep recall cheap: one indexed store read per list, with no projection load and no row scan.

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

Each entry holds collection, row id, starts, ends, due and the raw status or state value. Composite indexes on
(status, due), (status, ends) and (status, starts) keep each list one range scan. The table stores no titles;
the served rows are decoded for their titles.

Rejected options:
- **A due-state family.** Its entries are review items that can be dismissed, and its serve path skips future
  dates.
- **A side index in the due projection.** Nothing refreshes it on retract or by schedule, and untopical recalls
  would load the whole projection file.
- **A query per recall across collections.** It decodes rows on every call and grows with history.

### What decides which dates count
- A manifest declares `dated`. `starts`, `ends` and `due` must name date or datetime fields, checked like the
  `subject` declaration.
- `state` names the field whose value a Records row shows. `closed_states` lists the values that close a row,
  and `awaiting_states` lists the values that wait on someone else, such as a leave request pending approval.
  A row in an awaiting state joins the waiting list whatever its date. All three are user data, and no value may
  sit in both lists.
- Planning collections whose schema has `window_start` and `window_end` get `{starts: window_start, ends:
  window_end}` unless their manifest declares otherwise. A manifest may add `due`.
- Every Planning row is indexed, dated or not, so undated awaited items still reach the waiting list.

### What decides "waiting" and "open"
- Code reads the registry. The open-class status values and the values with `awaits: true` go into the queries
  as `IN` lists. A status class is fixed once saved, and `awaits` is a separate boolean attribute.
- **Pack growth.** Shipping `status.waiting` could collide with a vault that already defines it, so the overlay
  parser changes. A vault entry whose key a later pack ships no longer refuses the whole overlay:
  - the shipped entry wins;
  - the duplicate is reported as a finding;
  - stored items keep their bare value.

### The lists
"Today" is the owner's local date in `time_zone`. Without a zone it is the UTC date, and the block says so. Date
fields compare as dates. Datetime fields compare as UTC instants against the local day's bounds.

| List | Rows |
|---|---|
| Today | open items whose window covers today, open items due today, items and rows starting today |
| Waiting | open items whose status has `awaits`, and rows whose state is in `awaiting_states`, whatever their dates |
| Overdue | open items whose `due` date has passed |
| Next 7 days | items and rows starting or due in the next seven days |
| Ended but still open | a count with up to three titles: open items whose window has ended; they are not overdue |

An open-ended window is dated by its start only. Records rows never count as overdue. Closed rows are left out of
the lists, and the block counts them.

### Budget, place and gate
- The lists are read in a store read slot before the packet body is built. Their size is reserved before the
  body, as the later-turns and ledger reserves are, so a full map cannot starve them.
- The reserve is capped at a quarter of `limit_chars`, so 12 rows is the most it holds.
  - Each list's count is always exact.
  - Rows are cut in this order: today, waiting, overdue, next seven days. The block says how many rows were cut
    and in which collections.
  - When room is short, every list of names collapses to a count.
- The block follows `positions` and precedes every other block. Placed mid-packet, `positions` was passed over;
  placed first, it was read. `user_summary` gains one line of counts.
- The owner always receives the block. When the owner's connector has a ceiling, or the boundary read fails, the
  block says `available: false` with the reason. Callers who are not the owner receive no block, and the final
  egress filter applies.
- The block rides every recall that is not withheld. It is state, not a notice: a once-per-session delivery
  would lose it when a client compacts its context.

### Missing Planning fields
Some writes set one of Planning's own optional fields on a plan whose schema lacks it. The writer adds that field,
with its fixed Planning definition, through the existing manifest revision helper. It does this in the same
transaction, and the reply says so.
- **Authority.** The addition rides the authority of the write it serves. At every capture level the write is
  allowed or refused as before. The fields form a closed, purely additive set.
- **Other fields.** Any other undeclared field is still refused.

### Time zone
`memory_settings` gains `time_zone`. Valid values are the zone names in the pinned tzdata. The value is stored
with the owner's preferences, which every owner client shares.

### Lifecycle
Booked events go to Records and intended actions to Planning, so each has one place. The guidance closes the loop:
the agent updates an item when the person reports doing, dropping or moving it. When the agenda shows overdue or
ended items, the agent asks once whether they happened. The agenda gives the agent the prompt, and the person
gives the fact; nothing infers completion from time.

## Risks / Trade-offs

- **The store migration is one-way.** Older releases refuse a newer store schema, so a rollback needs a store
  restore. Installs take a verified backup first.
- **Every recall carries the block, up to a quarter of its room.** Engineering turns are measured before and
  after. If they lose leads, the cap drops, or rows ride only on turns that resolve no anchor; the counts stay.
- **Capture may not use windows.** The block is then honest but empty. Guidance, tool descriptions and the
  automatic field addition make windowed capture the easy path. A real-model capture-then-ask check proves it
  before merge.
