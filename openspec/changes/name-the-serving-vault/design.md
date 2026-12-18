## Context

- `cloud_cell.store_identity()` returns `kind` and `name` by deployment kind only: "personal Evermatter", "Evermatter Hosted" or "Evermatter Cloud".
- `mutation_terminal` appends that name to the write `user_summary`. Bootstrap carries it as `store` in the session, full, diagnostics and `section=all` payloads.
- No read, recall, search, records or error result names the store.
- `cloud_cell.cloud_read_only_enabled()` reads `EVERMATTER_CLOUD_READ_ONLY` with no deployment check.
- `_cloud_read_only_guard` in `writer_lease.py` wraps `invoke_command` and refuses with `CLOUD_CELL_READ_ONLY`. It runs after the provenance decorator and before the busy-write intake.
- The guard lets through every invocation that `commands.invocation_is_read_only` classifies as a read. That classification includes the validation, dry-run and preview forms of write commands, so those forms pass today.
- A kept write-intake row holds a refused save for the person to redeem or discard. A redeem dispatches the kept call, with the person's overrides merged, through `invoke_command`.
- A drainer replay of a queued write-intake row runs through `invoke_command`. The guard therefore refuses it in the mode today, and the drainer ends the row as `failed`.
- `write_intake_kept.capture` keeps no row while the mode is on, and the kept-schema upgrade at start skips a read-only vault.
- The write intake, import filing and the upload routes also read the mode. Import filing matches the code and parks with the `read_only` need. The upload routes answer `503` with the code in a JSON body. The dispatcher and the personal REST facade answer `400`.
- Write-intake rows can store `error_code='CLOUD_CELL_READ_ONLY'`.
- No status counts the admitted work that has not landed. The write intake's drainer counts its open saves, the media job store counts jobs by state, and the projector holds queued intents. An export drains the projector itself and writes a drained-export proof.
- cellctl renders `EXOMEM_CLOUD_READ_ONLY=1` from `desired_state='read_only'`, through `spec.env_name()`.
- `desired_state='read_only'` is also the state of a past-due cell, and the entitlement sweep can overwrite it. The operator runbook therefore forbids a direct `read_only` change as a durable maintenance override.
- cellctl already carries per-cell settings from Helm values: `linkAcquisitionCellSettings` is a map keyed by cell id, and `facesHostedCellIds` and `dedicatedCellIds` are lists of cell ids. The chart passes each one to cellctl as JSON, cellctl validates the cell ids, and the chart's serving-environment policy names each setting that cellctl renders.
- `model_env` is an allow-list: `MODEL_ENV_KEYS` in `manifests.py` names the only settings that it may carry.
- The collection store keeps `store_id`, a UUID, and `instance_id` in `store_meta`. A takeover or adoption keeps `store_id` and mints a new `instance_id`. The first writer open creates the store. A cell id is 16 base32 characters.
- A managed install keeps its settings in `service.env`. The hooks read it through `service_env_path` and `service_env_value`. `service_env_value` returns an empty value both for an unreadable file and for spellings that disagree. `service_env_path` returns no path on Windows.
- The MCP seam in `command_surface.py` adds the service, disk and update notices to every JSON-object result, by copy. A list result passes unchanged. `agent_refusal_result` sends every MCP refusal through the same seam.
- The published public tools declare no output schema, so `server._takes_another_key` accepts another key on them. `search_memory` returns an object through `_agent_search_reply`.
- `record_page.wrapper_reserve()` reserves the bytes that the MCP wrapper adds after a leaf returns.
- The server instructions sit close to their bound. `conversation-aware-activation` bounds them at 900 characters and forbids raising the bound.
- The compact bootstrap core has a 15,000-byte ceiling that the tests forbid raising. At `maximal` on `claude-code`, its leaf already sits close to that ceiling, so the store block must fit in the room left.
- The only specification of the mode is an ADDED requirement in the active change `adopt-exomem-cloud-plain-cells`, capability `cloud-cell`. That change keeps live-deployment tasks open, and no canonical `cloud-cell` spec exists.

## Goals / Non-Goals

Goals:

- Every MCP result says which vault served it, and two vaults of one kind can be told apart.
- An operator can make any vault refuse new writes, and the refusal tells the agent where to write instead.
- Work that a vault admitted before the mode began still lands, and a read shows how much is left.
- The agent receives one consistent set of rules for several memory connectors.

Non-goals: sync between vaults, a new role or vocabulary set, a change to which server a client connects to, rename work, and owner self-service for the label and the read-only switch. On Cloud, only the platform operator sets them; a self-service path is deferred.

## Decisions

### D1. The key stays `store`

Bootstrap and the shipped skill already name `store`, and a second key would give one thing two names.

### D2. The block shape

```json
{"kind": "personal", "name": "personal Evermatter", "vault_id": "0f8fad5b-d9cb-469f-a165-70867728950e", "label": "Home notes", "read_only": true, "pending": 2, "held": {"kept_saves": 1, "import_stages": 0, "projection_intents": 0}}
```

