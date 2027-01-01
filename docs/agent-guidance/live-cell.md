<!-- authority:non-specification -->

# Task-specific agent guidance

Read the relevant sections before the work named by the root guidance. OpenSpec remains the specification authority.

Identify the live deployment from current service configuration and Evermatter recall before acting. The platform-specific commands and historical incident details below are not evidence of the current host. On WSL use the actual user unit and its configured paths; do not apply Windows service commands there.

## Connector triage ("MCP not working" / slow first call / forced reconnect)

Find the vault that answered before you diagnose anything. Every MCP result, refusal and
bootstrap carries a `store` block: `kind`, `name`, `vault_id`, the operator's `label` when one is
set and, on a read-only vault, `read_only`, `pending` and `held`. A connector's address can
point at a vault you did not expect, and two connectors can reach copies of one vault.

1. Call a read, for example `read_instructions`, through each attached memory connector.
2. Compare each result's `store.vault_id` and `store.label`; two connectors with one `vault_id` reach the same store.
3. If `store.read_only` is `true`, read the read-only steps below before you treat a refused write as a fault.
4. If the `store` block names the vault you expected, diagnose the connection as below.

The result is the vault behind each connector, named by its `vault_id`.

Connector problems are almost always **connection-side, not the service**. Known
connection-side patterns: (1) a long-lived client session's **first MCP call after an
Evermatter service restart** can stall minutes in the gateway's MCP-session
re-establishment while fresh sessions connect instantly — the server log shows
`Created new transport with session ID` when the delayed call finally lands, and the
request then executes in normal time; (2) Cloudflare's edge caps a single request at
~100 s when a Cloudflare Tunnel is the ingress, as it is for `exomem.substratesystems.io`. **Diagnose from the access log before
touching the server** (claude.ai gateway IPs `160.79.104.0/21` still appear through a
tunnel); don't restart the service reflexively — restarts CAUSE pattern (1) for live
sessions.

### Moving writes off a vault with read-only mode

The operator, never an agent, sets the mode. The service reads it once per process, so each
change takes effect at the next start. Refusals carry `VAULT_READ_ONLY`; readers also accept the
older `CLOUD_CELL_READ_ONLY`.

1. Set `EVERMATTER_VAULT_LABEL` on both vaults, so that each `store` block names its vault.
2. Finish or cancel each import stage and each running import of the old vault, continue or cancel each paused import, and redeem or discard its kept saves.
3. Set `EVERMATTER_VAULT_READ_ONLY=1` and the three `EVERMATTER_PRIMARY_VAULT_*` settings on the old vault.
4. On a Cloud cell, set `readOnly` and the primary fields in the cell's `cellctl.servingVaultCellSettings` entry instead, in the platform's private deployment values.
5. Restart the old vault's service.
6. Read through the old vault until `store.pending` shows `0`.
7. If `store.held.projection_intents` is above `0`, list the held items with `inspect_memory` operation `review.held`.
8. Resolve each held item with `manage_memory` operation `maintenance.held_resolve`, `keep-mine` or `keep-store`. The mode serves it.
9. If `store.held.kept_saves`, `store.held.import_stages` or `store.held.running_imports` is above `0`, lift the mode and restart the service.
10. Redeem or discard each kept save, finish or cancel each import stage, let each running import end or cancel it, and continue or cancel each paused import: a paused one is in no count, and its missing rows do not move. Then set the mode again and restart.
11. Export or copy the old vault only when `store.pending` and each `store.held` count show `0`. A `null` count could not be read: do not export. Restart with `EVERMATTER_LOG_LEVEL=DEBUG`, and the service log names the cause.

The old vault serves reads and refuses every new write with the primary's `vault_id`.

- `pending` counts the work that lands by itself: queued saves, unheld projections, open link
  fetches and upload commits. `held` counts the work that waits for a person, by kind:
  `kept_saves`, `import_stages` for import stages that are working or parked,
  `projection_intents` for held projections, and `running_imports` for import jobs that began
  before the mode and add no rows in it. `null` means that a count is unknown, never 0.
- A paused import job counts in neither: its status says that it stopped, and nothing continues it
  by itself. One whose time limit passed in the mode counts until a writable process records the pause.
- Media jobs count in neither. The new vault derives each media file again and keeps each
  completed sidecar, so the export does not wait for them.
- A redeem in the mode is refused, and the save stays held on the old vault. An upload that had
  not finished is refused at its next part, and the client keeps the file. An upload whose bytes
  all arrived lands, and its sender reads its receipt from the old vault.
