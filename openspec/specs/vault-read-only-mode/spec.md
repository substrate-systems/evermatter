# vault-read-only-mode Specification

## Purpose

An operator can switch one vault to read-only. A read-only vault keeps answering reads, refuses new writes with `VAULT_READ_ONLY` before the write intake or any vault access, lets work admitted before the mode began finish, and can name the writable vault that takes its new saves.

## Requirements

### Requirement: Only the operator makes a vault read-only

A personal, hosted or Cloud vault SHALL serve read-only while its operator configuration says so. Every deployment kind SHALL read `EVERMATTER_VAULT_READ_ONLY` and `EVERMATTER_CLOUD_READ_ONLY`, and either one set to on SHALL turn the mode on. cellctl SHALL render the older name from `desired_state='read_only'`. The service SHALL read the mode once per process, so a change takes effect at the next start. No MCP call, `memory_settings` key, REST route or vault file SHALL set or clear the mode.

#### Scenario: A personal install serves read-only

- **WHEN** the operator starts a personal install with `EVERMATTER_VAULT_READ_ONLY=1`
- **THEN** the vault refuses new writes and serves reads

#### Scenario: The older setting still works

- **WHEN** the operator starts a personal install with `EXOMEM_CLOUD_READ_ONLY=1`
- **THEN** the vault serves read-only

#### Scenario: A Cloud cell reads both names

- **WHEN** a Cloud cell starts with `EVERMATTER_VAULT_READ_ONLY=1` and without `EVERMATTER_CLOUD_READ_ONLY`
- **THEN** the cell serves read-only

#### Scenario: cellctl sets the Cloud mode

- **WHEN** cellctl reconciles a cell whose `desired_state` is `read_only`
- **THEN** the cell restarts and serves read-only

#### Scenario: A mode change waits for a restart

- **WHEN** the operator removes the setting while the service runs
- **THEN** the vault keeps serving read-only until the service starts again

#### Scenario: An agent cannot change the mode

- **WHEN** an agent calls `memory_settings` or any other MCP tool to turn the mode off
- **THEN** no call changes the mode, and the vault still refuses new writes

### Requirement: Every writer of a managed install reads the same settings

On a managed install, a process whose environment lacks a serving-vault setting SHALL read it from the install's `service.env`, when the install manifest names its vault, or names another while the file's own absolute `EVERMATTER_VAULT_PATH` names it. A process on another named vault SHALL log one warning and use its environment. When the manifest names no vault, only the file's mode SHALL hold, for every writer. CLI writers SHALL thus refuse writes as the service does.

#### Scenario: A CLI writer honours the service's mode

- **WHEN** `service.env` sets `EVERMATTER_VAULT_READ_ONLY=1`, and a CLI command writes to the same vault without that setting in its environment
- **THEN** the command is refused with `VAULT_READ_ONLY` and the vault is unchanged

#### Scenario: A CLI writer on another vault is not affected

- **WHEN** the install manifest names another vault as the default, `service.env` names no vault or another one, and a CLI command writes to this vault
- **THEN** the command ignores the settings in `service.env`, logs one warning and reads its own environment

#### Scenario: A rebound service keeps its mode on the vault it now serves

- **WHEN** a rebind has rewritten `service.env`'s vault path to this vault, the manifest still names the old vault, and the file turns the mode on
- **THEN** a CLI writer on this vault, whose environment lacks the mode, serves read-only

#### Scenario: A verified install moves the manifest to the vault it serves

- **WHEN** `install-service.sh` finishes a run that passes its checks, including the resume of a rebind that failed once, and the manifest's target is this service but its vault is another
- **THEN** the manifest's vault becomes the vault the service serves; the installer changes no other field, which `upgrade.sh` writes
- **AND** a manifest whose target is another address, an unreadable manifest, a manifest of another version, or a relative vault path leaves the manifest as it was

#### Scenario: A manifest that cannot name the vault keeps the mode

- **WHEN** the install manifest is missing, cannot be read or names no default vault, and `service.env` turns the mode on or cannot give it
- **THEN** a CLI writer whose environment lacks the mode serves read-only, and logs one warning that names the file and how to clear the hold
- **AND** it reads no other setting from the file

#### Scenario: Each mode setting falls back on its own

- **WHEN** a CLI writer's environment sets `EVERMATTER_CLOUD_READ_ONLY=0`, and `service.env` sets `EVERMATTER_VAULT_READ_ONLY=1`
- **THEN** the writer serves read-only

### Requirement: The managed fallback never leaves the mode off by mistake

