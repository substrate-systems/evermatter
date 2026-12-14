## Why

Evermatter keeps every original it captures, and that stays the default, because media storage is now cheap. Some owners would rather keep only what processing produced and let a large original go, and each owner should be able to make that choice for each kind of media. Video is the main case, because it takes the most space. Today an owner can only keep an original forever, or erase its whole Source, which loses the transcript and refuses while other pages cite it.

## What Changes

- **The choice.** The owner chooses, per media kind (image, audio or video), to keep originals or to discard them after processing. Keep is the default, and every existing original stays kept. A capture can override the choice for one original. An owner operation can discard one existing original, and another can cancel a pending discard.
- **What stays.** Evermatter processes the original as today. Discard keeps the Source page and its binding (path, hash and size), together with every output that processing made: the transcript, OCR text, the preview, image and frame vectors, and faces when they are on. Only the bytes go.
- **The mechanism.** A discarded original reads as `evicted` and also carries a discard marker. Every reader already keeps the outputs of an evicted original. The marker means that no copy will ever come back: hydration refuses, and reads say the owner discarded it. `original_state` decides the marker, so a marked original reads as evicted even on an install with no media store. The readers that give "evicted" a second meaning (a copy can come back, or the bytes are stored) are changed to see the marker: duplicate detection, the store drain, status and the replica workers.
- **The undo window.** Release marks the original as pending discard. It stays bound and readable for an undo window that the owner sets. After the window, the purge removes the local bytes through the pool's own removal, `original_pool.evict_object`. Discard is its own retiring path. It is not an eviction, so the rule that an eviction keeps a recoverable copy does not apply. On Cloud, the stored version is also released through the condemn path. Copies in the owner's own stores stay, and the answer lists them.
- **Outputs that survive a rebuild.** CLIP rows and previews are normally rebuildable caches, which backups and exports skip. Before the purge, discard writes the original's CLIP vectors and held preview into a portable record, which backups and exports carry and rebuilds load. Face rows never leave the face store, as face search requires. They are kept there apart from the rebuildable index, so an index rebuild keeps them. A restore or an import loads the carried CLIP vectors and re-detects faces from the kept preview. A model change re-embeds from the kept preview and scene frames at lower resolution, and the setting says so.
- **Reads.** A read that needs the bytes answers that the owner discarded them, gives the date and lists what remains. Fixity records it as `evicted`, which is never a finding. Export carries the Source with its marker.

## Capabilities

- New: `original-retention-choice`.
- Modified: `cloud-media-collection`, so that a discard is a retiring path.
- The closed state sets stay unchanged, because a discarded original reads as `evicted`.
- A compatibility ID, recorded before the first purge, stops an older release from serving the vault. An older release would read the marker's original as `missing` and delete its outputs.
- No encoder, no new dependency and no new spend. The Cloud image stays decode-only.

## Non-goals

- **A compact playable copy.** A later change can file one as its own derivative, with `derived_from`, as `keep-originals-exact-to-the-agent` specifies.
- **Documents, text, Evidence and RAW-protected originals.** These are always kept.
- **Filings whose bytes cannot be evicted,** such as an ordinary file in a vault without the pool. The answer gives the reason.
- **Collecting pool objects freed by an emptied Trash.** That gap exists today, and this change does not widen it.
