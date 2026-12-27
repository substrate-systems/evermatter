# Loading the tools

Load only the tools needed for the current intent. With deferred discovery,
Claude Code can use `ToolSearch("select:search_memory")` for a lookup, then discover
`read_page` after selecting a hit. Other harnesses use their own tool discovery
or directly call already exposed tools; `select:` is not a portable requirement.
Do not preload the mutation/media catalogue for recall.

Use `read_instructions(profile="session", skill_contract=<metadata.skill_contract>)` once
when this session lacks the current `engagement` (including `envelope`) or active
capability information. Reuse it until policy, connection, adapter, or returned
vault configuration/registry state changes. Inspect the exposed `read_instructions` schema: if it lacks
`skill_contract`, request `read_instructions(profile='compact')` directly. Otherwise request session;
if the server rejects the session profile or argument, request compact once.
`session_profile_unavailable` marks compact fallback, not loaded session rules. The static skill
cannot tell you a user's current overrides. Generic MCP clients without this skill
obtain their portable operating contract from compact `read_instructions`.
Use only the tools this connection lists, even when a workflow names another.
Use `profile="diagnostics"` only when investigating compute, timing, reranking, or
retrieval configuration.
Never recommend an unavailable command: `available_product_tools` belongs to the
active adapter, identified by `active_capabilities.active_capability_sha256`;
the canonical MCP discovery fingerprint describes a different, full surface.

Name the row that matches the current intent and read that row's procedure **before doing the
corresponding work**, once per session unless it changes. When no row fits, answer without the table. For large reference manuals, read the relevant
operation or page-type section, not the entire catalogue. Paths are relative to this skill package: use the
harness's filesystem or bundled-resource reader. Do not bulk-load references.
If a required reference cannot be read, obtain the portable contract through
`read_instructions`; do not improvise a mutation whose rules remain unavailable.

| Current intent | Tools to discover as needed | Required procedure |
|---|---|---|
| Ordinary recall | `recall_context` for a turn with no prior context, then `search_memory` and `read_page`; `inspect_memory` for structure | The short recall loop below suffices |
| Filtered/unit/media recall, unresolved identities, dataset rows, or retrieval diagnostics | `search_memory`, `read_page` (`part="units"` lists unit ids), `inspect_memory` (`connections.*`, `media.*`, `dataset.query`) | [recall](recall.md) |
| Capture/compile/edit a conclusion or entity, connect or supersede knowledge | `create_note`, `add_observation`, `edit_note`, `supersede_note`, `save_source`, `inspect_memory` and `manage_memory` (`connections.*`) | [writing](writing.md); [mutation results](mutation-results.md) before any mutation |
| Preserve or retrieve original files, process media | `save_source`, `save_evidence`, `upload_files`, `cancel_uploads`, `download_files`, `inspect_memory` and `manage_memory` (`media.*`) | [tools](tools.md); [upload block](upload-block.md) to send a file; [mutation results](mutation-results.md) before any mutation |
| Save intent or observed events; interpret an ambiguous action | `query_plan_items`, `add_plan_item`, `edit_plan_item`, `query_records`, `add_record`, `edit_record`, `inspect_memory` | [Planning and Records](planning-records.md); [mutation results](mutation-results.md) before any mutation |
| Record what a conversation worked on, decided and left open | `save_episode`, `inspect_memory` (`episodes.*`) | [engagement](engagement.md); [mutation results](mutation-results.md) before any mutation |
| Learn from a context miss or source-backed feedback | Existing recall and governed write tools | [context learning](context-learning.md) |
| Bring a folder, ZIP or notes export into the managed root | `inspect_memory` and `manage_memory` (`imports.*`); on Cloud also `observe_transfer` and `transfer_memory` | [importing](importing.md); [mutation results](mutation-results.md) before any mutation |
| Review, adopt, audit, restructure, or maintain a vault | `list_review_items`, `decide_review_item`, `inspect_memory` and `manage_memory` (`review.*`, `curation.*`, `imports.*`, `maintenance.*`) | [vault care](vault-care.md); [mutation results](mutation-results.md) before any mutation |
| Infer/change vocabulary or schema | `inspect_memory` and `manage_memory` (`schema.*`) | [vocabulary](vocabulary.md), [writing](writing.md); [mutation results](mutation-results.md) before any mutation |
| Give maps topics, or file unfiled pages under topics | `list_review_items(queue="vocabulary")` topic-carrier items, then `manage_memory` (`schema.*`) with `subject="topic-carriers"` | [vocabulary](vocabulary.md), section "Topic carriers"; never edit pages one by one for this |
| Seed, change or curate the owner's standing goals and preferences (a profile page), bind a repository or folder to its project, or act on an upkeep item that says a profile may be out of date | `create_note`, `edit_note`, `add_observation`, `read_page`, `search_memory`, `manage_memory` (`schema.bind_project`) | [profiles](profiles.md); [mutation results](mutation-results.md) before any mutation |
| Configured governance policy, a reserved withhold notice, or approving a procedure | `inspect_memory` and `manage_memory` (`governance.*`, `session.*`, `access.*`, `procedures.*`) | [governance](governance.md); [mutation results](mutation-results.md) before any mutation |
| Follow, save or revise an owner skill | `read_page`, `search_memory`, `inspect_memory` and `manage_memory` (`files.create`), `edit_note` | [Owner skills](#owner-skills) below |
| Any other file, connection, maintenance or settings operation | `inspect_memory` and `manage_memory` | [tools](tools.md) |
