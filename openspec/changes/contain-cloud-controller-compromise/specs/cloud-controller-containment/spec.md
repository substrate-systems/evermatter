## ADDED Requirements

### Requirement: A cell accepts a request only with a valid gateway proof

A Cloud cell SHALL require a gateway proof on `/mcp`, `/upload` and `/download`. It SHALL verify the proof against the pinned gateway key and match the request's purpose and the cell's own ID. Service-port health probes and cell discovery SHALL remain credential-free.

No component SHALL hold a key that derives a static credential that a cell accepts for a request. The health-only port SHALL stay unauthenticated and serve only readiness.

#### Scenario: A request with a bearer and no proof

- **WHEN** a request reaches a cell with a valid legacy bearer but no gateway proof
- **THEN** the cell refuses it

#### Scenario: A proof for another cell

- **WHEN** a request carries a proof that the gateway signed for a different cell ID
- **THEN** the cell refuses it

#### Scenario: The controller's keys are searched for a request credential

- **WHEN** every key that the controller holds is listed
- **THEN** none of them signs a proof or derives a credential that any cell accepts

### Requirement: The admission policy pins every trust anchor that a cell reads

The platform SHALL render each trust anchor into the admission policy as a literal value. The trust anchors are:
- the gateway verifying key;
- the grant verifying key;
- the object-store endpoint and bucket;
- the escrow recipient.

The admission policy SHALL accept a cell StatefulSet or Job only when each anchor that the workload reads equals the pinned current or next value. It SHALL also require that the cell ID a workload reads equals the cell ID in its namespace name. The controller SHALL NOT be able to change the pinned values.

The platform SHALL pin a minimum cell release, and admission SHALL refuse a cell image below it.

The platform SHALL qualify exact image references from signed release evidence before admission. Qualification SHALL cover subsequent native Pod starts and scratch restore. Ordinary deployment and rollback SHALL NOT lower the floor or change existing qualification evidence. The controller SHALL keep serving from the current image while the desired image is unqualified.

Once the platform selects the independent floor, the upgrade command SHALL refuse a return to legacy admission and SHALL disable automatic rollback. Each supported platform rollback SHALL retain local image admission and the controller check before drain.

#### Scenario: An existing workload reuses a release after the floor rises

- **WHEN** a managed workload or scratch restore would start a Pod with an image outside the current qualification record
- **THEN** admission refuses the start and permits an unchanged StatefulSet template to scale down while the qualification record is present.

#### Scenario: An operator stops a workload during a qualification outage

- **WHEN** the qualification record is missing and an operator scales a managed StatefulSet to zero through its scale subresource
- **THEN** the qualification policy permits the stop and refuses new Pods.

#### Scenario: The controller swaps a verifying key

- **WHEN** the controller's identity writes a cell StatefulSet whose gateway verifying key differs from the pinned value
- **THEN** admission refuses the write

#### Scenario: A key rotates

- **WHEN** a chart release pins a next verifying key beside the current one
- **THEN** admission accepts workloads with either key, and a later release that drops the old key refuses it

#### Scenario: A release's proof is claimed for another release

- **WHEN** the release verifier checks the proof of a release's cell image against a different release's tag or commit
- **THEN** it refuses the image and appends nothing to the qualification record

### Requirement: Cell workloads run a closed pod template

The admission policy SHALL accept a cell StatefulSet or Job only when its whole pod template has an allowlisted shape. Every container and init container SHALL meet all of these:
- it runs the fixed process preamble followed by `exomem` and a pinned subcommand, or the fixed backup verification command;
- it has no lifecycle hooks;
- its probes are `httpGet` on the cell's own fixed ports and paths;
- its volume mounts are exactly the known pairs for its subcommand. Only export upload can use `subPath`, bound to the exact spool directory in that export's staging claim;
- `workingDir` is unset;
- it has no `envFrom`;
- every environment name is on the allowlist for its subcommand.