When `service.env` exists but cannot be read, or is a link whose target is gone, a CLI process on the default vault whose environment lacks the mode SHALL turn the mode on and log one warning naming the file. It SHALL do the same when the file's spellings of a mode setting disagree. The label and the primary SHALL fail soft as before. Where the platform has no `service.env` path, as on Windows, a CLI process SHALL read the mode from its own environment only.

#### Scenario: An unreadable service file refuses writes

- **WHEN** `service.env` exists but cannot be read, and a CLI command writes without the mode in its environment
- **THEN** the command is refused with `VAULT_READ_ONLY`, and the log names the file

#### Scenario: Two spellings disagree

- **WHEN** `service.env` sets `EVERMATTER_VAULT_READ_ONLY=0` and `EXOMEM_VAULT_READ_ONLY=1`
- **THEN** a CLI writer that falls back to the file serves read-only and logs a warning

#### Scenario: Windows reads the process environment only

- **WHEN** a CLI command runs on Windows, where no `service.env` path exists
- **THEN** it reads the mode from its own environment only

### Requirement: A Cloud cell's operator switch survives the billing state

The per-cell Helm map SHALL hold a `readOnly` field, which cellctl SHALL render as `EVERMATTER_CLOUD_READ_ONLY`, the setting that every cell image reads. It SHALL be the operator's switch for a cutover and a rollback, because the entitlement sweep can overwrite `desired_state`. A cell that billing makes read-only through `desired_state` SHALL keep refusing through the older setting and SHALL drain its admitted work. Its refusal SHALL name no primary unless the map gives one.

#### Scenario: The sweep does not undo a cutover

- **WHEN** the operator sets `readOnly` for a cell in the Helm map, and the entitlement sweep later moves its `desired_state` out of `read_only`
- **THEN** the cell keeps serving read-only

#### Scenario: A past-due cell refuses without a primary

- **WHEN** billing sets a cell's `desired_state` to `read_only`, and the Helm map gives the cell no primary
- **THEN** the cell refuses new writes with `VAULT_READ_ONLY`, names no primary, and drains its admitted work
- **AND** its queued saves and media jobs land, where before this change their rows failed

### Requirement: An unknown setting value turns the mode on

The values `1`, `true`, `yes` and `on` SHALL turn the mode on. The values `0`, `false`, `no` and `off`, an empty value and an absent setting SHALL leave it off. The comparison SHALL ignore case and surrounding space. Any other value SHALL turn the mode on, and the service SHALL log one warning that names the setting.

#### Scenario: A mistyped value refuses writes

- **WHEN** the operator starts a personal install with `EVERMATTER_VAULT_READ_ONLY=ture`
- **THEN** the vault serves read-only
- **AND** the log names `EVERMATTER_VAULT_READ_ONLY` and the value it could not read

#### Scenario: An explicit off value takes writes

- **WHEN** the operator starts a personal install with `EVERMATTER_VAULT_READ_ONLY=Off`
- **THEN** the vault takes writes

### Requirement: Read-only mode refuses new work before any work

In read-only mode the dispatcher SHALL refuse every invocation that the command registry does not classify as a read, and every invocation that writes outside the writer. A write-intake replay of a row that the vault admitted before the mode began is not new work, and the dispatcher SHALL serve it. The refusal SHALL come before the write intake, the writer lease and any vault access. It SHALL leave the vault, the write intake and the idempotency store unchanged.

#### Scenario: A note write is refused

- **WHEN** an agent calls `create_note` on a read-only vault
- **THEN** the call is refused with `VAULT_READ_ONLY`
- **AND** the vault, the write intake and the idempotency store are unchanged

#### Scenario: A write outside the writer is refused

- **WHEN** an agent calls `save_source` with a link to fetch on a read-only vault
- **THEN** the call is refused with `VAULT_READ_ONLY` and no fetch starts

### Requirement: Validation and preview of a write are refused too

In read-only mode the dispatcher SHALL also refuse the validation, preview and dry-run forms of a write, so that validation rejects every write that commit would reject. The registry's selector adapters SHALL decide the forms, and design D11 lists them: the `validation`, dry-run, `apply-conditional`, `import-conditional` preview and `structure-preview` forms, the curation `preview` action and the `validate_only` forms.

#### Scenario: A validation call is refused

- **WHEN** an agent calls `edit_note` with `preview` set on a read-only vault
- **THEN** the call is refused with `VAULT_READ_ONLY` before the edit is validated

#### Scenario: An import preview is refused

- **WHEN** an agent asks for the `preview` mode of a records import on a read-only vault
- **THEN** the call is refused with `VAULT_READ_ONLY`