- `kind` and `name` keep their current values and source.
- `vault_id` is a string, or `null` while no store exists.
- `label` is present only when the operator sets a valid label.
- `read_only`, with the value `true`, `pending` and `held` are present only while the vault serves read-only. D12 defines `pending` and the kinds of `held`.

Absent fields keep the common block small, and a reader never has to interpret a `false` or an empty label.

### D3. Where `vault_id` comes from

- On Cloud, `vault_id` is the cell id from `EVERMATTER_CLOUD_CELL_ID`. Cloud identifies a tenant by its cell.
- On a personal or hosted install, `vault_id` is the collection store's `store_id`. A takeover or an adoption keeps it, and `instance_id` changes on both.
- The process reads `store_id` once and caches it, because a store never changes it.
- While no store exists, `vault_id` is `null`. The process looks for the store at most once per fixed interval, never once per result, and results in between carry `null`. The block never invents an id, because a made-up id that changes later is worse than a visible gap.

A copied vault shares `store_id` with its source, so the operator label is what tells a copy apart during a migration. Two copies that share a `store_id` are not supported as two serving writers: rules 1 and 3 key on `vault_id` and cannot tell them apart. The risks name this.

### D4. Where the label and the primary come from

Every deployment kind reads the same five operator settings. Each `EXOMEM_` spelling works through `env_compat`.

| Setting | Meaning | Valid value |
|---|---|---|
| `EVERMATTER_VAULT_LABEL` | The name this vault shows | One line of 1 to 40 characters, with no control or format character |
| `EVERMATTER_PRIMARY_VAULT_LABEL` | The label of the vault that takes writes | Same rule as the label |
| `EVERMATTER_PRIMARY_VAULT_ADDRESS` | The MCP address of that vault | An absolute `http` or `https` URL of at most 200 printable ASCII bytes, with no space, quote, backslash, user information, query or fragment |
| `EVERMATTER_PRIMARY_VAULT_ID` | The `store.vault_id` of that vault | A UUID or a cell id |
| `EVERMATTER_VAULT_READ_ONLY` | The mode, beside the older `EVERMATTER_CLOUD_READ_ONLY` | D9 |

- An invalid label is omitted. An invalid primary counts as not configured. In both cases the service starts and logs one warning that names the setting. A display setting must not stop the memory service.
- The primary counts as configured only when its label, address and id are all valid. The agent finds the primary's connector by its `vault_id`, because two connectors can show the same label. The label and the address tell the person which vault it is.
- The address rule refuses every character that JSON escapes. The size bound in the result-size table therefore holds for every valid address.
- A primary whose `vault_id` equals this vault's own `vault_id` counts as unset, and the service logs one warning. Rule 1 would otherwise send the refused call back to this read-only vault.

### D5. A Cloud cell takes its settings through cellctl

A Cloud cell reads the label and the primary from the same settings. On Cloud, the operator is the platform operator. cellctl renders the settings from its private deployment values, through the path that per-cell settings already use:

1. The chart defines one value map keyed by cell id, `cellctl.servingVaultCellSettings`. The public chart's `values.yaml` keeps it empty, and the platform operator sets the entries in its private deployment values. Each entry holds `label`, `primaryLabel`, `primaryAddress`, `primaryVaultId` and `readOnly`. Each field is optional, and the three primary fields come together.
2. The chart passes the map to cellctl as JSON, as it passes `linkAcquisitionCellSettings`.
3. cellctl validates the map when it loads its settings. It refuses a key that is not a base32 cell id, an unknown field, a partial primary, a value that breaks D4's rules, and a primary vault id equal to the entry's own cell id.
4. cellctl renders each entry into that cell's environment through `spec.env_name()`. `readOnly: true` renders `EVERMATTER_CLOUD_READ_ONLY=1`, because a cell image older than this change reads only that name.
5. The chart's serving-environment policy admits the four new names beside the older read-only name.

- Only the platform operator edits the deployment values. A tenant request, a gateway header and a cell owner's setting cannot set them, because a label that a request sets would let any caller rename a vault.
- A change re-renders only the cells whose settings change, and the new environment restarts their pods. The runtime reads the settings once per process, so a restart is the only way a change takes effect.
- `readOnly` is the operator's switch for a cutover and a rollback. `desired_state='read_only'` cannot serve: billing also sets it for a past-due cell, and the entitlement sweep can overwrite it.
- cellctl's `desired_state` and `observed_state` do not show the `readOnly` switch. Every result's `store.read_only` shows it, so the runbook tells the operator to read that instead.
- A past-due cell keeps refusing through the older setting, and drains its admitted work as D12 says. Its refusal names no primary unless the map gives the cell one.
- This changes what a past-due cell does with its queue. Before this change, the guard refused the drainer's replays and the media worker's writes, so those rows failed. Now its queued saves and media jobs land.
- cellctl refuses an invalid entry at load. The operator sees the refusal at deploy time, and an unrefused entry reaches the cell already valid. The runtime still validates every setting, because a personal install has no cellctl.

