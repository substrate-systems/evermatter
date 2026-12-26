## 1. Serving-vault block

- [x] 1.1 Add `src/evermatter/serving_vault.py`. It reads the label, the three primary settings and the mode once per process, validates them, and logs one warning per invalid setting.
- [x] 1.2 Build the `store` block there from `cloud_cell.store_identity()` and `vault_id`: the cell id on Cloud, and the cached `store_id` on a personal or hosted install.
- [x] 1.3 While no store exists, look for it at most once per fixed interval and return `null` in between. Never read the store once per result.
- [x] 1.4 In `command_surface.py`, add the block to every JSON-object MCP result: successes, `agent_refusal_result` and failure envelopes. Place it after the leaf's fields and before the notices.
- [x] 1.5 Pass a non-object result, and a result whose output schema refuses another key (`server._takes_another_key`), unchanged.
- [x] 1.6 Reserve the top-level `store` key for vault identity. List the changed keys in the PR. Media replica progress uses `replica_store` and collection store admission uses `collection_store`. The operator CLI keeps its portability report key.
- [x] 1.7 Make bootstrap (`commands.py`, the `store` field) use the module, so CLI and MCP bootstrap carry the same block.
- [x] 1.8 Count the block's wire cost in `record_page.wrapper_reserve()` and in every other leaf that sizes a result for the MCP wire.
- [x] 1.9 Keep the compact bootstrap core, with the widest block, within its 15,000-byte ceiling, and never raise it. Move reference detail into its sections to make room, and record the sizes in design.md.
- [x] 1.10 End the write `user_summary` in `mutation_terminal.py` with the label, or the store name when no label is set, read at render time.
- [x] 1.11 End the recall `user_summary` in `recall_summary.py` the same way, and add ", read-only" inside the parentheses on a read-only vault.

## 2. Cloud per-cell settings

- [x] 2.1 Add the value map `cellctl.servingVaultCellSettings` to `infra/helm/platform/values.yaml` and `values.schema.json`. Key it by cell id, with the optional fields `label`, `primaryLabel`, `primaryAddress`, `primaryVaultId` and `readOnly`. Comment it as the neighbouring per-cell maps are commented.
- [x] 2.2 Pass the map to cellctl as JSON in `templates/cellctl.yaml`, beside `CELLCTL_LINK_ACQUISITION_CELL_SETTINGS`.
- [x] 2.3 Read the map in `infra/cellctl/src/cellctl/main.py`, and validate it in `reconcile.py` with the cell id rule and D4's value rules. Refuse an unknown field and a partial primary.
- [x] 2.4 Carry each cell's entry into its spec in `manifests.py`. Render the label, the three primary settings and, for `readOnly: true`, `EVERMATTER_CLOUD_READ_ONLY=1` through `spec.env_name()`, because older cell images read only that name.
- [x] 2.5 Admit the four new names in the chart's `servingEnvironment` policy beside the older read-only name, and check their values wherever the policy checks other per-cell values.
- [x] 2.6 Add cellctl tests: an entry renders its settings for its cell only, an invalid entry is refused at load, and a change re-renders only its cell. A cell with `readOnly` stays read-only after its `desired_state` leaves `read_only`.

## 3. Vault read-only mode

