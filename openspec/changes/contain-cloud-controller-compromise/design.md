## Context

`cellctl` is the Cloud controller. It reconciles cell rows from the control database into namespaces, StatefulSets, Jobs, Secrets and NetworkPolicies. A chart-rendered ValidatingAdmissionPolicy confines its writes, and `cellctl` cannot change that policy.

What `cellctl` holds today (from `origin/main`):

| Item | Where | What it opens |
|---|---|---|
| Platform master keys | `CELLCTL_BACKUP_MASTER_KEYS`, pod env | Every cell's wrapped cell root key, restic password and object-store key |
| Fleet bearer key | `CELLCTL_CELL_TOKEN_KEY_*`, pod env; the gateway holds the same key | Every cell's request bearer: `HMAC(key, "exomem-cloud-cell-token-v1:" + cell_id)` |
| Parent object-store key | `CELLCTL_B2_KEY_MANAGEMENT_*` | Creates keys with any capability on any bucket in the provider account (D9) |
| Per-cell object-store keys | Unwrapped every pass | Read, write and delete in a cell's prefix |
| Write access to cell workloads | RBAC on StatefulSets and Jobs | The admission policy pins image, volumes, placement, Secret names and NetworkPolicies, but not command, args or environment |
| Export and import URLs | Presigned by `cellctl` | The cell checks only the `https://` prefix |

The cell already verifies gateway-signed Ed25519 proofs (`cloud_origin.py`), for MCP requests, uploads and downloads. Those proofs have audience separation, `cell_id` binding, bounded lifetime and canonical UUIDs. The verifying key reaches the cell as an environment value that `cellctl` renders.

`cellctl`'s RBAC allows only `get` and `list` on pods. It creates workloads only through StatefulSets and Jobs, so pinning those pod templates covers every workload that it can start.

## Goals / Non-Goals

**Goals**
- A compromised `cellctl` cannot read, forge or destroy tenant data:
  - **Read.** It cannot read any tenant's content or backups, and cannot send cell data to a destination that it chose.
  - **Forge.** It cannot impersonate a request to a cell, forge an operation grant, publish an export that the cell did not produce, or restore from a source or onto a volume that nobody confirmed.
  - **Destroy.** It cannot replace or delete an enrolled cell's namespace, claim, volume or credentials, and cannot delete a locked backup.
- Every check holds against an attacker who has read the source code.
- Each check sits in a component that `cellctl` cannot change:
  - the cell image;
  - the chart-rendered admission policy;
  - the protected executor, with its database role and its journal;
  - the cert-manager CA that issues the executor's certificates;
  - the live-fence admission webhook, once it is built;
  - Substrate.
- Each attack signal reaches the operator through a path that does not pass through `cellctl`.

**Non-Goals**
- **Operator-blind cells.** The operator still holds the volume key and the escrow key. `make-cloud-cells-operator-resistant` owns operator access.
- **Availability against `cellctl`.** A compromised controller can still stop or restart any cell, and can delete a cell that has not enrolled. After enrolment only the executor replaces or deletes a cell's storage (D4, task 3.5). Backup retention against deletion is `lock-cloud-backups-against-deletion`.
- **A compromised Substrate or gateway.** Each holds a signing key, and its compromise is stated as a limit.
- **A malicious release that passes the required checks.** It is public and permanent.

## Threat model

The adversary has code execution inside the `cellctl` pod, with its environment, its service account and its database role. It has read the whole repository. It does not hold:
- the gateway's request-signing key;
- Substrate's grant-signing key;
- the operator's offline escrow identity;
- write access to the chart's admission policy;
- the protected executor's HMAC secret for Substrate's restore-permission route;
- the executor's database credential;
- the key of the executor's cert-manager CA.

| Mechanism | Stops | Does not stop |
|---|---|---|
| Mandatory gateway proof (D1) | Impersonating any request to any cell; a bearer leak at the gateway or `cellctl` | A compromised gateway |
| Pinned trust anchors (D2) | Swapping a verifying key, endpoint or escrow recipient to forge proofs or grants, or to redirect data | A chart change, which is admin-tier under `make-cloud-cells-operator-resistant` D6 |
| Closed pod template (D3) | Running any command, hook or probe against a cell's volume or Secret; planting a CA or a DNS override | A cell subcommand that is itself exploitable |
| Signed grants, destination checks and recipients (D4) | Exporting, importing or restoring without a Substrate grant; sending data to an address that `cellctl` chose; reading an owner export or an import upload in transit | A compromised Substrate |
| Protected executor (D4) | Opening a restore writer, a write permission or a storage binding with `cellctl`'s authority; a restore onto a volume other than the confirmed destination | A compromised executor. It can record any volume as a cell's first binding, because `StorageBindings.bind` takes the first binding on trust. It can open fences. It can obtain signatures for confirmed restores with a physical device ID that it chooses. It, or its database credential, can install a reply key and Pod address of its choosing for any enrolled cell, so the gateway would accept a recipient that it chose for protected imports. A faulty kubelet, CSI driver or node, or an etcd restore that diverges from the nodes, can mount another volume than the API names. With its database credential it can also publish an archive of its choosing, encrypted to the owner's recipient, for any requested export, because Substrate binds the digest and link it writes. With its staging key it can delete any export |
| Cell-held backup keys (D5) | Decrypting any backup with what `cellctl` holds | The operator opening the escrow copy with their presence |
| Key custodian and key watcher (D9) | Creating an object-store key with any capability; changing the backup bucket's lock settings unnoticed | A compromised custodian or node, within the cell-data account |
| cellctl seccomp profile (D10), once D3 is enforced | Reaching the node kernel from `cellctl`'s process through the removed calls | A kernel bug in a syscall that the profile allows; a cell Job before D3 enforcement; anything inside `cellctl`'s own authority |
| Independent attack alerts (D7) | A compromise that stays unnoticed | Root on the node suppressing events before they leave it |

## Decisions

### D1. A cell accepts a request only with a valid gateway proof

Today the static per-cell bearer is the cell's gate, and the gateway's Ed25519 proof is an added layer. The change reverses this:
- The cell requires a valid proof on `/mcp`, `/upload` and `/download`. Health probes and cell discovery on the service port remain credential-free.
- The fleet bearer key is retired, so neither `cellctl` nor the gateway holds it.
- The cell's health-only port (`cell-recall-lagging`) stays unauthenticated and content-free, as before.

**Migration.**
1. For one release, Cloud's stateless MCP transport accepts either credential and records which ones verified. Upload and download require their request-bound proofs throughout.
2. Before MCP requires the proof, verify that each target cell runs the report-mode image on stateless Streamable HTTP. For each cell, find a successful HTTP access event and a `proof=valid`, `verdict=pass` credential event with the same `request_id`. Require exactly one record of each kind for that cell and ID. Send a gateway-signed MCP check to an idle cell to produce a pair. Account for all callers in Task 2.3 and check for legitimate bearer-only requests over the complete release. Delay enforcement if a cell or caller lacks evidence.
3. `cellctl` stops rendering `cell-token`, and the chart drops the bearer key Secret.

Before the observation window, establish a retained export of the cells' JSONL logs tagged by cell and pod. Keep `cloud_request_credential`, `http_request` and `log_write_error` events. Verify coverage through log rotation and pod replacement. Any reported loss, ambiguous join or unknown coverage leaves the evidence incomplete.

Why not keep a per-cell random bearer? `cellctl` would still render it. A signed proof needs a private key that only the gateway holds, and a fixed public key that the admission policy pins (D2).

**Which cells receive which signed object.** The gateway signs an `mcp` proof for every cell once its signing key is present. It signs the route capsule, the object that lets a cell publish an upload handoff, only for a cell that serves upload handoffs. A cell therefore verifies an `mcp` proof with no capsule, binds the login from the proof alone, and publishes no handoff. A capsule that is present must still verify and name the proof's login, or the cell refuses the whole origin. A bad capsule is never dropped to serve the request as capsule-less.

**Decided: a separate proof key name, and the upload key stays the upload switch.** A cell would otherwise register its `/upload` and `/download` routes whenever it holds the gateway's key, and the D1 migration needs the key in every cell. So the cell reads two names:
- `EXOMEM_CLOUD_PROOF_PUBLIC_KEY` verifies the proofs. `cellctl` renders it into every cell whenever it holds the gateway key, as the value that it already holds for `CELLCTL_UPLOAD_PUBLIC_KEY`.
- `EXOMEM_CLOUD_UPLOAD_PUBLIC_KEY` is the upload switch. `cellctl` renders it only into the cells that `CELLCTL_UPLOAD_CELL_IDS` lists, and only a cell that holds it registers `/upload` and `/download`.

A cell verifies with the proof key and falls back to the upload key when the proof key is absent, so a `cellctl` that predates the proof key still verifies on its upload cells. When both are set and differ, only the proof key verifies, and the cell never tries both. Rolling the proof key out restarts every cell once, because the render digest changes. The operator runs that rollout. Both names carry the gateway's verifying key, so the D2 policy pins both. The fallback ends with task 7.1: once the bearer retires, every `cellctl` renders the proof key and the cell stops reading the upload key for verification.

### D2. The admission policy pins every trust anchor that a cell reads

A cell trusts four values:
- the gateway's request-verifying key, which the cell reads from both `EXOMEM_CLOUD_PROOF_PUBLIC_KEY` and `EXOMEM_CLOUD_UPLOAD_PUBLIC_KEY`, and the proof key wins when both are set (D1);
- Substrate's grant-verifying key;
- the object-store endpoints and buckets: the staging store for exports and imports, and the backup store for backups and restores;
- the escrow recipient.

Today `cellctl` renders such values into the cell environment, so a compromised `cellctl` could swap a verifying key for its own and then sign proofs or grants itself.

The cell's own cell ID is a fifth anchor. The proof check and the destination check both compare against it. The policy therefore requires `EXOMEM_CLOUD_CELL_ID` to equal the cell ID in the namespace name.

The chart renders these values into the admission policy as literals. They are public values, not secrets. The policy accepts a cell StatefulSet or Job only when each anchor's environment value equals the pinned value, or the pinned next value during a rotation.

Why not a ConfigMap that the cell mounts? `cellctl` creates objects in the cell namespace, so it could create a decoy. A literal in the policy expression is out of `cellctl`'s reach.

### D3. Cell workloads run a closed pod template

Pinning the command alone is not enough. A pod template has other fields that run code, change what the process reads, or redirect its traffic, and Pod Security `restricted` limits none of them:
- `lifecycle.postStart` and `preStop` hooks;
- exec probes;
- `volumeMounts`, `subPath` and `workingDir`;
- `envFrom`, and environment values from any key of a Secret that `cellctl` writes;
- `dnsConfig` and `dnsPolicy`.

The admission policy therefore accepts a cell StatefulSet or Job only when its whole pod template is an allowlisted shape. Every container and init container must meet all of these:
- the command is the fixed process preamble followed by `exomem` and one subcommand from the closed set, or the separately pinned backup verification command;
- there is no `lifecycle`, and probes are `httpGet` on the cell's own fixed ports and paths;
- `volumeMounts` are exactly the known (name, mountPath) pairs for that subcommand, with no `volumeDevices`. Only export upload uses `subPath`. Admission binds its exact spool path to the export's staging claim so the upload cannot access the staged members or the media keys;
- `workingDir` is unset;
- there is no `envFrom`. Every environment name is on the allowlist for its workload. A `valueFrom` names an allowlisted key of `cell-credentials`. Backup, restore, migration and repository verification Jobs may also use allowlisted keys of `cell-object-store-key` (D9). A trust anchor is a literal `value` (D2). Export verification may also read the URL key of the Secret named for its own export ID. Cleanup removes only that export's Secret.

Pod Security `restricted` does not cover every security field, so admission also pins these on every container:
- `readOnlyRootFilesystem: true` and the full container security context;
- `terminationMessagePolicy: File` and `terminationMessagePath: /dev/termination-log`. `cellctl` can read that outcome file. Admission excludes log-tail fallback and any alternate file.

At the pod level:
- the template has no ephemeral containers;
- `dnsPolicy` is `ClusterFirst`, and there is no `dnsConfig`;
- `enableServiceLinks` is false, so the kubelet injects no environment from Services in the cell namespace. The kubelet always injects the Kubernetes API Service environment from the default namespace, which `cellctl` cannot change;
- each volume name is bound to its expected source: the data volume to the cell's own claim, and Secret volumes to `cell-credentials`, or to `cell-object-store-key` for the three backup subcommands.

Admission already denies `hostAliases`.

The `cell-credentials` Secret's data keys must come from an allowlist too. Its values stay free, but no allowlisted environment name or mount reads one as configuration that changes trust.

These lists are protocol vocabulary that the cell image implements, not data, so fixed lists in the policy are sound. The environment rule is an allowlist, not a denylist. A denylist misses names such as `AWS_CA_BUNDLE`, `REQUESTS_CA_BUNDLE` or `SSL_CERT_FILE`, which would let `cellctl` plant a certificate authority.

**Destination trust follows from this.** No allowlisted field can add a CA, change the cell's DNS resolution, or point the object-store host elsewhere. So the D4 host check rests on the image's CA bundle and the cluster DNS, and `cellctl` can change neither.

**Backup retention floor.** The hourly policy is the floor for every repository after cutover. It keeps the daily and weekly points and can keep extra snapshots on cells with only daily backups. Moves and upgrades can take a backup with `none` when the source and capture are already authorised. A `none` backup still writes a restore point and records its own success. Keep deferred pruning visible and eligible for a later authorised attempt independently of the backup timestamp and media collection.

A pruning Job reads the stopped cell's actual primary volume or the clone made for its hold. Verify the claim, its bound volume and its physical storage identity. For a clone, verify the hold's exact snapshot and its parent volume through evidence from the storage driver. Fence writes to the clone from creation, including through other mounts. Keep the source, binding and writer fence independently of `cellctl` through the prune. A class, snapshot name or controller-authored label cannot supply the source evidence. Refuse an unverified source for every backup profile.

