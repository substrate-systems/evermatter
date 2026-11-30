## Context

`UploadRoom._require_physical` is the one place that compares free space with `upload_floor_bytes`. Every
metered site (direct preserve, Source capture, container members, upload sessions, store-page reservation,
hydration, held uploads, client downloads) reaches it with the size of the original it allocates for. It
needs no new call site.

## Decisions

- **One size rule: the largest single original in the allocation chooses the floor.** The bytes the
  allocation needs are still counted in full, as the sum over every original and every row it writes. Only
  the choice between the two floors uses the largest original. A store commit passes the largest body
  among the originals it puts and the pages it moves. A drain batch passes the largest body among its
  metered pages. A graph continuation holds no body, so it passes the stored size of the original it
  continues, and an original the store no longer holds keeps the upload floor. A file-mode copy or a
  chunked write is one original, so its own size is the largest. A batch of small originals therefore meets
  the hard floor, whatever their total.
- **A stream of unknown length counts its bytes so far.** A multipart spool and a staged upload pass their
  running total, so a large upload meets the hard floor for its first MiB and the upload floor from the
  write that passes the small-save size. The room it spent before that is the cost of not knowing the size.
- **The small floor never exceeds the configured floor.** The rule applies `min(upload floor, hard floor)`.
  An owner who set a floor below the hard floor keeps it for small originals, and a floor of zero stays zero.
- **The unset hard floor is at least `max_temporary_bytes`.** Offload writes one temporary file of up to
  that size, so a default below it would let small saves leave no room for offload to finish. It is
  `max(1 GiB, max_temporary_bytes)` when the policy sets hydration capacity, else 1 GiB. An explicit
  `small_save_floor_bytes` replaces the default whole.
- **A moved page is an original like any other.** Projection of a moved page rewrites the file at its full
  size, so a page above the small-save size keeps meeting the upload floor in the commit. The commit then
  refuses the move before it changes anything. Exempting the move would commit it, delete the old file,
  and leave the new write waiting on the same floor, with neither file on disk.
- **Policy keys, not constants in branch code.** `small_save_bytes` and `small_save_floor_bytes` sit in the
  same per-vault policy as `upload_floor_bytes`, with the defaults named once in `media_capacity`. Saves
  must not stop on a typo, so an invalid value falls back to its default and logs one warning per process
  through the same warning that hydration capacity uses. `upload_floor_bytes` is still refused when invalid.
- **Publish-time copy.** `metered_chunks` measured each chunk alone, which the new rule would read as a
  small original for every chunk of a large artifact. The caller passes the artifact's size.

## Risks

- Many small saves can spend the room down to the hard floor. That is the intended trade: the upload floor
  stays for media, and eviction still runs against its own target.
