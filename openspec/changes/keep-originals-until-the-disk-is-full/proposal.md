## Why

An original that a person attaches is refused with `MEDIA_SPACE_BUSY` while the disk still has gigabytes
free. The personal policy sets `upload_floor_bytes` for media, and a vault on a shared disk can set it far above
what the disk needs. Today an original above 1 MiB meets that whole floor, so a file of a few megabytes is refused while free space is many times its size.
A refused ticket send also spends the ticket, so the agent has no way to retry. Nothing tells the owner that the
disk is close to refusing saves, and no command shows where the disk space goes.

The upload floor exists to stop media from filling the disk faster than eviction moves originals off. A person's
original does not need it. Only the hydration of a large evicted original does, because hydration is the write that
media volume can cause. A refusal also waits for the background worker to evict, though idle cached copies can be
evicted inside the request in a fraction of a second, because eviction only unlinks a copy that the store holds.

## What Changes

- Every original, of any size, meets only a hard floor that stops the disk filling. The unset hard floor is 1 %
  of the volume, never below the larger of 1 GiB and `max_temporary_bytes` and never above 10 GiB.
  `small_save_floor_bytes` still overrides it. The hydration of an evicted original above `small_save_bytes`
  (default 1 MiB) keeps `upload_floor_bytes`; a smaller one meets the hard floor, as before.
- Before a pre-body check refuses for room, it evicts idle cached copies for the shortfall, least valuable first,
  within about two seconds and with no lock held, and checks the room once more. It also wakes the eviction worker.
  The refusal names the free bytes, the floor, the size, the bytes evicted, the originals' recorded bytes and when
  they were counted, and whether waiting can help. That is so only when the evictable copies cover the shortfall,
  and only then do HTTP refusals carry `Retry-After`, a hold's included. The refusal reads recorded figures only.
- A companion page that never named a stored copy counts as 0 bytes in the media total instead of making the total
  unknown, so offload stops refusing `MEDIA_ALLOWANCE_UNKNOWN`. A page that had a binding and lost it by an edit keeps
  the total unknown. `evermatter doctor` names the pages that block eviction.
- `upload_files` checks room, the size limit and the hold quota before it issues a ticket, and a ticket send that is
  refused with nothing kept leaves the ticket usable, up to five sends. A ticket call never waits for the collection
  store, so a busy store does not refuse it.
- `upload_files` accepts `description` on every lane. A ticket without a save destination stores none and says
  which save field takes it.
- `upload_files` takes up to eight files in `uploads`: it admits them together on the disk floor, the media allowance
  and, for files that stay held together, the hold quota, then issues one ticket per file or none. `evermatter
  attach` sends one file per ticket and prints a refusal's reason.
- One function reports free space and bytes by category: originals, state, backups and other use, with the cached
  copies as a part of the originals. `evermatter doctor` prints it and `media.status` carries it. An unknown figure
  is null, and a figure that rests on an earlier count says when it was counted.
- `read_instructions` and `recall_context` carry one owner-only line when free space nears the floor or a queued
  save has waited too long. A vault with no upload floor is measured against the volume-sized hard floor, and a
  vault below its upload floor that has evicted originals hears that they cannot come back until space frees.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `personal-original-eviction`: originals meet a hard floor, a refusal for room evicts idle copies first and
  explains itself, tickets are admitted before they are issued and survive a refusal that kept nothing, and the
  owner can read and is warned about the disk.
