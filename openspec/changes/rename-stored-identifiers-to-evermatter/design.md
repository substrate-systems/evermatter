# Design

## Context

`rename-agent-surfaces-to-evermatter` renames what agents and users see. This change renames the internal and stored names. Some of those names are bytes that stored data depends on, so the change separates the names that move from the constants that never change.

| Family | Examples | Decision |
|---|---|---|
| Note identity | `exomem_id` in every governed note and evidence sidecar (about 330 uses in 57 modules) | Moves (D2, D3) |
| Reference scheme | `exomem://` in references and MCP resource URIs (about 150 uses in 49 modules) | New scheme emitted, both resolve forever (D4) |
| Import package | `exomem`, `python -m exomem`, installed units that run `-m exomem maintain` and `-m exomem.recall_canary` | Moves with an alias package (D5) |
| Machine-local state | `<state home>/exomem`, the mode config (`~/.exomem/config.json`), import journals under the user state directory, on every platform | Moves by rename (D6) |
| Machine-wide Windows data | `%ProgramData%\exomem`: the machine-wide mode config, logs and custody root that the LocalSystem service and every account's CLI share | Readers accept both names first; new installs use `%ProgramData%\evermatter`; an existing machine moves through the elevated installer, which stops the service and switches it and the CLI in step (task 5.4) |
| Installer-owned paths and local unit names | `$XDG_CONFIG_HOME/exomem` (the service config that holds the pin), `$XDG_DATA_HOME/exomem/service` (the service venv), `~/Library/Application Support/Exomem`, units `exomem.service`, `com.exomem` and NSSM `exomem` | Move through the installer and upgrade path, which already stops, re-renders and restarts the unit (D6, task 5.4) |
| Protocol and derivation constants | HKDF salts such as `exomem-session-storage-v1`, the cell bearer tag `exomem-cloud-cell-token-v1:`, token audiences and the issuer, hash domains behind derived ids and backups, the `exomem-operation-v1` fence in log notes, schema ids | Keep their bytes (D0) |
| In-vault directory | `.exomem` inside the vault, shared through sync by machines on different versions | Keeps its name (D0) |
| Cloud infrastructure | Helm release, `exomem.io/*` labels and annotations, metric names, host unit names, images and their provenance assets, the image-family predicate type, namespaces, secrets, cellctl tables | Stored and contract names stay; images, provenance assets, the predicate type and product metrics take the new name (D7) |

The design follows the rule of the agent-facing rename, which cites "Writing effective tools for agents" on namespacing: every reader accepts both names before any writer emits the new one, and stored data moves last, on an explicit request.

## Goals / Non-Goals

**Goals**
- After this change, new notes, references, paths, imports and new Cloud resources carry the `evermatter` name. The exceptions are a new Cloud label or annotation key, which joins `exomem.io/`, a new cell namespace, which keeps `exo-cell-`, and a new secret or cellctl table, which follows its existing family (D7).
- No note, reference, sign-in, derived id or stored state is lost, and each step can be undone until the next one starts.

**Non-Goals**
- Rewriting references that users or agents wrote into note text. A reference is content, and the old scheme resolves forever instead.
- Changing any protocol or derivation constant (D0).
- Renaming the `exomem` name on PyPI. The release publishes the package under both names. It publishes container images only under `ghcr.io/substrate-systems/evermatter*`, and the chart still allows the old repository for running cells and rollback targets.

## Decisions

### D0. Protocol and derivation constants keep their bytes

A salt, token tag, audience, issuer, hash domain, stored fence or schema id is part of the data it protects or identifies. Changing one makes every stored session record unreadable, every cell token invalid, every derived id different or every old backup unverifiable. Such a constant therefore keeps its bytes, whatever name it carries. Each one gets a one-line comment that says so, and the package rename leaves it unchanged.

