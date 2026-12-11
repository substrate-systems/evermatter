# Proposal

## Why

A person asks their agent "What's on my hands today?" in a client that has no memory of its own. Recall returns
the most recently active work and no dated commitments. Three gaps cause this:

- Recall has no time anchor. Nothing in it selects by date.
- Commitments are saved as plan actions whose dates sit in note text. Planning's own window fields stay empty,
  and nothing marks an item as waiting on someone else.
- The due projection carries vault upkeep, not the person's commitments. Its entries are dismissable review
  items, and it never serves a future date.

The person must get their agenda from Evermatter alone. Host memory may add to it but must never be required.

## What Changes

- **Date declaration.** A collection manifest may declare which of its fields mark a date that binds the
  person: `dated: {starts, ends?, due?, state?, closed_states?, awaiting_states?, label?}`.
  - Planning collections that have `window_start` and `window_end` get that declaration by default.
  - Records collections join only when they declare it.
- **Date index.** The collection store keeps `item_dates` in each row's write transaction, as it keeps row
  references. It holds the dates and the raw status or state value.
- **Waiting status.** Planning status values gain an `awaits` attribute. The shipped pack gains `status.waiting`
  (class `open`, `awaits: true`).
  - A vault that already defines a shipped key keeps working: the shipped entry wins and the duplicate is
    reported.
- **Agenda block.** Every recall that is not withheld carries an `agenda` block with five parts:
  - today;
  - waiting, whatever the date;
  - overdue;
  - the next seven days;
  - a count of ended windows still open.

  Each row has its state and an id. The block takes reserved room, capped at a quarter of the reply, and states
  the time zone and every collection it could not check.
- **Time zone.** `memory_settings` gains `time_zone`, an IANA zone name.
- **Missing Planning fields.** A Planning write that sets one of Planning's own optional fields, on a plan whose
  schema lacks it, adds the field to that schema under the same write's authority.
- **Capture guidance.** Guidance and two tool descriptions give agents these rules:
  - A booked event, such as a leave block or an appointment, is a Records row in a dated collection.
  - An intended action is a plan item with a window or `due`.
  - Awaited items are marked `waiting`, and a follow-on item is added where a step leaves something open.
  - The item's lifecycle is completed: when the person reports doing, dropping or moving something, the agent
    updates its item in the same turn.
  - When the agenda shows overdue or ended items, the agent asks once whether they happened.

The change adds no tool and no tool input. It adds one store table through a store migration.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `structured-collections`: the `dated` declaration and the `item_dates` index.
- `planning`: the `awaits` attribute, `status.waiting`, pack growth over a vault duplicate, the Planning date
  default and the automatic addition of Planning's own optional fields.
- `context-activation`: the `agenda` block.
- `command-surface`: the `time_zone` setting.

## Impact

The change affects the collection store schema and writer, the manifest validator, the Planning values registry,
the recall packet and its compact projection, the settings catalogue, the skill scaffold and two tool
descriptions.

Older releases refuse the migrated store. Rolling back therefore needs a store restore, so installs take a
verified store backup first.