Before enabling the floor, compare both policies over representative pre-prune churn and a window long enough to show retained usage. An already-pruned repository omits candidates the other policy might have kept. Compare logical referenced bytes and provider-billable pack, object-version and released-media bytes. Account for repacks, the time hidden versions remain billable under Object Lock, and media still reachable from a retained snapshot. Record the coverage, rate and window. Compare the media collector's headroom against its existing deadline under each policy.

Ship the compatible Job renderer first. Prove the source and writer fence on both backup paths and require it from every pruning Pod before the floor cutover. Drain earlier pruning Jobs and Pods. Refuse `daily` before the first hourly-floor run on a formerly daily repository. Verified-source backups can continue with `none` during this transition. Keep that admission floor across moves and rollback to supported images. The controller cannot lower the floor or switch a repository back to `daily`. The floor alone fixes the retention token and the command. It does not pin environment names or mounts, so containment of injected code under the floor relies on the chart's closed templates (`cellOperations.enforcePodTemplates`, which the chart leaves off by default). While the live record carries `backupRetentionFloor`, `platform_upgrade.py` refuses any render that lacks `CELLCTL_ENFORCE_POD_TEMPLATES=true`, so a forward upgrade and an upgrade-command rollback keep them on. A manual `helm rollback` and the floor turn-on step skip that check. They are text-only controls: the runbook tells the operator to confirm the setting first. Admission also refuses an ephemeral container that targets a container that holds the repository credential, as it refuses a shared process namespace, and an exec lifecycle hook or exec probe on such a container. Until D5 and D9 move stored-key cells onto the custodian's keys, the floor binds only Jobs and Pods: `cellctl` holds a stored-key cell's backup key and password and can prune that repository directly, so only Object Lock limits it there.

Bound the source check to named reads for one attempt and give it a deadline inside the existing API admission deadline. Compare before and after headroom at the Cloud load target of 10,000 tenants with one cell each. Include concurrent backups and the source check on actual Pod admission. [Cloud load target](../archive/2026-11-26-file-imports-on-the-cell/design.md)

The subcommands:
- `serve`
- `cell-init`
- `cell-backup`
- `cell-restore`
- `cell-import`
- `cell-export`
- `cell-export-verify`
- `cell-backup-migrate`, which runs once per existing cell (D5)

The `restic-verify` Job keeps a separate closed command and argument shape for its read-only check. It mounts no cell data volume. Pin its AWS credential entries to `b2-key-id` and `b2-key-secret` in `cell-credentials` for stored-key cells, or `keyId` and `applicationKey` in `cell-object-store-key` for custodian-key cells. Its current restic password comes from `cell-credentials`. Prove both credential variants in task 4.2, and refuse a different verification command or a different Secret mapping.

Before moving verification to a generation-based repository, task 6.1 must verify a record of the generation from cell-owned storage. Task 6.1 also defines how the Job opens that repository with the cell-owned restic password. Keep the password out of controller custody and keep the Job free of cell data mounts. Prove a successful check of a migrated repository. The controller must be unable to substitute the generation evidence or obtain the password.

**Backup and restore move off shell strings.**
- `exomem cell-backup --retention <token> --captured-at <hold start>` runs the vault check, `restic init` if needed, `restic backup`, the snapshot-ID capture, `forget`/`prune`, the media steps and the termination message. Every step that the joined shell string runs today moves inside the subcommand. `--captured-at` only labels a census or storage record that the Job could not read; it never reaches restic.
- The cell owns the backed-up paths, excludes and restic retention flags. `cellctl` picks only a built-in retention token. `none` makes a backup without pruning. The renderer accepts `daily` before cutover. With the floor selected, nightly and hourly pruning both use `hourly`, because restic applies the selection to the whole repository.
- `exomem cell-restore --snapshot <ID>` restores exactly the backed-up paths from restic. `exomem cell-restore --from-clone` replaces them from the read-only clone at `/snapshot`, as the clone restore's shell string does today. Both forms accept `--grant=<token>` and `--operation-id <ID>` from their first release and check only their shape, so a later release can pass them to an image of this release.
- The restic binary stays in the image. The subcommands run it with argument vectors, never through a shell.
- **Older images.** A pre-upgrade backup, rollback restore or Job on a cell waiting for rollout can select an image older than the subcommands. Until the D8 cutover is verified, the Job runs the subcommand when the image has its module and uses the existing shell path otherwise.

The policy also pins the remaining arguments where they carry trust. `cell-backup` takes no destination argument (D4).

`collect-released-media` D3 and D5 add two backup steps: the media manifest before `restic backup`, and the collector pass after `forget`/`prune`. The closed backup template therefore gains one `cell-credentials` key, `media-edge-collector-credential`, mounted as a file in the backup Job only, and one egress rule to the media edge's port.

Why pin the environment names? An unpinned environment could set `PYTHONPATH`, `LD_PRELOAD` or a restic hook variable and run other code inside an allowed subcommand. The command and the environment names are pinned together.

### D4. Data moves only to destinations that a signed grant names

**Signed grants.** Substrate signs a grant when it creates an export, import or restore request. The grant is an Ed25519 JWT with:
- a dedicated audience, `exomem-cell-operation`;
- `tenant_id`, `cell_id` and `operation` (one of `export`, `import` or `restore`);
- `operation_id`;
- for exports and imports, the object key;
- for an import, `ciphertext_bytes` and `ciphertext_sha256`;
- for a restore, the exact source and destination, bound to the restore attempt;
- `iat`, `exp` and `jti`.

`cellctl` relays the grant from the request row to the Job, as an argument. For exports and imports the relay is in place. Substrate writes the grant to the nullable column `operation_grant` of `exomem_cloud_exports` at creation and of `exomem_cloud_imports` when the upload completes. `cellctl`'s role can read the column and cannot write it. When the column is non-NULL, `cellctl` passes `--grant=<token>` to the export Job (including its `--verify` form) and to the `import` phase of the import Job. The token is one argument that the Job's `exec "$@"` receives as a positional, never part of the `sh -c` string. `cellctl` checks only that the token is printable ASCII within the cell's length limit, and it never logs the token. Restore permissions do not use this relay. The executor obtains each one from Substrate for one admitted worker (Restore execution).

**The cell checks before it moves data.**
1. It verifies the grant against the pinned grant key (D2).
2. It checks that the grant's `cell_id` equals its own.
3. It checks that the operation and ID match the subcommand's.
4. For export and import, it parses each presigned URL. The host must equal the pinned endpoint. The path must be the pinned bucket, then the exact object key for the operation and cell that the grant names.
5. For restore, it verifies the executor's consumed permission before any write (`cloud_restore_permission.py`). It opens each data directory once and requires the root of a mount in the required mode (`cloud_mount.open_mount_root`). For `--snapshot`, it checks the snapshot ID. It also checks that the signed repository is the path that its pinned endpoint, bucket and cell ID give for the signed generation. For `--from-clone`, it checks that the clone is read-only and on another device than the destination. The cell does not check the destination's namespace, claim or volume UIDs or its CSI handle. Substrate binds those before it signs (Restore execution). The restore check uses no presigned URL. Its repository follows the backup-store rule below.

A mismatch refuses the operation and logs a cataloged, content-free event (D7).

**Recipients travel on a channel that excludes `cellctl`.** Two data paths otherwise leak plaintext to a passive `cellctl`, even with a valid grant:
- **Owner exports.** Today an export is a plaintext ZIP in a bucket that `cellctl` can read.
- **Imports.** Today the cell's import recipient reaches the browser through `cellctl`, which writes the `recipient` column. So `cellctl` can substitute its own key and decrypt the upload.

The fix in both cases:
- **Exports.** The tenant's client generates an `age` key pair when it requests the export. Substrate takes the public recipient from the authenticated request and stores it in a column that only Substrate's role writes. It puts the recipient into the signed export grant. The cell encrypts the archive to that recipient before upload. The browser or CLI verifies the digest and decrypts with its locally held key. A client without the matching key can hand the encrypted file to the requesting client.
- **Lost export keys.** Home tells the owner to keep the requesting browser available until they save a verified ZIP. If the key is lost before decryption, the owner confirms a fresh export and the client generates a new key. The existing rate limit applies. Substrate atomically supersedes the exact confirmed request and accepts its replacement, including when the old request is still packing. The unique constraint covers only active requests. The executor retires the old attempt and releases its workers and local staging before starting the replacement. Late receipts cannot publish; existing signed links expire on their original deadline. The new archive reflects the cell's data when the job runs. Home explains those effects before confirmation. The platform holds no recovery key.
- **Export integrity.** `age` allows anyone with the recipient to encrypt an archive. Reuse the platform executor's protected journal and workload identity for one export attempt. Substrate binds the owner, cell, export ID and recipient when it accepts the request. The executor starts with the cell's independently enrolled source identity. It checks the admitted pause worker's actual source and staging mounts against the protected binding, and records the completed capture. It honours the existing volume custody rules. A running cell can resume after the capture is durable and the pause worker has unmounted.
- **Imports.** The serving cell publishes its import recipient on a route that the gateway calls with a signed proof (D1). `cellctl` cannot reach that port, so the path excludes it. Substrate puts the recipient into the signed import grant, and the cell checks that the grant's recipient is its own before it decrypts.

The executor protects the staging binding through the pack, upload and verification. It admits the fixed phase Pods and checks their actual UIDs, bound service accounts and physical mounts. Those identities, token projections and mounts stay outside `cellctl`'s authority. The pause Pod's `/data` chain must equal the cell's current binding. Its `/staging` chain must be a separate volume in the cell's namespace, and the executor records it as the attempt's staging identity. The pack's `/data` mount must equal that recorded identity. The upload worker is identified by its Pod alone and writes only through its spool mount; the full-length digest readback below binds every byte it sends. `cellctl` can submit an export for processing and read its observed status. A replacement source or staging volume, or a replaced phase Pod, ends the attempt: each export has one attempt, and a new one needs a new owner request.

The pack worker verifies the signed recipient and writes ciphertext to the existing bounded multipart spool. Wrap the `age` file key only to the owner's recipient. The executor owns multipart completion and records the provider's immutable version. If completion returns an unknown outcome, require independent reconciliation to the same attempt and exact version. Every verification read and owner link names that version. Keep the pack worker alive after multipart completion until its receipt commits or its attempt ends. Release the export slot after its workers and local staging are gone. Retry remote cleanup independently of the slot.

The pack supervisor feeds the existing canonical ZIP stream into the pinned `age` helper. It drains ciphertext concurrently into the bounded spool. The helper closes its ciphertext output after sealing and holds the transient key in that process. The supervisor reports the seal after the canonical writer succeeds, the helper closes the stream and the spool records its size, digest and parts. The executor authenticates the report from the still-running pack Pod. It completes the multipart upload only when the provider's own part listing shows exactly the sealed part count and byte total, and it takes the version's length from the provider. The uploader's report cannot supply the seal or the completion. Worker failure or timeout cancels both streams and ends the attempt without a ready link. The spool wait observes cancellation even if a failed uploader leaves no error marker.

New encrypted objects use `exports/<cell_id>/<export_id>.age` in the existing staging bucket. Keep imports under `cells/`. Give the executor mutation rights to `exports/` and limit `cellctl`'s legacy staging access to `cells/`. A separate read-only capability can serve controller observations of encrypted exports. Retire the rest of `cellctl`'s legacy staging access before enrolment and qualify these provider scopes. The executor also owns incomplete-upload cleanup, supersession, expiry and account-deletion cleanup for protected exports. Check the tenant's export prefix before deleting. [Backblaze provider capabilities](https://www.backblaze.com/docs/cloud-storage-s3-compatible-app-keys)

**Once `cellctl`'s legacy staging access is retired, the readback defends against no `cellctl` attack.** Other controls then stop a forged export:
- the pack worker's authenticated size and digest;
- the executor's check of the exact stored version;
- the executor's sole write rights on `exports/`;
- Substrate's binding of the version, digest and length, which the client checks.

Before publication, the readback is the only check of the uploaded bytes. The uploader has public egress, and completion checks only the part count and byte total. The pack worker's full-length digest readback of the exact stored version against the sealed digest is the integrity control for those bytes; the client's digest check is the check after download. Until `cellctl`'s legacy staging access is retired, the readback stays the only check against a substituted part, and nothing restores a removed published version. Never sample or shorten that readback. Bound its memory and time, never the bytes it reads.

The readback is the publication check that `hosted-vault-portability` requires: an export is "published only after all manifest entries have been verified against the completed archive". It is also a reliability control. It catches a fault in the `age` helper or a library before publication: a ciphertext that is not a complete `age` stream, or a plaintext that fails the canonical verifier.

Before publication, check the exact version's ciphertext length and full SHA-256 against the pack worker's authenticated receipt. The canonical reader verifies the ZIP structure, manifest, every entry and the manifest's export ID using authenticated plaintext ranges from that same ciphertext. Use the pinned `age` reader for those ranges. The pack worker obtains encrypted ranges through the protected attempt, with no general object-store credentials or public egress. Keep the existing staging bound and use a bounded cache for range reads. Reuse ordered read coverage for digest and canonical checks, and qualify extra reads against the transfer deadline. The pack process keeps the transient key out of files, credentials and receipts. If the process ends before verification, the attempt ends, and only a new owner request packs and verifies again.

The executor relays those reads over its private endpoint, so the pack Pod needs no object-store credential. It authenticates each range request with a Kubernetes TokenReview of the pack Pod's projected token, cached by the token's SHA-256 for at most 30 seconds and 64 entries. It admits the request only from the pack Pod UID that sealed the attempt, for one bounded range of the recorded version, while the attempt is open and before its authority window ends. The relay stores no readback session, so an executor restart or another replica answers the next range. The relay authenticates provider requests in HTTP headers. It checks the version, range, total length and attempt deadline before returning ciphertext. A pack Pod cannot contact the object store. The existing canonical verifier receives only decrypted ranges and checks the planned total and per-file bounds plus the expected cell, vault and export identities. It must finish within the existing transfer deadline. Qualify cache size and read amplification against that deadline using a representative archive.