### D6. One module owns the serving vault

A new module, for example `src/evermatter/serving_vault.py`, owns the settings, the block, the mode, the pending count and the refusal.

- `cloud_cell.store_identity()` keeps `kind` and `name`.
- Bootstrap, the result seam, `mutation_terminal`, `recall_summary`, the dispatcher guard, the write intake, import filing and the upload routes all call the module.
- The module puts each rule in one place, and keeps the label and primary out of `cloud_cell`, which is about Cloud.

### D7. The result seam adds the block

- `command_surface` adds the block to every JSON-object result of a public or an internal tool: successes, MCP refusals and failure envelopes.
- The block follows the leaf's fields and comes before the service, disk and update notices. It never leads, because `user_summary` and an `activate_context` packet's `positions` lead.
- The result layer replaces a leaf's top-level `store` key with the serving vault. Media replica progress in `process_media` and `change_media` uses `replica_store`. Collection store admission returns the result of opening an in-sync store under `collection_store`. The operator portability report keeps `store` because only the CLI serves that report.
- A result that is not a JSON object passes unchanged, as the notices do today. A tool whose output schema refuses another key also passes unchanged.
- The public tools declare no output schema, except `recall_context`, whose object schema accepts another key. Their leaves return the dispatcher's objects, so these gaps cover only internal tools.
- Bootstrap builds the same block inside its leaf, so CLI bootstrap carries it too. Over MCP the seam replaces it with an identical copy.

- The block is not one of a command's reply fields. A rule that a reply holds exactly its closed fields, such as the guarded note writes' rule, governs the leaf's reply, and the seam adds the block after it.
- A leaf's `budget.serialized_chars` measures the leaf's reply. The block and the notices come after that measurement, so the field does not count them.

The block is scoped to MCP results. REST and CLI results other than bootstrap stay unchanged, because the confusion comes from several MCP connectors in one client.

### D8. The vault name in `user_summary`

- The write summary and the recall summary end with the label in parentheses, or the store name when no label is set. The label is the name that the person chose to tell vaults apart.
- A recall from a read-only vault ends with "(<label or name>, read-only; send a save here first; its refusal says where it may go)". A real-model probe showed an agent that read `store.read_only` give up without writing, so it never saw the refusal that names the primary. A later run showed agents that read the primary's label route by name and skip the refusal and the store check, and read "takes no new saves" as "use the other one". The suffix therefore sends the save to this vault and leaves naming the primary to the refusal.
- The reporting rule tells the agent to include that name when it confirms a save. Agents can otherwise omit a parenthetical label.
- The suffix never adds a sentence, so the recall summary keeps its sentence limit.
- Both are read at render time from configuration, never from a stored terminal. A replay repeats the stored sentence and shows the current label in the parentheses.

### D9. Only the operator sets the mode

- Every deployment kind reads `EVERMATTER_VAULT_READ_ONLY` and the older `EVERMATTER_CLOUD_READ_ONLY`. Either one set to on turns the mode on.
- cellctl keeps rendering only the older name from `desired_state`. A cell owner cannot set either name: `model_env` admits only the names in `MODEL_ENV_KEYS`, and that allow-list names neither.
- On a managed install, a process whose environment lacks a setting reads it from `service.env` through the hooks' loader, when its vault is the install's default vault. The install manifest names that vault. The file's own absolute `EVERMATTER_VAULT_PATH` names it too: a manifest written before a rebind still names the old vault, so the file's mode then covers both vaults. After every run that passes its checks, `install-service.sh` sets the manifest's `vault_root` to the vault it serves when the manifest's target is this service, so a rebind that failed once and was resumed moves it too. A manifest that names another address waits for the next upgrade, so it never pairs one service's address with another's vault. An older release's rebind or a hand edit can still leave it stale until the next upgrade. An in-process CLI writer therefore refuses new writes as the service does.
- A CLI process for another vault, as the manifest and the file name it, logs one warning and uses its own environment, because the file describes the managed vault only. When the manifest names another vault and the file cannot name its own (unreadable, a conflict, or a relative path, which each reader resolves against its own working directory), the process does not hold, and its warning says the file cannot say which vault it serves. The manifest is positive evidence: it names the vault the file describes, and that vault stays held. A missing manifest is no evidence, so the next bullet holds every writer instead.
- When the manifest names no vault, because it is missing, unreadable or without `vault_root` (which `upgrade.sh` writes; `install-service.sh` only moves an existing one to the vault it serves), the file's mode still holds for every CLI writer and no other setting is read. Refusing a write on another vault costs less than taking one on a vault being moved. The warning names the file and says to restore the manifest's `vault_root` or set the mode to 0 in the process environment.
- The file's vault path never narrows the hold. A checkout install's working-directory `.env` overrides it, and macOS never reads the file, so it can name a vault the service no longer serves.
- The fallback fails closed for the mode. When `service.env` exists but cannot be read, is a link whose target is gone, or its spellings of a mode setting disagree, the process turns the mode on and logs a warning that names the file and the settings that clear the hold: both spellings when the file cannot be read. A writable vault that refuses one CLI write costs less than a read-only vault that takes one. The label and the primary still fail soft. The loader therefore reports an unreadable file and a disagreement apart from an absent value.
- Known limit: a config folder that is a dangling link, or that this process cannot open, hides the manifest as well as the file. The process then reads no file and its mode stays off. Unlike a missing manifest beside a file that is there, nothing here shows that a file exists, so the reader does not hold on a guess. A folder it cannot open still logs one warning that names the file.
- On Windows, `service_env_path` returns no path. A CLI process there reads the mode from its own environment only, and the docs tell the operator to set it there.
- The service reads the mode once per process, so a switch takes effect at the next start. D12 depends on this.
- No MCP call, `memory_settings` key, REST route or vault file sets the mode. The agent is the party that the mode restrains.
- `1`, `true`, `yes` and `on` turn the mode on. `0`, `false`, `no`, `off`, an empty value and an absent setting leave it off. The comparison ignores case and surrounding space.
- Any other value turns the mode on and logs one warning that names the setting. Today such a value leaves the vault writable, and during a migration a typo would split writes across two vaults. That costs more than a refused write that the warning explains. cellctl renders only `1`, so Cloud behaviour does not change.

