## Context

A Cloud cell is one pod with one encrypted volume on a node that the operator runs. Its runtime embeds, indexes, links and recalls the vault in plaintext memory. That server-side work is the product, so strict end-to-end encryption does not fit: an encrypted sync bucket gives a connector nothing to query.

Current key custody and access paths (from `origin/main`):

| Item | Where it lives | Who can read it |
|---|---|---|
| Volume passphrase | One Secret for every Hetzner volume, through the StorageClass node-publish reference | cluster-admin, node root, anyone who restores a datastore snapshot |
| Backup data keys | Per cell, wrapped under one backup master key in the control database; restic passwords rendered into each cell's Secret | cluster-admin, node root, anyone with a database backup and the master key |
| Cell bearer root | One Secret, read by cellctl and the gateway | cluster-admin, node root |
| Everyday read-only kubeconfig | On the server node, in root's home | anyone who logs in to the node as an administrator |
| Cluster audit log | On the server node, seven-day rotation | root can rewrite it |
| Admin capabilities outside SSH | Provider API token, K3s server token and CA material, snapshot restore credentials, Terraform state, SOPS/age escrow | whoever holds each credential |
| Dedicated-host disks (planned) | LUKS2 under the volume group, unlocked by Tang on the server node | root on the server |

The everyday operator identity has no exec and no Secret reads. But reaching it requires a node login as an administrator with passwordless sudo. The admission rule that denies exec in cell namespaces "guards against accidents, not intent". Automated agents now run many operator procedures with the operator's credentials, so a boundary that relies on good intent is too weak.

## Goals / Non-Goals

**Goals**
- Keep routine and deploy credentials, and the automation that holds them, away from every path to tenant content.
- Make content access deliberate, need the operator's physical presence, and leave a retained, tenant-visible record of what the record received.
- Let a tenant opt in to a lock that leaves no platform-held copy of their keys, once platform backup retention has passed.
- Make a deleted cell's keys expire everywhere by a stated date.
- Add no material infrastructure cost on the current hosting.

**Non-Goals**
- Operator-blind cells. Without hardware memory encryption, root on an unlocked cell's node can still read it. Confidential cells are out of scope (D8).
- A complete, tamper-proof record of what root does on a node. Root controls the record's sources (D4).
- End-to-end encryption.
- Protection against the AI client the tenant connects. It receives whatever recall returns.
- A move to a shell-less node operating system. It adds friction for the operator but no blindness, because the operator still holds its API.

## Threat model

Adversaries, in the order this change ranks them:

1. **An agent or attacker holding the operator's routine credentials.** It wants content and may run any procedure that those credentials allow. It cannot touch the operator's authenticator.
2. **The operator acting deliberately**, with every credential and their authenticator.
3. **A provider insider** with access to volumes, snapshots, backups or disks.
4. **Compelled disclosure** of stored data.

Already handled elsewhere: other tenants (namespace, volume and network isolation) and the public edge (`cloud-operator-access`).

Out of scope, and stated as limits:
- the tenant's own devices;
- the AI client;
- a malicious release that passes review and is published, because it is public and permanent.

What each mechanism stops:

| Mechanism | Stops | Does not stop |
|---|---|---|
| Per-cell keys (D1) | One leaked content key exposing every cell; a deleted cell's keys surviving past platform backup retention (D2) | Anyone holding the platform master key in standard mode |
| Tenant lock (D3) | Reading a locked, stopped or deleted cell; decrypting its backups or stored media offline, once earlier platform copies have expired; compelled disclosure of stored data | Root on the node while the cell is unlocked, through the decrypted mount, a memory read, or code that captures the key; the operator forcing a lock and capturing the key at the next unlock; reading an unlocked cell through the gateway |
| Access record (D4) | Erasing events after the record received them; an unnoticed shipper outage | Root on a node omitting, altering or forging events before they leave it while heartbeats continue; reads inside a session that the record shows only as a session |
| Tenant access log (D5) | Access that the record received but the tenant never hears about | Events the record never received |
| Access tiers and presence check (D6) | Adversary 1 reaching any content path or admin credential; a deploy of an image that the release workflow did not build from a source that `main` contains | Adversary 1 merging code to `main` through a pull request and the required checks, then releasing it. That path is public and permanent, but on this repository no second person reviews it. Also adversary 2 |
| Truthful claims (D7) | Users trusting a property that is not in force | — |

**Core truth.** Without hardware memory encryption, whoever controls the node that runs an unlocked cell can read it. This change keeps automation and routine credentials away from that path. It makes the act need the operator's presence, records what passes through the cluster API and node logins, and ends stored platform copies of a locked cell's keys. No mechanism in this change removes the live path. Confidential cells could remove it, and they are out of scope (D8).

## Decisions

### D1. One cell root key per cell; every content key hangs under it

A **content key** is a key that decrypts the cell's content without any other tenant-held key. A per-cell **infrastructure key** decrypts only the ciphertext of a tenant-held inner layer, so it alone opens no content. Only a tenant-locked cell has an infrastructure key (D3).

cellctl mints a 256-bit cell root key in standard mode. In tenant-locked mode the tenant's client mints the root as D3 specifies. Every content key is derived from the active root or wrapped by it:

- the volume passphrase, in standard mode;
- the inner-layer key, in tenant-locked mode;
- the media key bundle of `add-cloud-media-store`;
- any later key that decrypts content.

The restic repository password is outside this hierarchy: each cell generates its own in both modes and keeps it out of controller custody (`contain-cloud-controller-compromise` D5).

Wrapping uses AES-256-GCM, with the cell ID, purpose and version as additional data. This is the shape that backup keys already use. A tenant-locked cell's outer volume passphrase is an infrastructure key; cellctl keeps it per cell, wrapped under the platform master key, as in standard mode.

**Standard mode.** cellctl stores the cell root key wrapped under the platform master key in the control database. The operator can therefore unwrap it, and the privacy copy says so (D7). Per-cell keys still bring three gains:
- one leaked volume passphrase or restic password exposes one cell;
- deletion expires a key that only one cell used (D2);
- the tenant lock (D3) re-roots one key per cell, not every content key.

**Hetzner volumes.** The StorageClass names the volume Secret through the external provisioner's templated node-publish parameters, so each cell's volume reads a Secret in its own namespace. The pinned hcloud CSI driver reads `encryption-passphrase` from the NodePublish Secret (`infra/helm/platform/HCLOUD_CSI_PROVENANCE.md`). A real-volume create, mount and remount drill must pass before any cell moves, as that file requires.

**Early check 1.1 result (2026-11-06).** The drill ran on a disposable Hetzner Cloud server (cx23, fsn1) in a dedicated, otherwise empty project. The drill operator deleted the server and its volumes afterwards. It used K3s `v1.35.6+k3s1`, the `hcloud-csi` chart `2.21.1` with this repository's `hcloud-csi` values and image digests, and the per-cell StorageClass from `cloud-storage-class.yaml` with its parameters unchanged. Three namespaces each claimed a 10 GiB volume:
- `cell-a` and `cell-b` each held their own `cell-credentials` Secret. Both volumes were created, attached and mounted, and each pod wrote a marker. After both pods were deleted and recreated on the same node, each read back its own marker. The driver closes the LUKS mapping at unpublish, so this was a full close and reopen.
- `cell-c` held no Secret. Its volume was created and attached, and kubelet refused the mount with `fetching NodePublishSecretRef cell-c/cell-credentials failed`, before the driver was called. The external provisioner resolves the Secret in the claim's namespace, and kubelet mounts nothing without it.
- `cryptsetup luksDump` on both mounted volumes reported `Version: 1`, cipher `aes`, mode `xts-plain64`, hash `sha256`, and one enabled key slot. This confirms the LUKS1 format below.
- `cryptsetup open --test-passphrase` accepted each volume's own namespace passphrase and refused the other namespace's.

The drill used hand-made Secrets, so it proves the StorageClass and driver contract, not cellctl's rendering of them (task 1.3).

**The driver fails open on an empty passphrase.** The pinned driver sets up LUKS only when `encryption-passphrase` is non-empty (`internal/volumes/mount.go`, tag `v2.21.1`). If the Secret exists but lacks the key or holds an empty value, a blank volume gets plain ext4 with no error. The drill did not test that case. cellctl's manifest default for the volume passphrase is an empty string, and the reconcile path always derives a value today. Task 1.3 makes cellctl refuse to render a `cell-credentials` Secret with an empty passphrase.

**Existing volumes.** A LUKS keyslot change alone keeps a volume's master key. The pinned driver formats volumes as LUKS1 (`internal/volumes/cryptsetup.go`, tag `v2.21.1`), and cryptsetup re-encrypts LUKS1 only offline. Migration therefore reuses the existing relocation path of `move-cloud-cells-to-local-storage` (its D4):
1. stop the cell under a hold and take a fresh backup;
2. create a new volume under the cell's own passphrase, which gives it a new LUKS master key;
3. restore into it, verify recall, governance status and a governed write;
4. start the cell, and delete the old volume after a soak.

The downtime is one backup plus one restore, measured per size class in task 1.4. A cell counts as migrated once it runs on the new volume.

**Local storage.** `move-cloud-cells-to-local-storage` encrypts at the node level and calls per-tenant keys a non-goal (its D2). That non-goal is superseded. TopoLVM has no per-volume encryption, so a per-volume LUKS2 layer under the cell's passphrase needs its own integration. Task 1.6 names that integration, its maintained basis or custom part, and its owner before the cutover. Until it ships, a cell on local storage does not meet the per-cell key requirement, and the privacy copy may not claim it for that cell.

**Content scratch.** Today a cell also writes content outside its volume. The runtime's `TMPDIR`, media job scratch (video frames, OCR images, transcripts) and import and export staging sit on disk-backed emptyDirs on the node, and Hetzner Cloud node disks carry no encryption. Every content-bearing scratch path therefore moves onto the cell's own encrypted volume, inside the inner layer when the cell is tenant-locked, or into a memory-backed emptyDir within the cell's memory limit. The same rule covers core dumps and swap: cell processes write no core dumps, and node swap is off or encrypted. A memory-backed emptyDir survives a container crash, so a crash-locked cell restarts in a new pod. Until all of this holds for a cell, the per-cell encryption claim and the tenant-lock claim are not claimable for it. Task 1.7 inventories the paths and moves them.

#### Batch A implementation decisions

The additive C1 contract stores the wrapped root and its platform master version together.
`cellctl` locks the row while it creates the root and rewraps the existing restic password, a transitional step that ends when the cell-held password of `contain-cloud-controller-compromise` D5 replaces it.
It rechecks deletion under that lock and refuses partial key state.
Root presence selects the content wrapping protocol; legacy reads exist only before conversion.
HKDF derives the volume child with the cell, purpose and protocol version bound in its context.
The independently wrapped B2 API credential remains available for cleanup.
The media-store producer does not exist yet; its future implementation must use this root.

The chart adds a configurable per-cell Hetzner class without editing the immutable legacy class.
`cellStorage.domain=per-cell` selects it for fresh claims after the real CSI drill.
An explicit `exomem.io/move-storage-class` destination extends the existing stopped-backup relocation machine.
C1 records the destination and current transition pointer before claim removal, so a controller restart resumes the same move.
The existing `custody_observation` JSON owns `retained_volumes`, an inventory of every retained copy.
Each record contains `volume_id` and its original `storage_class`; either value can remain null when evidence is incomplete.
The controller adopts earlier singular evidence and deduplicates complete identities without replacing a recorded class.
Starting another planned or emergency move appends its source volume instead of overwriting earlier custody.
The retained volume remains available for rollback until separate acceptance and soak evidence permits its destruction.
After that cleanup, `exomem.io/move-accepted-volume` names the exact old volume.
The controller removes only the matching inventory entry when its recorded Hetzner class and provider absence both match.
It clears the transition pointer only when that pointer names the accepted entry.
Ambiguous or incomplete custody remains unknown, and every remaining entry prevents finite destruction or compliance claims.
An old local volume needs its own future absence proof; a Hetzner lookup cannot prove it absent.
The existing local-storage and import-admission rules still apply.

The canonical ZIP writer accepts a binary sink, and the canonical verifier accepts a seekable reader.
The local Path wrapper keeps its local-file safety checks.
The export Job stages one multipart part, uploads it, and reuses that file.
After part verification, the controller completes a private object and persists its version and packing report.
A separate cell-image Job verifies that exact version before C6 becomes ready.
It uses maintained `fsspec[http]` with a known size, encoded URLs, a bounded block cache and Range reads.
The Job receives no cell volume or cell key Secret.
A per-export Secret supplies its short-lived GET capability without exposing it in routine-readable workload metadata.
C6 cleanup removes only that export's Secret.
Publication remains fenced against newer supersede and deletion requests, and failed cleanup retries from C6.

| Content path | Batch A location | Boundary |
|---|---|---|
| Runtime `TMPDIR`, OCR images and media subprocess scratch | `/data/scratch/tmp` | Same volume; outside `/data/vault` and `/data/host` |
| Import staging and age identity | Existing `/data/.import-*` and `/data/.import-keys` | Same volume; outside canonical backup roots |
| Writable Job restic cache | `/data/scratch/cache` | Same volume; outside canonical backup roots |
| Owner export part | `/data/scratch/export` | One reusable temporary file; no whole archive |
| Read-only backup and clone Job cache and temporary files | Memory-backed emptyDirs whose caps use the existing Job memory limit | The shared Pod cgroup enforces the combined budget; never writes into the clone |
| Fixed `/tmp` fallbacks and content-free logs | Memory-backed emptyDir capped at 64 MiB | Inside each Pod's memory limit |

Cell commands disable core dumps before execution.
K3s service templates also set `LimitCORE=0`, and the existing node sysctl file discards piped core streams.
These are prepared node controls; this batch does not change the development host.
Observed node swap and core policy remain unknown until the deployed node supplies evidence.
The custody observation separates configured scratch from proven compliance and never blocks unrelated service.
Tenant lock and its new-Pod crash recovery remain group 5 work.

The real CSI create, mount, remount and `luksDump` drill passed on 2026-11-06 (D1, "Early check 1.1 result").
Live capture/media/export canary inspection and per-size migration downtime also remain open.
Static manifests, PostgreSQL tests and HTTP-boundary tests do not close those tasks.

The lab compared one completed, canonically verified export per arm with the same fixture and TLS provider boundary.
The process instrument was `/usr/bin/time`, including Python, pytest, fixture setup and the disposable storage endpoint.
The baseline used the whole-archive path; the candidate used streaming plus remote verification.
One paired sample recorded 2.74 s and 139668 KiB peak RSS before, then 4.42 s and 147288 KiB after.
This is descriptive lab evidence, without a confidence interval or a performance conclusion.
It measures no real CSI operation, encryption cost or migration downtime.

### D2. Deleting a cell destroys its live keys; platform backup copies expire by a stated date

Cell deletion destroys every live copy of the cell root key, of the content keys under it and of any infrastructure key: control-database rows, cell Secrets and the tenant's wraps.

Platform backups still hold earlier copies:
- control-database backups hold the platform-wrapped cell root key;
- cluster datastore snapshots hold the cell's Secrets;
- the backup bucket holds hidden object versions until its lifecycle deletes them.

These expire with their retention, and the platform master key alone cannot revoke them.
The controller retires database content wraps before Kubernetes or provider reads.
It independently deletes the cell's child Secret, while cleanup keeps the separately wrapped B2 credential.
Namespace and workload absence must prove that no live process retains a child key.
Only then can `last_live_key_destroyed_at` start the retention clock.

`CELLCTL_KEY_RETENTION_SOURCES` records deployed control-database, cluster-datastore and object-version policies.
Each source records its name, retention window and observation time.
`keys_expire_at` uses the longest known window after the last live copy disappears; the amendment below refines how each window counts.
Missing policy or absence evidence stays unknown; past deleted rows receive no invented date.
Legacy shared keys and retained old volumes also keep complete destruction unknown.
The owner status exposes this evidence independently of cell availability.

A shorter window needs master-key epoch rotation: re-wrap every live root key under a new master key, then destroy the old key and every escrowed copy. That is deferred to its own change, because it touches every cell and the escrow procedure.

