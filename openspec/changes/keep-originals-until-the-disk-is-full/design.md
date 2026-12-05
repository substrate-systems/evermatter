## Context

`UploadRoom._require_physical` is the one place that compares free space with a floor. Every metered site
reaches it through `media_capacity.upload_room`, so a floor change needs no new call site. The media total
that offload checks comes from the binding projection, which gives each page that names a stored original one row.
A ticket is a one-shot or resumable record that `claim_upload` deletes before the body is read.

## Decisions

- **Only a large hydration meets the upload floor.** Hydration marks its allocation with `original_pool.prepare`.
  One at most `small_save_bytes` (default 1 MiB) meets the hard floor, as it did before this change, so a small
  evicted original still opens between the floors. Every other allocation meets `min(upload floor, hard floor)`.
  The search and graph rows that an original causes follow the floor of that original. Where the owner set no
  `upload_floor_bytes`, a large hydration meets the hard floor too.
- **The hard floor applies to every vault that has an owner.** A personal install always meets it, with or without
  `upload_floor_bytes` or a media store, because its disk is the owner's own and a missing key must not let the disk
  fill. A served cell without `upload_floor_bytes` stays unmetered: its disk belongs to its platform, which sets the
  key where it wants a floor.
- **The hard floor is sized from the volume.** `1 %` of the volume gives 10 GiB on a 1 TB disk and 1 GiB on a 100 GB
  disk, so the floor scales with what the disk can lose. The result is the larger of the lower bound and the lesser
  of `1 %` and the upper bound. The lower bound is the larger of 1 GiB and `max_temporary_bytes`, which keeps room
  for the one temporary file that offload writes. The upper bound, 10 GiB, keeps a large disk from refusing saves
  at 100 GB free; a lower bound above it wins. The owner sets the floor with `small_save_floor_bytes`, which an
  existing override already used, and `0` switches it off.
- **Eviction removes only a copy that the store holds.** The bytes that eviction frees are the local copies of
  originals whose verified copy the media store holds. They are the only local copies of those originals, so
  eviction trades local room for a copy that hydration brings back. It removes nothing else: no note, no page, no
  original without a verified stored copy, and no state.
- **A pre-body check on a store that checks by HEAD evicts before it refuses.** `require_room` runs at ticket issue
  and before a ticket send's body. On a refusal it evicts idle cached copies for the shortfall, least valuable
  first, for about two seconds with no lock held, then checks the room once more and refuses only if it is still
  short. Such a store proves a copy with one HEAD request, so each copy takes milliseconds. Eviction runs outside the
  allocation lock, because `_evict_one` takes the mutation boundary and an allocation under the lock must never wait
  for that. It stops where the worker stops, once a retained store is drained, and on one thread at a time, so
  concurrent refusals do not each unlink the same copies. A refusal in the middle of a stream cannot retry and only
  wakes the worker.
- **A personal install never evicts inside a request.** A personal store proves a copy by a digest of the whole
  ciphertext, which takes seconds for one large copy. Two seconds of budget would free nothing, and the digest's
  thread would hold the eviction guard after the request ended. A refusal that waiting can help wakes the eviction
  worker; one that no eviction can cover wakes nothing. The request carries an absolute target, the free bytes at
  the refusal plus its shortfall, which is the bytes the allocation needs plus the reserved bytes plus the floor.
  Requests for one vault coalesce into one that keeps the largest target, with the expiry of the first ask: ten
  minutes. A caller that retries asks again with its own. The worker checks once, when it first takes a request or a
  larger one, that the evictable copies reach the target, by the check that a served cell's demand uses on each of
  its passes; a request that went stale thins nothing and is dropped. A pass evicts until the volume has the target
  free, or the request expires, and then drops it. A pass reads one page of copies and stops after about a second;
  the request stays, so the worker goes on without the agent retrying. A pass that advanced nothing waits five
  seconds before the next, which is how a store that did not answer is asked again. A served cell's woken pass
  honours the target the same way. This is what makes "waiting helps" true.
- **A request is served by a worker in the same process.** The registry of requests lives in the process that holds
  the media supervisor; the inline worker of a test setup evicts after a job and is not woken. A refusal raised
  elsewhere, such as in a media child or a command, or in a process whose media runtime is off, wakes no one, so it
  never says that eviction is under way: it says that no worker in this process can take the request and that the
  worker evicts on its own schedule, about every minute, down to its own target, and reports whether waiting helps
  as unknown, with no `Retry-After`.
