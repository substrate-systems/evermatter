# Design

## The rule

An edit by an old id already applies when nothing that it writes moved since the version that the id names ("A stale row edit applies when nothing it writes moved"). A key names no version. The design gives it the oldest possible one: the version that added the row. The same check then decides.

This is the strictest reading of a key. Whenever the agent read the row, it read a version at or after the add. If a field has not moved since the add, every read of the row showed the same value there. The edit can then not overwrite a value that the agent did not see.

The check counts what the check of an old id counts: a later value, a past-dated value, a correction, a removed field and a changed text. A row that was retracted since the add is refused.

## Where a key proves nothing

- **A row that moved from files into the store.** The store never saw it added, so it does not know the first version. A row that an import job adds to a store collection is an add like any other.
- **A collection kept in files.** It keeps no versions.
- **A caller who sees only some fields.** The moved fields could be hidden from it, so it takes the query path, which refuses a key.
- **A retraction.** It removes the whole row, so it needs the version that the caller read.

## What was considered

- **Bind the current version of the row.** This lands every edit by key, but it can overwrite a value that the agent never read.
- **Remember what each caller read.** This proves more edits, but it needs a store of reads per session, and a session is not reliable across clients.
- **Only name the id in the refusal.** The refusal does so already. It still costs a second call, and it leaves an open save behind.

## Risks

- An agent may edit a row that it never read. The first value of the field is then replaced, as with an id that the agent took from a query of other columns. The history keeps the replaced value, and the reply names the version that the edit was applied to.
- Undo: revert the change. It stores nothing new.
