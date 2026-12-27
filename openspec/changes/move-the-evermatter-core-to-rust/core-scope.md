# Core scope

This table assigns each public command to the piece that moves it. The latency class of a command lives in `src/evermatter/request_latency_contract.json`, not here.

| Piece | Commands |
|---|---|
| Reads 1 | `read_memory`, `read_guarded_note`, `record_memory` (reads) |
| Reads 2 | `search_memory` |
| Reads 3 | `recall_context`, with the hook's session fetch |
| Reads 4 | `bootstrap`, `browse_memory`, `review_memory`, `review_item_context`, `read_agenda`, `coordination_status`, `served_context`, `inspect_captured_sources`, `inspect_capture_erasure_policy`, `inspect_source_url`, `inspect_name_drift`, `query_dataset`, `prepare_note` |
| Writes 1 | `create_note`, `edit_note`, `observe_memory`, `supersede_note`, `create_guarded_note`, `supersede_guarded_note`, `set_guarded_note_status` |
| Writes 2 | `record_memory` (writes), `plan_memory`, `episode_memory`, `capture_source`, `reserve_source_capture`, `settle_source_capture`, `preserve_evidence`, `preserve_artifacts`, `triage_memory`, `dismiss_saves`, `memory_settings`, `configure_memory`, `connect_memory`, `schema_memory` |
| Ancillary | `maintain_memory`, `govern_memory`, `approve_procedure`, `erase_captured_source`, `manage_memory_file`, `manage_packs`, `viewer_map`, `transfer_artifact`, `observe_transfer`, `transfer_memory` |
| Python extension | `process_media`, `read_media`, `manage_faces`, `import_memory`, `adopt_vault` |

## What stays in Python or off, and until when

The target is that every save of the core runs in Rust by 31 December 2026. A command that misses it stands here, with the harm that holds it and the date on which it is done or decided again.

| Command | State | Harm that holds it | Date |
|---|---|---|---|
| Observations, new, edited and replaced notes, recaps, new and edited rows, rows taken back, plan items | A switch for each, shipped `off` | A new user's store would get a writer whose faults only its own audit shows | 8 January 2027 |
| `capture_source`, `preserve_evidence`, `preserve_artifacts`, appending to a file | Python, port written | No release opens them before their 50 real requests and the drill of their undo | 31 December 2026 |
| The bin, moves, classification and exports | Python, port written | A page in the bin is not yet judged right by the audit | 31 December 2026 |
| Installing and upgrading packs | Python | The core never replaces a file that stands, and an upgrade must replace the installed record | 15 January 2027 |
| `create_guarded_note`, `supersede_guarded_note`, `set_guarded_note_status`, `triage_memory` | Python, no port | Nothing proves yet that the core keeps a guarded note from a reader as Python does | 15 January 2027 |
| `memory_settings`, `configure_memory`, `connect_memory`, `schema_memory`, `dismiss_saves` | Python, no port | They change settings and vocabulary that Python still reads from files, and two writers of these files could lose a change | 31 January 2027 |

Two commands need a note:
- `search_memory` with a deep context pack is measured apart from an ordinary search.
- `preserve_artifacts` counts its commit, not the transfer of the bytes.
