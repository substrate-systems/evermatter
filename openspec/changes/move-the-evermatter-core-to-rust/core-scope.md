# Core scope

This table assigns each public command to the piece that moves it. The latency class of a command lives in `src/evermatter/request_latency_contract.json`, not here.

| Piece | Commands |
|---|---|
| Reads 1 | `read_memory`, `read_guarded_note`, `record_memory` (reads) |
| Reads 2 | `search_memory` |
| Reads 3 | `recall_context`, with the hook's session fetch |
| Reads 4 | `bootstrap`, `browse_memory`, `review_memory`, `review_item_context`, `read_agenda`, `coordination_status`, `served_context`, `inspect_captured_sources`, `inspect_capture_erasure_policy`, `inspect_source_url`, `inspect_name_drift`, `inspect_saved_days`, `query_dataset`, `prepare_note` |
| Writes 1 | `create_note`, `edit_note`, `observe_memory`, `supersede_note`, `create_guarded_note`, `supersede_guarded_note`, `set_guarded_note_status` |
| Writes 2 | `record_memory` (writes), `plan_memory`, `episode_memory`, `capture_source`, `reserve_source_capture`, `settle_source_capture`, `preserve_evidence`, `preserve_artifacts`, `triage_memory`, `dismiss_saves`, `memory_settings`, `configure_memory`, `connect_memory`, `schema_memory` |
| Ancillary | `maintain_memory`, `govern_memory`, `approve_procedure`, `erase_captured_source`, `manage_memory_file`, `manage_packs`, `viewer_map`, `transfer_artifact`, `observe_transfer`, `transfer_memory` |
| Python extension | `process_media`, `read_media`, `manage_faces`, `import_memory`, `adopt_vault` |

Two commands need a note:
- `search_memory` with a deep context pack is measured apart from an ordinary search.
- `preserve_artifacts` counts its commit, not the transfer of the bytes.