#### Scenario: A maintenance dry run is refused and its audit is served

- **WHEN** an agent asks for the default dry run of `maintenance.fix` on a read-only vault
- **THEN** the call is refused with `VAULT_READ_ONLY`
- **AND** `maintenance.audit` with the same categories is served and lists the findings

### Requirement: Reads stay served and say they come from a read-only vault

In read-only mode the service SHALL serve every command that the registry declares read-only and every selector value that the registry marks as a read. It SHALL serve the `status` mode of a records import and the non-writing forms of the `save-conditional` and `question-conditional` adapters. Every MCP object result SHALL carry `store.read_only` with the value `true`. Derived and machine-local state, such as search indexes, caches and usage counts, MAY change.

#### Scenario: A read is served from a read-only vault

- **WHEN** an agent calls `read_page` on a read-only vault
- **THEN** the page is returned and `store.read_only` is `true`

#### Scenario: A records query is served

- **WHEN** an agent calls `query_records` on a read-only vault
- **THEN** the rows are returned and `store.read_only` is `true`

#### Scenario: An import status is served

- **WHEN** an agent asks for the `status` mode of a records import on a read-only vault
- **THEN** the import's status is returned

### Requirement: Reads start no new Source custody on a read-only vault

The service SHALL defer a new restore that would register a canonical Source copy. It SHALL check before starting a background restore and before allocating custody. A previously queued job MAY restore its own original. An authorised download SHALL return HTTP 409 with `MEDIA_RESTORE_READ_ONLY` and no retry timer when a restore must wait. If the service cannot confirm current access without fetching the bytes, it SHALL keep the missing-file response.

#### Scenario: An issued download link outlives access

- **WHEN** a caller loses access before opening a link to an evicted original on a read-only vault
- **THEN** the link reveals neither the original nor its restore status

### Requirement: Admitted work drains in read-only mode

Work that the vault admitted before the mode began SHALL complete and land: queued write-intake rows, pending projections, open link fetches and upload sessions whose bytes all arrived. Because the service reads the mode once per process, a writable process admitted every such item. In the mode, the write intake SHALL keep no new row. No write-intake row SHALL end as failed with either read-only code. An upload whose bytes had not all arrived is not admitted work.

#### Scenario: A queued save lands after the switch

- **WHEN** the write intake holds a queued save and the operator restarts the service in read-only mode
- **THEN** the drainer replays the save, and it lands in the vault

#### Scenario: Pending projections finish

- **WHEN** a projection is pending as the service starts in read-only mode
- **THEN** it completes and changes the vault as it would without the mode

#### Scenario: An unfinished upload stays with its sender

- **WHEN** a read-only vault with a primary receives the next part of an upload session whose bytes had not all arrived
- **THEN** it answers `503` with `VAULT_READ_ONLY` and the primary, keeps none of the part, and the bytes stay with the client

#### Scenario: An unverified upload learns only the store's kind

- **WHEN** a read-only vault receives an upload whose credential it has not verified, such as a ticket-shaped bearer that no claim has checked
- **THEN** it answers `503` with `VAULT_READ_ONLY` and a reason that names only the store's default name, such as "personal Evermatter"
- **AND** the answer names neither the operator's label nor the primary

### Requirement: A finished upload answers its own state

In read-only mode an upload session whose bytes all arrived, or that has ended, SHALL answer `HEAD` and `GET` with its own state and receipt, as it would without the mode. Its answer SHALL NOT carry `VAULT_READ_ONLY` or name the primary, because the vault already holds the file. Only a session that still waits for bytes SHALL get the refusal. The answer SHALL come after the session's secret check and, on Cloud, after its login check.

#### Scenario: A sender whose bytes all arrived reads its receipt

- **WHEN** the service restarts in read-only mode with a primary, holding a session whose bytes all arrived, and its sender sends `HEAD` and then `GET`
- **THEN** `HEAD` answers `200` with the full offset, `GET` reaches `committed` with a receipt, and neither names the primary

#### Scenario: A refused write is not kept

- **WHEN** a covered save is refused with `VAULT_READ_ONLY`
- **THEN** the write intake stores no row for it

#### Scenario: A replay never fails on the mode

- **WHEN** a replay or a redeem of a write-intake row meets a read-only refusal
- **THEN** the row stays queued or kept, and never ends as failed with `VAULT_READ_ONLY` or `CLOUD_CELL_READ_ONLY`

### Requirement: A refused redeem leaves the save held on this vault