### D10. The refusal and its code

- New refusals carry `VAULT_READ_ONLY` on every deployment kind.
- Every reader in this repository treats `CLOUD_CELL_READ_ONLY` as the same refusal: import filing, the write intake, the Cloud rehearsal, and any list of busy or unavailable codes. Stored rows keep the code they hold.
- HTTP statuses do not change. The dispatcher and the personal REST facade answer `400`, and the upload routes answer `503`.
- The MCP refusal follows the existing refusal shape. `error.message` says that nothing was saved and names this vault. `error.primary` holds `label`, `address` and `vault_id`.
- With a primary, the message states rule 1 for that `vault_id`. Without one, it tells the agent to tell the person and write nothing elsewhere.
- The refusal carries no `retry`, because a retry at this vault cannot succeed.
- The refusal carries rule 1 itself, so an agent without the skill still learns the rule at the moment it applies.
- A redeem of a kept save is refused like any new write, and the row stays kept. The refusal names no primary and says that the save stays held on this vault, because the save's refs and held bytes mean nothing on another vault. `held` keeps the save visible, and Migration Plan steps 3 and 7 deal with it.
- The upload routes answer `503` with a JSON body that carries the code. They name the vault's label and the primary only to a verified caller: after the credential or session-secret check, never on a ticket whose proof only its claim checks.

Example message: "Nothing was saved: Archive vault is read-only. Send this same call once, only through the memory connector whose results show store.vault_id 1b4e28ba-2fa1-11d2-883f-0016d3cca427 (Home notes) and not store.read_only. If no connector shows it, tell the person and write nothing elsewhere."

### D11. What the mode refuses and serves, per selector value

The guard keeps its place in the decorator chain, before the write intake, the writer lease and any vault access. It reads the registry's selector adapters, which are a closed set, so the rule adds no command list. Validation must reject every write that commit would reject: a passing preview followed by a refused commit wastes the agent's work and misleads it.

| Form | Example | In the mode | Read counterpart |
|---|---|---|---|
| A command or selector value that the registry marks as a read | `read_page`, `schema_memory` `inspect` | Served | Itself |
| `validation` and the `validate_only` forms of `edit_memory`, `remember` and `replace_memory` | `edit_note` with `preview` | Refused | `read_page` reads the current page |
| The `preview` mode of `import-conditional` | records import `preview` | Refused | `query_records` and records `inspect` read the collection |
| The `status` mode of `import-conditional` | records import `status` | Served | Itself |
| The dry runs of `dry-run-default` and `dry-run-opt-in` | `maintenance.fix` without `dry_run` | Refused | `maintenance.audit` lists the findings |
| The non-applying form of `apply-conditional` | `maintenance.tag-variants` without `apply` | Refused | `maintenance.audit` lists the findings |
| The `structure-preview` selector values: `plan_memory` `validate`, `record_memory` `validate`, `observe_memory` `validate`, `schema_memory` `preview` | `plan_memory` with `validate` | Refused | `plan_memory` `inspect` and `query`, `record_memory` `describe`, `inspect` and `query`, and `schema_memory` `inspect` read the current state |
| The curation `preview` action of `maintain_memory` | `maintain_memory` curation with `preview` | Refused | The curation `status` action reads the run, and `work-item` reads the queue |
| The non-writing forms of `save-conditional` and `question-conditional` | `schema_memory` `infer` without `save` | Served | Itself |
| Any write, and any call that writes outside the writer | `create_note`, `save_source` with a link | Refused | None needed |

