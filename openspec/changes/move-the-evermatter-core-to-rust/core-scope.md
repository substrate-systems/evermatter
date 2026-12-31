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

Every save of the core is to run in Rust. A command that does not yet run there stands here, with the harm that holds it and the date on which it is done or decided again.

| Command | State | Harm that holds it | Date |
|---|---|---|---|
| Observations, new, edited and replaced notes, recaps, new and edited rows, plan items, the bin, moves and classification (`manage_memory_file`), and the exports of `manage_packs` | A switch for each, shipped `off` | A new user's store would get a writer whose faults only its own checks show: a wrong text or row soon after the save, a wrong derived row up to a day later, and some faults never (design D12) | 8 January 2027 |
| `edit_note` with `replace_body`, `fill_row`, `remove_observation`, `assess_observation`, `link_observation` and `revert` | Python, port written | The daily audit has no rule for them | 15 January 2027 |
| `edit_note` with `edit_observation` when the request has `links` or `expected_revision`, or when the observation has relations in its text; `supersede_observation` of a claim under a heading without a name | Python | The core has no port of these forms. The daily audit has no rule for the links of `edit_observation` either | 15 January 2027 |
| `capture_source` (the save `save_source`), `preserve_evidence`, `preserve_artifacts` (the save `save_evidence`) | A switch for each, shipped `off` | As for the notes and the rows above. Python also makes each of these saves that names a sensitivity, and evidence with options, because the daily audit has no rule for them | 8 January 2027 |
| Appending to a file | Python, port written | The daily audit has no rule for it, so the switch of `manage_memory_file` leaves it in Python | 5 January 2027 |
| `reserve_source_capture`, `settle_source_capture`, `erase_captured_source` | Python, no port | An erasure must also reach the core's own copies of earlier text (task 2.11) | 31 January 2027 |
| Creating or changing a collection or a plan by its manifest | Python | The way back is not rehearsed for a changed manifest. A row that starts a collection of its own goes to the core with `add_record` | 15 January 2027 |
| `maintain_memory`, `govern_memory`, `approve_procedure`, `transfer_memory`, `transfer_artifact`, `observe_transfer`, `viewer_map` | Python, no port | They decide who may read or move notes, or run rarely, so a fault costs more than the time that a port saves | 31 January 2027, decided again |
| The reads of the row Reads 4 | Python, no port | None is on the path of a chat's ordinary question, and each needs its own comparison | 31 January 2027 |
| Rows taken back (`change_records`) | Python, port written | The daily audit has no rule for them | 15 January 2027 |
| Of `manage_memory_file`: the deletion of a folder or of a curated page, a move that also changes fields or states a reason for a promotion, and a preview of a move. Of `manage_packs`: an export to a path outside the vault | Python | The daily audit has no rule for these forms, and it does not look outside the vault. The one switch of each tool leaves them in Python | 15 January 2027 |
| Installing and upgrading packs | Python | The core never replaces a file that stands, and an upgrade must replace the installed record | 15 January 2027 |
| `create_guarded_note`, `supersede_guarded_note`, `set_guarded_note_status`, `triage_memory` | Python, no port | Nothing proves yet that the core keeps a guarded note from a reader as Python does | 15 January 2027 |
| A new Entity (`connect_memory`), and saving and restoring a vocabulary registry whose shipped entries are fixed, binding a project and unbinding it (`schema_memory`) | Python, port written. This release has no switch for them, so no setting of an owner sends one to the core | The daily audit has no rule for them. Python also still reads the registries and the bindings from files, and two writers of these files could lose a change | 31 January 2027 |
| `memory_settings`, `configure_memory`, `dismiss_saves`, and the other writes of `connect_memory` and `schema_memory` | Python, no port | They change settings and vocabulary that Python still reads from files, and two writers of these files could lose a change | 31 January 2027 |

Two commands need a note:
- `search_memory` with a deep context pack is measured apart from an ordinary search.
- `preserve_artifacts` counts its commit, not the transfer of the bytes.