In read-only mode the dispatcher SHALL refuse a redeem of a kept save like any new write, and the kept row SHALL stay kept. The refusal SHALL name no primary, because the save's refs and held bytes mean nothing on another vault. Its message SHALL say that the save stays held on this vault. The save SHALL count in `store.held.kept_saves` until a process without the mode redeems it.

#### Scenario: A redeem is refused and the save stays held

- **WHEN** an agent redeems a kept `create_note` save on a read-only vault that has a primary
- **THEN** the call is refused with `VAULT_READ_ONLY` and no `error.primary`, the message says that the save stays held on this vault, and the row stays kept

### Requirement: Reads report the admitted work still pending

While the vault serves read-only, `store.pending` SHALL count the admitted items that land without a person: queued write-intake rows, unheld projection intents, open link fetches and open upload commits. It SHALL NOT count media jobs, which the destination derives again. The service SHALL refresh it off the result path, at most once per interval. `pending` SHALL be `null`, never 0, while any part is unknown. An export SHALL keep its own drain and proof, whatever `pending` says.

#### Scenario: A read shows the drain

- **WHEN** an agent reads from a read-only vault whose intake holds two queued saves
- **THEN** `store.pending` is 2, and it reaches 0 after both saves land and the count is refreshed

#### Scenario: An unreadable count stays unknown

- **WHEN** the upload session store and the import filing record cannot be read while the counts are refreshed
- **THEN** `store.pending` and `store.held.import_stages` are `null`, not 0

#### Scenario: A resumed upload keeps the drain open

- **WHEN** the service starts in read-only mode with an upload session whose bytes all arrived
- **THEN** `store.pending` counts the session until its commit lands

### Requirement: Reads report the work that the mode holds

While the vault serves read-only, `store.held` SHALL count the work that waits for a person or the operator, by kind. Its kinds SHALL be `kept_saves`, `import_stages` for stages that are working or parked, and `projection_intents` for intents under a hold. A kind SHALL be `null` while it cannot be read. Every admitted item that is not terminal, except a media job, SHALL count in `pending` or one `held` kind. No result SHALL present the drain as finished while any count is above 0 or `null`.

#### Scenario: Held work keeps the drain open

- **WHEN** a read-only vault has no queued work, one kept save and one parked import stage
- **THEN** `store.pending` is 0, `store.held.kept_saves` and `store.held.import_stages` are 1, and nothing says that the drain has finished

#### Scenario: A media job keeps no drain open

- **WHEN** a read-only vault holds one queued media job and one blocked because its engine is missing, and no other work
- **THEN** `store.pending` is 0 and each `store.held` kind is 0

### Requirement: The mode serves the resolution of a held item

In read-only mode the dispatcher SHALL serve `maintenance.held_resolve`, keep-mine or keep-store, because it completes work that the vault already holds. A redeem of a kept save SHALL stay refused.

#### Scenario: A held projection is resolved in the mode

- **WHEN** an operator resolves a held item with `maintenance.held_resolve` on a read-only vault
- **THEN** the call reaches the held-items resolution and is not refused with `VAULT_READ_ONLY`

### Requirement: Scheduled work starts no new canonical write

While the mode is on, no scheduled or background job SHALL start a new write of canonical vault content or queue new work. A job that would SHALL defer until a process without the mode runs it. Media reconciliation SHALL queue no media job and no offload. Import filing SHALL park with the read-only need. The mode SHALL govern only Evermatter's own processes, so the file watcher SHALL still take in a person's own edits to the vault's files.

#### Scenario: A scheduled job defers

- **WHEN** a scheduled job that writes notes comes due on a read-only vault
- **THEN** the job writes nothing and runs once a process without the mode starts

#### Scenario: A new media file waits for a writable process

- **WHEN** an audio file appears in a read-only vault
- **THEN** no media job is queued, an explicit media reconcile is refused with `VAULT_READ_ONLY`, and a writable process finds the file on its next pass

### Requirement: A start does not change how a read-only vault stores its content

While the mode is on, a start of the service SHALL NOT migrate the vault's storage, so the first-start store migration SHALL wait until the mode is lifted. The operator's explicit `store-mode` commands, which run only with the service stopped, SHALL NOT be refused by the mode.

#### Scenario: A read-only vault's start does not migrate its storage

- **WHEN** a file-mode vault set read-only starts on a build that migrates file-mode vaults at first start
- **THEN** the vault stays in file mode, the start logs why, and the migration runs at the first start without the mode

#### Scenario: The operator's store-mode command still runs

- **WHEN** the operator runs a `store-mode` command with `--apply` on a stopped read-only vault
- **THEN** the mode does not refuse it

### Requirement: The refusal names the primary vault

