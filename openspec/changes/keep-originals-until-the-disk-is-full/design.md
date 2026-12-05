## Context

`UploadRoom._require_physical` is the one place that compares free space with a floor. Every metered site
reaches it through `media_capacity.upload_room`, so a floor change needs no new call site. The media total
that offload checks comes from the binding projection, which gives each page that names a stored original one row.
A ticket is a one-shot or resumable record that `claim_upload` deletes before the body is read.

## Decisions

- **Hydration is the only caller of the upload floor.** Hydration marks its allocation with
  `original_pool.prepare`. Every other allocation meets `min(upload floor, hard floor)`. The search and graph rows
  that an original causes follow the floor of that original. A vault without `upload_floor_bytes` applies no floor.
- **The hard floor is sized from the volume.** `1 %` of the volume gives 10 GiB on a 1 TB disk and 1 GiB on a 100 GB
  disk, so the floor scales with what the disk can lose. The lower bound `max_temporary_bytes` keeps room for the
  one temporary file that offload writes. The upper bound keeps a large disk from refusing saves at 100 GB free.
  The owner key stays `small_save_floor_bytes` so that an existing override keeps working.
- **A refusal never evicts.** It asks the eviction worker for a pass through a take-once request and answers at
  once. Eviction inside a request would hold the request for the length of a file copy to the store. The message
  says that waiting helps only when an evictable local original exists.
- **Refusal facts are read outside the allocation lock.** `SpaceRefusal` is raised with the room's own figures.
  `upload_room` completes it after the lock is released, because the state-directory walk would otherwise hold the
  allocation lock that every upload needs.
- **A page without a stored copy reference counts 0.** The projection records whether a page names a stored
  original, and the total counts only those rows. Eviction's strict check of pages with incomplete identity stays, and
  `evermatter doctor` lists the blocking pages by path. A change to which pages count changes the projection key,
  so existing projections rebuild once.
- **A ticket is admitted before it is issued and before it is claimed.** One check runs in both places: the size limit,
  the disk floor and the hold quota. A refusal there leaves no ticket and spends none. The check reads the floor
  without reserving room, so a send can still be refused after it; that case is the next decision.
- **A send that keeps nothing puts a one-shot ticket back.** `_hold_ticket_upload` returns a refusal only when
  nothing was kept (the hold cleans up on any exception), so a returned non-201 restores the ticket, up to five
  sends. A raised exception, a 201 and a refusal that says the login is gone leave it spent. The `kept` state of a
  save counts as bytes kept.
- **A resumable ticket comes back only before a session record exists.** A typed refusal that `create` raises
  before it writes the record restores the ticket. A cancel or an `OSError` leaves it spent, because a record or a
  partial file may exist.
- **The disk report is one function.** `disk_report.report` reads the volume, the recorded originals, the state
  directory and the cached copies once. `other` is the used bytes less the rest. A figure that cannot be read is
  null, so a partial reading is never shown as the whole.
- **The warning reuses the notice seam.** `with_disk_warning` runs where `with_service_notice` runs, adds one
  line only for the owner of a local personal service, and leaves `recall_context` summary keys unchanged.
  The line leads with the outcome and an unknown reading stays silent.

## Risks

- A policy that set a low `upload_floor_bytes` as a media limit now applies it to hydration alone. Originals meet the
  hard floor, so a disk can fill with originals until eviction runs. Eviction still targets its own threshold.
- A restored ticket can be sent five times. Each send still needs the issuing login, and the ticket expires as before.
