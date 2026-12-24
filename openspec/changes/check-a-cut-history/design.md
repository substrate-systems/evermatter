## Context

The record store keeps the history of each collection as a chain. Each event has a number over its own text and the number of the event before it. Each version of a row and each collection description has a number too, and later events name those numbers. The store checks the chain when it opens, when it reads a history and before it hands out a copy.

A later release takes words out of old events, versions and descriptions when a person asks for it. This change makes the check ready for that and ships first.

## Goals / Non-Goals

**Goals:**

- A history from which words were removed on request can be read, checked, copied, exported and written to.
- Any change of the history that no removal names is refused as before, and so is a removal event that frees more than the words it cut.
- An older release does not open a store that it cannot check.

**Non-Goals:**

- Writing a removal event. Only the tests make one here.
- Proving that a cut event is as it was first saved. Its first number needs the words that are gone.

## Decisions

### D1. A removal is its own event in the chain

For each older event that held the words, the removal event records two numbers: the old one, and one of what the event holds after the cut.
The check accepts a named event only if the old number is the named one and the new one fits what is stored. Everything else is proven as before.
A second removal from the same old event records another new number, and only the newest is compared. A long list is split over several receipts, and a list that is not complete does not count.

In an imported collection the removal event always names the import as well, because the number of the import covers none of the rows that it wrote.

The alternative, new numbers for the whole chain, would change every number that a receipt, a link or a copy of the store still holds, and nothing would show that words were removed.

### D2. A named event must be a complete event of its kind

The new number is made for the form that the event has now, so a form that reads less would free what the event wrote.
A check with a removal therefore holds each named event to a list of what an event of its kind writes, none missing and none more, and refuses a kind that is not on the list. From the side of the rows it proves that each row, version, effect, source, description and retraction has its event.
An event of a control kind may still be named, because its reason is the person's own text.

### D3. What cannot be proven is said

The first number of an event needs its words, so after a removal nobody can make it again. Somebody who can write the store file could:

- put another complete event in the place of a named one;
- before the removal is numbered, change what only the first number covered: one source among several, one time fact among several, or a time stamp.

The numbers of the chain are not signed, so that person could as well make the whole chain anew. A second number for the structure of each event would be a new event format and close only these two ways.

The inspection of a collection therefore says for how many changes and descriptions its history no longer proves that they are as first saved. The history of a single row does not repeat that sentence.

### D4. Stored numbers stay

A cut version keeps its stored number, and only the removal event carries the number of the cut values.
The next update names the stored number of the version before it (`collection_store/history.py`, `_effect_material`), and a retraction has it in its own number (`_retract_material` there). A new stored number would break both.
Collection descriptions follow the same rule: the events under one read only its stored number (`_event_material` there).

### D5. The new number covers a fixed list

The list has a format number and never covers whole table rows, so a later column or another stored form of a value does not break an old removal.

### D6. The check is a step of the store's version number

The store already refuses a program older than its number, so no new guard is needed. The step changes no table, no trigger and no row.
It needs no entry in `upgrade-barriers-v1.json`: it lives inside the store file, a restore of the backup from before the upgrade undoes it, and no person has to do anything first.

## Risks / Trade-offs

- [An older release refuses the store after the upgrade, also when nothing was removed] → The deployment document and the release text say it, with the two ways out below.
- [A removal event could be made up to hide a change] → D2 refuses every form that frees something. What stays possible is named in D3 and said in the inspection.
- [The check of a history with a removal reads more] → A history without a removal event is checked as before.

## Migration Plan

1. Ship this step. No stored data changes its meaning.
2. At least one release later, ship the command that removes words.
3. Way back: every older program refuses the migrated store. The ways out are a newer release or the backup from before the upgrade, which lacks later writes.