The refusal SHALL carry the code `VAULT_READ_ONLY` and no `retry`. Its message SHALL say that nothing was saved and name this vault. With a configured primary, it SHALL carry `error.primary` with the primary's `label`, `address` and `vault_id`, and the message SHALL state rule 1 of `serving-vault-identity` for that `vault_id`. Without a primary, the message SHALL tell the agent to tell the person and write nothing elsewhere.

#### Scenario: The refusal points at the primary

- **WHEN** a vault labelled "Archive vault" serves read-only, with a primary labelled "Home notes" at `https://memory.example.org/mcp`, and refuses a write
- **THEN** `error.code` is `VAULT_READ_ONLY`, and `error.primary` holds that label, that address and the primary's `vault_id`
- **AND** the message tells the agent to send the same call once through the memory connector whose results show that `vault_id`, and through no other connector

#### Scenario: No primary is configured

- **WHEN** a read-only vault without a primary refuses a write
- **THEN** the refusal carries no `error.primary`
- **AND** the message tells the agent to tell the person and write nothing elsewhere

### Requirement: The primary comes from operator configuration

Every deployment kind SHALL read the primary from `EVERMATTER_PRIMARY_VAULT_LABEL`, `EVERMATTER_PRIMARY_VAULT_ADDRESS` and `EVERMATTER_PRIMARY_VAULT_ID`. The primary SHALL count only when all three are valid. The label follows the vault label's rule. The address SHALL be an absolute `http` or `https` URL of at most 200 printable ASCII bytes, without space, quote, backslash, user information, query or fragment. The id SHALL take the form of a `store.vault_id`: a UUID or a cell id.

#### Scenario: An invalid address counts as no primary

- **WHEN** the operator sets the primary address to `memory.example.org` without a scheme
- **THEN** the service starts, logs one warning naming `EVERMATTER_PRIMARY_VAULT_ADDRESS`, and refuses writes as without a primary

#### Scenario: A primary without an id counts as no primary

- **WHEN** the operator sets the primary label and address but no primary vault id
- **THEN** the refusal carries no `error.primary`, and the log names `EVERMATTER_PRIMARY_VAULT_ID`

### Requirement: A primary that names this vault counts as unset

A primary whose `vault_id` equals this vault's own `vault_id` SHALL count as unset, because rule 1 would send the refused call back to this vault. The service SHALL log one warning that names `EVERMATTER_PRIMARY_VAULT_ID`. cellctl SHALL refuse at load a Helm map entry whose primary vault id is its own cell id.

#### Scenario: A primary that names this vault counts as no primary

- **WHEN** the operator sets the primary vault id to this vault's own `vault_id`
- **THEN** the refusal carries no `error.primary`, and the log says that `EVERMATTER_PRIMARY_VAULT_ID` names this vault

#### Scenario: cellctl refuses a cell that names itself

- **WHEN** a Helm map entry gives a cell its own cell id as the primary vault id
- **THEN** cellctl refuses to load its settings

### Requirement: Both read-only codes name one refusal

New refusals SHALL carry `VAULT_READ_ONLY`. Every reader of a refusal code SHALL treat `CLOUD_CELL_READ_ONLY` and `VAULT_READ_ONLY` as the same refusal, and every list or map that names one SHALL name both. Stored write-intake rows and parked imports SHALL keep the code they hold. A requirement that names `CLOUD_CELL_READ_ONLY`, or a cloud cell's read-only mode, describes this mode.

#### Scenario: An import parks on either code

- **WHEN** a filing call of a parked import is refused with `VAULT_READ_ONLY`, and another with `CLOUD_CELL_READ_ONLY`
- **THEN** both imports park with the read-only need and keep their stored calls

#### Scenario: A stored row keeps the old code

- **WHEN** the write intake reads a row stored with `error_code='CLOUD_CELL_READ_ONLY'`
- **THEN** it treats the row as refused by the read-only mode

### Requirement: The new code keeps the old code's HTTP statuses

The dispatcher and the personal REST facade SHALL answer `VAULT_READ_ONLY` with status `400`, and the upload routes SHALL answer it with `503`, as they answer `CLOUD_CELL_READ_ONLY` today.

#### Scenario: The REST facade keeps its status

- **WHEN** a read-only personal install refuses a write through the personal REST facade
- **THEN** it answers `400` with `VAULT_READ_ONLY`

#### Scenario: An upload route keeps its status

- **WHEN** a read-only Cloud cell receives a `POST /upload` with a valid ticket
- **THEN** it answers `503` with `VAULT_READ_ONLY` and leaves the ticket unspent