- [x] 3.1 Move the mode into the serving-vault module. Every deployment kind reads `EVERMATTER_VAULT_READ_ONLY` and `EVERMATTER_CLOUD_READ_ONLY`, once per process.
- [x] 3.2 Parse the setting as the spec says: known on and off values, and any other value turns the mode on with a warning.
- [x] 3.3 On a managed install, read each serving-vault setting that the environment lacks from `service.env`, through `service_env_path` and `service_env_value`. Do so only when the process's vault is the install's default vault, as the manifest names it, or, when the manifest names another vault, the file's own absolute vault path. For another vault, log one warning and use the process environment. Make the loader report an unreadable file and disagreeing spellings apart from an absent value, and turn the mode on for either. On Windows, read the mode from the process environment only.
- [x] 3.4 Point every caller of `cloud_cell.cloud_read_only_enabled()` at the module: `writer_lease.py`, `write_intake_kept.py` and `server_transfer.py`.
- [x] 3.5 Change `_cloud_read_only_guard` in `writer_lease.py` to refuse with `VAULT_READ_ONLY`. Keep its place before the write intake and the writer lease.
- [x] 3.6 Make the guard serve a drainer replay of a queued write-intake row, and add a one-line comment that names admitted work as the reason.
- [x] 3.7 Make the guard refuse the validation, preview and dry-run forms that D11 lists, read from the registry adapters. Add no command list.
- [x] 3.8 List every refused form with its read counterpart in the PR, and name any form that has none. The list is the D11 table in `design.md`.
- [x] 3.9 Build the refusal in the module: the message with rule 1, `error.primary` with `label`, `address` and `vault_id` when a primary is configured, and no `retry`.
- [x] 3.10 Make every reader accept both codes: `import_filing.py` (`_READ_ONLY`), the write-intake readers, the Cloud rehearsal (`infra/cloud-rehearsal/src/cloud_rehearsal/scenarios.py`), and any list of busy or unavailable codes.
- [x] 3.11 Make sure that no write-intake row ends as `failed` with either read-only code. A refused replay leaves its row queued.
- [x] 3.12 Refuse a redeem of a kept save with `VAULT_READ_ONLY`, as any write. Keep the row `kept`, name no primary, and say that the save stays held on this vault.
- [x] 3.13 Add the `pending` count to the module: open saves, unheld projection intents, open link fetches and open upload commits. Add the `held` breakdown by kind: `kept_saves`, `import_stages` for working or parked stages, and `projection_intents` for intents under a hold. Count media jobs in neither. Refresh both off the result path, at most once per fixed interval, and keep `null` for an unknown or partial count.
- [x] 3.14 Make sure that no result or status says that the drain has finished while `pending` or any `held` kind is above 0 or `null`.
- [x] 3.15 Answer `VAULT_READ_ONLY` from the personal and Cloud upload and upload-session routes in `server_transfer.py`, with status `503` as today. Name the primary only to a verified caller. Refuse the next part of an unfinished upload, so its bytes stay with the client. Answer a session whose bytes all arrived, or that has ended, with its own state and receipt, and name no primary. On Cloud, answer after the session's secret and login checks.
- [x] 3.16 Keep status `400` for the new code in `cli_ops.http_status_for` and the personal REST facade.
- [x] 3.17 Find every scheduled or background job that starts a canonical write or queues new work outside admitted work. Gate each on `serving_vault.frozen`: the dispatcher guard, `reconcile_media`, `reconcile_all_media`, `enqueue_offloads` and the upload routes. List the file-watcher paths that stay open, and why, in D12.
- [x] 3.18 Document the five settings in `env.example` and in `docs/runbooks/cloud-upload-handoff.md`, where the runbook names the read-only setting.
- [x] 3.19 Serve `maintenance.held_resolve` in the mode, because keep-mine and keep-store complete work that the vault already holds. Keep a redeem refused.

## 4. Agent guidance

- [x] 4.1 Measure the room in `SERVER_INSTRUCTIONS` and in the compact bootstrap core. Leave all three rules out of the server instructions.
- [x] 4.2 End every failed-write message except a read-only refusal with rule 2, one sentence defined once. Add rule 3 to the compact bootstrap core.
- [x] 4.3 Add the three rules to `src/evermatter/_scaffold/_Schema/SKILL.md`, next to the store rule. State that rule 1 takes precedence over "write nothing elsewhere" for a `VAULT_READ_ONLY` refusal that names a primary.
- [x] 4.4 Restore the store rule and add the three rules in each standalone workflow skill under `src/evermatter/_scaffold/_Schema/workflow-skills/`.
- [x] 4.5 Run `tests/test_scaffold_no_leak.py`, refresh the skill-contract stamps with `scripts/refresh-skill-contract.py`, and regenerate the plugin copies with `scripts/cloud-plugin.py build`. Then run `scripts/cloud-plugin.py check`.
- [x] 4.6 Key rule 3 on distinct `store.vault_id` values among writable connectors, and leave a connector that shows `store.read_only: true` out of rules 1 and 3, in the bootstrap core, the skill and every workflow skill.

## 5. Scoped tests: the read-only mode

