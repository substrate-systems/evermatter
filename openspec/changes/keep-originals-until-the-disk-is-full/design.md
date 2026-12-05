## Context

`UploadRoom._require_physical` is the one place that compares free space with a floor. Every metered site
reaches it through `media_capacity.upload_room`, so a floor change needs no new call site. The media total
that offload checks comes from the binding projection, which gives each page that names a stored original one row.
A ticket is a one-shot or resumable record that `claim_upload` deletes before the body is read.

## Decisions

- **Only a large hydration meets the upload floor.** Hydration marks its allocation with `original_pool.prepare`.
  One at most `small_save_bytes` (default 1 MiB) meets the hard floor, as it did before this change, so a small
  evicted original still opens between the floors. Every other allocation meets `min(upload floor, hard floor)`.
  The search and graph rows that an original causes follow the floor of that original. A vault without
  `upload_floor_bytes` applies no floor.
- **The hard floor is sized from the volume.** `1 %` of the volume gives 10 GiB on a 1 TB disk and 1 GiB on a 100 GB
  disk, so the floor scales with what the disk can lose. The lower bound `max_temporary_bytes` keeps room for the
  one temporary file that offload writes. The upper bound keeps a large disk from refusing saves at 100 GB free.
  The owner key stays `small_save_floor_bytes` so that an existing override keeps working.
- **A pre-body check evicts before it refuses.** `require_room` runs at ticket issue and before a ticket send's
  body. On a refusal it evicts idle cached copies for the shortfall, least valuable first, for about two seconds
  with no lock held, then checks the room once more and refuses only if it is still short. Eviction takes
  milliseconds per copy because `_evict_one` unlinks a copy that the store already holds and copies nothing. It runs
  outside the allocation lock, because `_evict_one` takes the mutation boundary and an allocation under the lock
  must never wait for that. A refusal in the middle of a stream cannot retry and only wakes the worker. The eviction
  runs on one thread at a time, so concurrent refusals do not each unlink the same copies.
- **Waiting can help only when the evictable copies cover the shortfall.** The shortfall is the bytes needed plus
  the reserved bytes plus the floor, less the free bytes. `Retry-After` and "retry shortly" need
  `evictable >= shortfall`; a smaller evictable total says how many bytes eviction can free at most.
- **A refusal reads recorded figures only.** `SpaceRefusal` carries the room's own figures and completes after the
  lock is released, from the last inventory of the originals and one sum over the cached-copy rows. It walks no
  directory and reads no file, so a refusal costs one ledger read at any vault size. The state directory's size is
  not in it. A hold reads the refusal after it releases the store lock and the allocation lock, and its
  `HeldUploadError` keeps the typed refusal's code, figures and `Retry-After`.
- **A page that never named a stored copy counts 0.** The projection records whether a page names a stored
  original, and the total counts only those rows. A page that had a binding and lost it keeps the total unknown, so
  an edit that drops a stored reference cannot hide that original's bytes. Eviction's strict check of pages with
  incomplete identity stays, and `evermatter doctor` lists the blocking pages by path. A change to which pages
  count changes the projection key, so existing projections rebuild once.
- **A ticket is admitted before it is issued and before it is claimed.** One check runs in both places: the size limit,
  the disk floor and the hold quota. A refusal there leaves no ticket and spends none. The check reads the floor
  without reserving room, so a send can still be refused after it; that case is the next decision.
- **A batch is admitted on its totals.** The disk floor holds the allocation of every file together. The media
  allowance holds the bytes of the files that offload would store, and a note or dataset that the volume keeps is not
  charged. The hold quota holds the files together only when the sends end as held files: a ticket that saves on
  arrival releases its hold with the save, so its send meets the quota alone. The refusal for a held batch names the
  files held at once and the cap on all held bytes, so the agent can split the batch.
- **A ticket call does not take the collection store's thread.** `invocation_issues_ticket` runs the call on the
  caller's thread, because a ticket's row lives in session-private state and no page is committed. A busy store
  therefore never refuses an issue. The ticket reads the disk, the allowance record and the hold quota, and none of
  them is written by the store thread.
- **A send that keeps nothing puts a one-shot ticket back.** `_hold_ticket_upload` returns a refusal only when
  nothing was kept (the hold cleans up on any exception), so a returned non-201 restores the ticket, up to five
  sends. A raised exception, a 201 and a refusal that says the login is gone leave it spent. The `kept` state of a
  save counts as bytes kept.
- **A resumable ticket comes back only before a session record exists.** A typed refusal that `create` raises
  before it writes the record restores the ticket. A cancel or an `OSError` leaves it spent, because a record or a
  partial file may exist.
- **The disk report is one function.** `disk_report.report` reads the volume, the recorded originals, the state
  directory and the cached copies once, and each directory walk stops after one second, so `media.status` answers in
  bounded time. A walk that stops leaves its figure null. The cached copies are a part of the originals, so they
  are reported as `cached_originals_bytes` beside the categories and never added to them. `other` is the used bytes
  less the originals and, when the state directory is on the vault's volume (`st_dev` equal), the state and backups.
  It carries `other_as_of`, the time of the inventory that it rests on, and it is null when an input is unknown
  or the inputs sum to more than the used bytes. A figure that cannot be read is null, so a partial reading is
  never shown as the whole.
- **The warning reuses the notice seam.** `with_disk_warning` runs where `with_service_notice` runs, adds one
  line only for the owner of a local personal service, and leaves `recall_context` summary keys unchanged.
  The line leads with the outcome and an unknown reading stays silent. A vault with no upload floor is measured
  against the volume-sized hard floor, because its disk fills all the same. A vault below its upload floor that has
  evicted originals adds that they cannot come back until space frees, since a large hydration needs that floor.

## Risks

- A policy that set a low `upload_floor_bytes` as a media limit now applies it to large hydration alone. Originals
  meet the hard floor, so a disk can fill with originals until eviction runs. Eviction still targets its own threshold,
  and a refusal for room evicts idle copies first.
- Request-time eviction adds up to two seconds to a refusal that eviction may still not resolve. It runs only when a
  refusal is otherwise certain, and one thread at a time.
- A restored ticket can be sent five times. Each send still needs the issuing login, and the ticket expires as before.
