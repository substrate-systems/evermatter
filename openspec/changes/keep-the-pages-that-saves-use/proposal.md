# Keep the pages that saves use

## Why

Evermatter's own operations read and write a few pages of the vault: its lists (`index.md`, `log.md` and the listings of `Sources`, `Notes` and `Entities`), the settings in `_Schema/`, the shipped instructions in `.exomem/schema/`, and the `_collection.md` page of each collection. The pages are ordinary files that a person also reaches with an editor or a file manager. A save and a start should go on when one of them is missing.

## What Changes

- **The pages that saves use stay in place.** A delete or a move of one is refused with the code `NEEDED_PAGE` and a sentence that says what to do instead. The refusal comes before the checks that a flag can answer, in a preview too, and no flag overrides it. A folder that holds such a page is refused likewise. A page counts by the rule that already owns it, not by a new list of names.
- **Edits stay free.** The text of each of these pages can change as before.
- **A collection still goes as a whole.** On file storage, a delete of the collection's folder takes its `_collection.md` along, and one recovery brings both back.
- **A missing list is built again, and the save goes on.** The save writes the page in its own batch. It starts from the newest copy in the trash, else from the page of a new vault, and the reply says which.
- **A missing list of projects comes back the same way.** Without a copy in the trash, the save starts a new list and the reply says so.
- **A start puts missing shipped files back**, only in a folder that this machine's state record proves to be a vault, and writes a line to the log.
- **`evermatter init --force` keeps the owner's files in `_Schema/`** and adds the ones that are missing.
- **An unexpected error before a save's commit keeps the text.** The reply is `SAVE_FAILED`, it says that nothing was saved, and the kept save can be redeemed. One plain sentence for the person says where the text is, and the next step for the agent reads it again.
- A refusal for a collection that is not found names the trash as the way back.

## What a refusal costs

A person who wants to remove or rename one of these pages through an app gets one refused call and does it by hand. This mostly meets a person who drops a file from `_Schema/` to return to the shipped settings; the refusal names the edit that does the same: one line, `schema_version: 1`. Nothing that was stored is at risk from the refusal.

A new list of projects names each new project's folder after its key. Notes that are saved before the owner puts the old list back can land in a folder with another name than before.

## Not in this change

- **The `Notes` and `Entities` listings are not built again by a save.** No save needs them. A delete or move of the page itself is refused; a delete of the whole folder takes the listing along, and a recovery brings it back.
- **A missing `_collection.md` is not built again.** It holds the owner's own fields, which nothing else records.
- **The single store keeps its present answer to a page that is removed by hand**: the store holds the page, so saves go on.

## Impact

- `needed_pages.py` is new. The delete and move writers call it, and a later removal path can call it too.
- The writers that read a list (`add.py`, `note.py`, `edit.py`, `link.py`, `preserve.py`, `create_file.py`, `records.py`, `episode_memory.py`, the log writer in `vault.py`) read it through one helper.
- `project_keys.py`, `init.py`, `server_runtime.py`, `write_intake_kept.py` and `writer_lease.py`.