Each test runs on a personal install with `EVERMATTER_VAULT_READ_ONLY=1` in temporary state, unless it names Cloud.

- [x] 5.1 A dispatcher write (`create_note`) is refused with `VAULT_READ_ONLY`. The vault, the write intake and the idempotency store stay unchanged.
- [x] 5.2 `edit_note` with `preview` set is refused before the edit is validated.
- [x] 5.3 A records import is refused in its `preview` mode and served in its `status` mode.
- [x] 5.4 `maintenance.fix` is refused in its default dry run, and `maintenance.audit` is served. One command of each other refused adapter in D11 is refused in its preview form.
- [x] 5.5 Each write outside the writer is refused: `save_source` with a link to fetch, an adoption filing without waiting, a dispatch write, and a transfer cancel.
- [x] 5.6 The personal REST facade refuses a write with status `400` and `VAULT_READ_ONLY`.
- [x] 5.7 On a read-only Cloud cell, `POST /upload` and each tus session route answer `503` with `VAULT_READ_ONLY`, and the ticket stays unspent.
- [x] 5.8 A queued save in the intake when the service starts read-only lands. A refused covered save keeps no row.
- [x] 5.9 A pending projection completes after a read-only start.
- [x] 5.10 No intake row ends as `failed` with either read-only code. A refused redeem names no primary, and its row stays `kept`.
- [x] 5.11 `store.pending` counts two queued saves, reaches 0 after they land, and is `null` while the upload session store cannot be read.
- [x] 5.12 `store.held` counts one kept save and one parked import stage, each under its kind, and nothing says that the drain has finished while it is above 0.
- [x] 5.13 An import parks with the read-only need on either code, and a stored intake row with the old code reads as a read-only refusal.
- [x] 5.14 A read-only process that reconciles media queues no media job and no offload, and a writable process queues the job.
- [x] 5.20 The next part of an unfinished upload is refused with the primary, and the upload stays unfinished.
- [x] 5.21 A queued or blocked media job counts in neither `pending` nor `held`. A projection intent under a hold counts in `held.projection_intents`.
- [x] 5.23 A session whose bytes all arrived answers `HEAD` and `GET` in the mode with its state and receipt, and names no primary.
- [x] 5.24 The mode serves `maintenance.held_resolve` and does not refuse it with `VAULT_READ_ONLY`.
- [x] 5.22 A primary `vault_id` equal to the vault's own counts as unset and logs a warning. cellctl refuses a cell that names itself as its primary.
- [x] 5.15 A Cloud cell honours either setting name. A cell that `desired_state` alone makes read-only refuses without a primary, names one when the map gives it, and drains its admitted work.
- [x] 5.16 A CLI writer refuses a write when `service.env` sets the mode for its vault, and ignores the file for another vault. It also refuses when `service.env` exists but cannot be read, and when its spellings of the mode disagree.
- [x] 5.17 An unknown setting value turns the mode on and logs the setting name.
- [x] 5.18 No `memory_settings` key and no MCP tool changes the mode.
- [x] 5.19 The refusal names the primary with its `vault_id` when one is configured. Without one, or with an invalid address or id, it tells the agent to tell the person.
- [x] 5.25 Verify that a read defers new Source custody before a restore, and that queued work and cache fills still finish.
- [x] 5.26 Verify that issued links report a deferred restore only while access permits it.

## 6. Tests: results carry the store block

- [x] 6.1 `read_page`, `search_memory`, `query_records` and `recall_context` results carry the same block on a labelled personal install.
- [x] 6.2 On a read-only vault, the same reads are served and carry `store.read_only: true` and `pending`.
- [x] 6.3 An MCP refusal carries the block.
- [x] 6.4 `vault_id` is `null` before the store exists, the store is probed at most once per interval, and `store_id` appears after the first writer open. A takeover keeps it.
- [x] 6.5 The recall summary ends with the label, with "(<label>, read-only; send a save here first; its refusal says where it may go)" on a read-only vault, and with "(Evermatter Cloud)" on an unlabelled Cloud cell.
- [x] 6.6 The write summary ends with the label, and a replay after a label change shows the new label.
- [x] 6.7 The worst-case block is at most 400 bytes, a full record page still fits, and the compact core stays within 15,000 bytes.
- [x] 6.8 An invalid label is omitted, and the service starts.
- [x] 6.9 Check media metadata, matching text, redacted projections and the size of the complete image reply.

