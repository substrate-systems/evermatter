## Context

- **The binding.** A companion binds one original. Previews, scene frames, RAW protection, stored references and face rows are all bound to its digest, so the binding must not change.
- **`evicted` keeps outputs.** `originals.available` counts it as holding bytes, so reconcile's CLIP, face and frame orphan passes keep its rows. `delete_after_remove` and `face_scan._removed` exempt it. Governance `_read_artifact` and `resolve_original_relative` accept it. Fixity records it, and it is never a finding.
- **Without a media store, nothing is evicted.** `originals.evicted` returns False when no store is configured.
- **Personal eviction keeps a recoverable copy** (`personal-original-eviction`). `_evict_shared` keeps an object that has no recoverable copy.
- **Pool objects leave one way.** They leave through `original_pool.evict_object` inside the media ledger's write exclusion. Pins are rechecked there, as `original_conversion._pin_exclusion` and `_pinned` do.
- **Preview reads stage the original** (`artifact_recovery.stage`) before they serve the held JPEG.
- **The Cloud image is decode-only.**

## Decisions

1. **Keep is the default; the owner decides.**
   - A vault-scoped, owner-gated `memory_settings` entry holds the choice per media kind (image, audio, video) and the undo window, which defaults to 30 days.
   - A capture can pass `original: keep | discard_after_processing`.
   - `originals.discard` discards one existing original, and `originals.keep` cancels a pending discard.
   - Any caller other than the owner principal with unrestricted content authority gets `RETENTION_OWNER_ONLY`. Validation is identical at preview and at commit.
   - The default covers only originals that a capture call admitted after it was set. It never covers sync, Obsidian or manual drops, nor an original under an opted-in protection policy.
2. **Eligibility is decided per filing.**
   - A filing is eligible when it is an image, audio or video held as a pool object, or as a digest-addressed filing on Cloud.
   - An ordinary file is ineligible, even in a pooled vault.
   - Documents, text, Evidence and RAW-protected originals are never eligible.
   - Every refusal names its reason.
3. **The release gate follows the enabled features.** These outputs must be readable before release:
   - audio and video: a transcript;
   - images: OCR text, when OCR is on;
   - images and video: a preview, when preview generation is on;
   - CLIP rows, when CLIP is on;
   - persisted scene frames, when that setting is on;
   - faces, when the owner has consented.

   The setting's description says that a feature turned on later cannot use discarded bytes.
4. **A discarded original reads as `evicted`, with a discard marker.**
   - The marker is a machine-written custody field on the binding, beside `stored_object`. It holds the date and the actor.
   - It is not a registry page field, and the closed state sets do not change.
   - `original_state` decides the marker: a marked binding reads as `evicted` whether or not a store is configured, and readers that check the store themselves also check the marker. So every reader that keeps an evicted original's outputs keeps these.
   - Hydration refuses a binding with the marker.
   - Readers that read `evicted` as "a copy can come back" or "the bytes are stored" treat a marked binding as absent:
     - duplicate detection (`named_duplicate`, `_bound_original_size`), so a re-capture stores the bytes;
     - the store drain, its census and the evicted-bytes figures;
     - processing status, which reports `discarded`;
     - the allowance census, sampled replica checks and the protection-policy worker;
     - background processing and preview demand, which end with the discard reason instead of retrying.
5. **Pending discard.**
   - Release writes `discard_pending` into the marker. During the window, the original stays present, and every reader treats it as kept.
   - `originals.keep` cancels the pending discard. So does trashing the Source, or a capture that keeps the same digest.
6. **Kept outputs, split by data class.**
   - **CLIP vectors, with their vector space, and the held preview** go into a kept-outputs record for each original. The record is registered `rebuildable=False`, so backups carry it, and is classified portable-derived, so exports carry it.
   - A rebuild, a restore or an import loads the vectors when their space matches the index. It re-embeds from the kept preview and scene frames only when the space differs, which happens after a model change, and then rewrites the record.
   - **Face rows stay in the face store,** as `add-face-search` requires. They sit in a family registered `rebuildable=True`, because the kept preview can recompute them, so no backup or export carries them. Index rebuilds keep them. `faces.delete` erases them, and a restore or an import re-detects them from the kept preview.
   - Old-model rows do not keep serving.
   - **Lifecycle.**
     - The record is an erasure owner.
     - It stays while the Source is in Trash, so a restore can load it.
     - It is deleted when that Trash entry is emptied, on erasure, and when a re-capture clears the marker.
7. **The purge is its own retiring path, not an eviction.** After the window, inside the media ledger's write exclusion, the purge:
   - rechecks the `media_access` pins (including a pin with a NULL `object_key`), job pins and capture pins;
   - skips the digest when another filing's live binding or a Trash page still references it, found through the `media_bindings` lookup by `object_key` plus the Trash pages;
   - sets the marker to `discarded`;
   - removes the pool object through `original_pool.evict_object`;
   - deletes the original's `media_cache` row and updates the bindings projection.

   On Cloud, it also commits a release row for the stored name, and the version retires through the condemn path. A cell that does not collect (`mediaEdge.collect` is off) reclaims nothing, and the answer says so.
8. **Reads.**
   - A read that needs the bytes returns an outcome that leads with the discard and is distinct from `ORIGINAL_UNAVAILABLE`. It gives the date and lists the remaining outputs and replicas. It also says what backups hold, from the backup configuration.
   - A preview read makes the same access checks against the unchanged binding and companion, then serves the held preview without hydration.
   - Export carries the Source with its marker and completes.
9. **Bytes present win.** When a capture publishes the same digest, the marker clears and the original reads as kept again.
10. **Downgrade safety.** Before the first purge, the vault records a compatibility ID, and the launcher must support it. An older release would read the marker's original as `missing` and delete its outputs. The pool's compatibility ID guards the same risk this way.

## Risks

- **No rebuild from the original.** A later model or feature cannot reprocess discarded bytes. The setting says so before the owner chooses.
- **No full-size playback after discard.** The preview remains. A compact copy is a later option.