- **Waiting can help only when eviction can run and its copies cover the shortfall.** The shortfall is the bytes
  needed plus the reserved bytes plus the floor, less the free bytes. The evictable bytes apply the worker's own
  gate: the vault has a media store, the owner's protection policy authorises eviction, the store is mounted and
  its identity reads, and the retained-store drain has not stopped it. A gate that fails counts 0 evictable bytes and
  the message names what the person can change in that vault: add a media store, authorise eviction, mount the
  store, free disk space, or lower the floor. A vault with no store is never told to turn on a store's eviction.
  `Retry-After` and "retry shortly" need `evictable >= shortfall`; a smaller total says how many bytes eviction can
  free at most. A store that an earlier read still holds is busy, not unmounted: the probe's pending read counts the
  copies as usual and says the store is busy, because the worker waits for it longer than a refusal can. A store
  that did not answer the probe in time is slow, not absent: the copies are counted, the message says that the store
  is slow to answer and that Evermatter will evict once it does, and whether waiting helps is unknown. "Reconnect"
  is said only of a store that is absent. A count that cannot be read, and a window that stopped short of the
  shortfall with more copies beyond it (including one with no evictable copy in it), report whether waiting helps as
  unknown, never as no, and wake the worker, whose own coverage check decides. They say that the others were not
  checked and never that none can be evicted.
- **A refusal reads recorded figures only, and bounded ones.** `SpaceRefusal` carries the room's own figures and
  completes after the lock is released, from the last inventory of the originals and a read of the cached-copy rows.
  That read is an index seek over `(evicted, size)` for a fixed window of 256 rows, the largest copies first, never
  a `SUM` or an `ORDER BY` over every row. A vault with more candidates than the window reports "at least" that many
  bytes. It walks no directory and reads no file, so a refusal costs one bounded ledger read at any vault size. The
  state directory's size is not in it. A hold reads the refusal after it releases the store lock and the allocation
  lock, and its `HeldUploadError` keeps the typed refusal's code, figures and `Retry-After`.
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
  directory, the configured local backup repository and the cached copies once, and each directory walk stops after
  one second, so `media.status` answers in bounded time. A walk that stops leaves its figure null. The cached copies
  are a part of the originals, so they are reported as `cached_originals_bytes` beside the categories and never added
  to them. `backups` is the repository that the backup configuration names, when it is a local path on the vault's
  volume (`st_dev` equal); a remote repository, one on another volume, no backup and an unreadable configuration give
  null with `backups_unknown_reason`, never 0, and the first three leave the other use whole. `other` is the used
  bytes less the originals and, when the state directory is on the vault's volume, the state and backups. It carries
  `other_as_of`, the time of the inventory that it rests on, and it is null when an input is unknown or the inputs
  sum to more than the used bytes. A figure that cannot be read is null, so a partial reading is never shown as the
  whole.
- **The warning reuses the notice seam.** `with_disk_warning` runs where `with_service_notice` runs, adds one
  line only for the owner of a local personal service, and leaves `recall_context` summary keys unchanged.
  The line leads with the outcome and an unknown reading stays silent. It runs on every recall, so it reads the
  volume with `statvfs`, the owner's policy, the recorded inventory, and the oldest open save by two index seeks over
  `intake(state, seq)`; it never counts the queue. A vault with no upload floor is measured against the hard floor,
  because its disk fills all the same. A vault below the floor that a large hydration meets, which is the upload
  floor or else the hard floor, adds that evicted originals cannot come back until space frees.

## Risks

- A policy that set a low `upload_floor_bytes` as a media limit now applies it to large hydration alone. Originals
  meet the hard floor, so a disk can fill with originals until eviction runs. Eviction still targets its own threshold,
  and a refusal for room evicts idle copies first.
- A served cell that set `upload_floor_bytes` now lets originals fill the disk down to the hard floor, where that
  floor used to refuse them first. An operator who relied on the upload floor for originals sets
  `small_save_floor_bytes` to the figure they want, in the same policy file.
- Request-time eviction on a HEAD-check store adds up to two seconds to a refusal that eviction may still not
  resolve. It runs only when a refusal is otherwise certain, and one thread at a time. A personal install adds none.
- The default that caused the incident stays for large hydrations on an existing install: `personal_eviction.enable`
  sets `upload_floor_bytes` to half of the free space that the owner asked for. A hydration above `small_save_bytes`
  still meets that floor. Saves and small hydrations no longer do.
- A personal install that had no floor now refuses saves below the volume-sized hard floor, where it used to fill
  the disk. The owner sets `small_save_floor_bytes` to change it, or `0` to switch it off, in the same policy file and with
  or without a media store: an entry that carries only that key is valid and names no store.
- The binding projection's key gains the page-names-a-reference fact, so an existing projection rebuilds once at the
  first start after this change. The rebuild reads every companion page once and keeps the earlier binding of each
  page that it read, so a page that lost its binding stays unknown across it. Until it ends, the media total
  answers that the projection needs a rebuild, and an upload or an offload that needs the total waits for it.
- A restored ticket can be sent five times. Each send still needs the issuing login, and the ticket expires as before.