The pod SHALL have no ephemeral containers, no `dnsConfig` and no `hostAliases`, and its `dnsPolicy` SHALL be `ClusterFirst`. The `cell-credentials` Secret SHALL hold only allowlisted data keys.

No cell workload SHALL run a shell command string that the controller assembles.

The platform SHALL measure the fleet's retained-byte and cost difference before enabling the hourly retention floor. Before cutover, admission SHALL require actual backing and an independent writer fence for every pruning Job and Pod. The platform SHALL drain earlier pruning Jobs and Pods. After cutover, admission SHALL also require the hourly floor for every pruning run.

#### Scenario: The controller runs a shell in a cell Job

- **WHEN** the controller's identity writes a Job in a cell namespace whose command is `sh -c` with its own string
- **THEN** admission refuses the write

#### Scenario: The controller adds an environment variable

- **WHEN** the controller's identity writes a cell Job that sets an environment name outside the closed set, such as one that changes the interpreter's module path
- **THEN** admission refuses the write

#### Scenario: The controller adds a lifecycle hook or an exec probe

- **WHEN** the controller's identity writes a cell StatefulSet whose container has a `postStart` hook or an exec probe
- **THEN** admission refuses the write

#### Scenario: The controller plants a certificate authority

- **WHEN** the controller's identity writes a cell Job that sets a CA bundle variable, mounts a CA file, or sets `dnsConfig`
- **THEN** admission refuses the write

#### Scenario: A backup runs

- **WHEN** a cell's scheduled backup runs
- **THEN** its Job runs `exomem cell-backup` with no destination argument, and admission accepts it

#### Scenario: An hourly-floor repository is moved or rolled back

- **WHEN** a scheduled prune runs after a volume move or a rollback to a supported cell image
- **THEN** admission requires the hourly retention policy and verifies the pruning Job's actual backing and writer fence independently of the controller

#### Scenario: A pruning source cannot be verified

- **WHEN** a backup Job's physical source or held snapshot lineage cannot be verified
- **THEN** admission refuses the backup under every retention profile

#### Scenario: An authorised backup must defer pruning

- **WHEN** a backup has an authorised source and capture but cannot prune under the current writer fence or rollout state
- **THEN** the workflow can take the authorised backup with `none` and keeps the deferred prune visible for a later authorised attempt

#### Scenario: Repository verification runs

- **WHEN** a cell's repository verification runs
- **THEN** admission accepts only its pinned read-only check with the expected arguments and Secret mapping. The Job mounts no cell data. After migration, it uses trusted generation evidence and opens the repository with the cell-owned password, which stays outside controller custody.

### Requirement: Data moves only to destinations that a signed grant names

A cell SHALL run an export, import or restore only when it holds a grant that Substrate signed for that cell, that operation and that operation ID, and that has not expired. The cell SHALL verify the grant against the pinned grant verifying key.

Before export or import, the cell SHALL parse each presigned URL and check three things:
- the host equals the pinned object-store endpoint;
- the path is the pinned bucket, then the grant's object key;
- the object key sits under the cell's own prefix.

A backup SHALL go only to the repository that the cell derives from its own cell ID, its repository generation and the pinned endpoint and bucket. The cell SHALL keep the generation on its volume.

A refused operation SHALL log a cataloged, content-free event that names the cell, the operation and the reason.

#### Scenario: An export with no grant

- **WHEN** the controller starts an export Job for a cell with no grant, or with a grant for another export
- **THEN** the cell refuses the export and uploads nothing

#### Scenario: An export to a foreign host

- **WHEN** an export Job carries a valid grant and a presigned URL whose host is not the pinned endpoint
- **THEN** the cell refuses the export and uploads nothing

#### Scenario: A restore with no grant

- **WHEN** the controller starts a restore Job without a restore grant for that snapshot
- **THEN** the cell refuses the restore and leaves its volume unchanged

### Requirement: An independent authority approves a restore

