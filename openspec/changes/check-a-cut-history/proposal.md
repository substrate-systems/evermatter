## Why

A person who asks an assistant to forget a statement expects the words to be gone, also from the record history. That history is a chain of numbers: each event and each collection description has a number made from its text. Once a word is taken out, the number no longer fits, and the store refuses to read or write the collection. So no words can leave the history before the check knows what a removal is.

A program that cannot check a removal must not open a store that holds one. The check therefore ships at least one release before anything can remove words.

## What Changes

- The record store's history can hold a new kind of event, a removal. It names each older event and each collection description that was cut, with the old number and the number of what is stored now.
- The history check accepts a named event or description only when both numbers fit and it still is one complete event of its kind. Everything else is checked as before.
- Earlier collection descriptions are compared with their stored number as well. Until now only the current one was.
- An inspection of a collection says for how many changes and descriptions the history no longer proves that they are as first saved.
- The record store moves to schema 26. The step changes no table, no trigger and no row. Its number makes an older release refuse the store.

Nothing writes a removal event yet. The command that removes words is the open change `forget-a-statement-everywhere`.

## Capabilities

### New Capabilities

- `statement-removal`: this change adds the part on the record history. The command and every other place follow in `forget-a-statement-everywhere`.

## Impact

- Code: the history check, one schema step and the collection inspection.
- There is no way back to an older release without a backup from before the upgrade, also when nothing was removed. The release text says so.
- No upgrade barrier and no step by a person is needed.
