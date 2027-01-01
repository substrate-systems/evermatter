# Keep the pages that saves use

## Why

Evermatter's own operations read and write a few pages of the vault: its lists (`index.md`, `log.md` and the listings of `Sources`, `Notes` and `Entities`), the list of projects in `_Schema/`, the shipped instructions in `.exomem/schema/`, and the `_collection.md` page of each collection. The pages are ordinary files that a person also reaches with an editor or a file manager. A save and a start should go on when one of them is missing.

## What Changes

- **The pages that saves use stay in place.** A delete or a move of one is refused with the code `NEEDED_PAGE` and a sentence that says what to do instead. The refusal comes before the checks that a flag can answer, in a preview too, and no flag overrides it. A folder that holds such a page is refused likewise. A page counts by the rule that already owns it.
- **Only files that a save or a start needs.** In `_Schema/` that is the list of projects; the layout record keeps its older refusal. In `.exomem/schema/` it is the shipped files. Every other file there can be deleted and moved as before: the owner's own contracts, history and notes, stray copies, and settings that have a shipped version to fall back on.
- **Edits stay free.** The text of each of these pages can change as before.
- **A collection still goes as a whole.** On file storage, a delete of the collection's folder takes its `_collection.md` along, and one recovery brings both back.
- **A missing list is built again, and the save goes on.** The save writes the page in its own batch. It starts from the newest copy in Evermatter's trash, else from the page of a new vault, and the reply says which. It also says what is not on the page, and that another app's or the computer's trash may still hold a page that was removed there.
- **A missing list of projects comes back the same way.** Without a copy in Evermatter's trash, the save starts a new list and the reply says so. Only a save that names a project reads the trash for it, and that save writes the list, so no later save reads the trash again. Where the folder is not known to be the whole vault no list is built: the save goes on, and the reply names the project that it did not add. A relocation to a new project is refused there, because only the list ties its folder to the project.
- **Nothing is built in a folder that lost its content.** An unmounted drive or an unfinished sync leaves a folder at the vault's path that is empty or holds only the shipped files and the settings. On file storage a save that finds a list missing builds it only when the folder holds the shipped `SKILL.md` that marks a vault and at least one of its lists (`index.md`, `log.md` or `Sources/index.md`). Otherwise nothing is built. A save of something new in a folder without any page, and a save that cannot do without the list, is refused with `VAULT_NOT_CONNECTED`; a sentence says that the folder looks empty or not connected and what to do, and the text is kept outside the vault. Settings files, the list of projects included, and a system's own files do not count as pages. In a folder that has pages, as while a sync runs, a save that can do without the list goes on as before, and the reply says that it has no entry there. An operation on a file that is there, such as a move, a delete or a recovery, goes on in the same way.
- **A start puts missing shipped files back**, only when this machine's state record names the folder and at least one of the same three lists is in it, and writes a line to the log. In the single store a start does not write them, because only the thread that serves the store may; the line names `evermatter init --force`, which does. A start that cannot put them back goes on to the check that it had before.
- **`evermatter init --force` keeps the owner's files in `_Schema/`** and adds the ones that are missing.
- **An unexpected error before a save's commit keeps the text.** The reply is `SAVE_FAILED`, it says that nothing was saved, and the kept save can be redeemed. One plain sentence for the person says where the text is, and the next step for the agent reads it again.
- A refusal for a collection that is not found names Evermatter's trash as the way back.

## What a refusal costs

A person who wants to remove or rename one of these pages through an app gets one refused call and does it by hand. Nothing that was stored is at risk from the refusal.

When the shipped `SKILL.md` and a list that `save_source` needs were both removed by hand, `save_source` is refused until a start has put the shipped files back, for which one other list has to be there. The refusal names the restart.

When all three lists were removed by hand, nothing proves that the vault is there. `save_source` is refused until one of them is put back; notes are saved without an entry.

A sync that has brought `SKILL.md` and one list, but not yet the others, looks like a vault that lost a page. A save then builds the missing list, and the sync meets two versions of it. A sync that keeps the newest file can then replace the real page, and its older entries are lost there; on `log.md` these include the records that an undo reads. The reply says that the list was built again; nothing on the disk tells the two cases apart.

A new list of projects names each new project's folder after its key. Notes that are saved before the owner puts the old list back can land in a folder with another name than before.

## Not in this change

- **The `Notes` and `Entities` listings are not built again by a save.** No save needs them. A delete or move of the page itself is refused; a delete of the whole folder takes the listing along, and a recovery brings it back.
- **A missing `_collection.md` is not built again.** It holds the owner's own fields, which nothing else records.
- **Operations that need a collection's whole history still refuse without `log.md`**: a revision or a new baseline of a collection, and a filing of structured files. A new log would not hold that history.
- **An operation whose log entry is its undo record** (a merge of tags or of folder spellings, a filing of structured files, a workflow contract) still refuses where the log is missing and cannot be built.
- **A change of the vocabulary in `_Schema/` still goes on in a folder without any page.** It builds no `log.md` there, the reply says that the change has no entry in it, and the next save is still refused. A workflow contract is still refused there, because it needs its entry.
- **The single store keeps its present answer to a page that is removed by hand**: the store holds the page, so saves go on. When its whole folder lost its content, it keeps its own refusal and the text.

## Impact

- `needed_pages.py` is new. The delete and move writers call it, and a later removal path can call it too.
- The writers that read a list (`add.py`, `note.py`, `edit.py`, `link.py`, `preserve.py`, `create_file.py`, `records.py`, `episode_memory.py`, the log writer in `vault.py`) read it through one helper.
- Audited operations go on with a fresh log when `log.md` is missing, and their replies say so: `workflow_contracts.py`, `path_variants.py`, `tag_variants.py` and `observe_memory.py`.
- `project_keys.py`, `cli_ops.py`, `init.py`, `server_runtime.py`, `write_intake_kept.py` and `writer_lease.py`.