A stored key that holds a reference keeps the `exomem://` spelling for the same reason: tombstones, unit identities, aliases, erasure progress and every other store or cache keyed by a reference. Every reader and writer of such a key maps a reference in either scheme to that stored spelling through one function in `context_refs`. The writer flip in D4 then changes only emitted text and needs no data migration. A hash, digest or comparison over reference text also takes the stored spelling, so its value is the same before and after the flip. A collection link value is stored data too: the writer stores its reference in the stored spelling, the natural key hashes that spelling, and a read emits it in the new scheme (D4), so rows, group keys and filters agree on one page whichever scheme wrote it. A field that holds a reference to another item, which a type's named validator follows, such as a Planning item's area or parent, takes the same three steps, and a filter literal on it matches either scheme. This includes a collection grant's identity and subject references, so an open grant survives the upgrade and a rollback. The other-scheme cases in `tests/test_identity_readers.py` and the collection grant case in `tests/test_collection_store_governance.py` simulate the flip in process. The product E2E's compatible-application step, pinned to the published readers release, proves that the release before the flip runs on collection store state that the writers release wrote. It does not cover the other stores. A comparison that no test pins would drift without an error, so a new store or digest over reference text adds its own other-scheme case.

The image-family predicate type `https://exomem.dev/attestations/image-family/v1` is the one exception among these. The release workflow signs it into every public release attestation, so people see it, and old attestations keep it for good. It moves readers first (D1, D7): the release verifier and the admission policies accept it and `https://evermatter.ai/attestations/image-family/v1`, and the signer flips later.

The in-vault `.exomem` directory keeps its name for a related reason. Machines that share a vault through sync run different versions, and an older machine would recreate the old directory beside the new one.

### D1. Readers first, writers second, data last

Each moving name changes in three steps, and each step ships in its own release:
1. Every reader accepts both names.
2. Every writer emits the new name.
3. Stored data moves on an explicit request.

A client, vault or cell then never holds a name that the running code cannot read. For note identity and references, step 1 ships in two releases. v0.217.0 reads both names. A second readers release maps every comparison over reference text through the stored spelling. The writers release then changes only what Evermatter emits, so a rollback to the release before it keeps every record readable and matching. A writer and its only reader may ship in one release when that reader runs from the same commit, as release recovery does from the release workflow's own revision.

### D2. One accessor for note identity

One function reads a note's identity, and one function writes it. The writer writes `evermatter_id`. The reader returns the value when the note holds one key, or both keys with the same value. When the note holds both keys with different values, the reader returns an integrity error, never one of the two values. The index then keeps that note under its path without an identity, the resolver resolves neither value, and the audit names the note and the fix: keep one value. Every module calls these two functions, and none reads the key directly.

### D3. The rewrite is a governed maintenance job, and its rollback reverses the rename

The rewrite follows the shape of the existing `backfill-ids` job and commits through `maintenance_jobs.commit_pages`:
1. A preview lists the notes that will change, and the notes whose text names `exomem_id`, such as Obsidian queries.
2. A start with the preview's plan ID renames the key in each note. `commit_pages` re-reads each page and skips any page that changed since the plan.
3. The job is resumable and idempotent, and it writes a receipt.
4. A rollback is the same job in reverse: it renames `evermatter_id` back to `exomem_id` through the same path. It keeps no copies, and it skips and lists any note edited since the rewrite, so no edit is lost.

A personal vault runs the job when its owner asks. On Cloud, the operator's run is the request: the operator runs the job one cell at a time, a sample cell first, under a production grant. No notice goes out, and the run does not wait for the Cloud host move: the rewrite changes one hidden key line per note and leaves the dates written in the notes as they were. The owner decided on 2027-01-01 that no notice goes out, knowing of no effect but the key line. It has three effects that a person can meet, and the last two were found after that decision, so the first cell waits for the owner's answer on them. A cell restarts when its break-glass opening ends, as at a release. Each rewritten file gets the time of the run as its modification time, which a rollback does not undo and which a listing shows for a note that carries no date of its own. And what is bound to a page's bytes goes stale: a sharing release of a rewritten page, or of a page with a rewritten source, is refused until the owner approves it again, an approved procedure counts as stale, or unapproved for another reader, until approved again, and a waiting curation plan or fold has to be made again. The job neither renews nor counts these. A rollback renames the key back, which restores an otherwise unchanged page byte for byte and with it the match, except a page that held both keys, which keeps only the old one, and a page approved again after the rewrite.

