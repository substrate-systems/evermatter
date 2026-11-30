## Context

`UploadRoom._require_physical` is the one place that compares free space with `upload_floor_bytes`. Every
metered site (direct preserve, Source capture, container members, upload sessions, store-page reservation)
reaches it with the size of the original it allocates for. It needs no new call site.

## Decisions

- **The size is the original's size, as each site already passes it.** A chunked write passes its declared
  total; a single write passes its length; a store commit passes the sum of the originals it writes. A
  stream of unknown length passes its running total, so it meets the upload floor once it passes the
  small-save size. A batch of several small originals meets the hard floor for each, not for the sum. The
  hard floor still bounds the disk, and that cost is accepted over a second accounting scope.
- **The small floor never exceeds the configured floor.** The rule applies `min(upload floor, small-save
  floor)`. An owner who set a floor below 1 GiB keeps it for small saves, and a floor of zero stays zero.
- **A move's page bytes are not media.** The commit reservation and the derivation drain sum only the
  bodies of originals that a commit puts. A move keeps its WAL and page-growth reservation, so the hard
  floor still refuses it when the disk is nearly full. Projection of a moved original writes a file of
  its full size, so it keeps meeting the floor for that file; the existing requirement for later
  projection stands.
- **Policy keys, not constants in branch code.** `small_save_bytes` and `small_save_floor_bytes` sit in the
  same per-vault policy as `upload_floor_bytes`, with the defaults named once in `media_capacity`. A
  value that is not a nonnegative integer is refused as `upload_floor_bytes` is.
- **Publish-time copy.** `metered_chunks` measured each chunk alone, which the new rule would read as a
  small save for every chunk of a large artifact. The caller passes the artifact's size.

## Risks

- Many small saves can spend the room down to the hard floor. That is the intended trade: the upload floor
  stays for media, and eviction still runs against its own target.
