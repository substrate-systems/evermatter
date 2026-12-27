# Tasks

## 1. One rule for dot-named folders

- [x] 1.1 Reproduce the fault in file mode and in store mode with a foreign dot-named folder beside a part folder: search, the skill walk, the id backfill plan, a file event, and rows that an earlier release indexed.
- [x] 1.2 Add the rule to `vault.py` and use it in the search walks, the vault walk, the page and identity census, the scope checks for events and writes, the importer, and the relayout plan. Verify that the walk tests record a hidden folder as left out.
- [x] 1.3 Refuse a row of a hidden folder at search and recall, and drop it in the watcher's periodic pass without an operation, or in file mode at a reconcile where no such pass runs. Verify words, page list, units, identities, graph and vectors, in both modes, and that the watcher stops asking.
- [x] 1.4 Apply the rule in the read engine's walk of loose files, and in the gate that its search, recall, name and catalogue lanes ask. Verify with its own tests that a part page still counts, and that a tool's copy and an old row of one do not.
- [x] 1.5 Say in the reply to a save or a move that succeeds in a hidden folder that search leaves the page out. Verify the save in both modes and the move in file mode, and that a page in an ordinary folder does not carry the sentence.
- [x] 1.6 Stop the file-mode watcher from sending a media file in a hidden folder to media processing, and name the exception in the requirement on media events. Verify in file mode that an event for a recording in one queues no media work.
- [x] 1.7 Add the user note.
- [x] 1.8 Verify that audit fixes, reconciliation and media and artifact backfills leave hidden files intact in both modes, and that eviction leaves a hidden original on the disk.
- [x] 1.9 Verify that file-mode moves can recover hidden pages, and that search and the catalogue work with a dot-named managed folder.
- [x] 1.10 Verify that work on a named file goes on in a hidden folder: a restore of an original from its own copy, its copy in the media store, the clean-up of a video's frames, and the processing of a saved medium.
- [x] 1.11 Admit the frame folder of a dot-named video like a part folder, in Python and in the read engine.
- [x] 1.12 Verify in both modes that the path of a hidden page opens it, that its id and title do not, and that a link by title counts as unresolved.
- [x] 1.13 Name in the reply to a save the way out that works in the vault's own mode, and prove each way.
- [x] 1.14 Verify in both modes that a link by path to a hidden page brings no warning at a save and no audit finding, that a link by path to a missing file and a link by title still do, and that a reader who may not see the page gets the answer for a missing one.
- [x] 1.15 Give media work its own admission question, which a hidden folder passes and every other refusal still fails. Verify by the worker's result that a saved recording gets its transcript, that a video processed again gets new pictures and no vectors, that a preview is queued, and that an excluded file is still not read.

## 2. Release

- [ ] 2.1 After the release, confirm on an installed package that a disposable vault with a foreign dot-named folder loses the old rows while the service runs with its watcher on and nobody runs an operation, and that the words of a part page still lead to its Source.
- [ ] 2.2 Synchronize the delta into `live-index-freshness` and archive this change.

## Later work, not part of this change

- The check of whether eviction can free enough room (`_room_covers` in `media_store.py`) counts the originals in hidden folders as evictable, although eviction leaves them alone. It should leave them out of the sum.