*Amendment, 2026-11-22: sources per store, enforced bounds and a confirmation.* A forecast built from hand-typed windows can state a date that no system enforces. These rules close that gap:
- **Per store.** A deleted cell's backup-object window comes from the source whose `bucket` matches the cell's backup bucket (`backup_store` in `infra/cellctl/src/cellctl/manifests.py`). Cells created before the locked cell-data bucket existed keep their original bucket, and new cells use the locked one. The datastore snapshot and control-database sources apply to every cell. A cell whose bucket has no declared source keeps `keys_expire_at` unknown. The legacy bucket never deletes a hidden version, so a cell backed up there stays unknown for good.
- **Two kinds of window.** A stated date rests only on bounds that hold when the platform's own jobs stop, and on effects the platform has already observed.
  - *Provider-enforced windows* count from the cell's last live key: the provider's lifecycle and lock settings for the datastore snapshot bucket, and, for control-database backups, a bucket rule that hides every backup file a fixed time after upload. Every bucket window adds the provider's observed delay. When group 5 is taken up, `lock_complete_at` follows the same two kinds of window. A retention that only the backup tool's own count keeps gives no time bound, so a store without such a bucket rule stays undeclared.
  - *Job-dependent windows* count from the job's observed effect, and the date stays unknown until that effect is observed. The locked bucket's current versions leave only through the custodian's purge, which hides them and skips held cells (`automate-cell-storage-deletion` D2). Its window starts at the hide time that a listing of the cell's prefix observes. It then runs for the bound that `automate-cell-storage-deletion` D2 sets after a hide (R + 1 days, which the watcher already computes), plus the provider's observed delay. Node-local datastore snapshots leave only through K3s's count-based rotation (`etcd-snapshot-retention`). That store clears once K3s's `ETCDSnapshotFile` records list no node-local snapshot older than the cell's last live key.
- **One source.** The deployment renders the windows from the Terraform outputs that set them, with `observed_at` set to the provider readback time. Nobody copies a number by hand. A source observed longer ago than `cellctl.keyRetentionMaxAge` makes the forecast unknown. The chart's schema rejects a zero or negative maximum age, which would make every date unknown. A very large value lets a stale source stand; the deployment's value states that trade-off.
- **Forecast, then confirmation.** `keys_expire_at` remains a forecast. The owner status reports the platform copies expired only after the date has passed, a listing finds no file version under the cell's prefix in its backup and media buckets, hidden versions included, and the node-local snapshot store has cleared. It never reports the keys destroyed. The build plan below names who runs the listing and how its result reaches the owner status.

*Task 1.5 build plan, 2026-12-02.* The amendment above stays the contract. These choices implement it; task 1.5 and the `cloud-cell-key-custody` requirement follow them.
- **Control-database window (infrastructure repository).** The bucket rules alone bound the window: every backup file hides 30 days after upload, whatever pgBackRest's retention keeps. pgBackRest therefore keeps its count-based retention. The control-durability bucket replaces its whole-bucket rule with 12 prefix rules. Terraform reads the repository path and the stanza from the `postgres` role defaults, so the rules match what pgBackRest writes. The backup sets (`<repo path>/backup/<stanza>/20`) and the WAL archive (`<repo path>/archive/<stanza>/1` to `/9`, every PostgreSQL version) hide 30 days after upload. The info files and the backup history (`…/backup/<stanza>/backup.` and `…/archive/<stanza>/archive.`) keep only the delete-after-hide rule. Every WAL push loads `archive.info` and pgBackRest rewrites the info files only when a backup runs, so an age rule on them would stop WAL archiving once backups stop; a restore also needs them. Every rule deletes a hidden version one day after the hide, and cancels an unfinished large file one day after it starts, because pgBackRest never cancels an upload that stops halfway. The window is 30 + 1 days plus the provider delay, equal to the datastore snapshot bucket's, so it moves no cell's date. Terraform refuses an age under 30 days and a delete-after-hide under one day. Its output `pgbackrest_retention` (schema 1) states the bucket name and the three day counts, and the render refuses a readback that differs from them. The infrastructure repository's contract test pins which prefixes the rules cover. Restores stay whole only while the history the backup tool keeps spans well under 30 days: raising its full retention far, or adding differential or incremental backups that rest on an older full set, needs the age raised with it. A WAL archive that stalls across the last live key for longer than the provider delay uploads older WAL late, so that WAL outlives the date; the freshness alert reports the stall, and a recorded date is not corrected.
- **Backup freshness first.** The age rule removes backups for good once the nightly backup has stopped for about 26 days. Before the rule applies at 30 days, the key watcher alerts when the newest finished backup is older than 36 hours. pgBackRest writes `<label>/backup.manifest` when a backup completes, so the watcher dates each set by that file, and the files of a backup that stopped halfway never read as fresh. The watcher uses a list-only key on `<repo path>/backup/<stanza>/`, created in the control-durability root. Applying the rule changes a live system, so it waits for the operator's approval. The release first applies the prefix rules at today's age, makes the alert live, checks that every kept backup and the WAL it needs is under 30 days old, and only then sets 30 days, updating the watcher's pinned rules in the same step.
- **Sources.** Each `cellctl.keyRetentionSources` entry gains `starts`: `last_live_key` for a provider-enforced window, or `observed_hide` for the locked bucket's job-dependent window. An `object_versions` entry also names its `bucket`. The datastore snapshot and control-database buckets are `last_live_key` sources. The locked cell-data bucket is an `observed_hide` source with a window of R + 1 days. Every window adds the provider delay, whose one home is `PROVIDER_DELAY_SECONDS` in `infra/scripts/b2_key_watcher.py`; the render imports it. A bucket window is also at least the bucket's unfinished-upload cancel days, because the parts of an upload that stopped halfway hold backup bytes; the render refuses a bucket whose rules cancel none, and the etcd snapshot bucket's rule cancels them after one day. The legacy bucket gets no source.
- **Age check once.** cellctl checks `cellctl.keyRetentionMaxAge` (whole seconds above zero) only at the last live key, against the sources it records then. A cell whose sources were stale at that moment keeps `keys_expire_at` empty for good. The deployment's value is therefore longer than its usual time between platform upgrades, and the key watcher's hourly drift alerts cover a policy change in between. The pinned set must include the datastore snapshot bucket's settings, in its account entry, and the control-database bucket's lifecycle rules, in its `control_backup` entry. The control-database watch key may list only that bucket and its backup sets, so the watcher compares that bucket's rules, not its other settings. A repository path or stanza on the control host that differs from the rules leaves the watched prefix without new backups, so the freshness alert fires. A planned retention change updates Terraform and the pinned set together, which raises no drift alert, so its procedure also renders the sources again and upgrades the platform.
- **Evidence from cellctl's own listing.** cellctl's deletion relay (`deletion_relay.py`) already lists every version under a granted cell's prefix in the backup and media buckets after `purge_after`, with list-only views. The relay runs this listing, not the key watcher, because cellctl writes the forecast either way and the relay already lists the same prefixes. The watcher stays an independent alarm for a stalled or early purge. From the relay's listing, cellctl records on the cell row:
  - `backup_hidden_at`: the newest hide marker, recorded at the first listing that shows no current file in either bucket, so a held or crashed purge sets no early start;
  - `backup_absent_at`: the first listing that shows no upload and no start entry in either bucket. Absence with no hide at all, such as a cell deleted before its first backup, meets the bucket window.

  The listing's version type gains the upload time, which the B2 adapter drops today. The relay reads each listing only as far as its answer needs: before the hide is recorded, to the first current file; after it, to the first stored version. A listing with neither is read to its end, where the newest hide marker is. The key custodian and the media meter share that type.
- **Forecast.** cellctl computes `keys_expire_at` in one place: the latest end among the `last_live_key` windows, and the bucket window counted from `backup_hidden_at`. The date stays empty until `backup_hidden_at` or `backup_absent_at` exists, and for a cell whose bucket has no source. The relay writes these columns while it lists, at most `RELAY_LISTINGS_PER_PASS` cells a pass, so no new scan of deleted rows runs. A cell backed up to the legacy bucket has no source, so it stays unknown for good.
- **Node-local snapshots.** cellctl lists `etcdsnapshotfiles.k3s.cattle.io` with a new read-only cluster permission and records `node_snapshots_cleared_at` once the records without `spec.s3` include at least one and none has a `status.creationTime` before the cell's last live key. A failed list records nothing, and so does an empty one, because K3s takes scheduled snapshots. K3s removes an on-demand snapshot only when later on-demand snapshots are taken, so one taken before the last live key keeps the cell unconfirmed until it is removed.
- **Owner status (Substrate).** A Substrate migration adds the three columns and grants cellctl's role their update. The status computes at read time, from the row: the copies have expired once `keys_expire_at` has passed and both `backup_absent_at` and `node_snapshots_cleared_at` are set. Until then it shows the forecast, or unknown.
- **Render.** `infra/scripts/render_key_retention_sources.py` reads `terraform output -json` from the durability, cell-data and control-durability roots. It reads each named bucket's lifecycle and lock settings back from the provider, with a list-only key for each account; each listing names its bucket, as a key restricted to one bucket must. It writes a values file that holds only `cellctl.keyRetentionSources`, with `observed_at` set to that readback. The platform upgrade passes it after the private values file.
- **Residue, and the promise it corrects.** A row update leaves the old tuple's bytes in database pages until the space is reused, and etcd keeps freed pages until a defragmentation. A backup taken after the last live key can copy those bytes, so the date bounds the copies made before it, not that residue. That residue opens nothing once the backup and media buckets hold no version of the cell's encrypted data. Removing it needs the master-key epoch rotation above. D7 and the owner status therefore promise less than "no copy remains". The date is when the platform backups taken before the last live key expire under the provider's rules. The owner status reports the copies expired only once that date has passed and the listings above find no version of the cell's encrypted data and no older node-local snapshot. Neither says the keys are destroyed, and D7 discloses that residue in later backups is not bounded by the date. This change rewords D7 and the requirement, and task 1.5 builds the owner status to match.

### D3. The tenant lock is opt-in and leaves no platform copy of its keys

**The invariant.** For a tenant-locked cell, no copy of its cell root key or of any content key (D1) is written to:
- the cluster datastore, which includes every Secret;
- the control database, except the tenant's own wraps;
- a log;
- any platform backup.

The CSI node-publish Secret therefore cannot carry a content key. A Secret deleted right after the mount still reaches datastore history and snapshots. The outer volume passphrase is an infrastructure key: it stays in the node-publish Secret as in standard mode, because it alone yields only the inner layer's ciphertext. The cell's content scratch lives inside the inner layer or in memory (D1, "Content scratch").

**Decision (2026-12-02, unlock methods amended 2026-12-06).** Use a node-local unlock agent with an inner LUKS2 layer. The tenant unlocks with a PRF passkey or an unlock password, and keeps a mandatory recovery code. Passkeys launch with the lock, behind no flag. "Customer-held keys" below sets the unlock methods, recovery and re-key.

The agent opens the inner layer on the existing per-cell CSI infrastructure volume. It holds the unwrapped keys in memory and passes the volume key to dm-crypt. The stock CSI node plugin handles the outer layer. The cell, backup and media pods stay in restricted namespaces and get only the filesystem or the purpose key they use.

#### Early check 5.1 measurements (2026-11-06)

This section records the original comparison with in-pod FUSE, which requires device and mount privileges in each cell pod.

**SQLite write latency.** The measurement ran on the cell storage stack from the 1.1 drill: a Hetzner CSI volume (LUKS1, ext4) on a cx23 server with AES-NI. It is a synthetic workload with the collection store's settings (`journal_mode=WAL`, `synchronous=FULL`), not a running cell. Each round made 1,000 single-row commits of 4 KiB, one 20,000-row bulk transaction of 1 KiB rows, and 5,000 point reads after a cache drop. Rounds rotated the layer order. The ranges below span three rounds per layer, and the baseline spans six.

| Layer | Commit p50 (ms) | Commit p95 (ms) | Bulk 20k (s) | Cold 5k reads (s) |
|---|---|---|---|---|
| Baseline: CSI volume as in standard mode | 2.83 to 3.16 | 12.1 to 14.2 | 0.37 to 0.52 | 4.0 to 4.4 |
| Inner LUKS2 nested on the outer dm-crypt device, one ext4 | 3.24 to 3.41 | 14.2 to 14.4 | 0.39 to 0.59 | 4.1 to 4.3 |
| Inner LUKS2 on a file-backed loop inside the outer ext4 | 9.76 to 10.46 | 22.1 to 26.2 | 0.52 to 0.73 | 4.2 to 4.5 |
| gocryptfs 2.4.0 (Ubuntu 24.04 package) over the outer ext4 | 10.63 to 11.08 | 17.5 to 20.5 | 4.61 to 5.09 | 4.1 to 4.5 |

The nested-block row ran on a second volume of the same class, which the CSI driver had attached but never mounted. On it, the drill formatted the outer LUKS1 layer by hand with the driver's format type, then nested LUKS2 and one ext4. Its comparison with the baseline therefore also includes any difference between two volumes.

These are descriptive single-host results, without confidence intervals. The block-level inner layer added 2% to 12% to commit p50 in each paired round. At three rounds that cost cannot be separated from run-to-run drift, because the baseline itself ranged from 2.83 ms to 3.16 ms. The file-backed variant cost 3.4 to 3.6 times the paired baseline, most likely through its second filesystem journal; the drill did not isolate the cause. On the bulk transaction, gocryptfs took 9 to 14 times as long as the paired baseline.

**Privileges.**
- *Node-local unlock agent.* A node DaemonSet needs device-mapper and mount privileges on the host. A block-level inner layer cannot sit under the CSI driver's own ext4. The pinned driver's source handles raw-block claims: it formats and opens LUKS before the bind mount, so the agent can take the opened outer device; a drill must still confirm this. The agent then owns the inner layer and the filesystem. Cell namespaces enforce the `restricted` Pod Security profile, which bars hostPath. The decrypted filesystem must therefore reach the cell pod through a path that Pod Security does not inspect, such as the agent's own CSI node plugin or a `local` PersistentVolume over the agent's mount. Task 5.1 chooses that path, and each option adds custom code.
- *In-pod FUSE.* The cell pod needs `/dev/fuse` and `SYS_ADMIN`. Both the `baseline` and the `restricted` profiles bar `SYS_ADMIN`, so the cell namespace would move to `privileged`. The encryption key lives in the memory of the FUSE process inside the cell pod.
- In both channels, root on the node can read the key (dm-crypt state or process memory), as the threat model states.

**Maintenance.** gocryptfs is a maintained upstream project; the channel code around it is still custom. The unlock agent is custom code on top of maintained cryptsetup and dm-crypt, as "Reuse" already states for the handover channel.

**WebAuthn PRF coverage, read 2026-11-06 from vendor documentation, release notes and issue trackers.**