Substrate SHALL sign a manual restore grant only after an authenticated operator confirms the exact source and target. Before signing for automatic rollback or relocation, Substrate SHALL verify the eligibility of the attempt and its restore point independently of the controller.

#### Scenario: An operator confirms a manual restore

- **WHEN** an authenticated operator confirms the displayed backup and target cell
- **THEN** Substrate records the confirmed attempt and signs a grant for its exact source and destination once independent execution proof exists

### Requirement: A restore writes only to its verified destination

A restore SHALL write only to the confirmed destination's current storage binding, checked through the Kubernetes API before write permission. The cell SHALL write only through a verified mount root. Other writers SHALL stop during the restore. Restore permission SHALL end before the cell resumes. The prior contents SHALL remain available until acceptance.

#### Scenario: A restore carries a grant for another source

- **WHEN** the selected restic snapshot or clone source differs from the source bound to the signed grant
- **THEN** the cell refuses the restore before changing its volume

#### Scenario: An admitted worker mounts storage other than the binding

- **WHEN** the worker's mount names a claim, volume or provider volume other than the cell's current storage binding
- **THEN** the executor withholds write permission and preserves the fence

#### Scenario: A fence names a volume other than the confirmed destination

- **WHEN** the fence's storage binding differs from the destination the operator confirmed
- **THEN** Substrate signs no restore permission

#### Scenario: An admitted worker restarts after permission was issued

- **WHEN** a replacement process presents the previous process's permission
- **THEN** the worker refuses to write until the platform verifies and authorises its own execution

#### Scenario: The cell has already resumed

- **WHEN** a restore Job presents the previous attempt's grant after the destination cell has resumed
- **THEN** the platform refuses restore writes and the cell keeps its current data

### Requirement: Exports and imports are encrypted to recipients the controller cannot replace

A cell SHALL encrypt an owner export, before upload, to the recipient that the signed export grant names. The tenant's client SHALL generate that recipient.

After enrolment, the platform SHALL refuse new plaintext export captures and uploads for that cell, including attempts with legacy grants. Substrate SHALL withhold encrypted links from requests that omit support for the protected response format.

The platform SHALL bind a verified export to its authenticated owner request, actual source volume, protected staging and exact stored ciphertext version. Substrate SHALL accept the digest and version only from the platform executor, which writes them through its own database role under a guard that requires a sealed, completed version and an open authority window, after the pack worker's full-length readback of that exact version matched its sealed digest and length and its canonical archive check passed. The readback SHALL never be sampled or shortened. The tenant's client SHALL accept a download only when decryption completes and its ciphertext matches the verified digest.

The provider SHALL enforce separate staging mutation scopes for imports and protected exports. The platform SHALL revoke the controller's overlapping mutation rights before enrolling a cell for protected exports.

The CLI SHALL preserve verified ZIP download for exports it requested. The platform SHALL preserve verified export while a cell remains stopped, with digest evidence independent of the controller.

A cell SHALL decrypt a protected import only when the signed import grant names the recipient of the identity used to decrypt it. Substrate SHALL obtain that recipient from the cell through the gateway, on a path that the controller cannot reach. The gateway SHALL authenticate the recipient response from the independently verified serving Pod and bind it to a fresh challenge. Substrate SHALL accept it only with the current unexpired registration and bind it to the exact open request and independently verified storage. A receipt accepted for that request SHALL survive serving key renewal and restart on the same storage. Enrolment SHALL keep controller-owned recipients out of owner responses throughout rollout and rollback.

#### Scenario: The controller reads a completed export

- **WHEN** an identity holding everything the controller holds downloads a completed owner export
- **THEN** it cannot decrypt the archive

#### Scenario: The controller forges an export

- **WHEN** the controller replaces a completed export with an archive that it encrypted to the tenant's recipient
- **THEN** the owner's link still names the verified version, and the tenant's client refuses any download whose digest differs from the verified digest

#### Scenario: An export from a stopped cell loses its storage binding

- **WHEN** an export starts from a stopped cell and the source or staging volume is replaced before the platform verifies the capture
- **THEN** the cell remains stopped and Substrate issues no download for that attempt

