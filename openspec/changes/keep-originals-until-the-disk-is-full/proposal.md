## Why

An original that a person attaches is refused with `MEDIA_SPACE_BUSY` while the disk still has gigabytes
free. The personal policy sets `upload_floor_bytes` for media, and a vault on a shared disk can set it far above
what the disk needs. Today an original above 1 MiB meets that whole floor, so a file of a few megabytes is refused while free space is many times its size.
A refused ticket send also spends the ticket, so the agent has no way to retry. Nothing tells the owner that the
disk is close to refusing saves, and no command shows where the disk space goes.

The upload floor exists to stop media from filling the disk faster than eviction moves originals off. A person's
original does not need it. Only the hydration of an evicted original does, because hydration is the write that
media volume can cause.

## What Changes

- Every original, of any size, meets only a hard floor that stops the disk filling. The unset hard floor is 1 %
  of the volume, never below the larger of 1 GiB and `max_temporary_bytes` and never above 10 GiB.
  `small_save_floor_bytes` still overrides it. Hydration keeps `upload_floor_bytes`.
- **BREAKING (policy key):** `small_save_bytes` is removed. A policy that still sets it is ignored with one warning.
- A refusal for room wakes the eviction worker, evicts nothing inside the request and answers at once. Its message
  names the free bytes, the floor applied, the size, the bytes that Evermatter's originals and state use, and
  whether waiting can help. HTTP refusals carry `Retry-After` when waiting can help.
- A companion page without a stored copy reference counts as 0 bytes in the media total instead of making the total
  unknown, so offload stops refusing `MEDIA_ALLOWANCE_UNKNOWN`. `evermatter doctor` names the pages that block eviction.
- `upload_files` checks room, the size limit and the hold quota before it issues a ticket, and a ticket send that is
  refused with nothing kept leaves the ticket usable, up to five sends.
- `upload_files` accepts `description` on every lane. A ticket without a save destination stores none and says
  which save field takes it.
- `upload_files` takes up to eight files in `uploads`: it admits them together, then issues one ticket per file or
  none, and `evermatter attach` sends one file per ticket and prints a refusal's reason.
- One function reports free space and bytes by category: originals, cached media, state, backups and other use.
  `evermatter doctor` prints it and `media.status` carries it. An unknown figure is null.
- `read_instructions` and `recall_context` carry one owner-only line when free space nears the floor or a queued
  save has waited too long.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `personal-original-eviction`: originals meet a hard floor, refusals explain and wake eviction, tickets are
  admitted before they are issued and survive a refusal that kept nothing, and the owner can read and is warned
  about the disk.