| Client or provider | PRF | Source |
|---|---|---|
| iCloud Keychain: Safari 18+ on iOS, iPadOS and macOS; Chrome 132+ on macOS | Supported at create and get | <https://webkit.org/blog/15865/webkit-features-in-safari-18-0/>, <https://chromium-review.googlesource.com/c/chromium/src/+/6001891> |
| Google Password Manager: Chrome on Android | Supported at create and get; some Android 14 providers may not support it | <https://github.com/w3c/webauthn/issues/1830>, <https://groups.google.com/a/chromium.org/g/blink-dev/c/iTNOgLwD2bI/m/Oz1C7oEYAgAJ> |
| Windows Hello | Partial: create needs Chrome or Edge 147+ or Firefox 147+ and a current Windows 11; the OS build that supports get is known only from secondary reports; no Microsoft statement found | <https://chromium-review.googlesource.com/c/chromium/src/+/7600513>, <https://bugzilla.mozilla.org/show_bug.cgi?id=1863819> |
| Firefox | Security keys and Windows get from 135; Windows create from 147; macOS from 139; Android from 149 | <https://bugzilla.mozilla.org/show_bug.cgi?id=1863819>, <https://bugzilla.mozilla.org/show_bug.cgi?id=1958716> |
| YubiKey 5 over USB | Supported at get; output at create needs firmware 5.8+; NFC on Android not supported | <https://developers.yubico.com/WebAuthn/Concepts/PRF_Extension/Developers_Guide_to_PRF.html>, <https://docs.yubico.com/yesdk/users-manual/application-fido2/hmac-secret.html> |
| Safari with security keys | From 26.4; YubiKey Bio returns no output (bug open) | <https://webkit.org/blog/17862/webkit-features-for-safari-26-4/>, <https://bugs.webkit.org/show_bug.cgi?id=314934> |
| 1Password | Supported (announced 2024); stable status per client not confirmed | <https://1password.com/blog/encrypt-data-saved-passkeys> |
| Bitwarden | Not supported in a release | <https://github.com/orgs/bitwarden/discussions/13838> |
| Dashlane | Not supported; the vendor states it is planned | <https://www.dashlane.com/blog/passkeys-long-way> |
| KeePassXC | Not supported in a release; pull request open | <https://github.com/keepassxreboot/keepassxc/pull/13529> |
| Cross-device (hybrid) | Partial: Apple fixed mismatched hybrid output in iOS 18.4 and macOS 15.4; earlier output differs from local output | <https://developer.apple.com/forums/thread/764730> |
| Proton Pass, Chrome profile authenticator on desktop, in-app WebViews | Unknown: no primary source | none |

The main risk is a provider that reports PRF as enabled and returns no output or a different output, not missing support. A passkey wrap therefore needs an enrolment round trip that unlocks twice, a key-check value, `userVerification: required`, and a per-credential salt. It never replaces a working wrap before the double unlock passes and is never the only one. The recovery code remains mandatory.