The executor publishes the result through its own database role, with no gateway hop. Substrate's guard on the attempt row accepts the publication only when the seal and version exist, the export is still requested, the source binding is current and the authority window is open. At publication the executor presigns one download link that pins the exact version, and Substrate answers link requests from that row. Substrate does no archive read and holds no storage key on that route. A superseded or expired attempt cannot make an archive ready or renew a link. Home and the CLI stream to a temporary output and commit the ZIP only after decryption finishes and its ciphertext digest matches. An unavailable receipt leaves the download unavailable. An export never starts a stopped cell. After the capture unmounts, a separate authorised start can proceed while verification continues.

At the fleet target of 10,000 tenants, export status and link requests read one indexed owner and export record. A background worker verifies within the existing deadline for the planned archive size. Use the existing planned per-file limit for canonical verification. Qualify ranging, storage use and that deadline on representative large archives. Test the supported large-file path in Home and the CLI, including Home's signed GET from the private staging bucket.

Before enrolment, distribute Home and CLI support for the authenticated ciphertext format and prove the pinned workers and admission floor on both storage modes. Drain any legacy plaintext capture or upload, retire its unspent authority and exclude its workers before enabling encrypted exports. An enrolled cell accepts only encrypted export attempts. Its admission rules refuse plaintext phases or a legacy grant even if the request omits the ciphertext format. Substrate serves an encrypted link only to a caller that explicitly requests the protected response format. The legacy link response cannot cause an installed client to save ciphertext as a ZIP.

An encrypted create request names `format: "age-v1"`, its `export_id` and the client's X25519 `recipient`. The CLI stores its identity in machine-local state outside the download folder before creating the request. An exact retry uses the same ID and recipient. A caller requests a protected link with `format: "age-v1"`. The successful reply includes `format`, `export_id`, `version_id`, `ciphertext_bytes`, `ciphertext_sha256` and the signed `url`. The client checks that the URL names the same `version_id` and verifies the ciphertext against the reply.

Owner status reports `new_export_format: "age-v1"` when the cell accepts encrypted requests. It reports `format: "age-v1"` when the status describes an encrypted export. Clients use the first field for new requests and the second for downloads.

**Protected import recipients.** The trusted Cloud edge admits only the exact `GET /import-recipient` to the gateway. This route does not depend on upload enrolment. Qualify both hops through the Cloud edge before enrolment. The owner API uses the caller's Cloud OAuth bearer or a short-lived first-party Home access token. Reuse the gateway's OAuth admission and cell selection. The gateway signs a proof with the `import-recipient` purpose, the exact import ID hash, and the current registration, Pod and storage binding. Its random JWT ID is the lookup challenge. Both hops refuse redirects and bound the request time and response size. Never send the caller's bearer to the cell.

The serving process creates one Ed25519 reply key per Pod. Publish it atomically to a small memory-backed volume that only the serving container mounts. An ordinary process restart reopens the key. A new Pod has a new volume and key. Keep the key outside the vault, logs, receipts and backups. If the key is lost in a live Pod, replace the Pod before registering another key.

The serving process registers the public key over the executor's pinned TLS endpoint with its projected Pod-bound token and proof of possession. The executor checks the proof of possession, has Kubernetes authenticate the token with TokenReview, and reads the Pod and its storage with its own identity. It checks the serving service account by name and the Pod by the UID that TokenReview returned. The platform's serving template fixes the account's name, and `cellctl` holds no ServiceAccount verbs and cannot mint a token for it, so the account's own UID adds no evidence. It ties installation and renewal to one protected generation for the current Pod and storage binding. An exact same-key retry returns that generation. A different key for the same Pod or an older generation cannot install or renew. A storage replacement requires a freshly verified Pod and generation. Withdraw the old registration before the replacement can answer. Cap the registration at the expiry claim in the exact JWT that passed TokenReview. Read the rotated token again and stagger renewal before expiry. The executor bounds concurrent registration and renewal before making TokenReview and mount calls. A busy attempt backs off. Run registration outside ordinary readiness. An unavailable registration leaves only the protected recipient route waiting.

D3 admits the registration credential only for the serving container of a protected cell StatefulSet. The platform owns a dedicated serving service account with no Kubernetes API permissions. Keep token automount disabled. Pin a read-only 600-second projection for the executor audience at the fixed serving credential path. Mount the directory so the kubelet can update the token. Deny the projection to other containers, init containers and Jobs. Keep bound-token minting and alternate issuance outside controller authority. Pin the private executor URL, CA trust and network access. The protected admission tests prove the one supported projection and refusal of other uses.

The serving process checks the verified gateway proof's Pod, storage binding and registration against its own registration. It signs a short-lived Ed25519 JWT for the import recipient response audience. The reply binds the cell, Pod, storage binding, registration, import ID and recipient, and echoes the verified proof's JWT ID. The gateway verifies the time-bounded signature and compares the identifiers and challenge to its lookup. It validates the signed recipient's X25519 format. The Pod IP only selects the network destination. Refuse a missing or expired registration, unsigned reply, or reply for another challenge. Substrate requires the same current and unexpired registration when it accepts the recipient. The accepted receipt stays valid for that exact open request on the same verified storage, including across key renewal or a Pod restart. During registration or rotation, an owner waiting for a recipient receives no unverified key. [Kubernetes bound service-account tokens](https://v1-35.docs.kubernetes.io/docs/reference/access-authn-authz/authentication/#service-account-tokens)

The cell reads the existing private key for that ID without changing the volume. It returns the ID and its public recipient through the protected route. The owner API reports the import as waiting while the prepare Job drains, the cell resumes or the key is unavailable. It never gives an older client an error for that ordinary wait. Controller observations can signal that key preparation finished. They supply no recipient to the owner or the signer.

Substrate binds the recipient to the exact current import and the executor's verified storage binding. The protected binding advances when the platform replaces that volume. It does not follow desired-state generation, which also changes on ordinary resizes and image updates. The gateway obtains the response from a serving Pod whose actual mount the executor has verified for the expected binding. Recheck that binding and the request under a lock before recording or serving the recipient. The app role owns the verified recipient. Cancellation or replacement closes the old request to new upload authority. An ordinary resize or restart on the same protected volume keeps the import when its key survives. A lost key or changed binding needs a fresh import.

The protected worker verifies a grant that binds the recipient, import ID, object key and ciphertext digest and length. It checks the recipient against the identity it will use to decrypt before opening the object. Preserve idempotent retry of a completed import without repeating its write. A missing or mismatched key leaves the protected import without write permission.

Keep the existing import flow for cells that have yet to enrol. Fence creation of legacy requests and every controller write to the legacy recipient field for that cell. Verify that legacy writers and outstanding upload authority are retired independently of controller observations. While the fence holds, clear old recipients from retired history in bounded batches. Preserve the rest of each record. An indexed check must find no legacy recipient before the platform opens the protected flow. Keep the fence active between those steps and if enrolment stops. This protects the owner's first encryption even if an old Substrate replica still reads the legacy column.

The database accepts a verified recipient only with the current executor-owned registration and the active lookup reservation. Record that provenance on the request. Before enabling the protected flow, qualify and enforce the release floor for the API, gateway, controller and worker. Exclude every build that can accept an unsigned reply or read a verified recipient without its provenance. Hold protected imports unavailable on an incompatible rollback. Seed a legacy recipient before cutover and prove the old API cannot return it. Also prove that a build which expects an unsigned protected reply cannot publish its recipient and cannot serve as a protected reader.

At the fleet target of 10,000 tenants, normal status uses one indexed request and storage binding with a database budget of 50 ms p95. Apply per-owner admission and reserve one bounded lookup per import before minting a Home access token. Keep the gateway call outside the database transaction and cap the owner API's entire lookup at four seconds. The gateway's three-second budget includes authentication, rate limiting, the indexed registration read and the Pod request. Limit the signed Pod response to 1,024 bytes and the gateway's receipt to the owner API to 512 bytes. Qualify both full responses against those limits. Neither lookup calls Kubernetes. Other polls can return pending while the lookup runs. Qualify same-Pod restart, registration outage, staggered renewal and the shared database under that load. A retry can record the same recipient. A different recipient for the same attempt requires a new request.

**Backups need no grant.** The cell derives its repository from its own cell ID, its repository generation and the pinned endpoint and bucket: `cells/<cell_id>/repo-<generation>`. It keeps the generation on its volume and raises it only on a migration. A re-key and leaving the lock each create a new cell with a new cell ID (`make-cloud-cells-operator-resistant` D3), so its repository starts under the new ID. `cell-backup` takes no destination. Until task 6.1 adds the generation, the cell checks the repository that `cellctl` passes against `cells/<cell_id>` in the backup store, in report mode (task 4.1). Task 5.1's query sets aside only the expected legacy-destination mismatch for known stored-key cells, by cell ID, until D5 moves them. It keeps every other mismatch visible. Only the pinned store satisfies the check. The pinned store must meet the recovery and Object Lock requirements in `lock-cloud-backups-against-deletion`. From task 6.1 the cell derives the repository when its volume holds a generation; a cell without one keeps `RESTIC_REPOSITORY` under the report-mode check, and `RESTIC_REPOSITORY` leaves both Jobs once task 6.2 has moved every cell.

**Manual restores.** Substrate shows the exact source and target to an authenticated operator. It issues the grant only after confirmation of those values. The first release serves operators. A later Home workflow can let a verified owner confirm a restore for their own cell. Volume-loss recovery still needs the operator's presence in standard mode or the tenant's recovery key in tenant-locked mode.

The operator tool verifies the full snapshot ID in the selected repository under existing backup custody. Its read-only preview collector accepts that selection and reads the destination through the operator's existing Kubernetes identity. The collector reports binding metadata. The executor checks the worker's Pod-to-disk chain from the Kubernetes API against the storage binding. For a scratch drill or a replacement volume, resolve the new bound destination before confirmation. Use a binding Pod with no restore writes when a claim waits for its first consumer.

Substrate allows one pending confirmation per cell. A new preview supersedes an unconfirmed one. The same operator confirms the immutable preview by ID while it is current. The original preview deadline also ends eligibility to start execution without a fresh confirmation. A repeat can return the recorded outcome but cannot extend the deadline. The executor serialises explicit cancellation and consumption against the same attempt. An expired or cancelled request leaves a terminal receipt and cannot open a new write. Grant signing also requires independent execution proof for the actual storage.

The lifecycle sweep removes expired, unconfirmed previews in bounded batches through an expiry index. Retain confirmation and execution receipts over the operation audit window and every valid replay window. Cleanup may remove a terminal receipt only when no live worker can still refer to it. Account deletion follows the existing cell deletion contract.

The operator route uses the existing admin rate limit. At Substrate's load target of 10,000 tenants, each preview or confirmation touches one active cell and one request. The route makes no call to the cluster or backup store. Budget the added database work at 50 ms p95 on that dataset and bound checkout, lock and statement waits. An expired preview requires a new read of the source and target.

**Automatic restores.** The failed-upgrade, lost-node and planned-move paths still initiate their own restores. Before signing for an automatic restore, Substrate needs independent evidence of an eligible recovery attempt. A failed upgrade must bind the pre-upgrade restore point and the failed rollout. Controller arguments, annotations and observations cannot establish eligibility. Task 3.5 defines and proves the equivalent evidence for every supported move before task 5.1 enforces restore grants.

For an upgrade, the executor takes the target from Substrate's release intent. It records the previous eligible serving digest from a Pod it observed serving and associates it with the attested release and Substrate release history. Before the target starts, it records the stopped source volume and that attempt's restore point. During the attempt the admission policy protects the target Pod, the StatefulSet and its runtime inputs against controller changes. The executor times the admitted target's readiness against the existing deadline. It applies the release's forward-only barrier before authorizing a rollback. Recovery uses the attempt's clone, a clone of the same snapshot, or the same attempt's restic point in the existing order.

A planned move starts from an operator or node-removal request in the executor's protected intent store. It binds the source and the destination storage class. The executor records the verified backup of the stopped source before claim replacement and retains that point if the node subsequently fails. Node-loss recovery requires the out-of-service procedure's independent stop or destruction evidence for the old node, or a protected operator declaration with equivalent evidence. API absence and `NotReady` supply no stop proof. Among independently recorded source points, select the newest eligible snapshot. A failed prune can leave a valid new snapshot, which the executor verifies in the same repository without advancing backup freshness.

Before enabling restore enforcement for a cell, record a verified recovery point through this path. A controller-recorded legacy point needs independent repository verification and an operator's exact confirmation before it can restore a cell. An already stopped cell can enter through the operator path after a volume-loss or node-loss declaration. The operator must meet the existing custody requirements for the repository.

**Restore execution.** A platform-owned executor reuses the cell's restore command and admitted volume templates. Only its identity can create an authorised restore writer. `cellctl` proposes operations and reads results. Until the attempt closes, admission protects the actual Pods, claims, volumes, snapshot lineage, and credentials from other writers and replacement.

The destination binding has three checks, each by a different component:
- **Substrate** signs only when the fence's storage binding is current, and its namespace, claim and volume UIDs and CSI handle equal the destination that the operator confirmed.
- **The executor** verifies that the one admitted worker Pod mounts that binding, from the Pod-to-disk chain in the Kubernetes API (Mounted storage evidence).
- **The worker** checks only that each directory it opens is the root of a mount in the required mode (`cloud_mount.open_mount_root`).

For a clone, follow the clone's LogicalVolume origin chain to its physical snapshot and source volume. For restic, bind the full snapshot ID and pinned endpoint, bucket, path and generation. Legacy repositories also need an independently assigned store for the exact cell. A missing assignment keeps those restores in report mode. For the destination, bind the namespace, claim and volume UIDs and CSI identity. On TopoLVM include the physical UUID. A rebuilt clone needs a new binding and execution permission.

