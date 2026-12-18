## Why

A busy save is queued and answered as accepted, and its replay judges it later. A save that the vault already condemns then fails after its caller has left. A mistyped page or collection title, a cited source that does not exist and an unknown kind all failed this way. The canonical spec requires it: only declared values and untyped links may read the vault before queueing, and any open save sends a guarded edit to the replay.

## What Changes

- Before a save queues, the intake also refuses a missing target page, an unknown collection title, an unresolved cited source, a kind or relation that the registry does not admit, and an observation of a profile page sent without its preview.
- Each refusal stands only while no earlier save can undo it. A queued save counts when it may supply the missing page, collection or source, or change what the refusal read. A queued note counts under its title and under every file name that its title or slug can give it.
- A Records edit whose value the declaration alone refuses is refused behind an unrelated open save. A refusal that depends on the row still goes to the replay.
- A client write that the intake cannot queue waits for the collection store for the intake wait, then answers busy. Before, it waited for the mutation timeout.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: the refusals that may read the vault before a save queues, when each stands, and the wait of a write that cannot queue.

## Impact

- Code: `commands.py`, `write_intake.py`, `page_names.py`, `save_answer.py`, `collection_refs.py`, `record_memory.py`, `plan_memory.py`, `observe_memory.py`, `collection_store/runtime.py`.
- The active changes `keep-every-write-attempt` and `land-every-valid-save` restate two of these requirements. This change updates their text, so that their archive keeps the new rule.
- A caller that does not retry a busy answer sees one sooner for a write that the intake cannot queue.