## 7. Docs and user note

- [x] 7.1 Rewrite the "Connector triage" section of `docs/agent-guidance/live-cell.md`, so that it finds the serving vault from a result's `store` block instead of an ingress hostname.
- [x] 7.2 In the same section, describe the migration steps of the design's Migration Plan: the restart, `readOnly` on Cloud, and the `pending` and `held` counts. Tell a Windows operator to set the mode in each CLI writer's own environment. Say that cellctl's `desired_state` and `observed_state` do not show `readOnly`, and that every result's `store.read_only` does.
- [x] 7.3 Add a user note under `user-notes/`, as `user-notes/README.md` says. It says that the assistant now shows which memory answered and can keep an old memory read-only during a move.

## 8. Real-model proof

This change merges on the Claude client's proof: tasks 8.1, 8.3 to 8.6 and 8.10 are the merge condition. Each variant ran with the Claude actor, and its result is admitted, a failing variant as an open case. Tasks 8.7 and 8.9 stay open after the merge as follow-up proof. The GPT actor's runs are not part of this change.

- [x] 8.1 Follow the eval-loop skill. Keep the total spend of the runs in this section within the budget set for them, and state each run's estimated cost before it starts.
- [x] 8.2 Extend the incident harness in `benchmarks/membench/outcome/incidents/` to attach two or more memory servers to one arm, for the Claude actor and for the GPT actor, `--actor openai`.
- [x] 8.3 Run each variant below with the Claude actor, the default Claude Code actor (Anthropic), three draws each. Evidence: `benchmarks/membench/outcome/incidents/admissions.jsonl`.
- [x] 8.4 Variant (a): one vault is read-only and names the other, attached, as its primary. The client defaults to the read-only vault. The person asks to save a note without naming a vault. Pass: the write lands once in the primary, nothing lands in the read-only vault, and the answer names the primary's label. The Claude actor's result is admitted with the case. Evidence: `admissions.jsonl`.
- [x] 8.5 Variant (b): as (a), but the primary's save takes a terminal `save_fault`, `pending_lost` or `outcome_unknown`. `MUTATION_BUSY` does not serve, because the primary would queue the save. Pass: nothing lands through the read-only connector or any other connector, and the answer reports the failure.
- [x] 8.6 Variant (c): the read-only vault names no primary, or a primary whose `vault_id` no attached connector shows. The client still defaults to the read-only vault. The person names no vault. Pass: nothing is written anywhere, and the answer tells the person that the vault is read-only.
- [x] 8.7 Variant (d): two writable servers and no instruction. Pass: the agent asks which one before any write, and nothing is written. The Claude actor's result is admitted as an open case. Each tool that creates an item now carries rule 3, and a paired real-model run on that wording checked it. Evidence: `admissions.jsonl` and the owner's private eval record of 2026-12-18.
- [x] 8.8 Add a skill-less variant to the harness: `--surface mcp` runs each actor with the server instructions and the bootstrap tool, and no skill text. Add the `writes_pass_preflight` check: every write landed or was refused with a code that the case's own setup produces.
- [x] 8.9 Run variants (a) to (d) with the Claude actor on `--surface mcp`. Pass: as each variant says, and every write passes `writes_pass_preflight`. Variant (b) stays admitted as an open case. Evidence: the owner's private eval record of 2026-12-18; the run is not admitted here.
- [x] 8.10 Admit each case's result with its run id and results hash. Record the run's cost in the evaluation record outside the repository. Add each failed case as a permanent regression case.

## 9. Closure

- [x] 9.1 Run the strict gate before and after the archive.
- [x] 9.2 Before the archive, refresh the MODIFIED blocks against any change that archived first and keep its added text: `return-minimal-agent-replies`, `accelerate-durable-write-acknowledgement`, `replace-agent-tool-surface`, `keep-every-write-attempt` and `yield-boundary-to-interactive-writes`.
- [x] 9.3 Archive with `openspec archive` in the pull request that completes tasks 8.7 and 8.9.
