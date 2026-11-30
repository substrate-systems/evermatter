## Why

A save of a few kilobytes is refused with `MEDIA_SPACE_BUSY` whenever the vault's free space is below the
configured upload floor, even though the save needs almost no room. On a personal install the floor is
sized for media uploads (tens of gigabytes), so a vault that is merely getting full stops accepting
ordinary evidence, and the owner cannot save a note until eviction frees space.

The floor exists to stop media uploads from filling the disk faster than eviction moves originals off. A
2 KB original cannot do that. The refusal comes from direct preserve, which marks every evidence artifact
as a media allocation, so every artifact meets the full upload floor whatever its size. Page moves also
meet it for the bytes of the page they rewrite.

## What Changes

- Apply one size rule where the floor is checked: a save of at most `small_save_bytes` (default 1 MiB)
  meets only the lower of the upload floor and `small_save_floor_bytes` (default 1 GiB). A larger save
  keeps the upload floor.
- Keep a page move's own page bytes out of that size, so a move is never refused by the media floor for
  the page it rewrites. It still meets the hard floor.
- Pass the artifact's real size to the publish-time copy, which today measures each chunk alone.
- Both values are optional keys of the vault's media store policy, beside `upload_floor_bytes`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `personal-original-eviction`: small saves and page moves meet a hard floor instead of the upload floor.
