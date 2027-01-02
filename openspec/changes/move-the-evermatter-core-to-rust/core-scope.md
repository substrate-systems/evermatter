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
| Python extension | `process_media`, `read_media`, `manage_faces`, `manage_voice_prints`, `import_memory`, `adopt_vault` |

## What stays in Python or off, and until when

Every save of the core is to run in Rust. A command that does not yet run there stands here, with the harm that holds it and the date on which it is done or decided again.

An operation is decided as soon as it has its proof, which is 50 saves of it on a copy of a real vault (design D10). A date in a row about a switch is the latest one. A switch may go on when one operation of its command has its proof. The release then leaves the operations without one in Python. The two commands for settings are the exception: the switch of each waits for the proof of every operation that the command sends. `memory_settings` sends the involvement, the time zone, the reporting detail, a permission and a notice. `configure_memory` sends the involvement.

| Command | State | Harm that holds it | Date |
|---|---|---|---|
| Observations (`add_observation`), new, edited and replaced notes (`create_note`, `edit_note`, `supersede_note`), recaps (`save_episode`), new and edited rows (`add_record`, `edit_record`), new and edited plan items (`add_plan_item`, `edit_plan_item`) | A switch for each, shipped `off` | A new user's store would get a writer whose faults only its own checks show: a wrong text or row soon after the save, a wrong derived row up to a day later, and some faults never. One of these is a line that is lost from an index page, also one that a person had added to (design D12) | 15 January 2027. 31 January 2027 for an operation with fewer than 50 real saves by then |
| `add_observation` with `replaces` or `why`. `create_note` with `vocabulary_decision`. `supersede_note` with `by` or `vocabulary_decision`. `add_record` with `new_collection`, `held`, `sensitivity` or `options`. `edit_record` with `body`, `held`, `refresh_presentation` or `options` | Python | The daily audit has no rule for these arguments | 15 January 2027 |
| `edit_note` with `replace_body`, `fill_row`, `remove_observation`, `assess_observation` and `revert` | Python, port written | The daily audit has no rule for them | 15 January 2027 |
| `edit_note` with `link_observation`, or with `edit_observation` and `links`, in these forms: a preview or a review, a relation that replaces another observation, an observation with a row of relations in its text, a claim under a heading without a name, a line whose name is not at the end of one paragraph, and a request that changes nothing | Python | The core has no port of these forms and hands them back | 15 January 2027 |
| `edit_note` with `edit_observation` when the request has `expected_revision`, when the observation has relations in its text, or when its category changes and its text has a link; an observation with a row of the vault's own; `supersede_observation` of a claim under a heading without a name | Python | The core has no port of these forms and hands them back | 15 January 2027 |
| `capture_source` (the save `save_source`), `preserve_evidence`, `preserve_artifacts` (the save `save_evidence`) | A switch for each, shipped `off` | As for the notes and the rows above. No check reads the stored file itself (design D12) | 15 January 2027. 31 January 2027 for an operation with fewer than 50 real saves by then |
| `save_source` with `upload` or `sensitivity`. `save_evidence` with `upload`, `sensitivity` or `options` | Python | The daily audit has no rule for these arguments | 15 January 2027 |
| The bin, moves and classification (`manage_memory_file`) | One switch for the tool, shipped `off` | A fault takes a page from the place where a person looks for it, or opens it to a reader. Each of the four operations needs its own proof (design, Migration Plan) | 15 January 2027. 31 January 2027 for an operation with fewer than 50 real saves by then |
| The exports of `manage_packs` | A switch, shipped `off` | A fault puts a page into a file that leaves the vault | 15 January 2027. 31 January 2027 for an operation with fewer than 50 real saves by then |
| Appending to a file | Python, port written | The daily audit has no rule for it, so the switch of `manage_memory_file` leaves it in Python | 5 January 2027 |
| `reserve_source_capture`, `settle_source_capture`, `erase_captured_source` | Python, no port | An erasure must also reach the core's own copies of earlier text (task 2.11) | 31 January 2027 |
| Creating or changing a collection or a plan by its manifest | Python | The way back is not rehearsed for a changed manifest. A row that starts a collection of its own stays in Python too: that is `add_record` with `new_collection` | 15 January 2027 |
| `maintain_memory`, `govern_memory`, `approve_procedure`, `transfer_memory`, `transfer_artifact`, `observe_transfer`, `viewer_map` | Python, no port | No port is written. They decide who may read or move notes, or run rarely, so a new port with its proof costs more than the time that it saves. Nobody has measured that time. Classification, moves and exports are also of this kind, but their port and its checks exist already | 31 January 2027, decided again |
| `search_memory` | A switch, shipped `off`. A service compares it in the shadow when its owner asks for that | A wrong or late reply reaches a person. The limit of its time and its shared place in the door are not settled yet (tasks 4.4 and 4.5) | 4 January 2027 for a service that turns it on for itself. The default follows once it has served over one upgrade |
| `recall_context`, with the hook's session fetch | A switch, shipped `off`. A service compares it in the shadow when its owner asks for that | A wrong or late reply reaches a person. The 50 compared recalls of design D10 are not complete, and the limit of their time is not settled (task 5.6). Python chooses the parts that fit for both engines, so that choice holds nothing | 5 January 2027 for a service that turns it on for itself. The default follows as for `search_memory` |
| Page reads and records queries in a cloud or hosted cell | A switch for each cell, shipped `off` | Nobody has shown yet that a cell reads faster this way, and its memory on the serving hosts is not measured | 10 January 2027, decided again with what the first cells in the shadow show (task C4) |
| The reads of the row Reads 4 | Python, no port | None is on the path of a chat's ordinary question, and each needs its own comparison | 31 January 2027 |
| Rows taken back (`change_records` with `records.retract`) | Python, port written | The daily audit has no rule for them | 15 January 2027 |
| Of `manage_memory_file`: the deletion of a folder (`files.delete.recursive`) or of a curated page (`files.delete.allow_curated`), a move that also changes fields (`files.move.fields`) or states a reason for a promotion (`files.move.promotion_reason`), and a preview of a move (`files.move.validate_only`). Of `manage_packs`: an export to a path outside the vault (`pack.export.to`) | Python | The daily audit has no rule for these forms, and it does not look outside the vault. The one switch of each tool leaves them in Python | 15 January 2027 |
| Installing and upgrading packs | Python | The core never replaces a file that stands, and an upgrade must replace the installed record | 15 January 2027 |
| `read_guarded_note`, `create_guarded_note`, `supersede_guarded_note`, `set_guarded_note_status`, `triage_memory` | Python, no port | Nothing proves yet that the core keeps a guarded note from a reader as Python does | 15 January 2027 |
| A new Entity and an accepted suggestion of a relation (`connect_memory`) | One switch for both, shipped `off` | A fault makes two pages for one thing, or writes a relation that nobody accepted | 15 January 2027. 31 January 2027 for an operation with fewer than 50 real saves by then |
| `connect_memory` with `connections.create_entity.entity_family`, `connections.create_entity.registry_scope`, `connections.create_entity.facets` or `connections.create_entity.ref` | Python | The daily audit has no rule for these arguments | 15 January 2027 |
| A new Entity with a plain connection to another Entity, or with a name that another page has and no decision on it. An accepted suggestion with a decision on the vocabulary, with a relation that replaces a page, or on a page with two sections of relations. A relation between two Entities by any edit of a page | Python | The core has no port of these forms and hands them back. Python keeps a record of each relation between two Entities | 15 January 2027 |
| Of `schema_memory`: saving and restoring a vocabulary registry whose shipped entries are fixed (`schema.save`, `schema.restore`), and binding a project and unbinding it (`schema.bind_project`, `schema.unbind_project`) | One switch for the tool, shipped `off` | A fault changes what the words of a vault mean, or which project a folder belongs to | 15 January 2027. 31 January 2027 for an operation with fewer than 50 real saves by then |
| Of `schema_memory`: the arguments `schema.save.name`, `schema.save.registry_scope`, `schema.save.review`, `schema.save.vocabulary_ref`, `schema.save.vocabulary_fingerprint`, `schema.restore.registry_scope` and `schema.restore.review` | Python | The daily audit has no rule for these arguments | 15 January 2027 |
| `memory_settings`, `configure_memory` | A switch for each, shipped `off` | A fault changes what the person chose, such as what an assistant may save without asking. The daily audit does not see these files. So the service reads a file back after each change of the core, compares it with the text that it would have written itself, and counts equal and different files in the status (`read_back`). The count starts at 0 with each start of the service and names no release, so it warns and is no proof. One that differs turns the switch off | 15 January 2027. 31 January 2027 for an operation with fewer than 50 real changes by then |
| Of `memory_settings`: a value of `saving_without_asking` for one domain, and `sensitivity_lineage` | Python, no port | The first changes a registry of the store that the core has no port for. The second decides who may read a note | 31 January 2027, decided again |
| `dismiss_saves`, and the other writes of `connect_memory` and `schema_memory` | Python, no port | They change state and vocabulary that Python still reads from files, and two writers of these files could lose a change | 31 January 2027 |