#### Scenario: An earlier export completes after its replacement

- **WHEN** the verifier returns evidence for an export that the owner has superseded
- **THEN** Substrate leaves that export superseded and issues no new link for it

#### Scenario: The controller substitutes an import recipient

- **WHEN** the controller writes its own recipient into an import request row
- **THEN** the owner API and signed grant still name the cell's recipient, and the cell refuses an upload that was encrypted to any other recipient

#### Scenario: An import recipient reply reaches a retired request

- **WHEN** the protected storage binding changes or the import is cancelled before Substrate records the gateway's reply
- **THEN** Substrate rejects the recipient and issues no upload authority for that request

#### Scenario: An unverified response reaches the gateway

- **WHEN** a recipient response has no valid signature from the current serving registration or names a different lookup challenge
- **THEN** the gateway rejects the recipient before the owner can encrypt to it

#### Scenario: An enrolled import reaches an older API replica

- **WHEN** an older API replica reads an import for a protected cell that held a controller-owned recipient before enrolment
- **THEN** it cannot return that recipient or issue new legacy upload authority

#### Scenario: The cell is resuming after key preparation

- **WHEN** the prepare Job has reported its result and the qualified cell has yet to answer through the Cloud edge
- **THEN** the owner API reports a waiting import and publishes no recipient

### Requirement: The owner can replace an export after key loss

The authenticated owner SHALL be able to replace a packing or ready export with a new recipient. Substrate SHALL apply the existing limit and atomically supersede the confirmed predecessor. Replacement SHALL wait for its workers and local staging to clear. Remote cleanup SHALL retry independently. Home and the CLI SHALL explain replacement and capture time. The platform SHALL hold no recovery key.

#### Scenario: The owner loses the export key

- **WHEN** the owner confirms a new export with a new recipient and Substrate accepts it
- **THEN** the old request becomes superseded, any prior archive is scheduled for deletion, and the new request remains bound to its own recipient

#### Scenario: The CLI replaces an export after key loss

- **WHEN** the newest export is protected, the CLI holds no key for it, and the owner confirms the exact export id to replace
- **THEN** the CLI requests a new protected export naming that id as the predecessor, and on acceptance it verifies the new archive's ciphertext digest and decrypts the download

#### Scenario: The CLI supersedes an expired export without confirmation

- **WHEN** the newest export is a protected export whose display state is expired and the owner requests a new protected export
- **THEN** the CLI names it as the new request's predecessor without asking, and verifies the new export it downloads; a failed export asks like a live one, because it can still become ready

### Requirement: The controller cannot decrypt a cell's backups

Each cell SHALL generate its own backup repository password and keep it on its encrypted volume, outside every backup and export root. It SHALL write an escrow copy, under its own object-store prefix, encrypted only to the recipient that a valid signed mode statement names. The cell SHALL keep the highest statement generation it has seen and refuse an older one. A standard-mode statement SHALL name the pinned operator recipient.

No platform service SHALL hold the password or a key that decrypts it. In standard mode the escrow recipient SHALL be the operator's presence-gated identity. In tenant-locked mode it SHALL be the tenant's own key, and the platform SHALL write no copy that it can open. A restore after the loss of the cell's volume SHALL need the holder of the escrow recipient's identity.

A mode statement SHALL carry an audience that no operation grant carries. In tenant-locked mode the backup password SHALL sit only inside the tenant's inner layer, and a restore after volume loss SHALL receive it only on the tenant-lock key channel. A cell whose volume carries the tenant's inner layer SHALL refuse every standard-mode statement. Leaving the lock SHALL move the vault to a new standard-mode cell and delete the old cell, so the platform never receives a locked cell's root. It SHALL escrow to the operator no password that opens a snapshot from the locked period.

A cell SHALL destroy its platform-wrapped password only after the new repository passes `restic check --read-data` and holds every snapshot of the old one, matched by original snapshot ID.