- On a Cloud cell, cellctl's `desired_state` and `observed_state` do not show the `readOnly`
  switch. Every result's `store.read_only` shows it.
- On a managed install, a CLI writer on the install's default vault reads a missing setting from
  `service.env`. The manifest names that vault, and so does the file's own vault path after a
  rebind. `install-service.sh` moves the manifest's vault to the vault it serves after each run
  that passes its checks, when the manifest's target is this service; after a port change the
  next upgrade moves it. Once it moves, update any shell that still exports the old
  `EVERMATTER_VAULT_PATH`: the old folder is no longer held, and a CLI writer on another vault
  only logs a warning and reads its own environment.
- On Windows no `service.env` fallback exists. Set the mode in the environment of each CLI writer
  as well as the service's.
- To roll back, remove the mode setting, or `readOnly` on Cloud, and restart the service.

## Finding what a busy service thread is doing

`top -H` shows every service thread as `python`. To name them, send `kill -USR1 <worker pid>`
(the `service_manager ... worker` process). The worker writes `thread-dump-<time>-<pid>.txt` in
its log directory: each OS thread by CPU time, busiest first, with its Python name and stack. The
dump only reads state. Signal the worker pid itself: `systemctl kill -s USR1` also signals the manager and the media child. Send two a minute apart to see whether a thread is stuck or looping.

## Live-cell guardrails (2026-08 incident; standing until `bound-graph-recovery-funnel` lands in code)

- **Never run an out-of-process drain (`evermatter index --scope vault`) while the
  service is running.** The CLI takes the graph claim, blocks at 0 CPU on the
  live boundary, and the service mints full-index receipts on every write
  meanwhile — a measured soft-deadlock (~2,100 receipts in 40 minutes).
  Stop-window only: stop the actual service with its platform manager → drain → restart that same service. Windows examples use `Stop-Service` / `Start-Service`; a WSL user unit uses `systemctl --user`.
  Note: `evermatter maintain --reconcile` does NOT drain the deferred queue;
  `evermatter index` does.
- **Test kill-switch env INSIDE the venv python, never in the shell.** Unowned
  site-packages `.pth` files inject `EVERMATTER_*` flags at interpreter startup, so
  shell/user/machine/NSSM scopes all show them unset while every venv process
  has them. The 5-second test:
  `<venv>\Scripts\python.exe -c "import os; print(os.environ.get('EVERMATTER_DISABLE_GRAPH_SCHEDULING'))"`.
  A cell whose graph work is disabled while a durable recovery checkpoint
  exists can never converge, and every write mints a full-index receipt.
- **Chained builds + "index upsert incomplete" warnings while `graph_sync` is
  `recovery_required` are the graph accounting funnel** (openspec change
  `bound-graph-recovery-funnel`), not a regression of the 0.63.x fixes. Read
  `.deferred-index.sqlite` `full_upserts` and the graph state before
  diagnosing anything else; the fixed-era signature is full receipts at 0 and
  the graph converging within minutes of each write.
- **Machine-local state lives OUTSIDE the vault** (openspec change
  `relocate-machine-local-state`): the index stores, `.graph-sync*.json`,
  receipts, deferred queue, and due/review projections resolve under
  `EVERMATTER_STATE_ROOT`, else `%LOCALAPPDATA%\exomem\state\<vault-key>` on
  Windows. When inspecting a live cell, read them there — a `.sqlite` or
  `.graph-sync*.json` found under `Knowledge Base/` on a migrated cell is a
  dual-state leftover the doctor `state.placement` section will FAIL on
  (`evermatter maintain --adopt-state <which>` resolves it; never delete either
  copy by hand).

## Cloud cells

- **Never run an Evermatter writer inside a live Cloud cell.** A `kubectl exec`
  of a command or script that writes the vault (capture, index, a script that
  calls the store) makes an out-of-process writer. The server reads the
  change as an outside edit, repairs its lexical catalogue, and answers
  `/health/ready` with 503 until the repair proves the catalogue. A cell has
  one replica, so it has no endpoint meanwhile and its clients get 503. Write
  through the cell's MCP connector instead, and keep any exec read-only.
- **Restore a stored original with the offer Job, never a write into the vault.** The restore
  runbook's "Restore one original" runs a Job that mounts only the host root and keeps one copy in
  fixity's private state; the serving cell's next fixity pass installs it. A direct write into
  the vault is the out-of-process writer above.