- The maintenance reports that run as a dry run by default are refused. Each one returns a plan that only its write consumes, and a read-only vault cannot take that write. `maintenance.audit` stays served, so the findings stay readable.
- An import preview is refused for the same reason. The agent previews an import at the vault that will take it.
- `infer` and the vocabulary question stay served. Their output is an analysis that stands on its own, and no plan of theirs binds a later write.
- A selector value that the registry marks as a read is served, whatever its name, for example `collections-cutover`. The registry stays the one classification.
- The registry marks each `structure-preview` value as data, in `_SELECTOR_ADAPTERS`, and the curation previews in `curation.PREVIEW_ACTIONS`. The guard reads both; it holds no command list.
- A refusal of a call that acts on state held only on this vault names no primary: a redeem of a kept save and a cancel of held uploads. The refusal says that the item stays held here.
- The table gives a read counterpart for each refused preview. A write needs no read counterpart.

### D12. The mode freezes new work, then drains admitted work

The mode refuses work that the vault has not yet admitted. Work that the vault admitted before the mode began completes and lands:

- rows already queued in the write intake;
- pending projections;
- open link fetches, which a writable process accepted;
- upload sessions whose bytes all arrived, which the service commits when it resumes them.

The service reads the mode once per process, so a read-only process admits nothing. Every queued item therefore came from a writable process, before the switch.

- An upload whose bytes had not all arrived is not admitted work. Its next part gets the `VAULT_READ_ONLY` answer, which names the vault's label and the primary only to a verified sender, and the bytes stay with the client.
- An upload session whose bytes all arrived, or that has ended, is admitted work. It answers `HEAD` and `GET` with its own state and receipt and names no primary. Only a session that still waits for bytes gets the refusal.
- The dispatcher guard serves a drainer replay of a queued row: the replay is the end of an admitted save, not new work.
- `capture` keeps no row in the mode, as it does today, so a refused write leaves the intake unchanged.
- No write-intake row ends as `failed` with either read-only code. A redeem of a kept row is a new write, so the mode refuses it, and the row stays `kept`. A drainer replay that meets the refusal through another path leaves its row queued.
- Kept saves, import stages that are working or parked, and projection intents under a hold are held, not drained. They wait for a person or the operator, and no process finishes them on its own.
- The resolution of a held item, keep-mine or keep-store through `maintenance.held_resolve`, completes admitted work, so the dispatcher guard serves it. Both versions of the item are already on this vault. A redeem stays refused, because it dispatches the kept call again with the person's overrides.
- A resumed link fetch and an upload commit run as admitted work, because a writable process accepted each one. The guard serves them through a context mark. For a queued media job the ledger binds its running claim to its own original and records the first custody marker in one transaction.
- Media jobs are derived work, outside the drain. A queued job may still run in the mode, and nothing waits for it. The destination derives each binary again and keeps each completed sidecar, as the next paragraph shows.
- Derived and machine-local state may change, for example search indexes, caches and usage counts. Reads need them, and they do not travel with a migrated vault.
- The mode governs Evermatter's own processes only. An editor or a file sync that writes the vault folder directly is outside it.

One rule, `serving_vault.frozen`, decides what a read-only process may start: new work is refused unless it is a drainer replay or admitted work. These paths check it:

- the dispatcher guard;
- a restore that needs a new canonical Source copy. The service checks before starting a background restore and before reserving custody. Local reads and ordinary cache fills still work. In read-only mode each drain tick checks one batch and resumes after its last candidate. An authorised caller receives `MEDIA_RESTORE_READ_ONLY` when custody must wait. A download returns HTTP 409 without a retry timer only when the service can confirm current access without the original. Otherwise the file still looks missing. The notice check resolves the configured vault path once before it compares originals with it, because the service keeps that path as configured and it can run through a symlinked folder.
- discovery of images that lack a vector. A writable process resumes discovery at its next scan.
- media reconciliation, `reconcile_media` and `reconcile_all_media`, which queues no media job in the mode. The file watcher, the start-up pass and the reconcile command reach it, and an explicit reconcile is refused with `VAULT_READ_ONLY`;
- offload queuing, `media_store.enqueue_offloads`, because an offload moves an original out of the vault;
- the upload routes, for every request that would take new bytes.

A writable destination derives every binary that has no sidecar. `media_processing.reconcile_all_media` walks every governed binary from a saved cursor (`src/evermatter/media_processing.py:870-873` and `919-920`). A binary without a sidecar needs reconciling (`media_processing.py:1040-1041`). So does a pending sidecar with no job in the destination's own job store (`media_processing.py:1071-1074`). The start pass (`server_runtime.py:1574`), the file-mode watcher (`file_watcher.py:2003`) and the store-mode sweep (`vault_store/importer.py:397`) run it. A binary that the store-mode sweep imports in the mode therefore needs no admitted-work mark: the sweep skips its derivation, and the destination derives it.

Three older gates stay. Import filing parks with the `read_only` need, the original-fixity pass defers because it may restore an original into the vault, and the kept-schema upgrade at start skips a read-only vault. A fourth gate is new: the first-start store migration leaves a read-only vault in file mode, because a start must not change how a vault in a move stores its content. That migration ships behind `VAULT_STORE_FIRST_START_V1`, which this release does not turn on; when file mode retires, a read-only vault that still serves file mode needs its own decision.