A break-glass exec in the serving pod calls a cell-local socket as the serving user. The socket checks the peer's user ID and the request's cell ID. It starts the existing maintenance job in the serving process, where the writer lease and read-only guard apply. A start takes a completed preview from the same cell and direction. The operator reads progress and totals. The operator command returns no paths, note content or detailed job errors. The vault's public tools still refuse a Cloud rewrite start.

### D4. The reference scheme: emit the new one, resolve both forever

New references use `evermatter://`. The resolver accepts both schemes with no end date, because references live in places we never rewrite: users' notes, other agents' memories and ledgers. A tool result emits references in the new scheme, except where it echoes the caller's input unchanged. The MCP server registers its resources under both schemes, including the adoption run resources and the artifact-recovery prefix.

### D5. The package moves with an alias

The import package becomes `evermatter`. An `exomem` alias package follows the existing `kb_mcp` contract:
- `exomem.<submodule>` is the same module object as `evermatter.<submodule>`;
- `python -m exomem` and `python -m exomem.<submodule>` run like the new names, so installed service units keep working;
- the deprecation line goes to the log, never to a hook's stdout.

`kb_mcp` re-targets to the new package. The same commit moves the internal settings names from `EXOMEM_X` to `EVERMATTER_X`: every reader, and every in-process writer such as test fixtures, the demo and command-line flags. The rename rule in `rename-agent-surfaces-to-evermatter` D3 then runs the other way, renaming `EXOMEM_X` into `EVERMATTER_X`. The rename is one commit of moved files and rewritten imports. It lands in a freeze window that the Session manager announces to open branches, and it changes no constant (D0).

### D6. Machine-local state moves by rename

An explicit command renames `<state home>/exomem` to `<state home>/evermatter` on the same filesystem, with the mode config and the import journals, on Linux, macOS and Windows. The rename is atomic and takes no extra disk.

