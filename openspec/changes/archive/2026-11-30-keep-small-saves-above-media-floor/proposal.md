## Why

A save of a few kilobytes is refused with `MEDIA_SPACE_BUSY` whenever the vault's free space is below the
configured upload floor, even though the save needs almost no room. On a personal install the floor is
sized for media uploads (tens of gigabytes), so a vault that is merely getting full stops accepting
ordinary evidence, and the owner cannot save a note until eviction frees space.

The floor exists to stop media uploads from filling the disk faster than eviction moves originals off. A
2 KB original cannot do that. The refusal comes from direct preserve, which marks every evidence artifact
as a media allocation, so every artifact meets the full upload floor whatever its size.

## What Changes

- Apply one size rule where the floor is checked: an allocation whose largest single original is at most
  `small_save_bytes` (default 1 MiB) meets only the lower of the upload floor and `small_save_floor_bytes`
  (default: the larger of 1 GiB and the policy's `max_temporary_bytes`). A larger original keeps the
  upload floor. The rule covers every metered allocation, not only saves.
- A page above that size that is moved still meets the upload floor, so the move is refused before it
  changes anything. Projection writes the moved file at its full size, and a refusal there would lose it.
- Pass the artifact's real size to the publish-time copy, which today measures each chunk alone, and the
  original's stored size to the graph continuation, which holds no body.
- Both values are optional keys of the vault's media store policy, beside `upload_floor_bytes`. A value
  that is not a nonnegative integer falls back to its default and logs one warning.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `personal-original-eviction`: an allocation for small originals meets a hard floor instead of the upload floor.