The mode restrains Evermatter's own processes, at the service and in a CLI writer (D9). The operator's explicit `store-mode` commands (`migrate`, `rollback`, `release`, `relayout`) are not such writes: they run only with the service stopped, change how the vault stores its content rather than the content, and are the operator's own tools for a move. The mode does not refuse them. A new file, or a media job that an admitted save would queue later, waits for a writable process, which finds the file on its next reconcile pass.

These file-watcher paths stay open in the mode:

- The store-mode import of a person's own edits to the vault's files. The mode governs only Evermatter's own processes, and skipping the import would leave the store behind its files.
- The re-queue of sidecars that already wait for text recognition. Each one is admitted work.
- Derived and machine-local state: queued image indexing, cache eviction, name advice, preview retirement, the index, embedding and graph updates, binding recovery and the access-policy refresh.

`store.pending` counts the admitted items that land without a person: queued intake rows, projection intents under no hold, open link fetches and open upload commits. An open upload commit is a session whose bytes all arrived and whose commit has not ended, which the service resumes at its start. No status counts them all today, so the module adds one from the existing counters.

- The service refreshes the count off the result path, at most once per fixed interval. Each result reads the cached value, so the block keeps its no-I/O rule.
- The count is `null` while it is unknown or any part could not be read. It never shows 0 for an unknown count.

`store.held` counts the work that waits for a person or the operator, by kind. It is an object with three counts: `kept_saves`, `import_stages` for the stages that are working or parked (`import_filing.unfinished_count`), and `projection_intents` for the intents under a hold. The kind tells the operator which step of the Migration Plan deals with the item. A working stage parks on its next filing call, because a read-only vault files nothing. The projector releases a case-twin hold by itself on its next pass, so such an intent shows as held for at most that pass. `held` follows the same refresh and unknown rules as `pending`: a kind is `null` while it cannot be read, and `held` is `null` before the first count.

- Every admitted item that is not terminal counts in `pending` or in one `held` kind. Media jobs count in neither.
- The drain has finished only when `pending` and each `held` kind are 0. No result or status says that it has finished while any count is above 0 or `null`.
- The drained-export proof stays the check before an export: an export drains the projector itself, whatever `pending` says.

### D13. Agent guidance

The agent receives three rules:

1. After a `VAULT_READ_ONLY` refusal that names a primary, send the refused call once, only through a memory connector whose earlier result showed that primary's `vault_id` and did not show `store.read_only: true`. A read through a candidate connector shows its `store`. When no such connector is attached, tell the person and write nothing elsewhere.
2. Report any other failed write, and never send its content through another memory connector. A failure at the primary itself, such as `MUTATION_OUTCOME_UNKNOWN`, falls under this rule. A busy primary queues the save, so `MUTATION_BUSY` is no failure here.
3. When the person names no destination, try the client default first, even when it reports read-only. Only its read-only refusal with a primary can redirect the save. With neither a choice nor a default, read the candidate stores. In that case, when the writable servers show two or more distinct `store.vault_id` values, and no standing instruction from the person says which, ask which one to use before the first write. A server whose results show `store.read_only: true` does not count. Two connectors to one vault show one `vault_id`, so they need no question.

| Carrier | Rules |
|---|---|
| The read-only refusal message | 1 |
| Every other failed-write message | 2 |
| The compact bootstrap core | 3 |
| The shipped core skill and each standalone workflow skill | 1, 2 and 3 |

- Rule 1 lives where it applies: in the refusal that triggers it, and in the skills. The server instructions do not carry it.
- Rule 2 lives where it applies too. One sentence, `serving_vault.FAILED_WRITE_RULE`, ends every failed-write message at the refusal seam, `agent_refusal.reply`. A refusal whose change was saved, such as an incomplete cleanup after the commit, does not carry it. It keeps the write on this server, so the fix that a refusal names still runs.
- Rule 3 applies before the first write, so the compact bootstrap core carries it as `write.writable_servers`.
- The core skill and every standalone workflow skill carry one identical `## Memory connectors` block. One test keeps the copies equal. Another keeps the phrases that the block shares with the refusal, `FAILED_WRITE_RULE` and `write.writable_servers` in step, because each server carrier words its rule for its own reader.
- The server instructions keep their 900-character bound and stay unchanged. They have almost no room left and keep every phrase that a test pins, so they carry none of the rules.
- To make room for rule 3 and the widest `store` block, the core stops copying reference detail that a section serves. `write.preflight` stays in `authoring`, and the note-type lists in `routing`. The records, planning and workflow-contract routes stay in `records_planning`; `routing.by_intent` names the two tools. The entity capture rule stays in `vocabulary`.
- The ask applies before the first write only. A read names the vault that answered, so reading from both is safe and useful.
- Before its store exists, a personal install shows `vault_id` `null`. Two such connectors read as one vault under rule 3. The first writer open creates the store, so this lasts only until a new install first starts its writer.
- Rule 1 narrows the older skill rule "use the connector they named and write nothing elsewhere" for this one refusal. The refusal names the destination, and the operator set it.
- The standalone workflow skills lost the store rule when they were rebuilt on the published tool surface, although `mutation-terminal-contract` still requires it. This change restores the rule there with the new ones.