- **One decision per user.** Every location this command moves takes its name from one decision anchored on the state home: the new name when the new state home is a real directory or the old one links to it, else the old name when the old state home or another old location exists, else the new name. No location resolves on its own, because the first folder created under the new name would then split it from the rest. The hooks and the service scripts (`_service-common.sh`, `_service-common.ps1`) mirror the rule, and a test keeps the mirrors in step.
- **Every service that names the state moves with it.** The command finds each installed unit that runs the product (systemd user units, launchd agents, and every Windows service whose application runs the product, whatever its name) and whose state lies inside a moving location: its pin names one, or it has no pin and follows the state home. A unit with a pin there is re-pinned; a unit without one is stopped and started again. A unit that runs no product entry point and holds no pin is left alone unless its arguments name a moving path. The pins change all together or not at all: a failed rewrite restores every pin already written before the renames revert. It stops each one, rewrites each pin, and starts each one again after the move. On Windows the pin is the `EVERMATTER_STATE_ROOT` line in the service's app-directory `.env`, which the server loads over its registry environment. A unit that names a moving path where the command cannot rewrite it, such as an ExecStart argument, makes the command refuse and name that unit. A service never reads its state through a link, because its secure directory walk refuses links on every platform, so the pin rewrite is what carries a service across.
- **A link stays at each old path.** After a move, a link (a symlink on POSIX, a junction on Windows) at each old path serves plain readers that still name it, such as an older release or an old hook. The undo renames back and leaves a link at each new path. Without it, a process the command missed could recreate the new state home as a real directory and flip the decision to an empty store. The links stay until the Removal review.
- A running service never moves its own state: the command refuses while any other process of the user holds a file under a moving location. The undo is the reverse rename.
- `%ProgramData%\exomem` on Windows, the installer-owned paths and the local unit names move through the installer and upgrade path (task 5.4), not through this command. The machine-wide folder takes its own decision, anchored on `%ProgramData%` and never on one account's state home, because the LocalSystem service and every account's CLI share it; the elevated installer switches it for all of them in one step.
- `~/.cache/exomem` is a boundary decision and keeps its name until the Removal review. `%LOCALAPPDATA%\Exomem\managed-install.json`, `~/Library/Logs/Exomem`, the temp-dir `exomem/logs` fallback and the recall canary units follow D8.
- **A managed install moves on the same request.** The owner's explicit request (`--move-to-new-names`) is the only trigger. An unattended or ordinary upgrade never moves an install on its own. Every name the move uses comes from the installed-unit decision in `install_names`. That decision is anchored on the installed unit, and it is separate from the state-home decision of the first bullet. The move holds the default unit's installer lock and the managed operator lock. A managed upgrade, the unattended run included, holds that installer lock from the moment it has read its names until it exits (the unattended parent hands it to its transient run, which holds it until the run exits), so a move never lands inside an upgrade. An upgrade that read its names before a move finds its unit gone once it holds the lock, changes nothing and asks for a rerun. The move renames the unit's own name in `--unit-name` and in the stop drop-in, and rewrites the paths in the `active.json` release record. It refuses while the runtime holds an open transition, stop intent or launcher refresh record, or a failed install transition waits to resume, and while an unattended run under the install's current names is active, which covers a run from an earlier release that holds no installer lock. It checks these under its locks. Those records name the old unit and paths, so finishing them first is the only safe order. The undo reverses each step and restores the old names. After a move, `upgrade.sh` and the unattended upgrade find the unit, runtime and manifest through the shell mirror of the installed-unit decision in `_service-common.sh`. `install_names.py` mirrors the managed runtime's record names, and `tests/test_install_names.py` keeps both mirrors in step. The unattended run's transient unit takes its prefix from the installed-unit decision: `evermatter-unattended-upgrade-<id>` on a new or moved install, `exomem-unattended-upgrade-<id>` otherwise. A new run refuses while a run under the old or the new names is active: the default unit's id moves with the prefix (`exomem-unattended-upgrade-exomem` and `evermatter-unattended-upgrade-evermatter`), and another unit keeps its id under both prefixes. After a move, the move resets a failed run unit under the old names. The recall canary units follow D8: `upgrade.sh` refreshes the canary through the serving release's `canary_systemd`, so an installed unit keeps its name.

### D7. Cloud infrastructure: stored names stay; what people see moves

Most Cloud names live in stored objects, in selectors that Kubernetes cannot change, or in contracts with other systems. Those keep their spelling. The names that people see move: image provenance assets, the image-family predicate type and the product metrics.

Kept names and their reasons:
- **Label and annotation keys under `exomem.io/`.** The tenant isolation policy, the image qualification bindings, the NetworkPolicies and Kyverno's object selector read these keys. Each cell StatefulSet's selector holds `exomem.io/cell`, and Kubernetes refuses a change to a selector. A new key also goes under `exomem.io/`, so that every selector and admission rule reads one domain. The `release.exomem.io` API group keeps its bytes (D0).
- **The four `exomem_hosted_scheduler_*` metric names.** The v1 hosted-schedules contract with the control plane names them, and the scheduler chart refuses to render unless they match. They move with a v2 of that contract.
- **The Helm release and chart `exomem-platform`.** The release history holds the rollback targets. Every chart object carries the release name in its ownership annotations, and the subcharts use it as a workload label.
- **Host units that the Ansible roles install.** The K3s agent on a dedicated host requires `exomem-cells-ready.service`, so a wrong step in a rename stops every cell on that host. A unit for a new purpose takes the `evermatter-` prefix.
- **Cell namespaces, secrets and cellctl tables.** Renaming a live one is a migration with data risk and no visible gain. A new cell's namespace also keeps `exo-cell-`: no person sees it, every existing cell keeps that prefix, and a second prefix for new cells would make the fleet carry two names for good.

