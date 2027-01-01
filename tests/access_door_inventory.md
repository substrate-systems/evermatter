# Access-door inventory

The action names below come from `commands.PRODUCT_COMMANDS`,
`operation_entries.OPERATIONS`, `edit_operations.OPERATION_MODELS` and the
typed schemas in `public_tools`. For grouped commands, `access_door_calls.declared()`
joins the registered argument roles to the fields each action takes. A registered
preview has its own entry even when it shares its action selector with a write.
The table describes the walk at the base revision and records what this change adds.
Page, row or file names inside arbitrary prose are outside this inventory.

| Command or public tool | Already asked | Added |
| --- | --- | --- |
| `ask_memory` / `search_memory` | `relation_of` | |
| `read_memory` / `read_page`, `read_guarded_note` | Page and unit reference, guarded note read | |
| `browse_memory` | Overview and folder list | |
| `remember` / `create_note`, `replace_memory` / `supersede_note` | Create with sources, supersede with old path or sources | |
| `create_guarded_note`, `supersede_guarded_note`, `set_guarded_note_status` | Create preview with sources, supersede preview with page or sources, set status with page | |
| `edit_memory` / `edit_note` | Replace text, batch replace, replace section or body, set tags, patch frontmatter, fill row, revert. Text replacement is also previewed. | |
| `observe_memory` | Add, insert, validate (including an existing unit), update, remove, supersede, assess, embed and move via the command matrix. Add also runs in the general page walk. | Separate remove, supersede, assess, embed and move previews. Typed `edit_note` remove, edit, supersede, assess and link, each with and without preview. A removal preview and commit on a visible unit with an incident edge from a closed page. |
| `manage_memory_file` | List, create, append, move (both ends, including preview), delete (file, folder and recursive), recover (all three path fields), propose reclassification, reclassify, revert reclassification, classify | Create, append and classify previews. The matrix now also distinguishes the move preview. |
| `query_dataset`, `read_media` | Dataset, audio, image, image batch, video and media preview | |
| `process_media` | Status, process, retry, reprocess, attach speech/readings, rename speakers | |
| `compile_source`, `review_memory` | Compile, provenance, evolution, compilation, plan progress, vocabulary question against a page | |
| `connect_memory` | Suggest links/relations, context and graph context (page and unit), inbound links (path and target), accept relation (path and ref) | |
| `record_memory` / `query_records`, `add_record`, `edit_record` | Describe, inspect, query, find title, validate, create, append, update, history, retract, discard, revise, rebaseline, save view, bulk upsert, import status with a collection | History, update and retract by the row's versioned ID. Import preview, import start and bulk upsert with a preserved source selector. |
| `plan_memory` / `query_plan_items`, `add_plan_item`, `edit_plan_item` | Inspect, query, validate, create, add, update, history, triage, revise, rebaseline | Update and triage by the item's versioned ID |
| `adopt_vault` | Scan, save manifest, copy as sources, compile selected | |
| `adoption_studio` | Start, status, select by include/exclude, apply only paths, work-item sources | Select overrides |
| `maintain_memory` | Structured-files preview, curation work item by paths or refs, curation relocate by pages, curation propose with edit and move steps | |
| `govern_memory` | Explain one page and simulate paths | |
| `approve_procedure` | Revoke and an approve call without its version | Approve with the version and quarantine by ref |
| `manage_faces` | Status for a page and paged status with visible samples and counts | |
| `transfer_artifact` / `download_files` | Single download, plus HTTP download and upload into a closed location | Batch download |
| `manage_packs` | Zip opening at the shared file reader | Preview, install and upgrade with a vault zip as source. Export with a collection or skill selection. |

`SKIPPED` in the fixture lists each registered argument outside the command
matrix. Some run in dedicated twin tests (for example import run selections and
inbound links). Others are only echoed, refused for the action, or name a client file,
an import proposal, a held save, a vocabulary question or a review entry in its own
namespace. Review entry actions include `review_memory` item, `review_item_context`
and `triage_memory` decision. The access walk does not seed identical review ledgers to
test these actions. Raw-original grants and entity creation with an origin have
dedicated tests outside this file.

Other schema inputs outside the registered path roles remain outside this walk.
They include pack install mappings, an episode's
`about` refs and input/prepare material, adoption proposal payloads, and curation's
destination folder or held-item/unit-reference repair.
Capture and preserve also accept client uploads or originals by custody identity.
`session_profile` and recall's workspace refer to folders of the host.
