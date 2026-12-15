## 1. Setting and validation

- [ ] 1.1 Add a vault-scoped, owner-gated `memory_settings` entry for the choice per media kind and the undo window. The default is keep, with a 30-day window. Its description says that discarded bytes cannot be reprocessed.
- [ ] 1.2 Accept `original: keep | discard_after_processing` on capture calls for eligible filings only.
  - Refuse a non-owner with `RETENTION_OWNER_ONLY`.
  - Refuse an ineligible filing, Evidence or a RAW-protected original with its reason.
  - Refuse identically at preview and at commit.
  - Say when a deduplicated capture ignored the override.
- [ ] 1.3 Add the owner operations `originals.discard` and `originals.keep`.
- [ ] 1.4 Apply the default only to originals that a capture call admitted after it was set. Never apply it under an opted-in protection policy.

## 2. Marker, release and purge

- [ ] 2.1 Add the discard marker as a custody field on the binding. Decide it in `original_state`, so that a marked binding reads as `evicted` whatever the store configuration. Make hydration refuse it.
- [ ] 2.2 Check each reader that keeps an evicted original's outputs, so that it keeps a marked one:
  - `originals.available` and reconcile's CLIP, face and frame orphan passes;
  - `delete_after_remove`;
  - `face_scan._removed`;
  - governance `_read_artifact`;
  - `resolve_original_relative`;
  - `source_pointers._stored`;
  - `recover_from_trash._evicted_below`;
  - `vault_store/targets.py`;
  - `evicted_visible_original`.

  List any other reader you find.
- [ ] 2.2a Make the readers that take `evicted` to mean "a copy can come back" or "stored" treat a marked binding as absent:
  - `named_duplicate` and `_bound_original_size`;
  - the store drain, its census and the evicted-bytes figures;
  - processing status, which reports `discarded`;
  - the allowance census;
  - sampled replica checks;
  - the protection-policy worker and the replicate path;
  - `reconcile_media` and preview demand, which end with the discard reason.
- [ ] 2.2b Before the purge, write the kept-outputs record: the CLIP vectors with their vector space, and the held preview. Register it `rebuildable=False`, with `migrates_from_vault=True`, and classify it portable-derived, so that backups and exports carry it.
- [ ] 2.2c Keep a discarded original's face rows in a face-store family registered `rebuildable=True`, which index rebuilds keep. Leave backups, exports and `faces.delete` under the face-search rules.
- [ ] 2.2d On a rebuild, a restore or an import, load the carried CLIP vectors when their space matches. Re-embed from the kept preview and scene frames only when the space differs, then rewrite the record. Re-detect faces from the kept preview after a restore or an import.
- [ ] 2.2e Register the record as an erasure owner. Keep it while the Source is in Trash. Delete it when that Trash entry is emptied, on erasure, and when the marker clears.
- [ ] 2.3 Write `discard_pending` once the gated outputs are readable. Otherwise record the reason.
- [ ] 2.4 Cancel the discard on `originals.keep`, on a trash of the Source, and on a capture that keeps the digest.
- [ ] 2.5 Record the compatibility ID and require launcher support before the first purge.
- [ ] 2.6 After the window, purge inside the media ledger's write exclusion.
  - Recheck the pins.
  - Skip the purge when another filing's binding or a Trash page references the digest.
  - Set `discarded`.
  - Remove the pool object with `original_pool.evict_object`.
  - Delete the `media_cache` row and update the projection.
  - On Cloud, commit the release row.
- [ ] 2.7 Clear the marker when a capture publishes the same digest.

## 3. Reads

- [ ] 3.1 Give a read that needs the bytes the discarded outcome. It names the date, the remaining outputs and replicas, and the backup answer.
- [ ] 3.2 Serve the held preview of a marked original without hydration, after the same access checks.
- [ ] 3.3 Make export carry the Source with its marker.
- [ ] 3.4 Show the retention state on the Source page and in its compact read.

## 4. Proof and notes

- [ ] 4.1 Run one end-to-end test each on a pooled video and a pooled JPEG, with the file watcher running, on an install with no media store. After the purge and a full reconcile pass, check:
  - the transcript, OCR text, CLIP rows, face rows (with faces consented) and scene frames are intact;
  - a preview read through `read_media` serves;
  - search finds both;
  - fixity reports `evicted`;
  - an audit run raises no pointer drift;
  - export completes;
  - the pool object is gone;
  - after a backup restore, an export restored elsewhere, a Cloud import and a CLIP index rebuild, the video keeps every keyframe CLIP row, image search finds both, and the preview serves;
  - after a face index rebuild, face search finds the photo, and after a restore, faces are re-detected from the kept preview.
- [ ] 4.2 Run one test for each of these cases:
  - sync, Obsidian and manual-drop arrivals;
  - a failed transcription;
  - an audio original on a default install;
  - a pending original that every reader treats as kept;
  - `originals.keep`;
  - a trash during the window;
  - keep-wins-per-digest;
  - a capture pin at purge time;
  - a re-capture of the same bytes, which stores them and clears the marker;
  - turning off an owner store after a discard;
  - restoring a trashed folder that holds a discarded original;
  - the record deleted on Trash empty, on erasure, on `faces.delete` (the face family) and on a marker clear;
  - a launcher without the compatibility ID;
  - a non-owner refusal;
  - an Evidence refusal;
  - an ordinary-file refusal in a pooled vault;
  - a Cloud release row.
- [ ] 4.3 Real-model check: an agent asked for a discarded original tells the person the date and offers the transcript and the preview, and does not call it an error.
- [ ] 4.4 Update the media reference under `src/evermatter/_scaffold/_Schema/references/` and add the user note.
