# Proposal

## Why

A person asks their agent "What do I have on today?" in a client that has no memory of its own. Recall returns
the most recently active work and no dated commitments. Three gaps cause this:

- Recall has no time anchor. Nothing in it selects by date.
- Commitments are saved as plan actions whose dates sit in note text. Planning's own window fields stay empty,
  and nothing marks an item as waiting on someone else.
- The due projection carries vault upkeep, not the person's commitments. Its entries are dismissable review
  items, and it never serves a future date.

The person must get their agenda from Evermatter alone. Host memory may add to it but must never be required.

## What Changes

- **Date declaration.** A collection manifest may declare which of its fields mark a date that binds the
  person: `dated: {starts?, ends?, due?, state?, closed_states?, label?}`, with at least `starts` or `due`.
  - Planning collections that have `window_start` get that declaration by default.
  - Records collections join only when they declare it.
- **Date index.** The collection store keeps `item_dates` in each row's write transaction, as it keeps row
  references. It holds the family, each date with its kind, and the raw status or state value.
- **Waiting status.** Planning status values gain an `awaits` attribute. The shipped pack gains `status.waiting`
  (class `open`, `awaits: true`).
  - A vault that already defines a shipped key keeps working. An entry with the shipped class and parents takes
    the shipped entry, `awaits` included; one that differs keeps its own meaning. A warning reports each
    duplicate, and no warning makes the overlay unavailable.
- **Agenda block.** Every recall that is not withheld carries an `agenda` block with five parts, unless the vault
  keeps its collections in files:
  - today;
  - waiting, whatever the date;
  - overdue;
  - the next seven days;
  - a count of ended windows still open.

  Each row has its state and an id. The block takes reserved room, capped at a quarter of the reply, and states
  the time zone and every collection it could not check.
- **Time zone.** `memory_settings` gains `time_zone`, an IANA zone name. It lives in its own owner-scoped file,
  and `reset` removes it.
- **Hook sessions.** The retrieve hook renders the agenda's counts and rows, because hook sessions skip
  `recall_context`.
- **Missing window fields.** A Planning write that sets `window_start` or `window_end`, on a plan whose schema
  lacks either, adds both fields to that schema under the same write's authority.
- **Capture guidance.** Guidance and two tool descriptions give agents these rules:
  - A booked event that occupies a day or period goes in a Records collection that declares `dated`, when one
    fits. Otherwise it is a plan item with a window.
  - An intended action is a plan item with a window. A deadline goes in the plan's `due` field when it declares
    one, otherwise in `window_end` alone, and is overdue after it.
  - Anything awaited from someone else, such as an approval, is a plan item in `waiting`. A step that leaves
    something open gets a follow-on item.
  - The item's lifecycle is completed: when the person reports doing, dropping or moving something, the agent
    updates its item or row in the same turn.
  - When the agenda shows overdue or ended items, the agent asks once per conversation whether they happened.

The change adds no tool and no tool input. It adds one store table through a store migration.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `structured-collections`: the `dated` declaration and the `item_dates` index.
- `planning`: the `awaits` attribute, `status.waiting`, pack growth over a vault duplicate, and the automatic
  addition of the window fields. Three canonical requirements change and split to keep each under the length
  limit.
- `context-activation`: the `agenda` block, its limits agreement and its hook rendering.
- `command-surface`: the `time_zone` setting.

## Impact

The change affects the collection store schema and writer, the manifest validator, the Planning values registry,
the recall packet and its compact projection, the retrieve hook, the settings catalogue, the skill scaffold and two tool
descriptions.

Older releases refuse the migrated store. Rolling back therefore needs a store restore, so installs take a
verified store backup first.

The agenda reads the collection store only. A vault that keeps its collections in files, as a new local install
does, gets no agenda until its collections move to the store: a fresh client on such a vault still answers a
question about the day from what the turn reaches. A later change may tell those agents once, where it costs no
room per recall.