### D14. Where the read-only requirements live

The read-only requirements are in the new capability `vault-read-only-mode`. The only current specification of the mode is an ADDED requirement in the active change `adopt-exomem-cloud-plain-cells`. A MODIFIED delta cannot target a requirement that no canonical spec holds yet, and the mode now applies to every deployment kind.

- The two canonical requirements that name the old code get MODIFIED deltas: the busy-write-intake requirement on Planning values, and the adoption-studio requirement on filing stops.
- A bridge requirement states that any requirement naming `CLOUD_CELL_READ_ONLY`, or a cloud cell's read-only mode, describes this mode. It covers `cloud-cell` and the active changes that name the old code, without copying their blocks.

### D15. Spec drift

The MODIFIED blocks change "personal Exomem", "Exomem Hosted" and "Exomem Cloud" to the names that the code returns. The store names now live once, in `serving-vault-identity`, and the bootstrap requirement refers to that block.

OpenSpec warns when a MODIFIED requirement grows past 500 characters and past its canonical length. The blocks therefore drop a few redundant words, such as "have" in "have already loaded", and change no meaning. The connector rules live in `serving-vault-identity`, not in the narration rule, for the same reason.

## Result-size cost

The compact size is the block's own UTF-8 JSON. The wire cost is `copy_cost({"store": block})`: the keyed block's structured copy and escaped text copy, as `record_page.copy_cost` counts them.

| Block | Compact | Wire cost |
|---|---|---|
| Personal, no label | 98 bytes | 230 bytes |
| Personal, label "Home notes" | 119 bytes | 276 bytes |
| Read-only, label "Home notes", `pending` 3, each `held` kind 0 | 213 bytes | 476 bytes |
| Worst case: 40-character label of 4-byte characters, 36-character `vault_id`, `read_only`, 10-digit `pending` and 10-digit `held` kinds | 399 bytes | 848 bytes |

- The spec bounds the block at 400 bytes compact. On a 10 KB recall reply, a typical block adds about 2 percent. Without `held`, the worst case is 656 bytes on the wire.
- `error.primary` adds at most 445 bytes compact to a refusal, its key included, and `copy_cost({"primary": primary})` is at most 908 bytes. The worst case has a 40-character label of 4-byte characters, a 200-byte address and a 36-character `vault_id`. A refusal is small, so the cost is acceptable.
- Media results carry the block in structured metadata and its matching JSON text. The wrapper preserves images and separate text projections. The image fit reserves the wrapper cost before choosing how many images to send. The existing single-image allowance still applies.
- `record_page.wrapper_reserve()` reserves `copy_cost({"store": block})`, as it reserves the notices. Every other leaf that sizes a result for the wire reserves the same cost.
- The compact bootstrap core keeps its 15,000-byte ceiling, and the ceiling tests count the widest block. The core's measure escapes each 4-byte label character to 12 bytes, so the widest block costs 737 bytes there, and a labelled one 137 bytes. With the widest block, the core stays inside the ceiling at `maximal` on `claude-code`.
- The block takes no per-result I/O. The settings are read once per process and `store_id` once per store. The store probe and the two counts run at most once per interval.

## Risks / Trade-offs

- **Instruction bound.** The server instructions have almost no room left and carry none of the rules. An agent without the skill receives rules 1 and 2 in a refusal, and rule 3 only when it reads the bootstrap core. The real-model proof runs each connector case once more with no skill text, and checks that every write still passes the vault's own checks.
- **Core room.** The core has little room left with the widest block, and the ceiling tests guard it. A client without the skill reads the moved reference detail from its section, one call later.
- **Copied vaults.** A copied vault shares `store_id` with its source. The two show the same `vault_id`, so rules 1 and 3 cannot tell them apart. Two such copies are not supported as two serving writers. The docs tell the operator to set a label on each vault during a migration and to make the copy read-only before it is attached.
- **Unmanaged CLI writers.** A CLI writer outside a managed install, or on Windows, reads only its own environment. The docs tell the operator to set the mode where every such writer runs.
- **Long drains.** A large intake queue keeps `pending` above 0 for a while. The person sees the count fall, and the export drains whatever remains. A media queue does not hold the drain open: the destination derives its binaries again.
- **Held work.** `held` does not fall on its own. The operator resolves each held projection intent in the mode. A kept save or a parked import stage needs a step outside the mode, as the Migration Plan says. The drain does not read as finished until each held item is dealt with.
- **Archive order.** `return-minimal-agent-replies` and `accelerate-durable-write-acknowledgement` modify "Compact Success Is The Default Projection". `replace-agent-tool-surface` modifies "One Narration Rule Reaches The Agent Through Two Carriers". `keep-every-write-attempt` modifies the busy-write-intake requirement, and `yield-boundary-to-interactive-writes` modifies the adoption-studio requirement. Whichever change archives later must refresh its MODIFIED blocks and keep the text that the others add.
- **External clients.** A client outside this repository that matches `CLOUD_CELL_READ_ONLY` on a fresh refusal stops matching. The user note and the release note name the new code.
- **Fail-closed parse.** An unknown value for the mode setting refuses writes. The warning names the setting, so the operator can fix it.

