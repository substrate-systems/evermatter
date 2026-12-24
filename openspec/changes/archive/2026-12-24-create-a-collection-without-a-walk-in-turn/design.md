# Design

## Context

A create checks its paths against every file declaration (`_collection.md`) at four or more points: before the commit, before the publication and before the marker. Each check found the declarations by a walk.

## Decisions

1. **The sending thread walks.** `record_memory` and `plan_memory` declare the walk as `Command.look_up_first`. It runs before the save is timed, queued or sent, and the store thread finds the result in the request (`request_side.sent`). A queued save runs it again in the worker that applies it, so a listing is never older than the request that uses it.
2. **The listing holds names, not contents.** Each check reads again every manifest that the listing names, so a changed or unreadable manifest is seen at the turn.
3. **Saves name what they place.** Other saves commit between the walk and the turn. Each save of this process names its new files to the listings of running requests, as it already does for the file census. The projector names a page's file as it places it. The listing is registered before the walk starts, so no save falls between them. If a note fails, the listing is withdrawn and the create walks. The listing ends with its request.
4. **The commit generation shows the saves of other processes.** A command line, the terminal interface or a second server saves under the same vault boundary, and cannot name its files here. Each `mutation_guard` advances one counter file under the boundary, in every process. The listing keeps that number, and this process's own count of advances, from before the walk. Where the file moved further than this process moved it, or cannot be read, the check walks. A check holds the boundary, so the answer stands for it.
5. **The create's own paths are looked at on the disk.** Another program names nothing. So where these paths hold a declaration that the listing lacks, another spelling, or a folder that the walk did not see, the check walks, and the walk decides. A file collection elsewhere may own such a folder. The folders that the view of a stored collection makes are known from the marker, so they cause no walk. A folder that a page save makes there does. It is rare, and it costs a walk and no wrong answer.
6. **A create is in flight while it walks.** It is listed before the walk, with the title and the path of its collection. A save into that collection answers busy with its input kept. It does not queue, because the create is not queued yet and the row would run first and fail. Behind a create that the queue applies, a row queues as before. The walk stays outside the answer budget, because it would spend the whole budget in a large vault.
7. **No listing means a walk.** The first enrolment, a migration, a resume, the store thread's own finish of a pending create, a start and a direct call hand nothing over, so they walk as before. A pack install (`domain_packs/install.py`) creates its collections inside one command that declares no look-up, so it walks in its turn too.
8. **A hold proves the chain once.** `chain.proved_once` opens with nothing proved. The first check of the hold starts at genesis, and later ones start at the head that the hold proved. A head from the vault or from an earlier hold is never a start.

## What remains open

- A declaration that a program other than Evermatter writes into another folder after the walk, and whose source is a folder on the new collection's paths that the walk already saw or that does not exist yet, is not seen until a later walk.
- A declaration that another program writes at the new manifest path after the commit does not stop the marker, as before this change: the committed create already owns that path.
- The walk has no time limit, and until it ends the sender has no receipt.
- Many creates at once each walk.
- A create that the store refuses anyway walks first.
- Not every hold of the boundary advances the commit generation. `projection_guard` does not: it writes derived rows, projection files and job rows. The steps of the offline owner that hold only `consistency_guard` do not: the export to files, the change to and from store mode, a relayout, and the settings that `store_mode_write` saves. They refuse to run while a service holds the writer lease. A create of a store collection does not either, but it changes the marker, which each check reads. The media, receipt and episode steps that hold only `consistency_guard` place no declaration.
- A process that ends between its write and its advance, or that cannot write the counter, leaves it behind. The next create walks, but a create that walked just before does not see that file.
- A save hears "busy" for a title that another caller's create is about to give, where another title is unknown. With a queue this is not new. Without one it is, and it needs the exact title or path.
- A row can queue behind a create that the queue applies. A create that is not queued answers its rows with "busy", because a queued row would run before it.

## Rejected ways

- **Refuse when an unknown folder appears on the paths.** It keeps the store thread free, but it refuses creates that were valid, it names a folder to other callers, and it can fail a queued create. Such a folder is rare, so a walk is the better price.
- **Follow the folders that saves make.** The file watcher and readers name files too, so a folder of another program would count as made by a save.
- **Hand the walk back from the store thread** (`request_side.off_store_thread`). A queued save has no request thread that could take it.
- **Use the published file census.** It can be older than the request, and it is kept between requests.
- **Rely on the commit generation alone.** Every save of this process moves it, so in a busy service nearly every create would walk again in its turn.
- **Walk under a store snapshot, as the review lists are read.** A long walk would keep the store's log from shrinking, and it reads no page.
- **Pass the listing through every function as a parameter.** The checks lie under the writer and the publication, which other callers share.
- **Keep a proved head between holds.** Another process can write between them.