The page can also send a save back to Python while its command is on:
- `replace_section` where two headings still fit, or where the new text leaves a Markdown block open. Python refuses both.
- `replace_text`, `replace_section`, `set_tags` and `set_fields` on a page with Windows line ends. Python saves them.
- A save that changes a count in the vault's index, where the row of that count is missing. Python saves it. The rows of the notes and of the entities also send it back when they stand there twice. The row of the sources does not: both programs then change the first one.
- A save that would drop a line with a link from the recent activity. Python saves it.

The settings of a person are files beside the store, so two programs can write one of them. No change is lost:
- Both programs take the same lock file for a change, and each replaces the file whole.
- Python judges the call and writes the reply. The core makes only the change, and it refuses a file that is no longer the one that Python read. A file with one value, the time zone or the reporting detail, needs no such check, because a change replaces all of it.
- Python makes each change that the core refuses, or whose answer it does not hear. If the file differs after the core changed it, Python puts its own text there, unless another writer changed the file since.
- Python also makes the change when the config file or its folder is not there, or has another spelling than Python's own; when the involvement record has the earlier schema; when the file is a link, is too large or cannot be read; and when a lock stays taken.

Two commands need a note:
- `search_memory` with a deep context pack is measured apart from an ordinary search.
- `preserve_artifacts` counts its commit, not the transfer of the bytes.