Moved names:
- **Images and their provenance assets.** The release pipeline publishes every image under `ghcr.io/substrate-systems/evermatter*`. The old repository stays allowed while a running cell or a rollback target uses it. New releases name their provenance assets `evermatter-image-*`, and release recovery reads both prefixes, because a published release never changes.
- **The image-family predicate type.** It moves readers first (D1). The chart, the admission policies and the release verifier code accept both types from this change on. The verifier CronJob runs the image that the platform values pin, and an older verifier image checks only the last type it is given, so the old type stays last until the signer flips. The signer flips in the order of task 6.2.3: readers first, then the flip, then a real-cluster admission run on the first release signed under the new type, before the platform adopts it, with a revert as the undo. That order matters because admission refuses an image it cannot verify and a wrong flip stops every cell upgrade.
- **Product and executor metrics.** Every install serves the product metrics at `/metrics.json`, and the public docs list them, so they move to `evermatter_*`. The metrics snapshot restores old names to new ones, and the executor's alert rules read both names for one release.

Each kept name moves only through its own change, with its own trigger: a fleet rebuild that recreates every cell for the labels, the Helm release and the host units, and a schedules v2 contract for the four scheduler metrics. A label key moves by dual-write only. Writers set both keys with equal values, and admission accepts the new key only as an exact copy of the old one. A cell StatefulSet keeps its selector, because Kubernetes refuses a change to it. A selector change needs the StatefulSet deleted with `kubectl delete --cascade=orphan` and recreated, so a later label move names that step for each cell or leaves StatefulSets on the old key. Other selectors switch after a census shows every object carries both keys. Writers then drop the old key.

Cell namespaces stay `exo-cell-<cell id>`, and a new secret or cellctl table follows the naming of its existing family. cellctl, the memory-health template, the runbooks and the rehearsal build `exo-cell-<cell id>` from the cell id:
- Readers that discover or check namespaces also accept `evm-cell-<cell id>`: the key custodian, the protected executor, the chart's admission and network policies, break-glass, operator access, the restore tooling and cellctl's twin check. They look for both names and stop when both exist, and cellctl sends such a cell to `IDENTITY_CONFLICT`. Only cellctl and a cluster admin can create a namespace that matches the cell pattern.
- Substrate migration 0123 added the column `exomem_cloud_cells.namespace`, with a check that allows only the cell's own two names and a trigger that refuses any change to a stored name. Nothing writes it, and Substrate's readers treat an empty value as `exo-cell-<cell id>`.
- The cell gateway is a separate image: a manual publish builds it, and it reaches production only when the `exomem-platform` values pin its digest.
- A change that later chooses `evm-cell-` for new cells ships cellctl's stored-name reader and its writer together, and moves every per-cell runbook command and template to that name with a check that the name belongs to the cell. It first confirms that the live gateway digest reads the stored name, sets one rollback floor for the whole platform release, rehearses a full `evm-cell-` lifecycle that includes an MCP request through the gateway, and records why the second prefix is worth its cost.

### D8. Names that a new install still creates

The first inventory missed some names and kept others for convenience. A new install must create none of them, so they move here. Each follows D1: the release that reads both names ships before the release that writes the new one. No step renames or rewrites what an install already holds.

Every path below has one precedence, for readers and writers alike: the old path while it exists, else the new one. A reader that preferred the new path while a writer kept the old one would serve stale data after a rollback.

