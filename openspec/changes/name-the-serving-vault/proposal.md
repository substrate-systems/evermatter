## Why

A person can attach several Evermatter servers to one AI client: for example a personal install, a Cloud cell and a second Cloud tenant. The agent then picks one server, sometimes not the one the person meant. It can also fall back to another server when a call fails.

For example, with one connector bound to an old vault and another bound to a new vault, the agent can save new material in the old vault.

Three gaps let that happen:

- Only the write summary and some bootstrap profiles name the store. A read, recall, search, records or error result does not say which vault answered.
- The store name gives only the deployment kind, so two vaults of one kind look the same.
- During a migration the person needs one vault that refuses writes while another vault takes them. A read-only mode exists, but only Cloud specifies it. Its refusal does not say where to write instead, the validation and preview forms of a write still pass, and it fails the saves that the vault had already queued.

The specs also drift from the code. They name the stores "personal Exomem" and "Exomem Cloud", and the code says "personal Evermatter" and "Evermatter Cloud".

## What Changes

- Every MCP tool result that is a JSON object carries a `store` block: `kind`, `name`, `vault_id`, an optional operator-set `label`, and `read_only: true` with `pending` and `held` counts while the vault refuses writes. One module builds the block. Bootstrap and the MCP result seam both use it.
- `vault_id` is the cell id on Cloud and the collection store's `store_id` on a personal or hosted install. It is `null` until the store exists.
- The write `user_summary` and the recall `user_summary` end with the label, or with the store name when no label is set. A recall from a read-only vault adds ", read-only".
- The read-only mode becomes a vault read-only mode on every deployment kind. It refuses with the new code `VAULT_READ_ONLY`. Every reader also accepts `CLOUD_CELL_READ_ONLY` as the same refusal.
- The mode freezes, then drains. It refuses new work before any work, including the validation, preview and dry-run forms of a write. Work admitted before the mode began still lands: queued saves, pending projections, open link fetches and uploads whose bytes all arrived. Kept saves, import stages that are working or parked, and projection intents under a hold are held for a person or the operator, not drained. The mode serves the resolution of a held projection. Media jobs are derived work outside the drain, because the destination derives each binary again. A read shows how many items are still pending, and how many are held of each kind.
- The refusal names the primary vault's label, address and `vault_id` from operator configuration. It tells the agent to send the same call once, only through the connector whose results show that `vault_id`. A refused redeem leaves the save held on the old vault.
- Only operator configuration sets the mode, the label and the primary. Every deployment kind reads the same settings. On a managed install, CLI writers read them from `service.env` too, and an unreadable or contradictory file turns the mode on. On Cloud, cellctl renders them per cell from the platform operator's private deployment values, whose `readOnly` field is the durable switch. It keeps rendering the older mode setting from `desired_state`, which billing also uses.
- The agent receives three rules:
  - send a `VAULT_READ_ONLY` refusal once, to the connector that shows the primary's `vault_id`;
  - report any other failed write, and never send it through another memory connector;
  - when writable memory servers that show two vault ids could take a write and nothing says which, ask first.
- The specs use the store names that the code uses.

Non-goals: no sync between vaults, no new role or vocabulary set, no change to which server a client connects to, no rename work, and no owner self-service for the label or the read-only switch.

## Capabilities

### New Capabilities

- `serving-vault-identity`: the `store` block on every MCP object result, its fields and their sources, the Cloud per-cell settings, the vault name in the recall summary, and the connector rules that the agent receives.
- `vault-read-only-mode`: the operator-set read-only mode on every deployment kind, its settings, its refusal and code alias, what it refuses and serves, and the drain of admitted work.

### Modified Capabilities

- The `audio-moments` and `video-frames` reads defer a restore that would create a new canonical Source copy on a read-only vault.
- `mutation-terminal-contract`: the write summary ends with the label or the store name, read at render time. The narration rule says that each result's `store` names the vault that served it. The store names match the code.
- `agent-bootstrap-contract`: bootstrap's `store` is the serving-vault block, the compact core carries it over MCP, and the store names match the code.
- `busy-write-intake`: a read-only vault refuses a new Planning save with `VAULT_READ_ONLY`, and the earlier queued save still lands.
- `adoption-studio`: a filing stop on either read-only code gives the `read_only` need.

## Impact

- Code: a new serving-vault module, plus `cloud_cell.py`, `writer_lease.py`, `command_surface.py`, `mutation_terminal.py`, `recall_summary.py`, `commands.py`, `bootstrap_core.py`, `record_page.py`, `import_filing.py`, `write_intake.py`, `write_intake_kept.py`, `server_transfer.py`, `upload_sessions.py`, `link_acquisition.py`, `media_processing.py`, `media_store.py`, `source_original_custody.py`, `artifact_recovery.py`, `media_replicas.py`, `original_fixity.py`, `agent_refusal.py`, `collection_store/admission.py`, `collection_store/import_modes.py`, `vault_store/mode.py`, `_hooks/evermatter_local_credentials.py` and `server.py` under `src/evermatter/`.
- Skill text: the scaffold skill, its workflow skills, and their generated plugin copies.
- Infrastructure: a per-cell value map in the Helm chart, its schema and its serving-environment policy, and the cellctl settings, validation and rendering that carry it. The Cloud rehearsal accepts both codes.
- Clients: a client that matches `CLOUD_CELL_READ_ONLY` on a new refusal must also match `VAULT_READ_ONLY`. A client that matches a whole `user_summary` sees the label when an operator sets one.
- Stored data: write-intake rows and parked imports keep the code they hold, and readers accept both codes.
- Result size: the block adds a few hundred bytes to an MCP result, counting its key and its structured and text copies. The spec bounds the worst case at 850 bytes.
- Docs: `docs/agent-guidance/live-cell.md`, the settings reference, the Helm values comments, the upload handoff runbook and a user note.