**Raw-block attachment (2026-12-02).** The disposable provider test reproduced a stale mapper after physical detach with the previous driver. The official chart and driver release with the upstream fix reopened the same inner LUKS2 volume after physical reattach. The outer infrastructure key exposed only inner-layer ciphertext. The same release passed standard-mode filesystem create, mount and remount. The tenant lock requires the platform to pin and verify hcloud-csi chart and driver v2.24.2; the earlier 2.21.1 pin that D1 describes is not enough. Task 5.1 also tests a reattach with an inner mapping still in use. A busy prior mapping must prevent publication until it closes. [Upstream CSI release](https://github.com/hetznercloud/csi-driver/releases/tag/v2.24.2) · [Busy mapper handling](https://github.com/hetznercloud/csi-driver/pull/1364)

#### Node-local unlock boundary

- **Placement.** Keep the raw claim and its per-cell device consumer in a platform namespace. Give the node agent the outer raw device through Kubernetes `volumeDevices`. Validate the claim UID, volume and node against the cell's current storage binding before opening it. The tenant pod has no volume, claim or host path that names the plaintext filesystem, no access to the raw claim, and no mount privileges.
- **Filesystem publication.** Every new content reader needs a fresh Pod UID and a one-use publication grant before its first process starts.
  - *Local PV prototype (2026-12-02, failed).* On disposable K3s v1.35.6+k3s1, a node-bound local PV with a prebound claim and container restart policy `Never` stopped the ordinary restart. A supported in-place image update of the same Pod then created a fresh container in the same Pod UID, and its first read returned the held canary. Kubernetes 1.35 lets a Pod update change a container image, and the kubelet then restarts that container whatever its restart policy. It also re-creates a container whose runtime record is lost. A volume that kubelet mounts for the Pod therefore cannot carry a one-use grant. [Kubernetes 1.35 Pod updates](https://v1-35.docs.kubernetes.io/docs/concepts/workloads/pods/#pod-update-and-replacement)
  - *Mechanism.* An NRI plugin in the unlock agent's process adds the plaintext bind mount when the runtime creates a container, before its first process exists. The agent owns the grant state in the same process and writes the consumer's container ID before the plugin returns the adjustment. The plugin acts only on containers of Pods that carry the reader annotation and a live grant; it changes no other Pod's containers except to remove a mount under the dedicated root (below). For such a Pod it matches the Pod UID, namespace, container name and current placement against an unused grant, records the container ID and adds the mount. Any later creation in that Pod, such as a restart, a retry after lost runtime state or an image update, gets no mount and fails. In a Pod whose PID namespace is shared, the plugin also fails every other container's creation while the grant is live, so a reader Pod runs only the reader, plus init containers that finish before it, and never shares its PID namespace; the shared-PID rule only guards against a misconfiguration. [NRI adjustment API](https://github.com/containerd/nri/blob/v0.12.0/pkg/api/adjustment.go)
  - *Host mounts.* The agent mounts the plaintext filesystem in the host mount namespace, through a host-namespace mount helper and not through a `Bidirectional` volume. Each publication sits under a dedicated root, which is a private, unbindable mount. A later recursive bind of a parent path therefore omits the plaintext, and a mount under the root never propagates to a running container. Pod Security and the D6 admission rules keep privileged and host-path Pods out of cell and reader namespaces. The plugin also removes a mount whose source lies under the dedicated root; that is an extra check, not the guarantee, because it runs only while the plugin is connected.
  - *Scope.* The check covers containers that the kubelet creates through CRI. `ctr`, another NRI plugin, `setns` and any privileged process already act as root on the node, which D3's stated limit leaves outside the lock. So does a host-path Pod in a platform namespace that permits host paths, which is admin-tier. The node role disables the kubelet's container checkpoint API, which could otherwise write a reader's memory to node disk.
  - *Order.* cellctl creates each reader Pod with a scheduling gate. The agent issues the grant for that Pod's UID, then cellctl removes the gate. A reader container therefore never starts before its grant exists, and no kubelet back-off adds to unlock time.
  - *Failure direction.* containerd creates a container without a plugin's adjustment when the plugin is absent, times out or disconnects. Because only the plugin adds the plaintext mount, each of those failures starts the reader without content. Before it opens any store, the reader checks that its data path is a mount of the expected filesystem, by a marker inside the inner layer, and exits otherwise. It never creates a new store in an empty directory. Reader Pods also carry containerd's required-plugin annotation, with the default validator enabled, so an absent plugin fails creation; the validator does not cover a timeout on the same call, so the reader check stays required. NRI stays enabled through K3s's containerd defaults; the node role pins that state and the platform reports a node without it as unable to host a locked cell.
  - *Grants.* A cell holds at most one live grant per purpose. While the cell is unlocked and its runtime is live, the agent may issue a new one-use grant for a new Pod of a declared job purpose, such as a backup, indexing or media job. A failed job fails only that job and revokes its grant. Job Pods use `restartPolicy: Never`, so the Job controller retries in a fresh Pod under a new grant. Within a planned stop, one handover grant authorises the sequence of one-use publication grants that "Planned stops" lists, and the end of one consumer moves the handover to the next authorised consumer. Any other end of the runtime consumer, including a runtime that started without content, ends the unlock, so a replacement needs a fresh authorised unlock.
  - *Revocation.* On an unplanned end of the runtime consumer (see Grants), the agent acts at once. The agent revokes the grant, stops the remaining consumers through the runtime, detaches the plaintext from every mount namespace that holds it, found by device number in each `/proc/<pid>/mountinfo` and in namespaces pinned by nsfs mounts, closes the inner mapping with `cryptsetup close` and zeroes its copy of the key. The cell reports `locking` until the mapping is closed, then `locked`. While `locking`, the gateway answers `CELL_LOCKED`, the unlock route answers busy with a retry hint, and the owner status shows that locking is in progress. A consumer that will not stop keeps the cell `locking` and alerts the operator; it never returns the cell to `locked` with the mapping open. A failed job only stops its own container and revokes its own grant.
  - *Agent restart.* The grant table, the key and the plugin live in the agent's process, so a restart ends every unlock on the node. On start, before it registers the plugin, the new agent lists the mappings and mounts under the dedicated root, stops their consumers, and closes the mappings as Revocation does. Each affected cell reports `locking`, then `locked`, and the tenant unlocks again.
  - *Proof before product code.* Run on disposable K3s at the pinned release; record `k3s --version`, the effective NRI configuration and the reader image, which is the real cell runtime. Each same-Pod path needs positive evidence: the plugin's refusal log with the Pod UID and new container ID, and the kubelet's creation error. The paths are an image update, a forced container kill, a lost runtime record (`crictl rm`, then the kubelet's retry) and a `crictl create` into the same sandbox with the same container name. Also run: a plugin timeout on the consuming call; a plugin and agent restart while the consumer runs; a containerd restart; a creation that fails after the adjustment; old and new Pods at once; an already running container with a `HostToContainer` mount of `/`; a container created after publication with a parent host path; a sibling in a shared PID namespace; and an ephemeral container. Each must read nothing, and the revocation paths must show the closed mapping in `dmsetup` and in every process's `mountinfo`. Add a namespaced unit started after publication (`systemd-run -p PrivateTmp=yes`) and show that `cryptsetup close` still succeeds, and an agent restart that leaves every affected cell `locked` with its mapping closed. For `crictl create`, the `crictl` error stands in for the kubelet's. An unresolved outcome counts as a failure.
  - *Why NRI.* Injecting a mount into a running container (`open_tree`, `setns`, `move_mount`) acts only after the first process starts, so the reader races its own mount. A runtime-class hook would fail closed and touch only reader Pods, but it needs a separate hook binary on every node that reaches the agent's grant state over a socket; NRI keeps the decision in the process that holds the key. NRI's costs: it sits in every container creation on the node with a two-second timeout, it depends on containerd configuration, and an agent upgrade locks every locked cell on the node.
- **Routing.** The control plane checks a fresh owner session for enrolment, unlock and leaving the lock. The cached session path for ordinary requests cannot authorise those operations. The gateway derives the cell from the authenticated account-to-cell mapping. It verifies the agent's platform-issued node identity and the current placement before it returns an ephemeral public key. cellctl assigns placement and publishes readiness and lock state. It has no client for the content-key channel. The Kubernetes API receives placement and state metadata.
- **Key transfer.** Use a maintained HPKE implementation and one versioned suite across clients. Bind the envelope to cell ID, operation, attempt, recipient instance, placement generation and expiry. The addressed agent accepts an attempt once and discards it on agent or placement replacement. The browser and the agent hold the unwrapped root key. The gateway forwards the envelope without logging its body. [RFC 9180](https://www.rfc-editor.org/rfc/rfc9180.html)
- **Consumers.** The agent checks the workload's authenticated identity and the current cell, Pod UID, container instance and purpose. A job receives only its purpose key and holds it in memory. On an unplanned stop, revocation runs as the publication rules above set it out, before any new unlock.

The NRI plugin reuses the runtime's creation path, so every container that the kubelet creates through CRI passes the same check. It runs inside the agent, which is already privileged. Cryptsetup and dm-crypt own disk encryption. The agent owns the binding from the authorised key envelope to a live volume and consumer.

The unlock path uses one indexed cell lookup per request, one active attempt per cell and a configured node-wide cap on concurrent unlocks. Return busy with a retry hint when the cap is reached. Qualify against the node's published cell-slot limit in the [plain-cell capacity design](../adopt-exomem-cloud-plain-cells/design.md). Fill a serving cell to the largest supported plan's data allowance. Record that size and compare SQLite write p95 against the same cell in standard mode. Budget at most 20% overhead. Time unlock separately and record its full elapsed time through ready. Ordinary gateway requests keep their existing route.

**Enabling the lock**
- The tenant's client generates 128 random bits with a cryptographic generator and encodes them as unpadded RFC 4648 Base32. The client derives the recovery wrap key with HKDF. It verifies an unwrap from the saved code before enrolment can proceed. Each unlock method adds an independent wrap and cannot replace the recovery wrap. The lock turns on only after the tenant enrols at least one unlock method and confirms the saved recovery code. [HKDF entropy requirements](https://www.rfc-editor.org/rfc/rfc5869.html#section-4)
- The client generates the final tenant root. The platform stores only the tenant wraps for that root. A new locked cell waits for the saved-code check before the platform provisions it. Conversion leaves the old keys in force until the new storage verifies and the owner has confirmed the code.
- Substrate signs the first tenant-locked mode statement for a cell only after the client registers the ceremony public key, with a signature by that key over its challenge ("Ceremony operations"), and registers each code's sign-in public key. That is the server-side gate behind the saved-code check.
- **Ceremony operations.** One ceremony proof format serves every operation that needs it. The signed JCS message under the label `evermatter/signin/v1/ceremony-proof` binds the cell, the session, the operation, a hash of its arguments, the challenge, its issue time and its expiry. Leaving the lock, re-keying, a wrap or code change, an owner export, a deletion, the cancel of a wait, and Home's removal of a passkey or of the authenticator app or confirmation of an app under the lock each name their own operation. The platform holds every challenge by digest and accepts it once. A challenge comes one of two ways:
  - *Platform-issued.* The four set-up operations take one: registering the ceremony key, the first tenant-locked statement, enrolling a wrap and removing a wrap. The platform mints 32 random bytes, binds them before issue to the tenant, the session, the cell, the operation and the argument hash, and accepts them within 5 minutes. It also refuses an issue time more than 60 seconds ahead of its own clock, as for a client-chosen challenge, so the browser signs set-up proofs on the server's clock.
  - *Client-chosen.* Every other ceremony operation takes one, including an owner export, a deletion and the cancel of a wait. The client chooses 32 random bytes and signs an issue time and an expiry at most 300 seconds later. The platform refuses an issue time more than 60 seconds ahead of its own clock.

  The browser signs every lock proof, of either kind, on the server's clock. The lock status carries the server's time, and the browser adds the time elapsed on the device since it read the status. A device clock that runs fast therefore does not fail a proof. An owner who holds no secret starts the wait of "No secret left" instead.
- **Turning the lock on** follows one gate for every cell, new or an existing standard one. The request that asks Substrate for the first tenant-locked statement needs:
  - an emailed code that the owner passed in this owner session within the last 10 minutes and has not used before; the request uses it up, and the emailed code that signed the session in does not count;
  - a current authenticator-app code when the account has a confirmed app, or two consecutive codes while the app is locked after failed codes;
  - the platform-issued ceremony proof ("Ceremony operations").

  The platform checks the app code after the proof and the lock state, so a bad proof or a lock that is already on spends none of the app's failed-code budget.

  It asks for no passkey check. The transaction that turns the lock on also queues the owner's notice, by email and in Home. An attacker who holds the owner session, the mailbox and any confirmed app can still lock the owner out.
- **An existing cell converts with new keys.** It gets a new cell root key, new content keys and a new infrastructure key. Its data moves into the new inner layer through the restore path, a new backup repository starts, and stored media is re-encrypted under the new media key. The old repository and old media objects are deleted after the new ones verify.

  Earlier keys can still open old data in backups, retained rollback volumes or other retired stores. The final tenant root was never wrapped for the platform. Calculate `lock_complete_at` for the old data from D2's observed store and provider windows. Keep it unknown while required retirement evidence is missing. Report old copies expired only after the date and D2's absence checks. The existing disclosure for readable owner exports also applies.

**Unlocking.** The control plane serves the tenant's client the wrap for the unlock method that the tenant uses, and the password wrap only after a password check ("Customer-held keys"). The client unwraps it locally and encrypts it to the node agent as described above. Root on the node can still inspect an unlocked cell.

**Planned stops.** Before stopping the runtime, the node agent creates one in-memory grant for the current cell and exact hold. The grant binds the authorised sequence of consumers including the fresh backup Job, the candidate runtime and, if it fails, the restore Job and the prior runtime. Each receives only the purpose it needs. Each publication uses a fresh authenticated consumer identity. The grant:
- is one per cell at a time;
- expires within a configured bound;
- binds each transfer to that consumer's ephemeral key;
- is never written to durable state.

A grant that expires, loses its agent or crosses an unplanned placement change ends the handover and locks the cell. Keep a verified restore point. The next tenant unlock authorises a fresh recovery sequence. No step resumes from a stale grant.

**Unplanned stops:** a crash, an eviction or a node failure locks the cell. While a cell is locked:
- the gateway answers its requests from cellctl's recorded state, which works with no runtime, with a coded `CELL_LOCKED` state that names the unlock route. `CELL_LOCKED` is distinct from the retryable `CELL_WAKING` of `add-cloud-cell-sleep`;
- backups, indexing and media jobs do not run, and report `locked`, not `failed`;
- content-free health, resource and lifecycle status keep working;
- a restore or relocation waits for the tenant's unlock;
- losing every unlock method, the recovery code and any contact code loses access, and the product says so before the tenant enables the lock.

**Sleep.** A tenant-locked cell never sleeps. Sleep drops the in-memory key, and the sleep contract promises automatic wakes, backups of sleeping cells and upgrades while asleep, none of which a locked cell can honour. Whichever change becomes canonical first, `add-cloud-cell-sleep` treats tenant-locked cells as set never to sleep (task 5.4). Each tenant-locked cell therefore holds its idle memory permanently, and capacity counts it as awake.

**Leaving the lock.** While unlocked, the owner may return to standard mode, after a fresh owner session and the unwrap ceremony ("Customer-held keys"). Leaving reuses the re-key move: the vault moves to a new standard-mode cell under a new root that cellctl mints and wraps, and the old locked cell is deleted. The platform never receives the locked-period root, which would open the old volume's free blocks, clones and retained copies. The old cell's backup history is lost, and Home says so before the owner confirms. Subscription state never blocks leaving the lock, an owner export or deletion.

The unlock user interface lives in the control plane, in a separate repository. This repository owns the cellctl, gateway and runtime halves and the wire contract.

#### Customer-held keys (2026-12-06)

This subsection sets the unlock methods, recovery and re-key of the tenant lock. It replaces the earlier plan to ship the recovery code first and to hold passkeys behind a default-off flag. The key channel, the node unlock agent, its NRI publication plugin, revocation and mount handling stay as the subsections above set them.

**What the lock protects.** The platform stores no content key that it can open. Stored data, backups, stored media and seized disks are therefore ciphertext to the operator, to a compromised controller and to anyone who compels stored data. Owner exports join that list once they are encrypted to the tenant (`contain-cloud-controller-compromise` task 4.3). A converted cell gets this only once its old platform copies expire ("Enabling the lock").

**What the lock does not stop.** A serving cell holds plaintext and keys in memory. The operator issues the node agent's identity and serves Home, the control plane's web client, which sees every unwrap secret in the browser. A deliberate operator can therefore force a lock and capture the cell root key at the next unlock. The cell takes the owner's identity from gateway-signed proofs, so anyone who holds an owner session can read an unlocked cell through the gateway, and so can the operator. D7 discloses each of these.

**Key derivations.** Every key that the client or the node agent derives uses HKDF-SHA-256 with its own label. The node agent derives the content keys from the cell root key; the client derives every other key. The info field holds the label, the cell ID and the key version, so no output serves two purposes or two cells. A code's sign-in key is the one exception: its info field holds the account ID and that code's own code-key version instead, and each code has its own key ID, because a code recovers the account, which can exist without a cell. Sign-in returns the account ID and the code-key version to the client only after the mailbox proof. No derivation takes a TOTP seed or a TOTP code as input.

| Input | Label | Output | Platform stores |
|---|---|---|---|
| PRF output of a passkey | `evermatter/lock/v1/wrap/prf` | AES-256-GCM wrap key | The wrap and its per-credential salt |
| Argon2id output of the unlock password | `evermatter/lock/v1/wrap/password` | AES-256-GCM wrap key | The wrap, its salt and its Argon2id parameters |
| Argon2id output of the unlock password | `evermatter/lock/v1/check/password` | Ed25519 key pair, the password check key pair | Only the public key |
| Recovery code or contact code | `evermatter/lock/v1/wrap/code` | AES-256-GCM wrap key | The wrap |
| Recovery code or contact code, with the account ID and code-key version in the info field | `evermatter/lock/v1/signin/code` | Ed25519 key pair | Only the public key, in the sign-in capability |
| Cell root key | `evermatter/lock/v1/ceremony` | Ed25519 key pair | Only the public key |
| Cell root key | `evermatter/lock/v1/escrow` | X25519 age identity | Only the age recipient (`contain-cloud-controller-compromise` D5) |
| Cell root key | `evermatter/lock/v1/kcv` | Key-check value: the first 16 bytes of the output | The value, once for each root, beside the root's wraps |
| Cell root key | `evermatter/lock/v1/content/<purpose>` | The D1 content keys, such as the inner-layer key and the media key bundle's wrap key | Nothing |

**Version 1 byte formats.** The browser, the node agent and the platform each implement part of these formats, so the formats are fixed here. The browser and the node agent meet only in the unlock channel's envelope, whose byte format task 5.2 adds. The platform rebuilds the password check message to verify a signature. The HKDF salt, info layout, output length and big-endian version follow the encoding that the sign-in code key ships (`add-sign-in-passkeys` decision 6); the PRF input, the envelope, the additional data and the check record are new in this change.

| Item | Bytes, in order |
|---|---|
| HKDF salt | 32 zero bytes |
| HKDF info for every cell-bound label | UTF-8 label, `00`, the cell ID as its 16 ASCII bytes (`[a-z2-7]{16}`, never normalised), the key version as an unsigned 32-bit big-endian integer |
| HKDF output | 32 bytes |
| PRF `eval.first` | the UTF-8 label `evermatter/lock/v1/prf-eval`, `00`, the 32-byte per-credential salt (60 bytes) |
| Wrap envelope | format byte `01`, a 12-byte random nonce, the 32-byte ciphertext of the root, the 16-byte GCM tag (61 bytes) |
| Wrap additional data | the UTF-8 label `evermatter/lock/v1/wrap-aad`, `00`, the format byte `01`, the purpose in ASCII (`prf_passkey`, `password`, `recovery_code` or `contact_code`), `00`, the cell ID as 16 ASCII bytes, the key version as an unsigned 32-bit big-endian integer |
| Password check record | the 32-byte Ed25519 public key of the check key pair |
| Password check message | the UTF-8 label `evermatter/lock/v1/password-check`, `00`, the challenge's 32 random bytes, the cell ID as 16 ASCII bytes, the ASCII operation `password_unlock`. The platform stores the challenge with the tenant, the session, the cell, the operation and an expiry, and verifies a signature only against a row that matches the requesting session and cell, once |
| Ed25519 and age keys | the 32-byte HKDF output is the RFC 8032 private seed; an age identity takes the 32 bytes as its X25519 scalar, written as an `AGE-SECRET-KEY-1` string by the age rules |
| Content key labels | exactly `evermatter/lock/v1/content/inner-layer` and `evermatter/lock/v1/content/media-bundle` in version 1; the backup repository password has no label, because each cell generates its own in both modes (`contain-cloud-controller-compromise` D5); a new purpose needs a design change and new vectors |
| Content key use | the inner-layer key is the 64 lowercase hex characters of the output, used as a passphrase with no trailing newline; the media bundle key is the 32 bytes used as an AES-256-GCM key; the inner layer's cipher and key size come from task 5.2's rehearsal and do not change these bytes |

- *Key version.* The root key version is the root's generation within its cell: an unsigned 32-bit integer that starts at 1 and is stored beside the key-check value as `root_key_version`. It is not the mode statement's generation counter, which Substrate raises when it signs a new statement. Every wrap, the key-check value, the ceremony key and the derived content keys of one root use the same value. It is 1 in version 1, because a re-key moves the vault to a new cell with a new root. The label's `v1` and the envelope's format byte carry the format, so this number never does. The node agent takes the version from the client inside the unlock channel's encrypted envelope, never from controller state. The HPKE suite, the envelope's plaintext layout and the context bytes that bind the cell, operation, attempt and expiry belong to the unlock channel, not to this wrap contract: task 5.2 fixes them, and they join the vectors of task 5.21 before any node agent is built.
- *Test vectors.* A reference implementation that is independent of the browser module, the node agent and the platform's verifier produces the vectors for every label, the envelope, the PRF input and the password path, and they live in the Evermatter repository as `docs/contracts/tenant-lock-v1-vectors.json`. Task 5.21 writes them. The browser module and the node agent each pass the sections that they implement in their own test suites. The node agent never reads a stored password parameter row or runs Argon2id. Its sections are `hkdf.cell_bound_cases`, `deterministic_inputs`, `root_derived_keys.content` and, once task 5.2 adds it, the unlock channel's envelope. The browser module passes every section except `root_derived_keys.content`, including the unlock channel's envelope, which the browser module seals and the node agent opens. A consumer matches the refusal, not the `reason` text; a wrap negative case still matches its `expected_failure_stage`. Task 5.8's evidence requires this of the browser module, and task 5.2's of the node agent. Task 5.9's evidence requires of the platform's verifier that it rebuilds `password.check_message.message_hex` from the cell ID in `deterministic_inputs` and verifies `signature_hex` under `password.check_public_key_hex` as plain Ed25519.
- *PRF wrap key.* The input key material is `prf.results.first`. The client refuses an output that is not 32 bytes. HKDF takes no per-credential salt of its own and runs extraction with the RFC's default all-zero salt (RFC 5869 section 2.2), because the input is already a uniform key and the sign-in code key uses the same salt. The client takes the cell ID from the cell it is unlocking, as the route that the session is authorised for names it, never from the stored wrap. A new locked cell gets its ID before any wrap exists: the platform reserves the ID, the client binds every new wrap, code and ceremony key to it, and the ceremony challenge's argument hash covers it. Tenant-held wraps for a re-key therefore bind the new cell's ID, not the old one.
- *Envelope.* The client refuses any wrap that is not 61 bytes long or whose format byte is not `01`, and decrypts with AES-256-GCM through WebCrypto. A wrap for one cell or purpose fails authentication for another, because its key and its additional data bind both, and the key-check value catches what is left. The platform stores the envelope as bytes and sends it as unpadded base64url, and the client refuses a padded value before it decodes or uses it. Each stage has its own refusal: the length check, the format-byte check and authentication are separate outcomes. A refusal at the length or format stage is never reported as an authentication failure.
- *Double unlock.* "The second output differs" in task 5.8 means two separate authentication ceremonies for the same credential with the same input. Ceremony 1 wraps the root locally and submits nothing. Ceremony 2 uses a fresh challenge, unwraps ceremony 1's wrap, checks the key-check value, and only then submits the wrap. Both assertions need the same credential and the user-verified flag. Version 1 never sends `second`, and a wrap of a credential that already has one gets a new salt. Two ceremonies on one device do not show that synced devices agree; task 5.7 covers that.
- *Several passkey wraps.* A credential holds at most one wrap on a cell; a wrap for an enrolled credential replaces its old wrap only through an unwrap ceremony, after the double unlock passes, in the same operation. An unlock sends `allowCredentials` for every credential that has a wrap on the cell and the sign-in capability has not revoked, with the input of each in `evalByCredential`, and picks the wrap by the returned credential ID. The platform serves a passkey wrap only after it verifies a user-verified assertion from such a credential.
- *Password.* The password is normalised with NFKC and encoded as UTF-8, without trimming. Argon2id uses a 16-byte random salt, m = 65536 KiB, t = 3, p = 4, version `0x13` and a 32-byte output. The wrap key and the check key are separate HKDF outputs of that one output, under their own labels, so one Argon2id run serves both and neither gives the other. The platform stores the wrap, the salt, the parameters and the check public key. To unlock, the client asks for a one-use challenge that binds the cell, the operation and an expiry, signs it with the check key, and the platform verifies the signature and serves the wrap only on success. No reusable password-equivalent leaves the client: a signature binds one challenge, so seeing one gives no access. Version 1 has no Argon2 secret and no associated data. At unlock the client accepts stored parameters only when m is from 65536 to 262144 KiB, t from 3 to 8 and p from 4 to 8 (each field on its own), with version `0x13`, a 16-byte salt and a 32-byte output. The stored row carries m, t and p and the salt. Each of m, t and p must be present as a whole number, so a missing field, a string, a boolean or a fraction is refused like an out-of-bound value; a number with no fractional part, such as 65536.0, is a whole number, because a JavaScript parser does not tell it from 65536, and the client uses it as that integer. Version 1 fixes version `0x13` and the 32-byte output, so a row need not carry them; a row that does carry one must hold that value, and a null is not that value. The client refuses any other row before it derives anything, so a tampered row can neither weaken the check key's Argon2id run nor demand more work than the bounds allow. Task 5.9's measurement chooses the enrolment value inside the bounds. Enrolment and re-wrapping write the version 1 values or a higher setting inside the same bounds. A tenant's unlock needs one Argon2id run of at least these parameters; if task 5.9 shows that the weakest supported phone cannot run them, the answer is a faster implementation, not smaller parameters.
- *Failure budget.* The daily failure budget uses a window of 24 hours that starts at the first failed check after the previous window ended. Each check takes one unit of the window's budget before it verifies, in one statement, so parallel requests cannot spend more than the budget; a valid signature returns its unit. Once the failures reach the budget (the 10th failure, with the default), password unlock pauses until the window ends, and the reply carries that time. During the pause the platform refuses before it verifies anything, so a reply never shows whether a guess was right. The owner gets one notice for the window when it first pauses, and a valid signature does not reset the window. Every older mention of "until the next day" in this change means the end of this window. The check public key alone lets its holder test guesses offline, and so does one observed signature with its challenge, because a guessed password yields the public key that verifies the signature. The platform therefore never sends the check public key to a client, and no log line or error carries a signature or a challenge. D7's "online" guessing holds while neither is seen.
- *Codes.* The wrap key derives from the code's 16 bytes, which the keys side gets through the same normalisation and decoding (`decodeCode`) as the sign-in key (`add-sign-in-passkeys` decision 6, steps 1 and 2), under `evermatter/lock/v1/wrap/code`, with the cell ID and key version as above. The sign-in key of the same code uses a different label and the account ID, so one cannot be mistaken for the other, and a 128-bit code needs no stretching. A code file is UTF-8 text with LF line endings, named `evermatter-recovery-code.txt` or `evermatter-contact-code.txt`. Its lines are the title (`Evermatter recovery code` or `Evermatter contact code`), `Account: <email>`, `Code: <the code in groups as minted>`, `Created: <date> (UTC)` with the date as `YYYY-MM-DD`, and the disclosure sentence `Anyone with a code and access to your email can sign in as you and read your memory.` Printing shows the same lines. A file upload reads only the value of the `Code:` line.
- *Saved-code check.* The check unwraps the exact recovery-wrap bytes that are about to be stored, using the typed or uploaded code, and compares the key-check value. It also derives the code's sign-in public key, with the account ID and code-key version that will be registered, and compares it with that key. A string comparison of the typed code with the minted code does not meet the requirement.

**Key-check value.** After every unwrap, the client derives the key-check value from the unwrapped root and compares it with the stored one. A mismatch means a wrong root, so the client stops before any key reaches the node agent. Enrolment's double unlock uses the same check.

**Backups of a locked cell.** A locked cell's backups die with it. Deleting the cell destroys its live wraps. Control-database backups keep copies of the wraps for about 31 days ("Deletion"), and until those expire, only the tenant's secrets open the cell's backups. After that, nobody can open them, and they expire under retention. A re-key and leaving the lock therefore lose the old cell's backup history. While the cell lives, a restore receives the backup password on the tenant-lock key channel, and no locked-period password ever goes into a cluster Secret.

**Unlock methods.** The tenant chooses how to unlock. Each method adds one independent AES-256-GCM wrap of the cell root key, with the cell ID, purpose and version as additional data. A tenant-locked cell always has at least one unlock method and the recovery-code wrap. The platform refuses to remove the last unlock method.
- *PRF passkey.* Any passkey whose authenticator supports the WebAuthn PRF extension: a phone, Windows Hello, a security key, or a password manager that supports PRF. The unlock uses the same passkey credential as sign-in, under the sign-in relying party ID `evermatter.ai`. Home evaluates PRF only in the unlock ceremony and the unwrap ceremony, both only from Home's origin, and never at sign-in; passkey registration requests the PRF capability with no evaluation input, as the sign-in design does, and records whether the authenticator reported it. Each ceremony uses a per-credential random salt that the wrap stores, and user verification is required. One PRF passkey is enough, because one unlock opens the whole cell and the unlocked cell serves every assistant. Home suggests a second passkey from another provider. An unlock and an unwrap ceremony each refuse a passkey wrap whose credential the sign-in capability has revoked; the wrap stays inert until an unwrap ceremony removes it.
- *Relying party scope.* Any origin under `evermatter.ai` can request an assertion, and with it a PRF output, from that credential. Only Home's origin may serve code that runs the unlock ceremony or the unwrap ceremony. No other subdomain serves code that requests PRF.
- *Unlock password.* For a tenant without a PRF passkey. Argon2id derives the wrap key's input from the password with m = 64 MiB, t = 3 and p = 4, the second recommended option of RFC 9106, and a 128-bit random salt for each wrap. The wrap records its parameters, so a later re-wrap can raise them. Task 5.9 measures unlock time on the weakest supported phone. A PRF output and a 128-bit code are random; a password is not. The client also derives a password check key pair from the Argon2id output under its own label, and the platform stores only its public key. The platform serves the password wrap only after the client signs a one-use challenge with the check key. Failed checks count against a failure budget for each account: a configuration value of 10 a day by default, bounded between 3 and 50. Past the budget, password unlock pauses until the failure window ends, and the owner gets a notice. A holder of an owner session without the operator's database therefore guesses online, within the budget. Such a holder can also keep password unlock paused day after day; passkeys and codes still unlock. The operator, and anyone who holds a control-database backup, holds the wrap and the check public key and can still guess offline. Home therefore applies a strength floor in the client and says why when the tenant picks a password. The floor is a configuration value with a hard minimum of an estimated 10^10 guesses, the top score of a maintained zxcvbn estimator. A tenant may hold a passkey wrap and a password wrap together. Home offers the passkey first. Home cannot prove that a tenant has no PRF passkey, so the choice stays the tenant's.

[Argon2id, RFC 9106](https://www.rfc-editor.org/rfc/rfc9106.html)

**Tested providers.** Enrolment accepts any PRF authenticator that passes the double enrolment unlock and the key-check value, unless the deny list matches it. The tenant's choice of authenticator stands. The tested list marks providers that passed qualification. It is deployment configuration that holds authenticator AAGUIDs, never a code constant. Each entry records the AAGUID, the provider, whether it is a security key, and the browsers it was tested with. Testing is per provider and browser, on real devices, as task 5.7 records it. A synced provider is also tested with a second-device unlock, because no primary source confirms that each device returns the same PRF output. An authenticator that is not on the tested list gets a warning that it is untested and that the recovery code is the backup. An AAGUID is self-reported without attestation, so the marker informs the tenant and proves nothing. Depending on the browser, "none" attestation can report the all-zero AAGUID, and such an authenticator shows as untested. Which browsers zero it is unverified until task 5.7 measures it. An untested security key, over `usb`, `nfc` or `ble`, is accepted with the untested warning.

**Deny list.** A second configuration list refuses known-bad cases at enrolment. An entry matches an AAGUID, an attachment, a transport set, a browser or a combination of them. WebAuthn `getTransports()` lists what an authenticator supports, not what this ceremony used, and a synced passkey created on the device itself often lists `hybrid`. The default entry therefore refuses a registration only when its `authenticatorAttachment` is `cross-platform` and its transports either include `hybrid` or include none of `usb`, `nfc` and `ble`. That keeps hybrid (QR code) PRF out until hybrid qualifies. A passkey created on the phone or computer itself reports `platform` and is accepted, and a security key lists `usb`, `nfc` or `ble` and is accepted. A provider and browser combination found to return different outputs joins the list, and so can the all-zero AAGUID if a measured case needs it. Each browser's reported attachment and transports are unverified until task 5.7 records them.

**Cross-device passkeys.** Hybrid (QR code) PRF is largely untested. Before iOS 18.4 and macOS 15.4, it returned a different output from the local one. The browser dialog cannot exclude hybrid, so the deny list refuses a cross-platform registration that may be hybrid until hybrid qualifies. An unlock through hybrid may return the enrolled output, because outputs match on current Apple releases. If the output differs, the AES-GCM unwrap fails and no wrap changes, and the reply tells the tenant to unlock on the device that holds the passkey. A tenant whose computer has no PRF enrols and unlocks on the phone, in the phone's own browser, or with a security key.

**Authenticator apps.** TOTP is optional and recommended. Home recommends it at sign-up and when the tenant turns on the lock, and the tenant can skip it. Home names the reason: without a passkey or TOTP, access to the email alone signs in. TOTP protects sign-in. For a tenant who enrolled TOTP, a TOTP check also gates every unlock ceremony and every unwrap ceremony; while the app is locked after failed codes, that check takes two consecutive codes. The cancel of a live wait asks for no further app code, but its unwrap step does (D3 "No secret left"). That check stops an attacker who holds a stolen session but not the TOTP device; it does not stop the operator. TOTP holds no key, and no derivation takes it as input, because the server keeps the TOTP seed. The sign-in capability provides TOTP enrolment.

**Recovery code.** Every tenant-locked cell has one. The client generates 128 random bits ("Enabling the lock"). The tenant saves the code in two formats, a downloaded file and a printed or copied text, and confirms it before the lock turns on. The recovery code is the one secret that survives the loss of every unlock method.

**Contact code.** Optional. The contact code is a second copy of the recovery power that a trusted person holds for the tenant and gives back when the tenant needs it. It follows the recovery code's generation and wrap rules and has the same power. Like the recovery code, it recovers the sign-in account only together with control of the tenant's mailbox, and it unlocks only inside a signed-in owner session.

**Account recovery (decided).** The sign-in capability recovers an account with the recovery code or the contact code, together with proof of control of the account's email. Recovery needs neither the lost passkey nor any operator-held key. After the mailbox proof, sign-in returns the account ID and the code's key ID and code-key version. The client derives the code's sign-in key pair from them (see "Key derivations") and signs a one-use sign-in challenge. Sign-in holds no value derived from a recovery or contact code except that code's public key. Sign-in still keeps the TOTP seeds, and the hash of the emailed six-digit code: its hash can be guessed offline at any time, but a guess is useful only within its 15 minutes. Recovery revokes every sign-in passkey, removes any enrolled TOTP, and ends every session of the account. It removes no wrap; only an unwrap ceremony removes a wrap. TOTP is not needed for recovery. From a recovery until the tenant enrols a new sign-in passkey or TOTP, the account is pending enrolment: no session of the account reaches a cell, including a later session from an emailed code alone. After that enrolment, the tenant unlocks. The platform accepts a code for an unlock or a custody change only inside a signed-in owner session. Home tells the tenant plainly: anyone with a code and access to your email can sign in as you and read your memory.

**Emailed-code sign-in (decided).** An emailed code alone gives an owner session only when the account has no passkey and no TOTP. Once either exists, sign-in also needs the passkey or a TOTP check. A tenant who lost that factor uses account recovery, which needs a code and the mailbox.

**Takeover paths.** An attacker can act as the owner through a stolen session, a stolen sign-in passkey, a code together with the owner's mailbox, or access to the owner's email alone, when the owner has set up no passkey and no authenticator app. A stolen sign-in passkey that supports PRF also unlocks, because the unlock uses the same credential. The other paths give an owner session without a secret.

**Unwrap ceremony.** A custody change needs proof that the client holds the cell root key, not only a fresh owner session. The client unwraps the root with a passkey, the unlock password or a code. It then signs the operation's challenge with the ceremony key pair (see "Key derivations"). "Ceremony operations" sets how each challenge is issued, how long it lives and what the signature binds. The platform stores only the public key and verifies the signature. The following custody operations need the ceremony unless the notified wait authorises them.
- leaving the lock;
- enrolling a new wrap;
- removing a wrap;
- replacing or removing a code;
- an owner export of a tenant-locked cell;
- deleting a tenant-locked cell;
- re-keying.

An attacker with an owner session but no secret therefore cannot downgrade the cell, add or remove a wrap, take an export, delete the cell or re-key it. Such a session gets no password wrap without a valid password signature, so it cannot take the password offline. The one exception is the notified wait below, for an owner with no secret left. Each ceremony operation takes effect at once. For the operations listed above, except deletion, the platform sends the same notice as the wait. It reaches the owner by email, in Home and in the cell's replies to assistants. The section “Sign-in factor changes under the tenant lock” describes Home's separate use of the ceremony. The owner receives the sign-in notice for the factor added or removed. A deletion, by ceremony or by a wait's use, is announced by the account deletion email instead: the email outbox drops a lock notice once the account is pending deletion. Either message is the owner's signal that someone used a stolen passkey. The platform never removes the last recovery-code wrap or the last unlock method.

**Codes are replaced, not reused.** Replacing a code mints the new code and revokes the old code's sign-in public key in the same operation. Removing the contact code revokes its sign-in public key in the same operation. A re-key mints a new recovery code, and a new contact code if one existed, and the old codes' sign-in public keys are revoked with the old cell. Removing a wrap leaves copies in control-database backups for about 31 days (D2), which only the operator can reach. A code that the tenant believes is stolen therefore leads to a re-key.

**Re-key (stage 2).** After a stolen passkey, password or code, the tenant re-keys with the unwrap ceremony. Stage 2 re-keys by moving the vault to a new cell:
1. The platform reserves the new cell's ID by inserting its cell row in a state that cellctl does not provision, and returns the ID to the client. The old cell becomes `read_only` with a re-key marker that names that ID. Each reservation counts as one owner export toward the daily export limit, and the re-key's own archive export counts under that unit, not again, so abandoned reservations stay bounded; the cost is that an owner who abandons several re-keys in a day waits for the next day to export. A reservation that the client does not finish within a configured window expires: one transaction marks the reserved row `deleted` and clears the marker, as for a failed import. While the marker is set, its read-only refusal says that a re-key is running and when to retry, so no save is lost silently.
2. The client mints a new cell root key and new codes, and binds every wrap, code and ceremony key to the reserved ID. The tenant saves the codes, and the new root gets at least one unlock method. Only after the wraps and codes are stored does the platform move the reserved row to provisioning under that root, and the client unlocks it. A new locked cell for a tenant without a cell follows the same reservation.
3. The old cell exports, encrypted to the new cell's verified import recipient (`contain-cloud-controller-compromise` D4), so staging holds only ciphertext. The move looks that recipient up by the new cell's ID, not through the account-to-cell mapping, which still names the old cell until cutover. The new cell imports the archive, cell to cell inside the platform, and the import is verified. The browser carries no content, only the new root's wraps and the new codes.
4. At cutover, one database transaction marks the old cell `deleted`, which moves the gateway's account-to-cell mapping to the new cell. For a re-key, the same transaction writes the new cell's lock record. The transaction first locks the tenant row, then the tenant's live cells in cell ID order with `FOR NO KEY UPDATE`, then the tenant's entitlement row where the path writes it; the cutover writes none. Task 5.13 audits every site that locks `exomem_cloud_cells` rows and brings each one that can meet a re-key to this order. The lifecycle reconcile today locks a cell, then its tenant and entitlement together, and the storage payment record locks a cell, then the entitlement, so the reconcile moves the tenant row ahead of the cells, locks the cells with `ORDER BY` cell ID, and locks the entitlement after them. A cutover that deleted the old cell first would leave a gap in which the live-cell lock read finds no lock and a sign-in reset can start. Deletion destroys the old wraps and starts the old keys' expiry (D2).

If the import fails verification, one transaction marks the new cell `deleted` and clears the marker. No path deletes a cell row: the control database refuses a row delete by any role but the schema owner. The tenant's service credentials stay usable while another non-deleted cell of the tenant remains, so neither this rollback nor the cutover ends them. Otherwise each of these transitions, and the expiry of a reservation, is an ordinary cell deletion. It signs the cell's deletion grant, so the cell's backups and media are purged and its keys' expiry date becomes known (D2). It also revokes the tenant's OAuth grants, token families and access tokens, as the hosted MCP OAuth contract requires of every cell deletion. The tenant reconnects its apps after a re-key or a leave, and an app that a thief connected loses access. A re-key ends no Cloud session; that gap is older than this move. The old cell returns to the state that the marker recorded, so a cell that was `read_only` stays `read_only`.

Leaving the lock runs the same move. Its new cell is a standard-mode cell, whose root cellctl mints and wraps, and the archive is encrypted to that cell's import recipient in the same way.

The re-key reuses cellctl's `read_only` state, which already serves reads and refuses writes, and adds a nullable re-key marker column instead of a new state. The one-cell-per-tenant rule (`adopt-exomem-cloud-plain-cells` C1) is a partial unique index on `tenant_id` where `desired_state <> 'deleted'`. That index also excludes rows that carry the marker, so the new cell can exist beside the old one. A second partial unique index on `tenant_id`, over non-deleted rows that carry the marker, allows at most one re-key cell per tenant. The gateway routes by the account-to-cell mapping, not by tenant uniqueness, so it does not fail closed while a tenant briefly has two cells. The mapping names the old cell until the cutover transaction moves it (task 5.19).

**Methods after a re-key.** A re-key keeps only the passkey or method that performed its unwrap ceremony, and the client wraps the new root with it. The re-key revokes every other passkey through the sign-in capability's revoke operation, and wraps none of them for the new cell. The owner then enrols again the devices that they still hold. A re-key done with a code keeps no old method: the client wraps the new root only with the unlock method that the owner enrols during the re-key, plus the new codes. A re-key without a secret revokes every passkey.

This path needs no new node agent work. It loses backup history: the new cell starts a new backup repository, and the old repository dies with the old cell ("Backups of a locked cell"). Home says so before the tenant confirms. How long a re-key takes is unmeasured. An in-place re-key, with an agent that holds the old and new roots and a re-key consumer, is an optional later task that depends on the unlock-agent programme (task 5.15).

**No secret left.** A tenant who lost every unlock method, the recovery code and any contact code can keep the vault only while the cell is still unlocked. One request, with a fresh emailed code and a passkey or authenticator-app check when the account holds either, starts a wait. The wait lasts 7 days by default, a configuration value with a hard minimum of 3 days. A wait is *waiting* from its start until its due time. It is *matured* from its due time until it is used, cancelled or lapses. A *live* wait is waiting or matured. The platform's sweep *marks* a wait once its due time has passed; the mark is a stored record, and maturity follows the clock alone. The platform notifies the owner when the wait starts and when the sweep marks it:
- by email;
- in Home;
- in the cell's replies to assistants.

Each email, Home notice and reply notice names the operation that the wait is for: export, deletion or re-key.

An unwrap ceremony cancels a live wait, whichever method it uses. A matured wait authorises exactly one export, deletion or re-key, and binds the operation, not its arguments. It lapses once it has been matured for as long as it was waiting. Using it asks again for the start checks, so a session cookie alone cannot use it. It counts as used when that operation commits: a later rollback does not give it back. Using it for an export or a re-key sends the same three-channel notice; a deletion's use is announced by the account deletion email instead. A use that comes before the sweep marks the wait sends no notice of the due time: the use notice announces it, and the sweep never sends one for that wait. A tenant has at most one live export, deletion or re-key wait. An operation that commits from a matured wait cannot be aborted by a later ceremony. A live wait ends in the transaction that deletes its cell, whichever path deletes it, and the owner can then start a new wait for a later locked cell. A live export, deletion or re-key wait also ends when the cell locks, and an owner with no secret cannot unlock the cell, so the vault is lost. A cell that locks after a use, before the re-key's export completes, loses the vault the same way. With no live locked cell, an owner export or deletion needs neither a ceremony nor a wait, and subscription state never blocks either.

**Ruling: the cancel request asks for no app code.** Cancelling a live wait sends the unwrap ceremony's proof and no authenticator-app code, because a cancel can only stop an operation, never run one. The unwrap step before it still asks for the app: every path that serves a wrap needs a current app code when the account has a confirmed app, unless the browser already holds the root from an earlier unlock. The consequences:
- The mailbox alone, or the mailbox with a session, cannot cancel, because a cancel needs the cell root key.
- A session holder who spends the app's 100 failed codes locks it. The lock's own app checks then accept only two consecutive codes, with the lock on or still off, and a pass clears the app's lock. These checks are unlock, turning the lock on, wrap changes, export, deletion and Home's factor changes. Wrong pairs count toward a limit of 30 tries an hour for each owner session. A new session needs a sign-in factor. Someone with a stolen passkey can open more sessions and gets a separate allowance for each. There is no tenant-wide limit. It would let that person exhaust the owner's tries and prevent the owner from unlocking the cell or cancelling a wait. Sign-in, the session's factor check and the wait start still refuse a locked app. So an owner who holds the app and a live session still unwraps and cancels. A browser that already holds the unwrapped root needs no code to cancel. An owner who no longer has the app recovers sign-in with a code, which removes the app. An owner who can do neither cannot cancel.
- A thief who holds an unlock password or a code, a session and any confirmed app can cancel the real owner's no-secret wait each time it starts. The owner, holding no secret, cannot revoke that password or code: removing a wrap needs a ceremony proof, and code-key changes are refused while the lock is on.
- A stolen sign-in passkey that holds no wrap on the cell cannot at once remove the owner's app or other passkeys, or confirm an app of its own. Under the lock each of those needs a ceremony proof. With the mailbox too, the thief can start the app's removal wait below, which any ceremony cancels. A PRF passkey that holds a wrap is an unlock method: with the app check, it has every custody power, factor changes included.

**Sign-in factor changes under the tenant lock.** While the tenant lock is on, three Home changes in an owner session need the unwrap ceremony's proof for that operation in place of the recent factor check: removing a passkey, removing the authenticator app and confirming a new app. The separate notified wait below also permits app removal. A recovery session confirms its first factor with the recovery checks, because it holds no unlock. Immediate removal of a passkey or the app also needs the app check when the account has a confirmed app. The platform checks the proof first, so a bad proof spends no app try. Cancelling an unconfirmed app enrolment needs no proof, because it removes no factor. Revoking a sign-in passkey never removes the last working unlock method. With the lock off, each change needs the recent factor check, and a proof never stands in for it.

The cost: an owner who loses only the app device and holds no code cannot unwrap, so cannot remove the app. Under the lock, that owner has lost every secret, whatever passkey or password they still hold. An owner who can still use a passkey and receive email can remove the app through a notified wait. It is a wait of its own kind, with the other waits' configured length (7 days by default, never under 3 days), their three notice channels, and its own rules: its start asks for a passkey check and a fresh emailed code; its notices name the app's removal; a tenant has at most one live removal wait, beside any other wait; any ceremony cancels it; the cell locking does not end it, because the removal needs no running cell, while deleting the cell, by a leave or otherwise, does; once matured, using it asks again for the start checks and removes the app; and it lapses after as long as it waited. Task 5.22 owns it, and the operator turns the lock on for no tenant before it lands. Changing the account's email needs only the session's factor check, so a thief with a stolen sign-in passkey can move the mailbox and then pass this wait's emailed code; any ceremony still cancels the wait, and the notices reach the owner in Home. Gating an email change under the lock is left to a later batch.

The sign-in reset, the refusal of code-key changes and Home's sign-in factors card read the lock of the tenant's live cell, never a lock record that a deleted cell keeps. The sign-in reset cannot start while that lock is on. A sign-in reset that is already waiting when the lock turns on cannot finish while the lock is on, and Home says so. An attempt to finish it cancels it, and Home names the tenant lock as the reason.

**Not taken: a sign-in reset under the lock.** Letting the sign-in reset run while the lock is on, with code keys and wraps kept, would end the dead end below. It is not taken: a mailbox-only attacker who outlasts the reset's notices would get a session that reads the unlocked cell.

The assistant's reply carries the wait's notice in the one header that orders an incident before an account notice before maintenance. An active incident therefore hides it, while Home and email still show it. The reply carries it while the wait is live, and for a configured number of hours, 72 by default, after a ceremony operation or a use. After the wait, the re-key runs as above: the running cell provides the export, and the owner's client mints the new root, saves the new codes and enrols a new unlock method. The same wait also guards an owner export or a deletion requested without a secret.

**The tenant-lock switch.** Every lock feature ships behind one switch, and unsetting it also drops the lock's gates. A locked cell's export and deletion then run without a ceremony proof. Home's factor changes fall back to the ordinary factor check, and code-key changes are no longer refused. The sign-in reset is refused for every owner while the switch is off. Once any tenant has locked a cell, the operator does not unset the switch. The operator sets it for no tenant before removing the app through the wait exists (task 5.22). No narrower switch yet turns off new lock enrolment alone while locked cells keep their gates; that is a known limit.

**What the wait gains.** The wait turns an instant custody takeover into a 7-day window with notice in three channels. An owner who still holds a passkey, the unlock password or a code cancels it with one ceremony. The wait does not stop an attacker reading the unlocked cell through an owner session during those days. It does not help an owner who misses every notice, or who has no secret left either and so cannot cancel. An owner who loses only the passkey device is not in this case: account recovery with the recovery or contact code has no lock gate, so that owner signs in again and the recovery-code wrap unlocks the cell. The dead end has three conditions. The account holds a sign-in factor, an active passkey or a confirmed app. The owner can use none of them: the passkey device is lost, the app device is lost, or the app is locked after failed codes. And the owner holds no recovery or contact code. Starting the wait then needs a passkey or app check that the owner cannot give, and the sign-in reset cannot start while the lock is on, so the vault is lost. While the lock is on, losing only the app device also stops every unwrap, whatever passkey or password the owner holds; an owner with a passkey then leaves through the wait ("Sign-in factor changes under the tenant lock"). This covers an owner who signs in with an app only and unlocks with a password, then loses the app device and the codes. A session holder who spends the app's 100 failed codes locks it. The owner who still has the app then passes the lock's checks with two consecutive codes, but cannot sign in or start a wait with it. A second passkey or an authenticator app on another device avoids the dead end, unless an attacker has locked that app; a phone that held both the passkey and the app is lost with both. The setup warning and Home's dismissible recommendation cover the loss of the only passkey or authenticator app. Both recommend a second sign-in factor on another device (task 5.14). Home's page for an owner who lost every unlock method says the request cannot start and the vault is lost. An attacker who holds the session and the mailbox, and any passkey or authenticator the account holds, can use a matured wait at once and choose the export's recipient; the notices and the cancel are the answer to that, and a session cookie alone gets nothing. An attacker with the session can also revoke the assistant connections and so cut the reply channel; the owner sees the disconnection, not its reason.

**Locked saves.** While the cell is `locking` or `locked`, the gateway refuses a save and never queues it in plaintext. The reply leads with a sentence that the assistant can repeat to the owner: memory is locked, the save was not kept, and here is the unlock link. The control plane emails the owner, without content, when the cell locks and again after 24 hours locked. cellctl records a tenant-locked cell's `observed_lock_state` (`unlocked`, `locking`, `locked` or `unknown` when it has lost the node or the agent) and `lock_state_changed_at` on its row, which moves only on a change between `unlocked`, `locking` and `locked`, so a pass through `unknown` and back is not a new lock and sends no email; a standard-mode cell has none. The gateway answers from those two columns and refuses saves in `locking` and `locked`. In `unknown` it forwards the request and lets the cell answer, with the gateway's ordinary unavailable reply if the cell does not, because the columns can lag a cell that is still serving, and a locked cell has no runtime to accept a save; it never queues a save in plaintext. The first email goes out on the change to `locked` and the second 24 hours later if the cell is still locked, each keyed by the cell, the email kind and that time. The cell relays the `account` notice kind like `maintenance` and `incident`.

**Deletion.** Deletion destroys the live wraps (D2). Control-database backups keep wrap copies for about 31 days, and the backup escrow copy of `contain-cloud-controller-compromise` D5 stays in the locked bucket until its retention ends. The operator alone opens neither. The tenant's passkey, password or code with a wrap copy would.

**Agent upgrades.** A restart or upgrade of the node unlock agent locks every locked cell on its node ("Agent restart"). A key handover across planned agent upgrades belongs to the node unlock agent's work, and it needs attested agent releases first. Until it ships, the lock-out risk below stands.

**Controls.**

| Control | Prevents | Wrong firing costs | Who pays |
|---|---|---|---|
| Lock on unplanned stop | A replacement process reading without the tenant | A crash, OOM kill or node failure stops recall and refuses saves until the owner returns | The tenant |
| No platform escrow | Operator or compelled decryption of stored data | Losing every unlock method and code while locked loses the vault | The tenant, totally |
| Password check and failure budget | Online guessing of the password by a session holder | Password unlock pauses until the failure window ends after the budget, 10 failures by default; a session holder can renew the pause daily | The tenant, who still unlocks with a passkey or code |
| Password strength floor | Offline guessing of the password by the operator or a control-database backup holder, who hold the wrap and the check public key | A longer password | The tenant, seconds |
| Deny list | A wrap from hybrid PRF, whose output may differ | A tenant enrols on another device or picks another method | The tenant, minutes |
| Unwrap ceremony for custody changes, exports and deletion | An owner session without a secret that downgrades, exports, deletes or re-keys the cell | A tenant who lost every secret waits 7 days; one who also can use none of the account's sign-in factors and holds no code cannot start the wait and loses the vault | The tenant |
| Wait without a secret | An owner session without a secret that takes custody at once | The tenant waits 7 days, and loses the vault if the cell locks meanwhile | The tenant |
| Reply notice after a custody change | A thief who dismisses the Home notice and hopes the owner never learns of the change | The assistant tells the owner once in each conversation for 72 hours after any ceremony operation | The tenant, a few repeated sentences |

**Cost.** Lock events per cell-month are unmeasured. Crashes, OOM kills, node failures, reboots and agent restarts each lock a cell, and a locked cell gets no crash auto-recovery, no sleep, no catalogue prewarm, no saves, no restores and no support inspection. Task 5.6 counts unplanned cell pod restarts over 30 days before stage 2 is built.

**Stages.**
1. In flight: per-cell keys and scratch (tasks 1.2 to 1.4 and 1.7), and backup custody and encrypted exports (`contain-cloud-controller-compromise` tasks 6.1, 6.2 and 4.3).
2. Tenant lock: tasks 5.6 to 5.14 and 5.19 to 5.22, where task 5.22 gates turning the lock on for any tenant, with the proofs of task 5.1 and tasks 5.2 and 5.3, then `contain-cloud-controller-compromise` tasks 6.3 and 6.4, then the copy (task 6.1).
3. Optional: an in-place re-key, a sealed inbox for locked saves, hybrid unlock once it qualifies, and providers that gain PRF (tasks 5.15 to 5.18).

### D4. The access record retains what its sources submit

Vector 0.60.0, a maintained log shipper, ships these events off the server node within five minutes. Task 2.1 chose it over Fluent Bit 5.1.4, whose S3-specific spool and retry behavior makes backlog and loss harder to observe. "Batch B source and sandbox plan" below states its configuration. The events are:
- K3s audit events for exec, attach, port-forward, proxy and ephemeral containers;
- Secret get, list and watch;
- every create, update or delete of RBAC objects, admission policies and their bindings;
- certificate signing requests.

The same shipper sends node session events: SSH logins with the key or certificate identity, sudo, and the end of each session.

**Content.** Request URIs keep their path but lose their query parameters, because an exec request's query carries the command line, which can name tenant content. Task 2.2 checks every shipped field, including the StatefulSet bodies that the audit policy records, for Secret values and content. That check is older debt, which off-node retention makes urgent.

**Destination.** One B2 bucket whose default retention uses Object Lock in compliance mode. B2's documentation (read 2026-10-26) says that no user, Backblaze support included, can delete or shorten a locked object version before its retention ends. Account closure and non-payment were not checked. Retention is a configured value with a floor of one year. The nodes' credential may write but not delete.

**Heartbeat.** The shipper writes a heartbeat object at a configured interval. A missing heartbeat is a gap, and the tenant access log shows it.

**What the record proves.** It proves that a received event exists, when it was received, and when the shipper went silent. It does not prove completeness. Root on a node controls the audit log, the session log and the shipper. It can omit, alter or forge events before they leave the node while heartbeats continue. The node's write credential can also add fabricated objects. The record shows a node session, not every read made inside it. The privacy copy carries this limit beside the claim (D7).

The audit policy needs one addition. Connect-subresource and Secret events stay at the Metadata level or above, whatever later policy edits do, and a test of the rendered policy pins this.

### D5. The tenant access log shows what the record received

cellctl derives each cell's received entries from the record into the control database, and the control plane serves the log. The log is therefore available while the cell is locked, stopped or deleted until its retention ends. Each received entry is one of these, and a database trigger writes the separate control-database entries described after the list:

- a connect or Secret event in the cell's namespace;
- a node session on the node that hosted the cell at that time, from cellctl's placement history;
- a break-glass credential issued while the cell ran;
- an image or configuration change to cellctl, which derives this log;
- a gap in the heartbeat;

**Control-database entries.** an owner export, an operation grant signed for an import, or a deletion of the cell. A trigger on the issuing tables writes each into an append-only table in the control database, whatever role wrote the row, so a hand-run statement is listed too. The application sets a transaction setting on its own three paths; the entry says whether that setting was present, and the log labels its path "Marked by the application", "Not marked by the application" or "Path unknown: recorded before this log existed". The entry keeps the kind, the time and whether the grant was signed, never the grant or the role. It catches mistakes, not a compromised control plane: any database role can set the setting and a schema owner can disable the trigger, so the mark shows the path of a write, not who made it. The deploy backfills earlier rows from the issuing rows' own times: an export from its creation time, a signed grant from the time it carries, and a deletion from the time its grant carries or, before deletion grants existed, none, which shows as unavailable. A backfilled row's path is unknown. An import that ran without a grant, which happens while enforcement is off, is not listed, and the log says so. The row trigger fires on an export's insert, on an import grant's write and on a cell's change to `deleted`, whether or not a grant is signed, and the table keeps the cell ID without a cascading foreign key and has an index by cell and time for the log read. No job removes expired rows yet, as with received entries; the read applies the retention window. An account deletion's receipt keeps the deleted cells' issued entries of every kind, and the access log lists those inside its retention window.

Received entries appear within ten minutes of receipt. An entry shows time, identity tier (routine, deploy, admin, or service for a credential that a running service holds, such as cellctl's or the CSI driver's), action and target. It shows a stated reason only where a content-free structured source supplies one. It shows no content, and renders every field as text. The view states the D4 limit: its received entries list what the record received. It lists the control-database entries in a separate section with their source and limit.

### D6. Three access tiers; admin capabilities need the operator's presence

1. **Routine.** The everyday read-only identity (`exomem-operator-read`) works from the operator's own machine over the private network. Its kubeconfig lives there, not on any node. Routine procedures need no node login. Agents keep pod status, events, endpoints, policies, resource use and content-free logs.

   *Amendment, 2026-11-27: the routine credential and its route.* The first routine credential was a 30-day client certificate, issued on the node and kept in root's home. Its re-issue needs an admin session every month, so a routine read path depended on an admin ceremony. Nobody ran it, and it lapsed on 2026-10-28. A certificate also cannot be revoked before it expires. The routine tier therefore uses one standing credential that the admin can revoke:

   - **Identity.** A ServiceAccount, `exomem-routine-reader` in `exomem-platform`, is the only subject bound to `exomem-operator-read`. The chart drops the `exomem:operators` group binding. With a group, anyone who can get a certificate signed into that group joins the tier, and nothing issues one any more.
   - **Credential.** A `kubernetes.io/service-account-token` Secret, which the admin creates at issue time. The chart does not create it, so a chart upgrade never re-creates a revoked token. A TokenRequest token cannot serve: the API server caps those at 24 hours (`service-account-max-token-expiration=24h`), a limit that stays for workload tokens. The token has no expiry.
   - **Revocation.** Deleting the Secret revokes the token. The API server caches a successful token check for about ten seconds, so new requests fail within that time; a watch opened earlier runs until it closes. The token also lives in etcd and in every datastore snapshot taken while it existed. Restoring such a snapshot brings a revoked token back, so the datastore restore procedures re-issue the reader. Re-issue it also when a machine that holds it is retired, when access to the secret store changes, or on any suspected leak. No rotation is scheduled.
   - **Custody.** The secret store holds only the token. The workstation tooling installs it on each administrator machine with mode `600`, in a kubeconfig that it builds from its registry row: the server (the node's NetBird address), the cluster CA, the TLS name, the proxy and the expected identity. The issue procedure prints the token once, into the store. No kubeconfig file stays on the node.
   - **Route.** K3s listens on every interface (the server config sets no `bind-address`); UFW decides which interfaces admit 6443. On the server, a UFW rule admits 6443/tcp on `wt0`, by interface and not by source, under its own comment. The K3s role adds it on the server and removes it everywhere else. The NetBird account policy (the substrate-infra administration Terraform root) picks the peers: the administrator group may reach a group that holds only this cluster's server, on TCP 6443. The public interface keeps 6443 closed at the provider firewall and at UFW. Pods keep reaching the API through the `kubernetes` Service as before.
   - **TLS name.** The registry row names the node's NetBird address and `tls-server-name: kubernetes`. That name is in the K3s serving certificate by default, so no new SAN and no K3s restart are needed. Certificate verification stays on.
   - **Workstation path.** The workstation's NetBird client runs in user space and serves a SOCKS5 listener on `127.0.0.1:21080`; Ansible reaches the nodes through it too. The kubeconfig sets that listener as `proxy-url`. TLS runs end to end through it, so the listener never sees the token. The workstation reader tooling, maintained outside this repository, must admit a loopback `socks5` proxy that its registry row names and refuse every other proxy; today it refuses every proxy. Agents can use the reader only once that tooling change and its registry row, with the ServiceAccount as the expected identity, have landed.
   - **Rollout.** The ServiceAccount and its binding are a separate chart template. The admin session that issues the token applies that one rendered template, with the Helm release's ownership metadata, so the reader works before the next platform upgrade. That upgrade adopts both objects and removes the `exomem:operators` binding.

   **Exposure.** Before this change, an agent could not read the cluster without a production grant. After it, these can read it at any time:
   - every machine whose secret-store access reads the shared project, which holds the token;
   - from the peers in the company-wide NetBird administrator group, any local process, because the SOCKS listener takes no login. That includes CI jobs on a self-hosted runner there. Without the token, such a process reaches the port but cannot read.

   Port 6443 also serves the K3s supervisor: agent join, kubelet certificate issue and server bootstrap. Those need the agent or server token, so for such a process the custody of those two tokens is now the only guard. Task 4.5 therefore inventories the agent token beside the server token and moves both into presence-gated custody.

   What the token yields is the `exomem-operator-read` ClusterRole: no Secret, no connect subresource and no write. The D6 threat model already assumes that an agent holds the routine credentials.

2. **Deploy.** This item moved to `require-attested-cloud-deploys` on 2026-12-01, with its release-ref text and its amendment of 2026-11-10.
3. **Admin.** Every credential that can yield one of the following is admin-tier:
   - node root;
   - cluster administration;
   - the cluster datastore or its snapshots;
   - provider control of a node (API token, rescue, console);
   - escrow decryption;
   - registry write.

   That covers:
   - node SSH keys;
   - the break-glass identity;
   - the K3s server token and CA material;
   - snapshot restore credentials;
   - the provider API token;
   - Terraform state and its backend credentials;
   - the SOPS/age escrow identity;
   - registry and package write tokens;
   - any machine-accessible secret store entry that holds one of these.

   **Custody of the admin tier.** The presence check covers the operator and recovery credentials that sit outside the running services: SSH keys, the operator's provider API token, Terraform state and its backend credentials, snapshot restore credentials, escrowed copies of the K3s server token and CA material, and the escrow identity.
   - Node SSH accepts only OpenSSH `-sk` keys whose every login needs a touch. A certificate, if used, certifies an `-sk` key, so its lifetime never replaces the touch.
   - Break-glass is minted only inside such a session, or by a unit that such a session started, such as the restore tool's, until that unit stops.
   - The other operator and recovery credentials are encrypted at rest to a presence-gated age identity, for example a FIDO2 age plugin, which needs a touch for each decryption.
   - The provider account itself sits behind the operator's own login with a hardware second factor.
   - No routine-agent environment and no secret store that the routine or deploy identities can read holds an admin credential in plaintext.

   **Two bounded exemptions.** Some admin capabilities must run unattended, so the rule names them instead of breaking them:
   - **The release publisher.** The repository's release workflow pushes images with its run-scoped token, which carries package write. It runs only on release refs, the token expires with the run, and the release attestation records every image it publishes. That provenance is exactly what the deploy tier checks.
   - **Service credentials inside the runtime.** Running services keep the credentials they need: the CSI controller's provider token, the K3s server token on the server node, and cellctl's wrapping keys. Each stays in the runtime, reachable only through node root or cluster administration, which are themselves admin-tier.

   Task 4.5 inventories every admin credential, its permissions, and which side of this boundary it sits on, and proves the move.

   **Limits.** The provider account owner can always regain control of the servers through the provider console. That path is the operator's own login, outside the reach of agents, and the design states it rather than claim to gate it. Passwordless sudo stays, but only behind a presence-checked login.

This is the one mechanism that stops adversary 1 before the fact. A presence check needs a human by design: its purpose is to keep automation that holds the operator's credentials away from content. A wrongly firing check costs the operator a touch for each admin session, Terraform run or escrow decryption. A missing or incompatible authenticator blocks administration until it is available, and the operator pays that delay. A skipped check would cost an unrecorded read of a tenant's vault. The exemptions keep releases and running services out of that cost.

The remaining agent path is code. An agent that can merge to `main` can ship code that leaks content in the next release. That path leaves a public pull request, commit and release, and the required checks run on it, but on this solo-maintained repository no second person reviews it. It is a stated limit, disclosed beside the claims (D7).

*Amendment, 2026-11-22: break-glass reaches one cell, and the cluster ends it within the hour.* Before this amendment, the procedure set the one-hour limit, and the cluster enforced none of it. The chart's standing binding (`operator-access.yaml`) gives the break-glass group `cluster-admin`, so a holder could extend their own access inside the hour. Because that binding names the group, any earlier certificate also regains power at every later opening. The amendment changes these things:
- **No standing binding.** No binding grants the group `exomem:break-glass` any role. The certificate keeps the group, because the connect guard (`exomem-cell-connect-guard` in `operator-access.yaml`) admits exec in a cell only for it.
- **One cell per opening, exec only.** Each opening uses a certificate request for at most 3600 seconds. Its common name, `exomem-break-glass:<cell ID>:<opening ID>`, names the cell and an ID unique to the opening. The opening names the namespaces it needs, each the cell's own namespace or one of its scratch namespaces, and RoleBindings in those namespaces only bind that one user to the ClusterRole `exomem-break-glass-cell`. An export that reads only a scratch copy names only the scratch namespace. The role grants `get` on pods, which `kubectl exec` reads first, and `create` on `pods/exec`. It grants no read of Secrets, volume claims, Jobs or StatefulSets: a cell's Secret holds its backup password and object-store key, which outlive the hour, and a scratch namespace holds copies of them. It grants no write, attach, port-forward, ephemeral container, RBAC, admission, certificate, impersonation or namespace right. Each binding carries the opening's TTL label. The access record and the tenant access log can then attribute each opening to one cell.
- **Writes go through the node session.** The restore, import and export procedures create namespaces, pods, Jobs and volume claims, and scale workloads. Those writes move to the admin kubeconfig (`/etc/rancher/k3s/k3s.yaml`) inside the presence-checked node session that mints the opening (task 4.4). Break-glass keeps only exec. The admin kubeconfig makes every other call, reads, writes and `pods/log` alike, in the same node session. One mint serves both callers: `infra/scripts/cloud_break_glass.sh` mints the opening and binds each namespace it names, `cloud_restore.sh` sources it, and the access runbook runs it as one rehearsed block. The chart renders the group, role, TTL label, name prefix and bound into the ConfigMap `exomem-break-glass` in the platform namespace, and the mint reads them there with the admin kubeconfig, so the script holds no copy and follows a deployed override. The ConfigMap is admin-tier: only cluster administration and the chart's install can write this ConfigMap, because the namespace's other ConfigMap roles are limited by name to their own, and that is the same tier that could rewrite the policies themselves, so whoever can write it decides what the next mint asks for. Each binding lapses the bound after its certificate began, and never more than the bound from now, so the certificate's hour always outlasts it. A task that touches only a scratch namespace names only that namespace, so its opening never reaches the live cell.
- **The cluster ends it.** A reaper checks every 30 seconds. It is a small Deployment that runs a `cellctl` image subcommand under its own ServiceAccount.
  - The reaper deletes each break-glass RoleBinding once its TTL has passed.
  - For the last live binding in a namespace, one pass deletes every pod in that namespace, and their controllers recreate them, then deletes the binding. The binding is therefore its own marker: if the reaper stops between the two calls, the binding is still there past its TTL, and the next pass repeats both, which also ends a session opened into a recreated pod meanwhile. A recreated pod takes longer to start than the gap between the two calls of one pass. The reaper needs no right to change a binding. Deleting the binding alone would not end an open session: the API server authorizes an exec stream once, when it opens. Deleting the pod ends every stream into it and every process that an opening started there.
  - The TTL label allows at most 55 minutes, which leaves the reaper's period and the pods' termination grace inside the hour. A deployment's bound (`breakGlass.maxTtlMinutes`) is at least 12 minutes, twice the restore tool's longest stretch between renewals. The reaper and cellctl read the TTL label with the chart's own format, passed through their environment.
  - A procedure that outlasts one opening mints the next before the current one ends: the restore tool renews before each exec and on each round of a long wait, and a manual task mints the next opening from a second shell before the current one lapses. The restore tool binds the live cell's namespace only at its first exec there, after the scratch namespace is gone, so a restore refused before downtime costs the tenant no restart, and it shortens its bindings to `0s` when it exits, so the reaper's restart comes while the operator is watching. The namespace then keeps a live binding, so its pods do not restart mid-procedure. The bound therefore runs from the namespace's last opening, not its first.
  - The cost falls on the tenant whose namespace an opening named: one restart of the cell after the opening, and a backup or verification Job pod running then fails and runs again at its next schedule. Restarting only the pods that received an exec would cost less, but the reaper cannot read the node-local audit log that records it.
  - When the restart fires wrongly, because an opening lapsed during a procedure, it deletes the procedure's running Job and helper pods. The operator pays: they mint a new opening and run the step again. Today a lapse only makes the tool mint again.
- **Controls on the reaper, and what each costs.**
  - The reaper's ServiceAccount holds a standing right to delete pods in every cell and scratch namespace, because admission cannot see which namespace holds an expired binding. A compromised reaper can therefore restart cells, which costs availability, but it reads nothing.
  - Admission limits that ServiceAccount to deleting break-glass bindings and pods in cell and scratch namespaces. It prevents a compromised reaper image from deleting anything else. When it fires wrongly, a binding and its sessions stay until the operator acts.
  - Admission lets only the reaper delete a break-glass binding, except while the binding's namespace is terminating (`namespaceObject.metadata.deletionTimestamp`), and admits no change to a binding except one that only shortens its TTL label. Deleting a namespace removes every pod in it, so the exception lets no session survive, and the export and restore cleanups still delete their scratch namespaces. An operator ends an opening early by setting its TTL to the present, and the reaper runs its pass on its next period. The rule prevents an early manual cleanup from skipping the restart. When it fires wrongly, an operator's change or deletion is refused, and the TTL change is the route that remains.
  - The reaper Deployment runs the cellctl image, so it is listed in `operatorDeploy.workloads`: the deploy identity gets its image-update Role and image policy, and a chart test fails when a Deployment on the cellctl image is missing from the list. Until the deploy path of task 4.7 applies those workloads, the reaper's image is as current as the chart's last install.
  - A check outside the reaper flags a break-glass binding more than `breakGlass.overdueAfterMinutes` past its TTL (3 to 5 minutes, 5 by default: at least the reaper's longest period, and short enough to keep the alert inside the certificate's hour) to the existing operator alert receiver, so a stopped reaper is visible. A wrong flag costs the operator one check.
- **Admission refuses six kinds of binding:**
  - a binding whose subject is a break-glass user (`exomem-break-glass:` prefix) and whose role is not the ClusterRole `exomem-break-glass-cell` (a namespaced Role of that name is refused too). The policy renders that role from the chart's values, not from the ConfigMap, so a ConfigMap that changes the role alone makes a mint fail closed instead of binding a wider role that the reaper would never delete. One that also changes the name prefix escapes this check, which is why the ConfigMap stays admin-tier;
  - a binding of `exomem-break-glass-cell` in any namespace other than the namespace or a scratch namespace of the cell that its user's name names. This is a format check over the platform's own naming scheme. It fires wrongly only if that scheme changes, and then the opening fails until the policy follows;
  - one that names a group, or more than one subject;
  - one whose TTL label is missing or longer than 55 minutes, checked with CEL `duration()`;
  - any binding whose subjects name the group `exomem:break-glass`;
  - one created with a finalizer or an owner reference, which would keep the binding in force after the reaper deletes it, or tie its end to another object; an UPDATE cannot remove either.

  A credential from an earlier opening is therefore powerless at every later one.
- **A certificate cap.** `kube-controller-manager-arg: cluster-signing-duration=1h` caps every certificate that the CSR API signs at one hour. Every request in the repository already asks for 3600 seconds, and since the 2026-11-27 amendment no routine credential is a certificate. The API server therefore ends every break-glass credential within the hour, even one whose common name was reused. K3s signs node and kubelet certificates outside that API, so the cap does not touch them. Setting it restarts the server, so the `k3s` role's default `k3s_cluster_signing_duration` stays empty, and no other run of the role restarts the server for it. The inventory sets `1h` in the backend-switch window of `encrypt-cloud-pod-traffic`, when both are ready.

Kyverno's cleanup controller is the closest maintained tool. The chart installs Kyverno only with the deploy tier (`operatorDeploy.enabled`). Installing it for this alone would add an admission webhook to the cluster's critical path, and a cleanup policy cannot express the restart once a namespace holds no live binding.

Cluster repair beyond one cell is node root. It goes through `/etc/rancher/k3s/k3s.yaml`, inside a presence-checked node session.

**Limits.** Node root, or anyone holding the client CA key (including escrowed CA material), can sign a certificate outside the CSR API. They can also impersonate with `--as`, remove the reaper or the policies, or rewrite the node-local audit log. Those are admin-tier capabilities under this decision's presence check. The restart ends sessions and processes, not what a holder wrote to the cell's volume during the opening, nor a credential a session copied out of a pod's environment: the cell pod holds the cell's bearer and its media identity, and a backup, restore or verification Job pod holds the backup password and the object-store key while it runs; the access record and the tenant access log record the opening. A leaked client certificate is answered by rotating the client CA (`exomem-k3s-rotate-client-ca.sh`, rehearsed in CI).

#### Batch B source and sandbox plan

Batch B covers the access record, tenant access log and access tiers together.
Its outcome is a stopped-cell log of received events and visible gaps, with scoped deploy credentials unable to reach content.
Source delivery does not establish that these properties hold in production.
Live bucket creation, credential migration, repository administration and hardware presence checks remain separate operator-run steps.

**Shipper.** Use Vector 0.60.0 for the K3s audit file and journald sources, disk buffering and the S3-compatible sink.
Fluent Bit 5.1.4 has an S3-specific spool and retry behavior that makes backlog and loss harder to observe.
Keep the existing Ansible and K3s deployment paths; add no recording service or custom shipper.
Configure a bounded disk buffer, its overflow behavior and alerts explicitly.
Use a batch timeout below five minutes, initially 30 seconds, then measure healthy delivery in the sandbox.
Disable the S3 health check that needs bucket listing for a write-only node key.
Configure journal recovery across boots explicitly; the source defaults to the current boot.

Construct each shipped event from an explicit metadata schema.
Parse Kubernetes audit JSON and the request URI with maintained parsers, retaining the path and dropping the query.
Do not forward request or response bodies, annotations, user extras, user-agent strings or status messages.
Drop command arguments and environment data from node records, including raw journal messages and sudo command fields.
The existing local audit policy can still retain raw request bodies; this plan makes no claim that local logs are content-free.
Tests inject canaries into each discarded field and inspect uploaded objects, buffers and diagnostics.
The shipper does not classify content by matching words.

Use Vector's `static_metrics` source and `metric_to_log` transform for a structured heartbeat through the same sink.
Configure its interval, node identity and boot identity; generate no user content.
Keep node source time, provider event time and control-plane receipt time separate, because a buffered heartbeat can arrive late.
A missing or late heartbeat is a visible gap, not evidence that no access occurred.
No cell service, node login or controller reconciliation waits on an upload.

**Node sessions.** Reuse the OpenSSH PAM session boundary and sudo's existing Linux audit producer.
A small optional PAM adapter records only authentication method, a SHA-256 fingerprint, source address and session identifiers.
OpenSSH supplies `SSH_AUTH_INFO_0` before `pam_open_session`; this is distinct from the post-authentication `SSH_USER_AUTH` file.
Parse the versioned OpenSSH format and hash the decoded authentication blob.
Label a certificate blob fingerprint as such; do not call it the subject key's fingerprint.
Do not persist the raw key, certificate, principals, key ID, environment or command.
Pair open and close records only with complete node, boot and monitor-lifetime identifiers.
Malformed identity is unavailable; an abrupt disconnect can leave an unknown end.
The adapter adds no authentication decision, forced command or network dependency to login.
Read structured systemd audit fields for sudo, and configure denied escalation records without enabling a second raw JSON log.
The sandbox records its exact Ubuntu, OpenSSH, PAM, sudo and systemd versions.
Live package and audit-source equivalence remains unverified until the operator-run check.

**Storage and derivation.** Extend the existing durability Terraform with a default-disabled access-record bucket and separate writer and reader credentials.
Its default compliance retention is configured, with a floor of one year.
The node key has `writeFiles`, without read, delete or retention administration.
This key can still add or hide object versions; readers must use exact retained versions rather than trust the latest visible name.
Owner-key deletion and retention-shortening refusals require live B2 proof; an S3 emulator cannot prove them.

Use B2's maintained signed object notifications to submit exact bucket, key and version receipts to the existing control plane.
The pinned B2 provider exposes `b2_bucket_notification_rules`; no new receiver service is required.
The receiver verifies the raw-body HMAC and configured bucket before it commits a deduplicated receipt and acknowledges it.
It never fetches a caller-supplied URL.
cellctl reads exact versions with the separate read credential and derives the tenant events in bounded batches.
Persist receipt identity and processing state so duplicate delivery and process death do not duplicate entries or lose progress.
Do not infer a complete record from a notification, cursor or heartbeat.
Notification availability, suspension and latency remain live inputs; Backblaze documents an account enablement requirement.
The access log shows unknown or delayed coverage when the receipt path is unavailable.
Do not enable the ten-minute claim until the deployed receipt path passes its integration check.

Add placement history from observed cell Pod identity, node and lifecycle evidence.
The current cell row holds only the latest node; it cannot reconstruct earlier placement.
Keep source time, provider event time, control-plane receipt time and observation time separate.
Unknown placement intervals remain gaps; do not guess a node from the current row.
Attribute a node session to each cell whose recorded placement overlaps it.
Retain received events and placement evidence for the access-log retention, including stopped, locked and deleted cells.
Store the schema and grants with the control-plane migrations and keep the controller's fixture synchronized through the existing contract path.
The control plane authorizes each page against the retained tenant owner, paginates by a stable key and renders fields as text.
A deleted cell's ordinary Cloud sessions remain revoked.
The canonical identity contract erases the email and forbids retaining an address fingerprint after deletion.
Neither a retained contact row nor a keyed email digest meets that contract.
Issue a high-entropy log-only recovery code before deletion, and retain only its digest and immutable owner, tenant and cell scope.
Exchange that code through an explicit browser challenge for a separate retained-log session, using the existing security primitives.
The code and session expire or revoke with the retained log's access window.
Deletion proceeds whether the owner saves the code or not.
The interface states that losing it prevents later log access; email cannot recover it.
Do not backfill a receipt for an already-erased owner from another product's contact information.
Bind the restricted session to the retained owner and log scope, without restoring cell, MCP, billing or provisioning access.
Re-admission must not promote a restricted session to an ordinary Cloud session.
It reports the collection window and partial or failed state beside the entries.
Do not collect free-text reasons or copy arbitrary annotations into a reason.
Show the reason as unavailable when no content-free structured source supplies one; add no reason taxonomy or content classifier.

**Deploy boundary.** This text moved to `require-attested-cloud-deploys` on 2026-12-01, with D6 item 2 and tasks 4.1 and 4.6.

**Delivery and proof.** Build one cohesive source batch across the runtime and control-plane repositories, disabled until its operational prerequisites hold.
Use existing authentication, controller, scheduler, migration and UI components; add no parallel journal or release service.
The custom PAM adapter covers only missing authentication-blob and session-boundary metadata.
Its maintenance cost is compatibility with the pinned OpenSSH/PAM format, checked on package changes.
The signed family assertion bridges the maintained release check to the maintained admission verifier.

The highest-level check runs a disposable Ubuntu workflow and an isolated tenant pair with external effects blocked.
It exercises SSH session types, permitted and denied sudo, break-glass and Secret events, buffered restart, and interrupted receipt processing.
It traces exact stored versions into derived rows and each tenant's stopped-cell view, with counts and privacy canaries.
After deletion, a fresh retained-log login must read the owner's retained log and fail every ordinary Cloud and cross-tenant route.
Healthy delivery must meet five minutes to storage and ten minutes to the tenant log; outages show gaps and recover without blocking cells.
Admission permits the correct signed family and denies unsigned, cross-family and non-image changes.
With registry access blocked, existing Pod restarts and Jobs under the admitted cell image still proceed.
The signed family assertion, and these two admission checks, belong to the deploy tier that `require-attested-cloud-deploys` holds. Its tasks 4.1 and 4.10 run the signed and denied cases, and its task 4.9 the Job cases; `tests/test_hosted_k3s_admission.py` already runs the case with registry access blocked.
Use CI or a disposable VM for kernel audit behavior; do not modify the WSL host's audit or service configuration.
Run the full relevant suites on CI, followed by one exact-content independent security review and outcome verification.
The operator-run packet names the live preconditions, undo and per-mode claim checks before any activation.
Do not remove existing credentials or enforce hardware-only SSH until a fresh presence check and tested recovery path exist.
Keep actual credential identifiers and account details in governed operational evidence; source records only the generic permissions and custody boundary.

Primary contracts checked on 2026-10-26:
- Vector 0.60.0: <https://vector.dev/releases/0.60.0/>, <https://vector.dev/docs/reference/configuration/sources/static_metrics/> and <https://vector.dev/docs/reference/configuration/sinks/aws_s3/>.
- OpenSSH 9.6p1 PAM handoff: <https://github.com/openssh/openssh-portable/blob/V_9_6_P1/auth-pam.c>.
- Linux-PAM 1.5.3 adapter boundary: <https://github.com/linux-pam/linux-pam/blob/v1.5.3/modules/pam_exec/pam_exec.c>.
- sudo 1.9.15p5 audit producer: <https://github.com/sudo-project/sudo/blob/SUDO_1_9_15p5/plugins/sudoers/linux_audit.c>.
- systemd 255 audit fields: <https://github.com/systemd/systemd/blob/v255/src/journal/journald-audit.c>.
- B2 notification semantics: <https://www.backblaze.com/docs/cloud-storage-event-notifications-reference-guide> and <https://github.com/Backblaze/terraform-provider-b2/blob/v0.12.1/docs/resources/bucket_notification_rules.md>.
- Kyverno 1.19.2 API and evaluator: <https://github.com/kyverno/kyverno/releases/tag/v1.19.2> and <https://github.com/kyverno/kyverno/blob/v1.19.2/pkg/image/verification/evaluator/policy.go>.

### D7. Claims follow the mechanisms in force, per mode

The privacy copy may claim a property only after the requirement that provides it runs in production for the cell in question.
The claim about deploy credentials waits on the requirement "Deploys cannot reach tenant content", which `require-attested-cloud-deploys` holds.

**Standard mode**, once D1, D4, D5 and D6 run:
- routine and deploy credentials cannot reach your content, and nobody sees it by accident;
- reaching content needs the operator's physical presence;
- access through the cluster API and node logins is recorded off the server, where received events cannot be erased, and is shown to you;
- your cell's data is encrypted under keys for your cell alone;
- deleting your cell destroys the live copies of those keys; the date shown is when the platform backups taken before then expire, and the status says your copies expired only once the platform has also confirmed that none of your cell's encrypted data remains.

**Tenant-locked mode**, once the tenant lock runs in production for the cell, may claim: "Your stored memory, backups and exports are encrypted with keys only you hold. While unlocked, our servers process it and could read it."
- The word "exports" stays out of the claim until owner exports are encrypted to the tenant (`contain-cloud-controller-compromise` task 4.3). Until then, the export disclosure below applies.
- For a converted cell, the claim waits until the old platform-readable copies are reported expired, after `lock_complete_at` and the verified retirement checks.

Disclosures, beside the claims:
- In standard mode, the operator holds your cell's keys on the serving infrastructure and could deliberately read content.
- Root on a node can suppress or forge events before they leave it, so the record shows what it received, not everything that happened.
- In tenant-locked mode, while your cell is unlocked, a deliberate attack on the node that runs it can still reach content.
- In tenant-locked mode, losing every unlock method, the recovery code and any contact code while the cell is locked loses the vault, and the operator cannot recover it; when the account holds a passkey or an app, losing every code and the use of every sign-in factor loses it even while the cell is unlocked.
- In tenant-locked mode, anyone with a code and access to your email can sign in as you and read your memory.
- Anyone with access to your email alone, when you have set up no passkey and no authenticator app can sign in as you and read your memory while your cell is unlocked.
- In tenant-locked mode, the operator, and anyone who holds a control-database backup, holds an unlock password's wrap and check public key and could guess the password offline. Anyone else guesses online, within a daily failure budget. The strength floor limits both.
- In tenant-locked mode, someone who holds a session signed in as you can keep password unlock paused day after day; your passkeys and codes still unlock.
- In tenant-locked mode, the operator serves the unlock page and issues the node agent's identity, so a deliberate operator could force a lock and capture your key at your next unlock.
- In tenant-locked mode, anyone who holds a session signed in as you can read your cell while it is unlocked, and so can the operator, because the cell takes your identity from the gateway.
- In tenant-locked mode, a re-key or leaving the lock moves your memory to a new cell, and the backup history of the old cell is lost.
- The edge and gateway see requests and responses in transit.
- Code merged to the repository can reach a release, so an agent or attacker with merge rights could ship code that reads content; that path is public and permanent.
- Leftover bytes of your cell's wrapped keys can sit in platform backups taken after deletion, until their space is reused. They open nothing once your cell's encrypted data is gone, and the date does not bound them.
- An owner export's archive sits in platform storage, readable by the operator, until the export expires (its configured retention, 24 hours by default) or a newer export replaces it.

No copy claims that the operator is technically unable to access tenant data while cells run without hardware memory encryption and attestation.

### D8. Confidential cells are out of scope

Decided 2026-12-06: this change does not plan confidential cells, per-cell SEV-SNP or TDX virtual machines with attestation. Without them, no mechanism removes the live path to an unlocked cell (D3, "What the lock does not stop"), and D7 discloses it. Task 7.1 is withdrawn. The provider availability read on 2026-10-26 stays in this file's history for any later change.

## Reuse

| Need | Maintained option used | Custom part, and why |
|---|---|---|
| Per-volume encryption | hcloud CSI LUKS with templated node-publish Secrets | None |
| Migration to per-cell keys | The existing relocation path (backup, new volume, restore) | None |
| Retained record | B2 Object Lock in compliance mode; Vector | The heartbeat writer, a few lines of configuration |
| Presence check | OpenSSH `-sk` keys; a FIDO2 age plugin for escrowed admin credentials | None |
| Image provenance | GitHub artifact attestations from the existing release workflow; Sigstore policy-controller or Kyverno | The admission policy |
| Image-only deploys | ValidatingAdmissionPolicy with CEL | The rule itself |
| Tenant lock | HPKE, WebAuthn PRF, HKDF, Argon2id, AES-GCM, TOTP, LUKS2 and containerd NRI | The unlock and handover channel, and the NRI publication plugin in the unlock agent, bind a user-held key to a live volume and its authorised consumers |
| Access log | — | Its derivation from the record, which is cell-specific |

## Risks / Trade-offs

- **Lock-out.** A tenant-locked cell stops serving after a crash, and after every restart or upgrade of its node's unlock agent, until its tenant returns. The enable warning says so. Mitigation: the lock is opt-in, the warning comes first, planned restarts hand over, and the gateway answers with a coded route.
- **Lost keys.** Losing every unlock method, the recovery code and any contact code while the cell is locked loses the vault. The client verifies the saved recovery code before provisioning or converting a locked cell. While the cell is unlocked, a tenant with no secret left can still export and re-key after the 7-day notified wait, if they can start it. An owner who can use none of the account's sign-in factors, because each device is lost or the app is locked after failed codes, and who holds no recovery or contact code, cannot start it and loses the vault. A second passkey or an app on another device avoids that unless an attacker has locked the app.
- **Account takeover.** A stolen session, a stolen sign-in passkey, a code together with the owner's mailbox, or access to the owner's email alone when the owner has set up no passkey and no authenticator app gives an owner session. Mitigation for the last: Home recommends a passkey and TOTP and names this reason. Without a secret, such a session reads an unlocked cell but changes custody, exports or deletes only after the 7-day notified wait, which any unwrap ceremony cancels. A stolen PRF passkey is a secret. The owner receives the notices listed under “Unwrap ceremony” for custody operations and sign-in factor changes. A re-key with another method revokes the stolen passkey at sign-in and wraps nothing for it on the new cell. An attacker who holds the session, the mailbox and any confirmed app can still turn on the lock for a standard cell and lock the owner out; the emailed code and the notice make that visible, not impossible.
- **A code in the wrong hands.** A code together with the owner's mailbox signs in as the tenant, and the code opens the vault. Mitigation: the contact code is optional, Home says so plainly, and a re-key mints new codes and revokes the old ones.
- **Locked cells cost density.** A tenant-locked cell never sleeps, so it holds its idle memory permanently.
- **Retention windows.** Old copies can outlast the live keys. Status reports the date from observed retirement evidence and confirms expiry after the absence checks in D2.
- **Shipper outage.** The record shows a gap that is not an attack. Mitigation: a gap is labelled as a gap, never as an access, and an operator alert fires on a missing heartbeat. A late upload never blocks service.
- **Presence friction.** Full chart upgrades, break-glass, Terraform runs and escrow decryption need the operator. Mitigation: attested image rollouts are touch-free, and routine checks need no node login.
- **Migration downtime.** Each existing cell stops for one backup and one restore. Mitigation: one cell at a time, owner first, with the old volume kept until the soak ends.

## Migration Plan

1. Run the early checks: templated Secrets, the driver's LUKS format, image provenance admission, the authenticator path, the tenant-lock key channel and PRF coverage.
2. Ship per-cell keys. New cells get them first. Existing cells migrate one at a time, owner first, through the relocation path. Remove the shared passphrase once no volume uses it.
3. Ship the access record, the tenant access log and the access tiers together, because the standard-mode claim needs all three. Move the admin credentials into presence-gated custody in the same batch.
4. Ship the tenant lock.
5. Change the privacy copy for each property as it comes into force.

**Rollback.**
- Before the shared passphrase is removed, a migrated cell can return to its retained old volume.
- After old volumes and keys are destroyed, no rollback restores them. That is the custody promise; restores come from the cell's own backups.
- The record and the access tiers are additive until node SSH stops accepting older keys.
- The tenant lock is per cell, and a tenant can leave it while unlocked.

## Open Questions

- Which FIDO2 authenticator works from the operator's workstation, and whether SOPS accepts a FIDO2 age plugin identity (tasks 4.2 and 4.5).
- Whether the NRI publication plugin passes D3's proof list (task 5.1). The local PV prototype failed it.
- How many lock events a cell has per month (task 5.6).