**What the current slice ships.** Enabling `protectedExecutor` today deploys the executor with the restore permission and import registration routes, and no node component. With `cellOperations.allowProtectedExports` and the executor's staging Secret it also serves the six owner export steps and runs the export sweeper. The executor needs `get` on namespaces, Pods, PersistentVolumeClaims, PersistentVolumes and TopoLVM LogicalVolumes, and `create` on TokenReviews. No production code yet opens a fence, creates a restore worker or creates a storage binding. Substrate's permission route signs only restic sources in a generation repository. The export steps run only for a cell that has a storage binding, and the protected export Jobs render only in a namespace that enrolment labelled. No production code enrols a cell, so every registration answers pending until enrolment writes the cell's storage binding. Enabling the executor therefore adds no containment yet. Gateway reply verification, Substrate's recipient acceptance and the Cloud edge route are built but not qualified end to end. Not built: enrolment and Home acceptance of exactly the published version; the CLI check exists but has not run against an executor-published row. Running live also needs D3 enforcement (task 4.2), retirement of `cellctl`'s legacy staging access, end-to-end qualification and a successful registration and capture on CSI storage.

**Mounted storage evidence.** The executor reads the Pod-to-disk chain from the Kubernetes API with its own identity (`cloud_restore_evidence.MountEvidenceReader`):
1. It reads the worker Pod by name and requires the UID that TokenReview bound and the journal admitted.
2. It requires the Pod to run, with its restore container started.
3. It requires the container to mount one whole volume at `/data`, with no `subPath`, in the required mode.
4. It follows that mount to its claim, the claim to its bound volume, and the volume to its CSI handle. The claim and the volume must name each other by UID, and the namespace must carry the cell's label.
5. For TopoLVM, it reads the LogicalVolume, its physical UUID and its origin chain. A Hetzner volume's CSI handle is its provider volume ID.
6. It compares the result with the storage binding in its journal.

On a match, the executor returns a provider-qualified physical device ID: `topolvm:<LV UUID>` or `hetzner:<volume id>`. It refuses a volume of any other CSI driver. The executor's ClusterRole grants `create` on TokenReviews and `get` on namespaces, Pods, PersistentVolumeClaims, PersistentVolumes and TopoLVM LogicalVolumes. It grants no write. All reads of one exchange run under one deadline, and these reads stay outside admission. A read that misses the deadline leaves the request unavailable, not refused.

**Why `cellctl` cannot alter the chain.** Each link is outside its write access:
- **The Pod.** `cellctl`'s RBAC allows only `get` and `list` on Pods, and no `pods/exec`. Kubernetes keeps a Pod's `spec.volumes` immutable, and the journal pins the Pod's UID.
- **The claim.** Admission rule 8 lets `cellctl` create a claim only with no `volumeName` and no data source, except a backup clone of the same hold's snapshot. An update keeps `volumeName` unchanged. A claim deleted and created again under the same name has a new UID, which the binding refuses.
- **The volume.** Admission rule 11 lets `cellctl` change only a cell volume's reclaim policy, and only to `Retain`.
- **The snapshot.** Admission rule 12 lets `cellctl` write only a backup snapshot of its own `cell-data` claim, never bound to existing snapshot content.
- **The storage objects.** `cellctl` holds no write on VolumeSnapshotContents, VolumeAttachments, StorageClasses or `logicalvolumes/status`. Its optional LogicalVolume `patch` changes only reservation requests (`exomem-cellctl-reservations`), never a source, node or lineage field.
- **A claim in use.** The `kubernetes.io/pvc-protection` finalizer keeps a deleted claim bound until its last Pod is gone.

The live K3s scenario `test_protected_executor_refuses_a_worker_that_the_api_chain_does_not_confirm` stages four workers, each differing from the journal in one link. The links are the ServiceAccount, the Pod UID, the claim, and a recreated claim. The executor refuses each one before it asks Substrate and before the worker writes. The scenario uses SubjectAccessReview to check that neither `cellctl`'s nor the executor's service account can write the chain. It also checks the finalizer on a claim in use. That cluster has no CSI node plugin, so it cannot prove a granted restore. For the same reason, both claim cases end at one API fact, a volume that is no provider volume; `tests/test_cloud_restore_evidence.py` proves each link of the chain separately. The SubjectAccessReview check covers the render without relocation or reservations. With either, `cellctl` gains `patch` on volumes or LogicalVolumes, and admission rule 11 and the reservation policy hold the chain instead. Task 3.5 proves the granted path on a cluster with a CSI storage driver, as part of worker creation.

**What stays out of scope.** The threat model trusts the kubelet, the CSI driver, the node and etcd. A faulty kubelet, CSI driver or node can mount another volume than the API objects name. An etcd restore that diverges from the nodes can do the same. The executor cannot detect either case from the API. The etcd recovery procedure below keeps the API state and the nodes in step.

**What the worker checks itself.** Before its first write, the worker opens `/data` once, without following a symbolic link. It requires the kernel to report that directory as the root of a mount in the required mode (`cloud_mount.open_mount_root`). For a clone restore, it opens the clone read-only and requires a device other than the destination's. Every later step acts on those descriptors. So the whole restore acts on the mount instance and mode that the worker checked, never on the container's own file system. This check does not identify the volume; the API chain does.

**The executor's namespace.** The executor runs in its own namespace at the `restricted` Pod Security level, with a read-only root file system, uid 10001 and Secrets by reference. Admission rule 1 confines `cellctl` to cell namespaces and its own, so `cellctl` cannot write the executor's namespace. The chart refuses a configuration where the executor's namespace matches the cell namespace pattern or equals `cellctl`'s namespace. The executor is not on the deploy identity's workload list, which grants `patch` on its entries. The executor holds the restore-signing secret and the control database credential, so it stays in the trust set beside the key custodian, which is also off that list. The release publisher instead verifies the image's attestation (`gh attestation verify` in `infra/scripts/release_recovery.py`), so the check runs at release, not at admission.

The signed permission carries the physical device ID. When Substrate answers, the executor checks that the permission names the fence's writer generation and storage binding. The worker generates a fresh nonce in process memory, and the permission names that nonce. A retry in that process can recover its receipt. A replacement process needs a new worker permission.

The executor reads the serving Pod's Pod-to-disk chain when it installs an import registration, and compares the volume with the cell's binding. A renewal does not read the chain again. It needs a token that TokenReview authenticates, the Pod UID and key that the cell row holds, and one read of the Pod that shows it exists with that UID and is not being deleted. Two facts make that safe. The kubelet does not remount a running Pod's volume, and node trust is outside this design. A binding change while the same Pod UID stays on the cell row is refused by Substrate's enrolment guard, so a new binding needs a new Pod and an install. The serving Pod's fixed name, held with a new UID, shows that the old Pod is gone. The install records the Pod's UID and address and withdraws the old registration in one compare-and-set on what the executor read first, so a late write from the old Pod matches nothing. A replacement serving process registers through that exchange before signing replies, even if it reopens the same Pod key. Before it completes registration, the route reports that the recipient is pending. An accepted import recipient still follows the separate same-storage restart rules.

To clear a fence, verify from the Kubernetes API that the old writer Pod has ended and that its volume's CSI publications have gone. Use independent stop or provider fencing evidence for a lost node. A missing or ambiguous observation keeps the fence or the protected import waiting. When the wait outlasts the attempt's Job deadline, the executor raises a platform alert through the existing receiver. The operator owns that alert and clears the fence only through the recorded close (live fence, below).

The executor serialises one writer per cell using a protected control database attempt record outside the restored etcd state. Bind and consume each write permission for one Pod UID before moving any data. Preserve admission denial of other writers and storage replacement from before drain until the executor proves that the worker and its writable mount have ended. A service restart reloads the attempt and keeps the denial. After etcd recovery, reconcile live mounts and the durable attempt record before starting a writer. If either record is unknown, the platform maintains the fence until it verifies the writer and attachment state. An expired permission prevents a new start and leaves the fence in force until unmount is proved.

The executor creates the fixed worker with its mount bound but with no write permission. The command starts by authenticating to the executor over pinned TLS. It presents a short-lived projected service account token whose audience names the executor and whose bound object is the worker Pod. The executor uses TokenReview, checks the returned Pod UID and service account against the attempt, and reads the Pod-to-disk chain (Mounted storage evidence). The worker's service account has no Kubernetes API permissions. Substrate signs after these checks. The executor asks Substrate over a route that requires an HMAC-SHA256 of the exact body under an executor secret that `cellctl` never holds, as the access-record receipts route already does. Substrate reads the admitted attempt through a narrow database function and signs only for an active, confirmed, unexpired and unconsumed manual restore that names the same writer, fence generation, Pod, account and storage binding. That binding must be current, and its namespace, claim and volume UIDs and CSI handle must equal the confirmed destination. Substrate takes the source and those destination identities from the confirmed request. It takes the physical device ID from the executor's request.

