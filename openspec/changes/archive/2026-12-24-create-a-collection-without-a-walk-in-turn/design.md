# Design

## Context

A create checks its paths against every file declaration (`_collection.md`) at four or more points: before the commit, before the publication and before the marker. Each check found the declarations by a walk.

## Decisions

1. **The sending thread walks.** `record_memory` and `plan_memory` declare the walk as `Command.look_up_first`. It runs before the save is timed, queued or sent, and the store thread finds the result in the request (`request_side.sent`). A queued save runs it again in the worker that applies it, so a listing is never older than the request that uses it.
2. **The listing holds names, not contents.** Each check reads again every manifest that the listing names, so a changed or unreadable manifest is seen at the turn.
3. **Saves name what they place.** Other saves commit between the walk and the turn. Each names its new files to the listings of running requests, as it already does for the file census. The listing is registered before the walk starts, so no save falls between them. If a note fails, the listing is withdrawn and the create walks. The listing ends with its request.
4. **The create's own paths are looked at on the disk.** Each check refuses a declaration at the new manifest path or directly in its source folder. It also refuses when a folder on these paths exists now that the walk did not see and that no save made, because a file collection of another program may own it from elsewhere. Such a refusal comes before the commit and a new call walks again, or it leaves a committed create pending, and the store thread decides with a walk. Before the marker, the create also refuses a path alias along both.
5. **No listing means a walk.** The first enrolment, a migration, a resume, the store thread's own finish of a pending create, a start and a direct call hand nothing over, so they walk as before.
6. **A hold proves the chain once.** `chain.proved_once` opens with nothing proved. The first check of the hold starts at genesis, and later ones start at the head that the hold proved. A head from the vault or from an earlier hold is never a start.

What remains open: a declaration that another program writes into another folder after the walk, and whose source is a folder on the new collection's paths that the walk already saw or that does not exist yet, is not seen until a later walk.

## Rejected ways

- **Walk again when an unknown folder appears on the paths.** It would be exact, but it would run on the store thread under the boundary.
- **Hand the walk back from the store thread** (`request_side.off_store_thread`). A queued save has no request thread that could take it.
- **Use the published file census.** It can be older than the request, and it is kept between requests.
- **Walk again only if something changed.** No cheap sign covers the changes of other programs, and the second walk would hold the other saves again.
- **Walk under a store snapshot, as the review lists are read.** A long walk would keep the store's log from shrinking, and it reads no page.
- **Pass the listing through every function as a parameter.** The checks lie under the writer and the publication, which other callers share.
- **Keep a proved head between holds.** Another process can write between them.