#### Scenario: The controller downgrades a locked cell

- **WHEN** the controller replays an older standard-mode statement to a tenant-locked cell, or renders its own recipient
- **THEN** the cell writes no escrow copy to that recipient

#### Scenario: An existing cell migrates

- **WHEN** an existing cell moves to a cell-held password
- **THEN** its snapshots are copied into a new repository with a new master key, and the old platform password opens none of the new repository's snapshots

#### Scenario: A tenant-locked cell's backup

- **WHEN** the operator, with every platform credential and their authenticator, downloads a tenant-locked cell's backup repository and escrow copy
- **THEN** they cannot decrypt any snapshot

#### Scenario: The controller reads a backup

- **WHEN** an identity holding everything the controller holds downloads a cell's backup repository
- **THEN** it cannot decrypt any snapshot

#### Scenario: A tenant leaves the lock

- **WHEN** a tenant leaves the lock after the unwrap ceremony
- **THEN** the vault moves to a new standard-mode cell with a new repository, and the old locked cell is deleted
- **AND** nothing that the operator holds opens a snapshot or escrow copy taken while the old cell was locked

#### Scenario: A standard-mode statement reaches a locked cell

- **WHEN** a validly signed standard-mode statement reaches a cell whose volume carries the tenant's inner layer
- **THEN** the cell refuses it and writes no operator escrow copy

#### Scenario: A grant is replayed as a mode statement

- **WHEN** a valid operation grant reaches the cell as a mode statement
- **THEN** the cell refuses it, because its audience is not the mode statement audience

#### Scenario: A migration copy is incomplete

- **WHEN** the new repository fails `restic check --read-data`, or lacks a snapshot of the old one by original ID
- **THEN** the cell keeps its platform-wrapped password and reports the migration as failed

#### Scenario: A volume is lost

- **WHEN** a cell's volume is lost and the operator restores the cell from backup
- **THEN** the restore succeeds only after the operator opens the escrow copy with their presence-gated identity

### Requirement: Attack signals alert through a path that excludes the controller

The platform SHALL raise an alert through the platform alert receiver for each of these signals:
- an admission denial for the controller's identity;
- a grant or destination refusal that a cell logged;
- a Secret read by an identity outside the expected set;
- a denied write of an unknown workload kind;
- an object-store key or a backup bucket setting outside the fixed shapes.

The alert path SHALL NOT pass through the controller. Each alert SHALL carry only an identity, a cell ID and a reason token. The evaluator SHALL coalesce signals by cell ID and reason, so that a flood of one class cannot bury another class.

#### Scenario: The controller is denied

- **WHEN** admission denies a write by the controller's identity
- **THEN** the operator receives an alert even though the controller sends nothing

### Requirement: Only the key custodian can create object-store keys

Cell backups SHALL live in a provider account that holds no other data. No in-cluster component other than the key custodian SHALL hold a key that can create object-store keys, in any provider account.

The custodian SHALL run outside every namespace that the controller can write, on a node that runs no cell. It SHALL create only two key shapes. The per-cell key shape holds the pinned bucket, the prefix of the cell ID in the cell's namespace name, and exactly `listBuckets`, `listFiles`, `readFiles`, `writeFiles` and `deleteFiles`. The purge key shape holds the same bucket, the prefix of a cell that a valid deletion grant names, exactly `listFiles` and `writeFiles`, and a validity of at most one hour (`automate-cell-storage-deletion`). It SHALL write each per-cell key only to its own Secret in the cell's namespace, SHALL write no purge key to any Secret, and SHALL read no other Secret. It SHALL delete a deleted cell's key only on a deletion grant that Substrate signed, once the cell's namespace is gone. It SHALL hide the cell's prefix with a purge key only after the grant's `purge_after`, and SHALL delete that purge key after the pass. The key watcher, not the custodian, SHALL raise the deletion alerts.