| Name | Readers (first release) | Writers (second release) |
|---|---|---|
| `%LOCALAPPDATA%\Exomem\managed-install.json` | `install_info` and the Windows installer take the record in the old folder while it exists, else one in the state home of D6; with no record, this release writes the old folder | The existing record while there is one, else the state home of D6 |
| `~/Library/Logs/Exomem`, temp-dir `exomem/logs` | Everything that resolves the log folder finds either | `~/Library/Logs/Evermatter` and temp-dir `evermatter/logs` where no old folder exists |
| `exomem.log`, `exomem-cli.log`, `exomem-media.log`, `exomem-door.log` | `obs_cli`, the restart and service scripts, the doctor hint and the Cloud rehearsal tools accept both names | A folder that holds any `exomem*.log*`, rotated or in `archive/` included, keeps the old names; else `evermatter*.log` |
| `exomem_view`, the stamp on every generated frontmatter view | The proof that a page equals the current render renders with the key that the page's bytes carry. Edit-back strips both keys, and both are reserved field names | A page gets `evermatter_view` when something else makes it render again |
| `exomem_version` in a retained history entry | Accept both keys for good, because an entry is never rewritten. A transition token or fold manifest keeps the key that it was sealed with, so a retry or a waiting fold plans the same bytes | A new token or manifest seals `evermatter_version` |
| `exomem-recall-canary.service` and `.timer` | The canary installer and `upgrade.sh` find either unit | An installed unit keeps its name; a first install uses `evermatter-recall-canary` |
| The `Exomem-Upload-*` headers | Read either spelling through `wire_headers` | Emit both spellings, as the other internal headers do |

The backup suffix, the retired-skills folder and export file names take the new name at once, because nothing reads them back.

Two costs and one exception. The stamp proof renders an older page twice once writers use the new key, because it tries the release's own key first. The D8 fallbacks are reviewed with the others at the Removal review. `upload_sender.sh` reads three upload headers under the old spelling only, so writers keep emitting both spellings until it reads either.

The Rust engine under `native/` knows only the old view stamp and the old version key. It accepts both in a release of its own before any writer moves (task 8.4), and its writers move together with Python's (task 8.3).

These stay, each for a named reason.

- **`~/.cache/exomem`.** It holds the writer lease state and the mutation lock. Two releases on one machine that resolve two folders could both write the vault.
- **The upload secret and cell-refusal headers.** An intermediary allows them by exact name (`wire_headers`). They move with a later version of the upload contract.
- **`/tmp/exomem-logs` in the Cloud image.** The admission policy requires that exact value, and no person sees it (D7).
- **`.cache/exomem-nudge` and `.cache/exomem-continuation` in client homes.** Hook scripts are copies in client homes and plugin bundles, each at its own version: one copy that has not been refreshed recreates the old folder and strands what newer ones saved. The path is also hashed into every checkpoint, and no person sees it.
- **Other names that mark stored data or a lock (D0).** The in-vault `.exomem` directory, `exomem_release` in export manifests, the `# exomem-history:` header, the presentation markers in pages, the restic tags, the `exomem-state-stage` folder and `.exomem-session-locks`.
- **`exomem-manifest.json`, `.exomem-store` and `.exomem-series.json`.** Each is a file that marks stored data: an export archive, an external media store and a staged import series inside a vault. Every release finds the data by that exact name, so they keep their bytes like the other stored fences (D0).
- **The temporary `exomem-locks-<user>` folder.** Processes of different releases on one machine must meet in one lock folder, as for the writer lease.
- **The `exomem-artifacts` model cache.** It holds large downloaded files that releases share, moving it needs a release of readers first, and no person sees it.
- **`exomem-service-release` and `exomem-endpoints.yml` on Windows.** Defaults of the Windows install and tunnel scripts. They stay until a change to them can be run on a Windows host.

## Risks / Trade-offs

- **Users' own queries.** Obsidian queries, templates and plugins that a user wrote against `exomem_id` stop matching after the rewrite. The preview lists the notes that contain them, and the release notes say so.
- **Approvals in a personal vault.** An owner who runs the job meets the same stale releases and approvals as on Cloud (D3). The preview does not count them yet (task 3.9).
- **Sync churn.** A vault under git or a sync service sees one change to every note. The job runs only on request, so a personal vault's owner chooses the moment.
- **Branch conflicts.** The package rename conflicts with every open branch, so it lands in an announced freeze window.

## Removal

On or after 2027-11-23, review the use of the `exomem` alias package, the old state-path fallback and the links that the state move leaves, and remove each only with evidence that nothing uses it on any supported platform. The `exomem_id` reader and the `exomem://` resolver stay, because the rewrite runs only on request. The D8 fallbacks are reviewed then too; the `exomem_version` reader stays, because a retained entry is never rewritten.