## Migration Plan

1. Ship the readers of both codes, the new emitter, the drain and the cellctl map in one release. All of them live in this repository.
2. To migrate, the operator sets a label on both vaults. On Cloud, the platform operator sets it in its private deployment values.
3. The operator finishes or cancels every import stage of the old vault, and the person redeems or discards its kept saves. The aim is each `store.held` kind at 0 before the mode starts.
4. The operator sets the read-only setting and the three primary settings on the old vault, then restarts it. On Cloud, the platform operator sets `readOnly` and the primary in its private deployment values. The settings take effect only at a start.
5. The old vault drains the work that it admitted before the restart. The operator waits until a read shows `store.pending` at 0.
6. `store.held` shows each kept save, each import stage that is working or parked, and each projection intent under a hold, by kind. A redeem in the mode is refused and leaves the save held on this vault. The operator finishes or cancels a parked stage after a restart without the mode, or redoes the import at the primary.
7. If `store.held.projection_intents` is above 0, the operator lists the held items with `review.held`. The operator resolves each one with `maintenance.held_resolve`, keep-mine or keep-store, in the mode.
8. If a held save remains, the operator lifts the mode briefly. The person redeems or discards the save, and the operator sets the mode again.
9. The operator exports or copies the old vault once `pending` and each `held` kind are 0. The export drains and proves the store itself. Media jobs need no wait, because the destination derives each binary again.
10. To roll back, the operator removes the read-only setting, or `readOnly` on Cloud, and restarts the vault. Stored rows keep their codes, and readers accept both.

## Delivery: integrating main and merging

This change is large and lives on its branch while `main` moves. Its review rounds were rejected for three causes. Two rounds were asked for before the pull request's CI had run green, and CI held the defects they found: a stale generated module list and missing admission lines. Two rounds found integration defects: a merge of `main` kept a call to a function this change deletes, a merge took `main`'s side of the conflicted scaffold skills and dropped this change's `## Memory connectors` text, and a test that `main` added kept the failed-write message from before this change. Two rounds found the rule copies in the skills unpinned, which a test now holds identical. Every round also named the real-model runs of section 8 of the tasks as unmet, and one approval passed with them unmet. The generated plugin trees, bundles and `release.json` were rebuilt from the reverted skills, so their own checks stayed green and hid the loss.

1. A merge of `main` resolves a conflicted hand-written file hunk by hunk, never by taking one side of the whole file. Only generated files (the plugin trees, the bundles, `release.json`) take `main`'s side, and then the generators rebuild them from the merged sources.
2. Before the merge commit is pushed, this change's own added and removed lines in each hand-written file are compared before and after the merge: `git diff <old base> <old head>` against `git diff <new base> <merge>`, line by line, not by count. A line of this change that is missing after the merge, other than a `skill_contract` stamp, is restored or explained as a resolution with `main`'s code before the push.
3. Before the push, a search finds each name that this change removes in the merged tree, and the code that `main` added is read for new write paths. A caller of a removed name is fixed in the same commit. Each new write path is classed by D12's rule: a write that Evermatter's own processes start, at the service or in a CLI writer, is refused or deferred, and an operator's explicit `store-mode` command is not. At this design's revision `main` had added one such write, the first-start store migration, now D12's fourth gate.
4. Before the push, `tests/test_package_skills.py`, `tests/test_serving_vault.py` and `tests/test_plain_write_outcomes.py` run locally. CI's per-pull-request tier runs only the modules that the pull request changes against `main`, so it does not run `main`'s other tests, and they are too many to run on the author's host. The merge queue's full run is the check for them: a test failure there bounces the pull request, the failure is fixed on the branch, and the fix gets a recheck scoped to it. A review is asked for only once the pull request's CI has finished green.
5. Auto-merge is armed only when the review approves and the merge condition at the head of section 8 of the tasks holds: each run it names is done and its admission lines are committed. An approval alone does not merge this change. The runs measure the text an agent reads for routing: the `## Memory connectors` block of the skills, the `VAULT_READ_ONLY` refusal, `FAILED_WRITE_RULE`, `WRITABLE_SERVERS_RULE`, the `store` block and the compact bootstrap core. A merge or fix that changes any of them makes the runs stale, and they run again on the new text; any other change keeps them.
6. The merge queue squashes the approved head onto `main`'s current tip and lands it when that merge is clean, whether or not `main` moved. A conflict, likely in `release.json` and the generated bundles, drops the pull request from the queue. Then steps 1 to 4 run on a fresh merge of `main`, and a recheck scoped to that resolution comes before the queue is asked again.

## Open Questions

None.