Until Substrate holds the grant key, the custodian SHALL hide and delete nothing. A cell deletion SHALL remove the cell's staged export and import objects. It SHALL raise a content-free cleanup alert only for a cell created before the switch. For that cell, the operator SHALL delete its key and every file version under its prefix in the old, unlocked bucket, only after confirming that Substrate set the cell's desired state to deleted. The controller SHALL hold no bucket-wide credential in the old provider account that can read, write or delete files. It MAY hold one key that can only list the media bucket there. Until a cell created before the switch migrates to the locked bucket, the controller SHALL hold only that cell's stored key, limited to the cell's prefix. The grace period SHALL end at the `purge_after` that Substrate signs in the deletion grant, never at a time the controller wrote.

A key watcher SHALL run outside the cluster, at least hourly, with keys that can only list keys, buckets and files and read bucket retention, encryption and replication settings and the retention of each file in the backup bucket. It SHALL match each single-purpose key by its key ID, and each per-cell key by its exact bucket, prefix shape and capability set, with at most one key per prefix. It SHALL accept a key of the purge shape only for a cell in Substrate's deletion set. It SHALL raise an alert for every other key, for every backup bucket setting that differs from its pinned value, for every failure to authenticate or list, and for every missed run. Its alerts SHALL use a receiver credential that no in-cluster component holds.

#### Scenario: The controller's keys are searched for key creation

- **WHEN** every object-store key that the controller holds is listed
- **THEN** none of them can create keys or change bucket settings

#### Scenario: The controller reaches the infrastructure state

- **WHEN** an identity holding everything the controller holds tries to read the Terraform state
- **THEN** it holds no key that can read it or create a key that can

#### Scenario: A rogue key appears

- **WHEN** an identity with the custodian's key creates a key that can change bucket settings, or a copy of an allowed key with the same name and capabilities
- **THEN** the key watcher raises an alert at its next run, through a path that excludes the cluster

#### Scenario: The watcher's key is deleted

- **WHEN** an identity with the custodian's key deletes the watcher's key
- **THEN** the watcher's next run fails to authenticate and raises an alert, and a missed heartbeat raises one too

#### Scenario: The controller deletes a cell's namespace

- **WHEN** the controller deletes or recreates a cell's namespace without a signed deletion record
- **THEN** the custodian hides none of that cell's backups

#### Scenario: The custodian purges a deleted cell

- **WHEN** Substrate signed a deletion grant for a cell whose namespace is gone, and the grant's `purge_after` has passed
- **THEN** the custodian has deleted the cell's key, hides each current backup file of the cell with a purge key, and deletes the purge key after the pass

#### Scenario: The controller raises a false cleanup alert

- **WHEN** the controller raises a cleanup alert for a cell whose desired state Substrate has not set to deleted
- **THEN** the operator's cleanup deletes no key and deletes or hides no file of that cell

#### Scenario: The backup bucket's default retention is removed

- **WHEN** a key removes the default retention of the backup bucket
- **THEN** the key watcher raises an alert at its next run, and every version locked before the change stays locked

### Requirement: The controller runs under a narrower seccomp profile when the operator enables it

When the operator enables it, `cellctl`'s Pod SHALL run under a seccomp profile that removes named syscall families from the container runtime's default. The Pod SHALL start only on a node that holds that exact profile.

#### Scenario: A removed call fails
- **WHEN** `cellctl` runs under the profile and a process in its container calls `splice`, `ptrace`, `msgget` or `memfd_create`, or opens an `AF_TIPC` socket or socket pair
- **THEN** the call fails with `EPERM`, and an `AF_INET` socket still opens

#### Scenario: No node holds the profile
- **WHEN** the operator upgrades the platform with the profile enabled and no Ready, schedulable node matches `cellctl`'s node selector, which includes amd64 and the label for the profile's digest
- **THEN** the upgrade refuses before it changes `cellctl`, and the running `cellctl` keeps its current profile

#### Scenario: The generated profile drifts
- **WHEN** the committed profile differs from what the generator produces
- **THEN** CI fails