The executor durably consumes the grant for that Pod before returning it. A retry of the same exchange can return the same receipt but cannot authorise another Pod. The pinned command verifies the receipt and checks its mount root before any destination write. [Kubernetes bound service-account tokens](https://kubernetes.io/docs/concepts/security/service-accounts/#authenticating-service-account-credentials-in-your-own-code)

The journal bounds which writer, attempt and storage binding a request can name. Nothing but the secret protects the rest of the request. A holder of a leaked secret sets the physical device ID freely. It can also probe journal state, because Substrate answers a request that the journal does not hold differently from one that it signs. The route is on Substrate's public origin. There is one secret, with no current-plus-next pair.

**Rotating the HMAC secret.** No production path uses the route yet.
1. Write the new secret to Substrate's and the executor's configuration together.
2. Until both sides hold the same value, expect restore permission requests to fail as unavailable.
3. Let each worker retry within its exchange budget.
4. Confirm one permission request succeeds after both sides restart.

Retain the static D3 checks and use a validating admission webhook for the live fence. Its protected scope covers the affected cell's Pod and parent workload writes, mount and claim changes, and storage replacement and deletion. It reads the current fenced state by indexed cell identity from the executor's protected journal. It makes no storage-provider call on admission. The namespace and ownership rules keep `cellctl` from leaving this scope. The webhook is not built yet.

**Live fence failure.** When the journal or the executor is unavailable, the webhook fails closed only for writes by `cellctl`'s and the executor's own service accounts. Other identities keep the static D3 checks.
- **What it prevents.** `cellctl` replacing a fenced cell's storage or starting a second writer while nobody can read the fence.
- **What a wrong firing costs.** Enrolled cells that stop stay stopped, and `cellctl`'s and the executor's writes to them are refused, until the journal and the executor return. The tenants of those cells pay in downtime. The webhook slice adds an executor availability alert to the existing receiver, so the operator learns of the outage.
- **A fence that never clears.** The operator clears it through the executor's recorded close, after the executor verifies that the writer and its writable mount are gone. The webhook slice defines that procedure (task 3.5).

At the fleet load target, test healthy and unavailable fence reads and keep the request within the existing API admission timeout.

Enrol a cell under the protected policy while its old storage lifecycle work is drained. After enrolment, only the platform executor can replace or delete its namespace, claim, volume, snapshot lineage or bound credentials, whether a restore is active or idle. `cellctl` reads those objects and submits lifecycle requests. API-managed status and ordinary controller annotations remain available where they cannot change the binding. Enrolment proves that no old controller request can still commit a lifecycle change before restore grants are enabled. Today `cellctl` deletes a cell's namespace (`automate-cell-storage-deletion`, "Keys first"). Task 3.5 moves enrolled-cell deletion to the executor. That changes the `automate-cell-storage-deletion` contract: for an enrolled cell, the executor removes the namespace after `cellctl` retires the content keys.

Commit the new fence generation before draining. Every qualified serving and maintenance image checks the current generation before its first write or serving process starts, including writes from init. This catches a Pod admitted before the fence was committed. A previous writer must be gone and the restore worker must hold the single-Pod mount before the executor grants restore permission. Enable this fence only after the floor excludes workloads that can write without the startup check. The staged data is available to serving code after the executor verifies the result, retires the grant and proves the writer and its writable mount are gone.

Recover etcd with the worker agents and ordinary reconciliation held outside the restored API state. Fence any prior restore writer at its node or establish that the node cannot write. Reinstall and verify the current admission rules and reconcile their protected attempt records before reconnecting workers. Do this even if the snapshot contained healthy policy and Pod objects. This replaces the existing post-start pause for this recovery path. Prove the boot order in the disposable recovery drill before enabling restore enforcement.

Use `ReadWriteOncePod` on the bound destination to exclude racing mounts during the authorised restore. Require the exact CSI stack to prove that it enforces this access mode, including any claim migration and supported rollback. Keep the existing report path for classes whose support is unproved. An ordinary ReadWriteOnce claim permits same-node writers. Preserve the existing source mount mode and bind a clone read-only. Verify claim replacement and delayed Pod admission races in addition to the worker's own permission check. [Kubernetes single-Pod volume access](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#access-modes)

Keep report mode for cells that use the optional catalogue prewarm Job while it co-mounts the live claim. A writable single-Pod claim cannot support that Job beside a serving Pod. Qualifying that configuration needs prewarm within the serving Pod, or a restore-only storage fence with equivalent proof. Preserve the current prewarm behaviour until that work lands.

The same trusted writer stages the prior roots before an in-place restore. Check space for the prior roots and the restored data before the stop. Retain the old volume for a replacement restore when it still exists. Keep the prior copy until owner acceptance and the next successful scheduled backup. A scratch drill writes only to its own independently bound target. An aborted or uncertain attempt keeps the prior data and the fence. A retry needs a new Pod-bound permission under the same verified attempt. Keep the configured relocation limit and owner-first ordering. The executor reads bounded ready work and current attempt records via indexes, with no scan of restore history on admission. Prove the manual path and all existing automatic paths before enabling enforcement. Until then, preserve report mode and the approved compatibility path.

If the restore fails before serving resumes, the executor requests a separate Substrate-signed undo for the attempt's exact prior copy. The executor verifies that the earlier writer has ended and that no serving Pod has started. The undo permission can begin after the original restore deadline. It has its own Job deadline and can move only the recorded prior roots back into place or rebind the retained volume. Verify the journal and prior identity before writing. Prove that the undo writer has ended before resuming. After any serving Pod starts, the old attempt cannot write again. A later rollback needs a new verified restore request.

A manual undo can resume the service on its verified pre-restore data and image. If an automatic rollback or relocation fails, retain `RESTORE_FAILED` and keep the cell stopped until an eligible recovery succeeds. In particular, reverting the executor's own changes after a failed upgrade rollback can leave data written by the failed target image. Those bytes cannot establish compatibility with the earlier runtime.

**The grant key is separate.** Substrate's control plane holds a grant key apart from the gateway's request key. A gateway compromise then cannot authorize exports, and a grant-key compromise cannot impersonate requests.

### D5. The controller cannot decrypt backups

**Options considered**

| Option | What a compromised `cellctl` gets | Cost |
|---|---|---|
| O1: keep the master keys in `cellctl` | Every backup | None, and it does not meet the goal |
| O2: the cell holds its backup password, with an offline escrow copy | Ciphertext only | A restore after volume loss needs the operator's presence |
| O3: an external KMS unwraps for `cellctl` | Every backup, but slower and logged | A paid third party; the hosting provider has none; it does not meet the goal |

**Decision: O2, in two modes.** The operator chose these on 2026-11-01.
- **Standard mode.** The escrow copy is encrypted to the operator's presence-gated recipient. `cellctl` holds nothing that decrypts a backup. The operator can still open the escrow copy deliberately, and the privacy copy says so.
- **Tenant-locked mode (opt-in).** This is the tenant lock of `make-cloud-cells-operator-resistant` D3. The escrow copy is encrypted to an age recipient that the tenant's client derives from the cell root key under its own HKDF label: one recipient for each root, not for each unlock method. Adding or removing a wrap therefore changes no recipient. The platform never receives the root of a locked cell, also when the tenant leaves the lock, because leaving moves the vault to a new cell. No platform copy is written. The operator then cannot decrypt the cell's backups, or read it while it is stopped, locked or deleted, once earlier platform copies expire. A tenant who loses the recovery code while a passkey or unlock password remains keeps the backups. A tenant who loses every unlock method, the recovery code and any contact code loses the backups, and a restore after volume loss needs the tenant.
- **The mode statement.** Substrate signs a statement with the grant key (D2). It holds the mode, the escrow recipient, the cell ID, the tenant ID, a generation number and an expiry.
  - A standard-mode statement must name the pinned operator recipient.
  - A tenant-locked statement names the tenant's recipient. Substrate signs a cell's first one, at lock enablement or for a re-key's new cell, only after the client registers the ceremony public key with a signature over a one-use challenge, and registers each code's sign-in public key (`make-cloud-cells-operator-resistant` D3). A statement that changes the recipient of an existing locked cell needs the tenant's unwrap ceremony. An authenticated owner request alone is not enough.
  - The cell reads the statement on the tenant-lock key channel (`make-cloud-cells-operator-resistant` D3, task 5.1), which excludes `cellctl`.
  - The cell keeps the highest generation that it has seen on its volume and refuses an older statement. So `cellctl` can neither substitute a recipient nor downgrade a locked cell by replaying an old standard-mode statement.
  - The statement carries its own audience, `exomem-cell-mode`, which differs from the operation grants' audience. So no operation grant passes as a mode statement, and no mode statement passes as a grant.
  - A cell whose volume carries the tenant's inner layer never writes an operator escrow copy. No standard-mode statement ever reaches such a cell. Leaving the lock moves the vault to a new standard-mode cell after the tenant's unwrap ceremony, and the old cell is deleted. An owner with no secret left cannot leave the lock; after the notified wait, a re-key moves the vault to a new cell instead.
  - Entering the lock follows `make-cloud-cells-operator-resistant` D3.
  - **A locked cell's backups die with it.** Deleting the cell destroys its wraps, so nobody can open its escrow copy or its snapshots afterwards, and they expire under retention. A re-key or a leave therefore loses the old cell's backup history, and Home says so first.
- **Tenant-locked cells keep their keys inside the inner layer.** The backup password sits only inside the tenant's inner layer, never on the outer volume, whose passphrase the platform keeps. A restore after volume loss receives the password on the tenant-lock key channel, never through a cluster Secret.
- **Neither mode stops one thing:** whoever controls the node can read a running, unlocked cell. Only a confidential cell would close that, and confidential cells are out of scope (`make-cloud-cells-operator-resistant` D8).

The steps:
- **Generate.** On first start, `exomem cell-init` generates the restic password and writes it to the cell's encrypted volume, at a path outside both backup roots (`/data/vault` and `/data/host`). Otherwise the password would sit inside the repository that it protects. It also stays outside the export root.
- **Escrow.** It writes an escrow copy, encrypted with `age`, to the cell's own prefix in the locked backup bucket (`lock-cloud-backups-against-deletion`), so no running service can destroy it before retention ends. The copy's name carries the repository generation and a hash of the password, so a recreated namespace cannot overwrite it. The recipient comes only from a valid **mode statement** (see below), never from a value that `cellctl` renders.
- **Back up.** `cell-backup` reads the password from the volume. The backup Job already mounts the volume.
- **Restore with the volume.** A restore onto an existing volume uses that password.
- **Restore after volume loss.** In standard mode, the operator decrypts the escrow copy with their presence-gated identity (`make-cloud-cells-operator-resistant` D6) and supplies the password to the restore through a one-time Secret. In tenant-locked mode, the tenant's client decrypts it, and the password reaches the restore only on the tenant-lock key channel; no locked-period password ever goes into a cluster Secret.
- **What `cellctl` keeps.** It no longer creates object-store keys (D9). Its remaining object-store keys cannot read a backup's plaintext.

**Existing cells move to a new repository.** Restic's `key add` and `key remove` change only key files, and every key file wraps the same master key. A re-key would therefore leave every snapshot readable to anyone who holds the old platform password and a copy of an old key file. Instead, each cell runs a new subcommand, `exomem cell-backup-migrate`:
1. `restic init` a new repository with the cell-held password, with `--copy-chunker-params` so deduplication continues.
2. `restic copy` every snapshot from the old repository. This re-encrypts every snapshot under the new master key.
3. Write the escrow copy.
4. Run `restic check --read-data` on the new repository. Check that every snapshot of the old repository appears in it, matched by the original snapshot ID that `restic copy` records.
5. Only when both pass, destroy the platform-wrapped password. Otherwise keep it and report the cell as not migrated.

This is the same move as `lock-cloud-backups-against-deletion` D5, which copies each repository into the locked bucket, so there is one migration, not two.

**Residual.** Snapshots in the old repository stay readable with the old platform password until the old repository is gone.

**Relation to the cell root key.** `make-cloud-cells-operator-resistant` D1 wraps the backup password under the cell root key, which the platform master key wraps. Under O2 the backup password leaves that hierarchy. The volume passphrase and the media key bundle stay under it, because the volume must open unattended when a pod is rescheduled.

**Costs.**
- Disaster recovery of a lost volume needs the operator. That needs a human by design: the purpose is that no running service can decrypt backups.
- A lost escrow identity permanently loses the backups of every cell whose volume is also gone. The escrow identity therefore follows the platform's existing age-custody recovery path.
- The escrow copy is written once and stays the current version. A tenant-locked cell's escrow copy opens only with that cell's root, so it becomes unreadable once the cell's wraps are destroyed. The locked bucket's lifecycle expires only noncurrent versions, so it never removes the escrow copy (`lock-cloud-backups-against-deletion` D3).

### D6. Job egress narrows to the object store (later phase)

With D3 and D4 in force, only cell code runs in a Job, and that code sends data only to verified URLs. Narrower egress is defence in depth against a code-execution bug inside a subcommand, for example an import parser.

**Options**
- **A platform egress proxy with a host allowlist.** Jobs may reach only the proxy. The proxy allows CONNECT only to the pinned object-store host. This is the recommendation.
- **An ipBlock list of the provider's address ranges.** It is brittle when the provider changes addresses.
- **The CNI's FQDN policy.** The current CNI does not offer it.

This phase starts after D3 and D4. The proxy is a new platform component with its own review. Until it lands, the closed pod template (D3) carries containment alone. A Job can still reach any public address on 443, so an exploitable subcommand would have an open path out.

### D7. Attack signals alert through a path that excludes the controller

A compromised `cellctl` would not report itself. The access record pipeline (`make-cloud-cells-operator-resistant` D4) ships cluster audit events and cell logs off the node. Its evaluator raises a platform alert through the existing receiver on any of:
- an admission denial for `cellctl`'s service account;
- a grant or destination refusal logged by a cell;
- a Secret read by an identity outside the expected set;
- a Job or StatefulSet that the policy denied as an unknown kind;
- an object-store key or a backup bucket setting outside the fixed shapes, which the key watcher reports (D9);
- a burst of hides in the media bucket above a pinned budget, or a failed media listing, which the key watcher also reports (`collect-released-media` D4).

Each alert carries only an identity, a cell ID and a reason token. It never carries content.

A compromised `cellctl` cannot suppress these signals, because they come from the API server and the cells, not from `cellctl`. It can flood them, though. The evaluator therefore coalesces by (cell ID, reason token), so a flood becomes one open alert for each class and cannot bury a different one.

### D8. Old attested images

The admission policy accepts any digest from the cell image repository. The attested-image verifier (`require-attested-cloud-deploys` task 4.1) limits digests to release-attested ones. A compromised `cellctl` could still choose an older attested image with a known flaw.

The platform pins a minimum stable release in a protected qualification record. The release verifier checks the published digest, expected Cloud cell family, signing workflow, source commit, release and configured repository-builder pair, and it reaches the build target through the signed family statement. It appends the exact reference and verified version. Admission refuses a release below the record's floor, an altered entry or a decrease in the floor. The release verifier can write only this record. The ordinary deploy identity and `cellctl` cannot change it.

The release verifier is a CronJob that the platform chart renders in the `exomem-release-policy` namespace, off until the operator sets `releaseVerifier.enabled` and a digest-pinned image. It runs every five minutes under the `release-verifier` service account, which holds the record's write right and no other. It has its own image with a pinned, hash-checked `gh`, because the key custodian image holds tenant key material and gets no network-facing CLI. Each run reads the release tags of every configured repository pair from the builder repository, keeps the tags at or above the floor whose version the record does not hold, and checks them oldest first. Per tag it resolves the cell image digest from the registry, fetches the family proof from the registry's fallback referrer index and runs `gh attestation verify` with the builder repository, the release workflow as signer, the tag as source ref and the tag's commit as source digest. It then requires that the signed statement names the image, the configured family, the builder, the tag and the commit. A digest whose proof is not yet published is pending and the next run tries again. A failed tag or registry read is pending too, because it says nothing about the release. Any failure of `gh` is a refusal, including its own reads of Sigstore's trusted root and log: the verifier does not read `gh`'s error text, so a refusal's cause can be an outage and not a forgery. The runbook says how to tell the two apart. A refusal is named in the Job log and the run exits non-zero after it processes the other tags. It alerts nobody: the cloud-deploy canary that times out on a release whose image the record never gains is the only alert. Tag discovery needs no credential and makes no REST call, because it reads the git smart-HTTP reference list.

The verifier does not read the image's build target. It checks the target through the signed family statement: the release publisher checks each image's signed receipt, source commit and BuildKit target (`verify_build_target`) before it signs that statement, and every release from v0.116.0 on ran that check. A statement that verifies for the release workflow at that tag and commit therefore carries it. The verifier relies on the signed release workflow for this, and the operator can contest that reliance.

The verifier is a root of trust for which images run: an entry in the record can start in a cell that holds the backup credential. The record's own policy limits the verifier to appending, but not what it appends. The policy `exomem-release-verifier-repositories` therefore admits an update by the verifier only when every new entry's repository is listed in the `CellImageRepositorySet` object `current`, which an administrator writes. The binding sets `parameterNotFoundAction: Deny`, so a missing list refuses every append. The record's own policy keeps no parameter, so the floor rule, the floor raise and the break-glass recreation never depend on that object. The operator applies the list, then the policy, then the binding. The list is a second copy of `cellctl.cellImageRepositories`. A difference between the two fails closed, because the verifier's append is refused. A compromised `cellctl` cannot write the namespace, and the verifier takes its candidates from GitHub and the registry, never from `cellctl`'s database. `cellctl`'s ClusterRole can create Jobs and NetworkPolicies in every namespace, so only rule 1 of the admission policy `exomem-cellctl-scope` keeps a Job that runs as `release-verifier` out of `exomem-release-policy`. A chart render test proves that rule's namespace pattern excludes that namespace; no K3s case exercises the rule. The operator can contest this placement. A verifier outside the cluster would need a credential that writes the record from outside, which this placement avoids.

Two residuals remain, and the operator can contest both.
- A stolen `release-verifier` token can still append an old digest from a listed repository under a newer version label. The record's policy checks only that the label is at or above the floor, not that the digest belongs to that release. A later floor raise keeps such an entry, because its label is above the new floor. The repository list narrows which repository the entry comes from and nothing else.
- The repository limit exists only once the operator applies the binding. The upgrade review now stops whenever a release renders the CronJob and the set is missing or lacks a configured repository. An etcd snapshot from before the policy still brings back a cluster without it, so any `ghcr.io` repository is open to the verifier again until the operator re-applies the list, policy and binding, as `cloud-node-loss.md` says.

Keep the qualification record and its policies outside application and workload-chart rollback. The platform publishes the next qualified image before any cell moves to it. `cellctl` reads one qualification snapshot per reconciliation pass and leaves an unqualified desired release pending before drain. The admission policy repeats the decisive check independently of `cellctl`.

After selecting the independent floor, support only platform rollback revisions that retain local admission and the controller's pre-drain check. Under the backup retention floor, every platform render also keeps the closed pod templates on, as the paragraph on the retention floor says. An older chart can reinstall registry-dependent admission even while the independent floor remains. Disable automatic Helm rollback in qualified mode because Helm may select such a revision. The upgrade command refuses a render that returns an active platform to the legacy mode.

The API server checks qualification by exact image reference when it admits a StatefulSet that can start a Pod, a new Job, or a new or changed Pod image. This covers native Pod replacement and both normal and scratch restore. With the record present, ordinary StatefulSet scale-down and Job cleanup remain available. If the record is missing, the operator can still stop a StatefulSet through its scale subresource. Common admission uses the local record without contacting the registry. The API schema bounds the record, and membership uses a map lookup by reference.

Before removing the task 4.1 fallback, verify that every current cell workload and supported rollback image can run the new commands. Confirm the floor denies unqualified creations before the final census and drain of older Pods and Jobs. A floor raise deletes every recorded image below the new floor. Only a break-glass recreation of the record undoes it. An etcd snapshot restore from before the raise also brings back the old floor and the removed images, so the etcd recovery runbook re-runs the raise after each restore. The operator raises the floor with `infra/scripts/raise_cell_image_floor.py`. The command first takes a census of the admitted namespaces: every StatefulSet image (containers and init containers, at any replica count), every unfinished Job image, and every `previous-image` and `upgrade-target` annotation. It skips bare Pods, which admission checks when they are created. An export's transfer Jobs take the image of the export's pause, which is the paused StatefulSet's image, so the StatefulSet covers them. Catalogue build Jobs take the target image without the prepare Jobs' skip. They are unfinished Jobs, so the census covers them. The command refuses the raise while any of them names a removed image, and it names each one. After the raise, it polls server-side dry-run creates until admission refuses a removed image and admits a kept one. It then repeats the census as a report. A rerun at the held floor, which follows a patch call that failed, and `--probe IMAGE` find no removed image in the record. They judge each reference by release instead: an image that the record does not hold is removed when its release in `cellctl`'s image history is below the floor or unknown, and a StatefulSet or unfinished Job that names one exits 2. Any other unrecorded image is a note, because the release verifier has not recorded it yet. They probe admission with a removed image of known release that the census, the database read or `--probe` supplies, because an image of unknown release may never have been in a record and every record refuses it. Such an image still counts as removed for blocking. With no probe image, they report that enforcement of the removed set is unconfirmed, name `--probe IMAGE` as the next step and exit 2, because an image that no record holds proves nothing about the record. The census replaces a standing pause.

The census covers the workloads that the cluster holds. It cannot see what `cellctl` reads from its control database. That database holds four images that can start a cell: a cell's `desired_image`, the fleet `cell_image`, the rollout's `last_good_image` and a cell's `observed_image`. A cell that has never served starts on its `desired_image`, or on the fleet `cell_image`. While the rollout is paused, such a cell starts on `last_good_image`. A served cell whose StatefulSet is gone restarts on its `observed_image`, for example after the etcd recovery above. The prepare Jobs that `cellctl` starts before an upgrade take the first two images and skip one that the record does not qualify, so they need no check of their own. The command reads the four, and the image history that maps each digest to its release, through a one-off Pod that it builds from the live `cellctl` Deployment's own pod template: the same image, environment, service account, security context and labels. The Pod needs no `cellctl` replica, so the read works at any replica count, including the escalation below and the etcd recovery. The command deletes the Pod after each read. It reads before the patch and again for the report, and a rerun at the held floor and `--probe` read it too. A raise names each image that it removes as a `warning:`. A rerun and a probe name each database image that the record does not hold and whose release is below the floor or unknown. They note an unrecorded image at or above the floor, which only waits for the release verifier. For `observed_image`, they name only the cells that have no StatefulSet in the census. These stay warnings and never refuse the raise, because the read can fail. A failed read prints one `warning:` that says the targets are unknown and points to a manual SQL check of the four columns in the runbook, and never a clean result. While the read fails, no database image was checked. The census and the warnings together cover each source from which an honest `cellctl` can start a cell on an image: the StatefulSet image, the two annotations, the Jobs, the StatefulSet image that operator and scratch restores take, and the four database images. The platform rollback is not a source, because the platform chart deploys no cell image: a platform rollback moves no cell onto an older image. So the older step that verified every supported rollback image against the next floor is no longer needed.

The window between census and patch gives a compromised `cellctl` no persistence that it lacked: it can already write an unqualified `observed_image` and delete the StatefulSet. A raise adds one effect. A cell that `cellctl` moved onto an image that the raise is about to remove keeps running that image until its Pod restarts, and the restart then fails admission. The window lasts until the command confirms enforcement. After the raise, `cellctl` cannot clear such a cell: its pre-upgrade backup Job runs the removed image, which admission refuses, and `cellctl` upgrades only running or read-only cells, so a stopped cell on a removed image never moves either. The listed next action for both names the manual step: first confirm a current backup of that cell, because a change by hand gets no pre-upgrade backup or barrier check, then change the StatefulSet's image to a kept image by hand, or follow break-glass. The final census report detects the cell: the command exits with 2 and names each workload or recovery that still names a removed image. When the census keeps changing, or a listed item has no explanation, scale `cellctl` to 0, clear or wait out the items, run the command again, and scale `cellctl` back. The command has no per-namespace override, because a stranded cell would lose its backups, re-renders and node-loss restarts. Prove creation, reuse, normal backup, cell and platform rollback, a failed platform upgrade, and scratch restore while the image registry is unavailable. The cell half is covered by `test_image_admission_runtime_admits_cells_with_image_verification_down`, which stops Kyverno and checks the cell writes that `cellctl` and the restore tool make. The platform half stays open: a platform rollback and a failed platform upgrade with Kyverno down. The same test's probe shows that a platform Deployment write fails closed while Kyverno is down.

Before restore enforcement, pin a signed restore-worker release that verifies the restore grant and fence in every restore path. Select it independently of the serving rollback release. Prove the supported combinations for both restore sources, moves, operator restores and scratch drills. Admission refuses a worker image that only parses the grant shape. The restore job performs no destination writes, including scratch preparation, before it verifies its permission.

### D9. One key custodian creates object-store keys

**Provider facts.** A disposable test on the object store, on 2026-11-01, showed two things:
- A key that can create keys can create a key with any capability. A key without `writeBuckets` or `bypassGovernance` created keys with `writeBuckets`, `bypassGovernance`, `writeFileRetentions` and `readFiles`. The provider has no rule that limits a new key to its creator's capabilities.
- A key that can create keys cannot be limited to a bucket. The provider refuses `writeKeys` on a bucket-level key.

So `cellctl`'s parent key can today create a key that reads, deletes or reconfigures any bucket in the provider account. The account also holds:
- the Terraform state, which holds the Cloudflare tunnel token and the Access service-token secret as plain JSON. Server-side encryption does not hide them from a key that can read files. With the tunnel token, a rogue tunnel connector receives tenant requests, which bypasses D1 to D5;
- the recovery and database backup buckets, which use governance mode, so a created key with `bypassGovernance` deletes them;
- the buckets of another product.

In the locked bucket of `lock-cloud-backups-against-deletion`, such a key could also:
- remove the default retention, so that new backups are written unlocked and can be deleted outright (shown in the same test);
- extend locks without bound, which nobody can undo in compliance mode.

It cannot shorten or remove an existing compliance lock, and it cannot switch Object Lock off. The same test showed both refusals.

**Options considered**

| Option | Who can create keys | Cost |
|---|---|---|
| Keep minting in `cellctl` | `cellctl`, its whole attack surface | None, and it fails the goal |
| A key custodian in the same account | One small component | A compromised custodian or node still reaches the Terraform state, the platform backups and the other product |
| A separate account for cell data, with the custodian only there | The custodian, within cell data only | One more provider account for the operator to create |
| Keys created ahead of time, outside the cluster | A scheduled job outside the cluster | A pool of reserved cell IDs, and a key-creating key in CI secrets |

**Decision.** The operator chose on 2026-11-01 to isolate the account first. Key custody is phase 1 of this change, before every other phase:
1. The operator creates a member account in the provider's account group, for cell data only. The group bills both accounts together.
2. The custodian runs only in that account. New cells get their keys and repositories there.
3. `cellctl`'s parent key in the current account is deleted. No in-cluster component then holds a key that can create keys in the current account. The Terraform state, the platform backups and the other product's buckets are then out of the cluster's reach.
4. The operator rotates the tunnel token and the Access service-token secret, because both sat within reach of `cellctl`'s key.
5. Existing cells keep their prefix-limited keys in the current account until the backup-lock migration moves their data. The operator's infrastructure tooling deletes those keys when a cell migrates or is deleted. When such a cell is deleted, the operator's cleanup script also empties its prefix in the old bucket.

**The custodian.**
- It runs as its own small Deployment, with its own service account, in its own namespace. It first used the controller's image with its own command; `adopt-fair-source-licence` D8 gave it its own image, so the custodian stays public when the controller moves to a private repository. That namespace is outside every namespace that admission rule 1 lets `cellctl` write. The same chart check as the lock extender's enforces this.
- It runs on the control-plane node (`keyCustodian.nodeSelector`). On a platform with one node, that node also runs every cell: see the Residual bullet on a platform with one node. A default-deny NetworkPolicy lets it reach only the API server and the object store. It takes no inbound traffic.
- It receives its key through a Secret reference, never as a literal environment value, because `cellctl` can list pods cluster-wide.
- It writes one Secret of its own in each cell namespace, `cell-object-store-key`, and no other Secret. Admission limits its writes to that name, because RBAC `resourceNames` cannot limit `create`. It never reads `cell-credentials`.
- Admission rule 7 already keeps `cellctl` off every Secret name except its own, so `cellctl` cannot read a key through a patch response. The closed pod template (D3) mounts `cell-object-store-key` only in the subcommands that need it.
- It creates exactly one key shape:
  - the bucket pinned in the chart;
  - the name prefix `cells/<cell_id>/`, where the cell ID comes from the namespace name, never from a request;
  - exactly `listBuckets`, `listFiles`, `readFiles`, `writeFiles` and `deleteFiles`.
- It takes the IDs of keys to delete only from the provider's key listing, matched on the prefix, never from a Secret. Every key listing uses the provider's v4 API: on 2026-11-01 the v3 listing of a live account returned 6 of its 25 keys.
- It hides a cell's prefix, and then deletes its key, only on a deletion record that Substrate signed with the grant key (audience `exomem-cell-delete`), and only after a 7-day grace period. It raises an alert on each hide. A deleted or recreated namespace alone hides nothing.

**Amendment, 2026-11-09: `automate-cell-storage-deletion` replaces the deletion bullet above.** That change calls the signed object the deletion grant (its D1). The custodian deletes a deleted cell's key once the namespace is gone. After the grace, it mints a second key shape: a short-lived purge key with only `listFiles` and `writeFiles`. It hides the prefix with that key (its D2). The custodian raises no alert. The key watcher raises every deletion alert, and it gains a list key on the backup bucket (its D4).

**What `cellctl` keeps.** It keeps two keys that cannot create keys in the cell-data account, and one in the founder account:
- a key limited to the staging bucket, for presigning and removing legacy export and import objects. At protected export enrolment, restrict its mutation capabilities to `cells/` as D4 specifies;
- a key that can only list files in the backup bucket, for version bookkeeping;
- in the founder account, a key that can only list the media bucket (`listBuckets`, `listFiles`), for the physical meter. It cannot read, write or delete a file. `add-cloud-media-store` D7 defines it.

`cellctl` holds no bucket-wide credential that can read, write or delete files in the founder account. It still unwraps the stored per-cell key of each cell created before the switch and renders it into that cell's Secret for its backup Jobs. That key is limited to the cell's prefix but can delete files in an unlocked bucket, so this residual lasts until those cells migrate to the locked bucket (step 5). The operator's cleanup script deletes the keys of a cell created before the switch, and every file version under its prefix in the old bucket. That bucket has no lock, so no grace applies there.

**The key watcher.** The provider cannot limit a key that creates keys, so detection catches a rogue key.
- It runs as a scheduled CI job outside the cluster, at least hourly. It alerts with its own receiver credential, which no in-cluster component holds.
- Its key in each account can only list keys and buckets and read bucket settings (`listKeys`, `listBuckets`, `readBucketRetentions`, `readBucketEncryption`, `readBucketReplications`). The provider withholds each of those settings from a key without the matching capability.
- It matches every single-purpose key by its key ID, from Terraform outputs. That covers the custodian, the lock extender, the watcher, the infrastructure key, the durability keys and every other key in the account. A clone with the same name and capabilities therefore does not pass.
- It matches each per-cell key on its exact bucket, prefix shape and capability set, with at most one key per prefix.
- It compares the backup bucket's Object Lock, default retention, lifecycle rules, bucket type, encryption, replication and CORS settings with pinned values.
- `collect-released-media` D4 gives it one more key in the founder account, which can only list the media bucket. With it, the watcher counts the media bucket's hide markers in a window and alerts above a pinned hide budget. The key and the media watch join the pinned set by read-modify-write of its live value.
- It raises an alert on any difference, on an authentication or listing failure, and on a missed run, because the receiver expects its heartbeat. Deleting the watcher's key therefore raises an alert.
- A version written after its default retention was removed can be deleted at once, so the run interval bounds that window. The 23-day margin protects every version written before the change.

**Residual.**
- Until phase 1 ships, `cellctl`'s key reaches everything listed above.
- Until D3 is in force, a compromised `cellctl` can render a Job in a cell namespace that reads `cell-object-store-key` through a Secret reference and leaks it. This adds nothing to today, when `cellctl` unwraps every per-cell key; D3 removes the route.
- After phase 1, a compromised custodian or node can still create any key in the cell-data account. Such a key can extend locks without bound or remove the default retention. The split does not shrink this, because there is no subset rule. The watcher reports such a key, but it cannot undo an extension.
- On a platform with one node, the custodian shares that node with every cell. The operator accepted this on 2026-11-02.
  - A compromised cell that escapes its container is then a compromised node, as the previous bullet describes.
  - It can reach the custodian's service-account token, which the pod mounts (`automountServiceAccountToken: true`).
  - It can also reach the custodian's own B2 key, in the Secret `exomem-key-custodian-b2`. That key creates keys in the cell-data account.
  - The cells set no runtime class today.
  - The residual closes only when the chart enforces one of two things, so that a reschedule cannot reopen it:
    - a placement that keeps every cell off the custodian's node, such as a taint that no cell tolerates, or anti-affinity;
    - a sandbox runtime, where every cell sets a `runtimeClassName`.
- Keys created ahead of time outside the cluster would remove key creation from the cluster. That option stays open (Open Questions).

### D10. cellctl's Pod runs under a narrower seccomp profile than the runtime default

The adversary starts inside `cellctl`'s Pod. One way out is the node kernel: on one node, that reaches every cell volume and the key custodian. Under `RuntimeDefault`, containerd's default profile still allows calls that `cellctl` does not use and that kernel exploits often do. Among them are the pipe-splicing calls, System V message queues, the extended-attribute setters, `memfd_create`, `execveat`, `ptrace` and the cross-process memory calls. It also allows every socket family except `AF_ALG` and `AF_VSOCK`, `modify_ldt`, and the 32-bit x86 and x32 entry points.

**Depends on D3.** This narrows the kernel surface only of `cellctl`'s own process. Until `cellOperations.enforcePodTemplates` is on, `cellctl` can start a cell Job with any command, and that Job runs under the cells' `RuntimeDefault`. The removed calls are then one API write away, so the profile adds no containment before D3 enforcement (task 4.2). After D3, a cell subcommand that `cellctl` feeds still runs under `RuntimeDefault` until cells take the same shape (task 9.3).

**Decision.** `cellctl` gets a Localhost profile built from containerd's own default, minus calls that a Python control loop with no subprocesses has no use for. It does not get an allowlist recorded from traces.
- A generator builds the profile in five steps:
  1. It calls the default-profile function of the containerd release that the pinned K3s ships, for a container with no capabilities.
  2. It removes these calls: the splicing calls, System V message queues, the extended-attribute setters, `memfd_create`, `execveat`, `ptrace` and the cross-process memory calls, and `modify_ldt`.
  3. It allows `AF_UNIX`, `AF_INET` and `AF_INET6` sockets, and netlink only for the route protocol that glibc's address lookup opens. It allows `socketpair` only for `AF_UNIX`, because `socketpair` also runs a family's create code.
  4. It keeps only the x86-64 architecture.
  5. It writes the chart's profile file.
  The generator names the K3s release it was built for. A test fails when the pinned K3s version changes until someone updates that name, as a reminder to check the containerd version. CI regenerates the file and fails on any difference.
- Calls that libraries plausibly use stay allowed, such as System V shared memory and semaphores, and POSIX message queues. The removal criterion is "unused by `cellctl` and a known exploit primitive", not "unused".
- The profile is static. A later containerd may add a syscall to its default; this profile does not gain it.
- A removed call fails with an error, not a kill; 32-bit and x32 entry points may meet the runtime's bad-architecture action instead. The profile sets no log flag. The node ships only sudo audit records, so logged denials would add no D7 signal, and a caller could flood the audit backlog with them.
- The chart value `cellctl.seccompProfile` defaults to `RuntimeDefault`. With `Localhost`, the Pod names the file by its digest. It selects only amd64 nodes that carry the label for that digest. The k3s role installs the file and then sets that label.
- `cellctl` rolls out with Recreate, so a Pod that cannot start leaves no controller. Running cells keep serving. A cell that `cellctl` had stopped for an upgrade, an export pause, a move or a restore stays stopped. Backups, provisioning and deletion wait. The platform upgrade refuses a `Localhost` deploy when no Ready, schedulable node matches `cellctl`'s whole rendered node selector, the digest label included. It does not read the file, so the Pod can still wait on a labelled node whose file is gone. The runbook checks the file before the upgrade.
- The operator turns it on or off with a Helm upgrade. A release deploy cannot, because the chart's `exomem-image-only-deploy` policy admits only image changes from it.

**Why default-minus.** A recorded allowlist is narrower, but it fails closed on any path that the recording missed, in the process that runs every cell's lifecycle. A wrong removal shows when `cellctl` makes the call. A rehearsal run (P3) runs `cellctl`'s real loop under the profile and probes a sample of the removed calls. P3 runs on pull requests that touch the rehearsal and by hand. The rehearsal workflow asks for a manual run after any change to `cellctl`, the chart or the cell image, but nothing enforces it, and an image-only `cellctl` release gets no rehearsal. Rare paths, such as the backup window and restores, show only when a rehearsal mode or production reaches them.

**Scope.** This covers `cellctl`'s Pod only. Cells take the same shape in a later change. That change must also handle the image builder, which cannot run under a custom profile, and the two specs that now require `RuntimeDefault` for cells.

## Early check evidence

### Task 2.1: the rendered kinds

Method: `cellctl` rendered each kind through `render_cell_manifests`, `render_backup_job`, `render_restore_job`, `render_import_job` and `render_export_job` (in `infra/cellctl/src/cellctl/manifests.py`). The check listed each command vector and environment name. It ran on 2026-11-01 against `origin/main` at `17624b2dc`, plus the trust-anchor environment that this change adds.

Every container command is `sh -c` with a preamble. The preamble is `ulimit -c 0`, then `mkdir -p` of the scratch directories under `/data/scratch`, then `exec "$@"` of the process. The two exceptions are the backup and restore Jobs, which run one joined shell string, and the export verification Job, whose preamble has no `mkdir`.

| Kind | Process and arguments | Environment names |
|---|---|---|
| StatefulSet init container | `command`: `exomem cell-init`. `args`: `--vault /data/vault --json` | `EXOMEM_CLOUD_CELL`, `EXOMEM_CLOUD_CELL_ID`, `TMPDIR`; with a local volume, also `EXOMEM_CLOUD_CELL_BACKED_UP` (optional `secretKeyRef`) |
| StatefulSet serving container | `exomem --transport http --host 0.0.0.0 --port 8765` | Fixed: `EXOMEM_CLOUD_CELL`, `EXOMEM_CLOUD_CELL_ID`, `EXOMEM_CLOUD_CELL_TOKEN` (`secretKeyRef`), `EXOMEM_CLOUD_HEALTH_PORT`, `EXOMEM_VAULT_PATH`, `TMPDIR`, `EXOMEM_LOG_DIR`. Conditional: `EXOMEM_CLOUD_CELL_TOKEN_PREVIOUS` (optional `secretKeyRef`), `EXOMEM_CLOUD_READ_ONLY`, `EXOMEM_CLOUD_ARTIFACT_BROKER_URL`, `EXOMEM_CLOUD_MEDIA_SLOT_URL`, `EXOMEM_CLOUD_UPLOAD_PUBLIC_KEY`, `EXOMEM_CLOUD_PROOF_PUBLIC_KEY`, `EXOMEM_MEDIA_STORE_CONFIG`, `EXOMEM_MEDIA_EDGE_URL`, `EXOMEM_MEDIA_EDGE_CREDENTIAL_FILE`, `EXOMEM_MEDIA_ENGINES`. Then every `model_env` entry |
| `cell-backup` Job | One shell string: vault check, `restic snapshots \|\| restic init`, `restic backup`, snapshot-ID capture, `restic forget --prune`, the termination message | `RESTIC_REPOSITORY`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` (`secretKeyRef`), `RESTIC_PASSWORD` (`secretKeyRef`), `RESTIC_CACHE_DIR`, `TMPDIR` |
| `cell-restore` Job | One shell string: `restic restore <64-hex snapshot ID> --target / --delete --include /data/vault --include /data/host` | The same six names as the backup Job |
| `cell-import` Job | `exomem cell-import <prepare\|import\|discard> --import-id <id>`; `import` adds `--request <json> --url <presigned URL>`, and `--grant=<token>` when the request row holds a grant; `discard` may add `--keep-adoption` | The init container's names, plus `EXOMEM_IMPORT_MAX_MEMBERS`, `EXOMEM_IMPORT_RESERVE_BYTES` |
| `cell-export` Job | `exomem cell-export --export-id <id> --part-bytes <n> --max-bytes <n> --part-url <presigned URL>` (repeated), and `--grant=<token>` when the request row holds a grant | The init container's names, plus `EXOMEM_LOG_DIR` |
| `cell-export` verification Job | The same subcommand with `--verify --archive-bytes <n> --archive-sha256 <hex> --archive-version-id <id>`, and `--grant=<token>` when the request row holds a grant | `EXOMEM_CLOUD_CELL`, `EXOMEM_CLOUD_CELL_ID`, `TMPDIR`, `EXOMEM_EXPORT_VERIFY_URL` (`secretKeyRef` to the per-export Secret) |

The `cell-import` and `cell-export` Jobs also carry the trust-anchor names of the next section when `cellctl` has the values.

Two fields carry the vector. The init container splits it: `command` holds the preamble and `exomem cell-init`, and `args` holds the rest. Kubernetes appends `args` to `command`, and the preamble's `exec "$@"` passes them on to the process. Every Job and the serving container put the whole vector in `command` and set no `args`. So the admission rule of task 4.2 must pin `args` as well, exact or absent. A pin on `command` alone leaves `args` free to extend the process.

What the check shows against D3:
- The closed set for the subcommands is smaller today than D3 names. The cell has `cell-init`, `cell-import` and `cell-export`, and `serve` is the process with no subcommand. `cell-backup` and `cell-restore` are shell strings until task 4.1. `cell-backup-migrate` belongs to D5.
- D3 lists `cell-export-verify` as a subcommand, but the cell runs it as `cell-export --verify` with a different environment set and no scratch volume. Task 4.2 must either add the subcommand or let the policy tell the two apart by `--verify`.
- The environment allowlist is per rendered variant, not per subcommand: `cell-export` renders two sets, and the serving container's conditional names depend on the cell.
- Task 4.2 closes `model_env` to the runtime settings that `cellctl` lists. `cellctl` accepts each setting under one supported environment spelling and refuses duplicate aliases. The platform chart supplies the configured names and values to the serving workload.

### Task 2.3: every caller of the bearer

Method: a search of the cell, `cellctl`, the chart, the rehearsal harness, the operator scripts and Substrate's gateway for the bearer, its fleet key and their environment names. It ran on 2026-12-01 against `origin/main` at `5530dff5c`.

The cell:
- `cloud_cell.CloudCellCredentials.from_env` loads `EXOMEM_CLOUD_CELL_TOKEN` and `EXOMEM_CLOUD_CELL_TOKEN_PREVIOUS`. It requires the token: without it, the cell does not start.
- The cell reads its own ID through `CloudCellCredentials` at startup, in `cloud_origin._serving_cell_id` for every proof check, in `governance/principal.cloud_owner_binding_matches`, which the write, import and capture paths call, and in the scope of `capture_attempts`. So a cell without the token would also refuse every proof.
- `server_auth.CloudCellTokenVerifier`, the FastMCP auth of `/mcp`, checks the bearer.
- `register_cloud_upload_route` and `register_cloud_download_route` in `server_transfer.py` check the bearer, then require the gateway's proof bound to the request.
- `governance/principal.resolve_mcp_principal` binds the owner only from a `CloudCellAccessToken`, which only the bearer check issues.
- `cloud_origin.CloudOriginMiddleware._admits` reads the bearer check's result for the `cloud_request_credential` event.

`cellctl` and the chart:
- `secrets.derive_cell_bearer` derives each cell's bearer as HMAC-SHA256 of the fleet key over `exomem-cloud-cell-token-v1:` and the cell ID.
- `cellctl` loads the current and previous fleet keys from `CELLCTL_CELL_TOKEN_KEY_*`, and `reconcile.py` derives both bearers for each cell.
- `manifests.py` renders them as `cell-token` and `cell-token-previous` in the cell's Secret, and as `EXOMEM_CLOUD_CELL_TOKEN` and `EXOMEM_CLOUD_CELL_TOKEN_PREVIOUS` in the serving container.
- `cellctl` never sends the bearer to a cell. It reads only the health port.
- The chart gives the fleet key Secret to `cellctl` (`cellctl.cellTokenKeySecretName`) and to the gateway (`cloudGateway.cellTokenKeySecretName`, as `EXOMEM_CLOUD_CELL_TOKEN_KEY`).

Substrate's gateway derives the bearer in one function with the same HMAC. It sends the bearer on its three request kinds to a cell: MCP, upload and download. The upload and download requests always carry a proof bound to the request. An MCP request carries a proof whenever the gateway holds its signing key. When signing fails, the gateway removes the proof and sends the MCP request with the bearer only.

Callers outside the gateway:
- The rehearsal harness runs three probes inside a cell: the drill, the scratch probe of `scenarios.py` and the operator-restore abort. Each sends `EXOMEM_CLOUD_CELL_TOKEN` to the cell's own `/mcp` on the loopback address, with no proof.
- The operator's scratch-restore renderer, `infra/scripts/cloud_restore_manifests.py`, renders a random bearer, because the cell manifest spec requires one.
- The rehearsal platform holds the fleet key itself: it seeds the fleet key Secret, gives its own gateway `EXOMEM_CLOUD_CELL_TOKEN_KEY`, and lists that name among the gateway's required settings.
- Two local measurement scripts, `scripts/cell_memory_profile.py` and `scripts/passage_evidence_latency.py`, and the benchmark worker `benchmarks/import_guidance/record_worker.py` start a local cell with a random token.

What the list shows against D1:
- Every remote caller is the gateway. The other callers run inside a cell, or start a cell of their own.
- The cell requires the bearer on all three routes today. The proof is an added check: required on `/upload` and `/download`, and reported on `/mcp`.
- So migration step 1 ("accepts either") is not in force yet. On `/mcp`, the origin middleware runs first: it logs a request with a proof and no bearer as `proof_only`, and then the route's FastMCP auth refuses it. On `/upload` and `/download`, the bearer check refuses it first. Task 3.4 puts step 1 in force.
- Retiring the bearer does not contain `cellctl`. Until task 4.2 pins the proof key in the admission policy (D2), `cellctl` can render a proof key of its own choosing.

The dual-accept plan for each caller:

| Caller | Today | Change |
|---|---|---|
| `/mcp` | Requires the bearer; reports the proof | On Cloud's stateless transport, task 3.4 accepts a valid proof alone and binds the owner from it. Task 5.1 requires the proof |
| `/upload`, `/download` | Require the bearer and a proof bound to the request | Task 3.4 accepts the proof alone |
| Cell startup and ID readers | Require the token, and read the cell's own ID through it | Task 3.4 requires a gateway proof key or a configured bearer. Every reader listed above takes the ID from `EXOMEM_CLOUD_CELL_ID` |
| Gateway | Sends the bearer and the proof, or the bearer alone when signing fails | Task 5.1 refuses a request without the proof. Task 7.1 stops deriving and sending the bearer |
| In-cell rehearsal probes | Send the bearer with no proof to the served `/mcp` | Task 5.1 refuses them, so before it they move to a path that carries a valid proof |
| `scripts/passage_evidence_latency.py`, `scripts/cell_memory_profile.py` | Call a local cell's stateless `/mcp` route with the bearer only | Both scripts send a proof before task 5.1 enforces it |
| Scratch restore, benchmark worker | Render or start a cell with a random token | Task 7.1 drops the bearer from the manifest spec and from the local cells |
| Rehearsal platform | Seeds the fleet key and gives it to its own gateway | Task 7.1 drops the fleet key from its Secret seed, its gateway and its required settings |
| `cellctl`, chart | Derive and render the bearer | Task 7.1 stops rendering it and drops the fleet key Secret |

Task 5.1 requires the caller changes above and the fleet evidence in D1 step 2. Before task 7.1, confirm coverage of each cell and no bearer-only requests in a release after enforcement. Every cell must run an image that supports task 3.4. A cell image older than 3.4 does not start without the token.

**Task 3.4.** Mount the proof gate on Cloud's stateless Streamable HTTP route. A verified proof supplies the owner and login for one request, and the SDK checks the route's required scopes. Without a verified proof, report mode leaves the bearer gate in charge. Stateful Streamable HTTP and SSE use bearer authentication in report mode and do not bind gateway origins. Proof enforcement requires stateless Streamable HTTP. A bearer-free Cloud HTTP service also requires an effective gateway verification key. The cell reads its identity from `EXOMEM_CLOUD_CELL_ID`. The upload and download routes require a fresh proof for the exact ticket or path before they touch the data.

### Tasks 3.1 and 3.2: names that the report-mode release fixes

The mode is a constant of the cell image, `cloud_containment.ENFORCE` in `src/exomem/cloud_containment.py`. No environment value, flag or rendered argument selects it, so nothing that `cellctl` writes can switch it. Each check also takes an `enforce` parameter that defaults to the constant, so tests cover the enforce branch. Task 5.1 changes the constant, and the minimum-release floor (D8) then stops a rollback.

Events. Both are in `EVENT_CATALOG`, carry no content and name no token, claim or URL. A serving cell writes them to its JSONL log. A Job writes them to its stderr in the `key=value` form.
- `cloud_request_credential`, once per request checked by the MCP proof gate. The event names the cell, the credential (`both`, `bearer_only`, `proof_only` or `neither`), the proof status (`valid`, `invalid`, `absent` or `unconfigured`) and the verdict. It includes the access log's canonical `request_id` when the access log is on. The verdict records proof verification. The HTTP response records the outcome of the request, including the SDK scope check. A cell without a proof key still reports a valid bearer as `bearer_only` so the D1 step-2 query covers it. During report mode an MCP request can still use the bearer alone. Upload and download always require the request-bound proof and have no report mode.
- `cloud_operation_check`, once per reason for each `cell-export` or `cell-import` run that moves data, or once with `reason=none` when the run passes. Fields: `operation`, `operation_id`, `cell_id`, `reason` and `verdict`. The cell logs `cell_id` only as sixteen base32 characters and `operation_id` only as a canonical UUID, and logs `invalid` otherwise, so no value can add a line to the log.
- `verdict` is `pass`, `would_refuse` (report mode) or `refused` (enforce mode).
- The reasons are `grant_missing`, `grant_unconfigured`, `grant_invalid`, `grant_operation`, `grant_request`, `destination_unconfigured`, `url_malformed`, `url_scheme`, `url_userinfo`, `url_host`, `url_path`, `url_foreign_key`, `url_grant_key`, `url_query`, `url_missing`, `check_failed` and `none`.

Proof key. The chart gives `cellctl` the gateway's public key under the condition that gives the gateway its private half: `cloudGateway.artifactTransportEnabled`, or a non-empty `cloudGateway.uploadCellIds`. `cellctl` then renders `EXOMEM_CLOUD_PROOF_PUBLIC_KEY` into every cell, so every cell can verify the proofs that the gateway signs.
- That condition is enough for report mode, where a cell without the key only reports. In enforce mode, a cell without the key refuses every `/mcp` request. So before task 5.1 switches, the gateway holds its signing key, and `cellctl` its public key, whenever the gateway is enabled, whatever the transport and upload settings.
- The public key comes from a Secret today. Task 4.2 moves it to a chart value, as for the grant key below, so that the admission policy can pin it as a literal and one value feeds the artifact broker, `cellctl` and the policy.

Trust anchors. `cellctl` renders them as literal values into the import, export and export-verification Jobs, from its own object-store endpoint and bucket settings:
- `EXOMEM_CLOUD_OBJECT_STORE_ENDPOINT` and `EXOMEM_CLOUD_OBJECT_STORE_BUCKET`;
- `EXOMEM_CLOUD_GRANT_PUBLIC_KEY`, an Ed25519 public key PEM that `cellctl` reads from its own `CELLCTL_GRANT_PUBLIC_KEY`. The chart value `cellOperations.grantPublicKeys` sets that variable as a literal. It is a public key, so it is a chart value and not a Secret, and task 4.2 pins the same value in the admission policy. The list holds one key until task 5.1 gives the cell a current-plus-next set. An empty anchor is not rendered.

Today `cellctl` renders these anchors, so a compromised `cellctl` can change them and the cell's checks report without yet protecting. Once task 4.2 pins them in the admission policy (D2), `cellctl` can change none of them.

Grant claims, as `cloud_grant.py` verifies them for exports and imports and `cloud_restore_permission.py` verifies them for restores. The token is an `EdDSA` JWT with header `typ` `JWT`.
- All grants carry `aud` (`exomem-cell-operation`), `iat`, `exp`, `jti`, `tenant_id`, `cell_id`, `operation` and `operation_id`.
- Export and import grants carry `object_key`. An import grant also carries `ciphertext_bytes` and `ciphertext_sha256`.
- A restore permission carries `pod_uid`, `fence_generation`, `process_nonce`, `source` and `destination`. `operation_id` names the restore attempt. `source.kind` selects a restic snapshot or a CSI clone. Substrate signs only restic sources today. An undo source for the exact recorded prior copy is a later task (3.5): neither the verifier nor Substrate's signer accepts one yet. The source and destination carry the D4 mounted identity for each local volume. The executor consumes the grant's `jti` under its protected attempt before the cell writes.
- Task 4.3 adds a `recipient` claim to the export and import grants. That changes the exact claim set, so the cell's verifier and Substrate's signer (task 3.3) change in the same release.
- There is no `v` or `iss` claim. For transfers, `exp - iat` is at most 72 hours. Substrate signs an import grant when it records the completed upload. The transfer grant binds one operation ID and object key, and the import grant also binds the digest. After the restore eligibility cutoff, only the separately issued undo grant may open a new writer. A restore or undo grant's lifetime cannot exceed its Job deadline. A running writer remains fenced until its mount ends.
- The cell checks the claims with the same function as the gateway proof (`cloud_origin.signed_claims`), then checks the operation and ID. It checks the presigned URLs for a transfer. For a restore it checks the active consumed permission and each mount root before any write.

Destination rule. The cell parses each URL with `urllib.parse`. The scheme, host and port must equal the endpoint anchor's. The URL may carry no user information and no fragment. The path must be `/<bucket anchor>/<object key>` with every segment decoded once, no empty, `.` or `..` segment, and no encoded slash. For imports and legacy exports, the key must sit under `cells/<own cell ID>/`. For protected exports, it must be `exports/<own cell ID>/<export ID>.age`. The key must equal the grant's `object_key` when a grant is present. Staging signers pin path-style URLs so the check does not rest on a library default.

The query may hold only these names, each once and in exact case, and no raw `;`: the six SigV4 presign names (`X-Amz-Algorithm`, `X-Amz-Credential`, `X-Amz-Date`, `X-Amz-Expires`, `X-Amz-SignedHeaders` and `X-Amz-Signature`), `partNumber` and `uploadId` for an upload part, and `versionId` and `response-content-disposition` for a download. The SigV4 and S3 protocols fix these names. They come from presigning with `cellctl`'s own export and import storage classes, and a `cellctl` test fails when a URL gains another name. A name such as `x-amz-acl` or `x-amz-copy-source` changes what the request does, so the cell reports `url_query`. An operation with no URL reports `url_missing`.

### Task 4.1: the backup and restore subcommands

**Job command.** Each Job passes its subcommand and arguments as positionals to the fixed preamble. Only a restic restore creates scratch directories for `TMPDIR` and the restic cache. A backup mounts `/data` read-only. A clone restore uses its two mounted volumes. Until task 4.2, the preamble checks whether the image has the subcommands' module and uses the legacy shell path for older images. Cellctl, the operator restore tool and the rehearsal use the same renderer.

**Report.** `cell-backup` writes the same termination message as the shell string, line for line.

**A failed prune.** The cell gives each pruning backup a fresh UUID tag and passes it to `--keep-tag` for that prune. This keeps the snapshot if a clock correction changes its order. Before pruning, the subcommand writes `BACKUP_PRUNE_FAILED <snapshot ID>` to the termination message. A successful prune allows the normal report and media collection. The subcommand limits prune time from its own start. At that cutoff or on Kubernetes termination it only sends SIGTERM to restic and gives it time to release its lock. Kubernetes starts the Job deadline earlier, and the controller can end the hold and remove its Job before it reads the report.

When `cellctl` observes a valid failed-prune report from the current backup Job, it records the ID as a restore point. Relocation can use it even if it is the first restore point. It also lets cell initialisation refuse an unexpected empty local volume. The report leaves `last_backup_at` unchanged, so the stale-backup alert still follows the prior success. Forced termination can leave the lock or the report unavailable.

**Failure codes.** A failed Job writes one value-free code as its message. The prune code also carries its snapshot ID. `cellctl` reads only known backup codes and uses restore Job status for the restore outcome.

**Repository check.** Both subcommands, except `cell-restore --from-clone`, parse `RESTIC_REPOSITORY` and compare it with `s3:<backup endpoint>/<backup bucket>/cells/<own cell ID>`: the same scheme, host and port, no user information, query or fragment, and exactly that path. The anchors are `EXOMEM_CLOUD_BACKUP_ENDPOINT` and `EXOMEM_CLOUD_BACKUP_BUCKET`, which `cellctl` renders from its cell-data endpoint and backup bucket settings. They reach the restore renderer as arguments, as the bucket and endpoint already do, so the operator restore tool renders them too. The cell ID comes from `EXOMEM_CLOUD_CELL_ID`, which both Jobs gain.

The check reports `destination_unconfigured` when the cell ID is missing or invalid.

**Events.** Each checked run logs `cloud_operation_check` with operation `backup` or `restore`, no `operation_id` for a backup, and a reason from the existing set: `destination_unconfigured`, `url_malformed`, `url_scheme`, `url_userinfo`, `url_host`, `url_path`, `url_query`, `check_failed` or `none`. `backup` is an event value only; no grant can name it. While `ENFORCE` is off, no check changes what a Job does.

**Proof.** The Live K3s protected-import group runs four rendered backups with real restic on the source-built image against its object-store stand-in. It uses `daily` for the first and last backups and `none` for the two in between. Restic can keep the oldest snapshot as well as the newest when retention buckets have counts left. The test checks that the first and reported snapshots survive and the final prune removes an obsolete snapshot. The test then restores the reported snapshot and restores from a clone. It checks the `cloud_operation_check` event for backup and restic restore and the completion line for clone restore. One case on the stand-in image asserts that the old-image path ran instead.

## Reuse

- The proof verifier, `cloud_origin.py`, and Substrate's `sign()` for the request proof and the grant.
- `age` for the escrow copy, which the platform already uses for SOPS custody and owner exports.
- The admission policy and its K3s forged-write tests, which already prove pins for images, volumes and NetworkPolicies.
- The access record pipeline and the platform alert receiver.

## Risks / Trade-offs

- **The operator holds the restore path for lost volumes.** Losing the escrow identity is a disaster for those cells. Mitigation: the escrow identity follows the platform's age-custody recovery path, and a rehearsal restores from escrow.
- **Rolling out the command pin can refuse a legitimate workload.** Mitigation: the K3s Live job renders every Job kind and checks that the policy admits it, before the pin enforces.
- **The bearer retirement can cut traffic.** Mitigation: a dual-accept release with request logging, and retirement only after a release with no bearer-only requests.
- **Pinned anchors make key rotation a chart release.** Mitigation: each anchor has a current and a next value.

## Migration Plan

1. **Key custody** (D9 phase 1). The cell-data account, the custodian and the key watcher start. Then `cellctl`'s parent key is deleted, and the tunnel token and the Access secret are rotated.
2. **Cell-side checks in report mode.** The cell verifies proofs, grants and destinations and logs each would-be refusal, but does not refuse. Substrate starts signing grants.
3. **Command pin.** Add `cell-backup` and `cell-restore`, and render every Job through them. The admission rules for command, environment names and anchors enforce once the K3s Live job admits every rendered kind.
4. **Enforcement.** The cell refuses a request without a proof, and an operation without a grant or with a foreign destination.
5. **Backup custody.** Cells move to new repositories one at a time, owner first. `cellctl` stops holding backup passwords.
6. **Retirements.** Retire the bearer, then the master keys' backup wrapping.
7. **Egress proxy** (D6).

## Open Questions

- The age-custody recovery path for the escrow identity, shared with `make-cloud-cells-operator-resistant` task 4.5.
- Whether to create cell keys ahead of time outside the cluster, which removes key creation from the cluster at the cost of a pool of reserved cell IDs (D9).
