## ADDED Requirements

### Requirement: Each cell has its own key hierarchy

Each Cloud cell SHALL have one cell root key, generated for that cell and used by no other cell.

A content key is a key that decrypts the cell's content without any other tenant-held key. Every content key SHALL be derived from the cell root key or wrapped by it. That covers the volume passphrase in standard mode, the inner-layer key in tenant-locked mode, the media key bundle and any later key that decrypts content. No content key SHALL be wrapped only by a platform-wide key. The backup repository password is outside this rule, because each cell generates its own.

An infrastructure key is a per-cell key that decrypts only the ciphertext of a tenant-held inner layer. A tenant-locked cell's outer volume passphrase is one, and it MAY be wrapped under the platform master key. No key of either kind SHALL be shared between cells.

In standard mode, the platform SHALL store the cell root key wrapped under the platform master key, with the cell ID, purpose and version bound as additional data.

Every content-bearing scratch path of a cell SHALL sit on the cell's own encrypted volume or in memory-backed storage within the cell's memory limit. These paths include the runtime's temporary directory, media job scratch, and import and export staging. A cell whose scratch does not meet this SHALL be reported as not meeting this requirement.

A cell whose volume was created under a shared passphrase SHALL count as migrated only once its data runs on a volume whose LUKS master key was generated for that cell. A keyslot change alone does not migrate a cell. A cell whose storage cannot yet carry a per-cell volume key SHALL be reported as not meeting this requirement.

The existing custody observation SHALL retain every rollback volume with its identity and original storage class.
A later move SHALL preserve earlier retained copies, including incomplete legacy evidence.
Acceptance and absence evidence SHALL remove only the matching retained copy.
Any remaining or unknown retained copy SHALL prevent a finite destruction or compliance claim.

#### Scenario: Two cells' volume keys

- **WHEN** the volume passphrases of two cells are compared
- **THEN** they differ, and neither opens the other cell's volume

#### Scenario: A content key leaks

- **WHEN** one cell's volume passphrase or backup repository password becomes known
- **THEN** no other cell's volume, backups or stored media decrypt with it

#### Scenario: A media key bundle is stored

- **WHEN** the stored form of a cell's media key bundle is inspected
- **THEN** that cell's cell root key wraps it, and the platform master key does not wrap it directly

#### Scenario: An existing volume migrates

- **WHEN** a cell created under the shared volume passphrase moves to a per-cell key
- **THEN** its data runs on a new volume created under the cell's own passphrase, verified by recall, governance status and a governed write
- **AND** the shared passphrase opens no volume of that cell

#### Scenario: Media and export scratch

- **WHEN** a cell extracts frames and a transcript from a video, and stages an owner export
- **THEN** no frame, transcript or archive is written to node storage outside the cell's encrypted volume or memory

#### Scenario: A cell on storage without per-cell keys

- **WHEN** a cell runs on storage that cannot yet carry a per-cell volume key
- **THEN** its status reports that the per-cell key requirement is not met

#### Scenario: A streamed owner export completes

- **WHEN** the cell uploads its canonical archive one part at a time
- **THEN** the controller completes a private object and records its immutable version and packing report while the export remains preparing
- **AND** a cell-image Job verifies only that version through bounded Range reads with the canonical archive verifier
- **AND** the export becomes ready only when the full archive, manifest, size and hash pass
- **AND** failed, superseded or deleted exports remove their unpublished object through the existing cleanup path


### Requirement: Deleting a cell expires its keys by a stated date

When a cell is deleted, the platform SHALL destroy every live copy of its cell root key, of the content keys under it and of any infrastructure key. That covers control-database rows, Secrets and the tenant's wraps.

Copies inside platform backups SHALL expire with those backups' retention. Platform backups include control-database backups, cluster datastore snapshots and backup object versions. The deletion record SHALL retain each deployed policy's source, window and observation time. It SHALL set `keys_expire_at` only after the last live key copy is absent and every retention window is known. The date SHALL be the latest end among the stores' windows, each counted as the paragraph below sets. Unknown retention or absence SHALL remain unknown. The date is a forecast: the platform SHALL report the cell's platform copies expired only after it has passed and the confirmation below holds. Until then, the platform SHALL say which platform backups can still hold copies. The report SHALL NOT claim that the keys are destroyed, because bytes of an updated database row or a freed datastore page can outlive the date until their space is reused.

A stated `keys_expire_at` SHALL rest only on bounds that hold when the platform's own jobs stop, and on effects the platform has already observed. A provider's lifecycle or lock setting, or a time-based retention with a bucket rule that bounds it, SHALL count from the cell's last live key. A store whose copies leave only through a platform job, such as a purge or a count-based rotation, SHALL count only from that job's observed effect, and the date SHALL stay unknown until then. The backup-object window SHALL come from the source declared for the cell's own backup store. A store with no declared source SHALL keep the date unknown. The deployment SHALL render the windows from the configuration that sets them, with the time of the readback that observed them. A source observed longer ago than the configured maximum age at the last live key SHALL make the date unknown. A job's observed effect SHALL come from the controller's own listing of the cell's prefix: the purge's hide counts only once no current file remains, and a listing that finds no version and no hide meets the backup-object window. The platform SHALL report the copies expired only once a listing of every file version under the cell's prefix in its backup and media buckets, hidden versions included, finds none, and the cluster's records list no node-local datastore snapshot taken before the last live key.

Database retirement SHALL precede Kubernetes and provider probes. The controller SHALL delete the cell's child Secret independently of provider cleanup. A running or terminating workload SHALL prevent a claim that all live copies are absent. A legacy shared passphrase or a retained old volume SHALL prevent a finite destruction claim without its own evidence.

#### Scenario: A provider cannot answer during deletion

- **WHEN** a deleted cell's provider cannot confirm volume or object absence
- **THEN** the controller still retires its live database content wraps
- **AND** it attempts child Secret deletion independently, retains the cleanup credential, and reports unresolved copies as unknown

#### Scenario: A retention policy is unknown

- **WHEN** one deployed backup source has no observed retention window
- **THEN** `keys_expire_at` remains unknown, and the platform does not report the copies expired

#### Scenario: Live copies at deletion

- **WHEN** cellctl deletes a cell
- **THEN** the live control database and the cluster hold no copy of its cell root key, content keys or infrastructure key, and the deletion record shows `keys_expire_at`, or names each store whose window is not yet known

#### Scenario: Copies reported expired

- **WHEN** a deleted cell's status is read before `keys_expire_at`
- **THEN** it names the platform backups that still hold copies, and does not report the copies expired
- **AND** once the copies are reported expired, the status still does not say that the keys are destroyed

#### Scenario: A cell in a store with no bounded retention

- **WHEN** a deleted cell's backups live in a bucket that never deletes hidden versions
- **THEN** its `keys_expire_at` stays unknown

#### Scenario: A locked-bucket cell before its purge

- **WHEN** a deleted cell's backups live in the locked bucket, and no hide of its prefix has been observed, because the purge has not run or the cell is held
- **THEN** its `keys_expire_at` stays unknown, and once a listing shows the purge's hide with no current file left, the date counts from that hide time

#### Scenario: A cell deleted before its first backup

- **WHEN** the listing of a deleted cell's prefix finds no version and no hide
- **THEN** the backup-object window is met at that listing, and `keys_expire_at` rests on the other stores' windows

#### Scenario: A stale retention observation

- **WHEN** a declared source was observed longer ago than the configured maximum age
- **THEN** a deletion records no `keys_expire_at`, and says which source is stale

#### Scenario: The date passes, but a backup remains

- **WHEN** `keys_expire_at` has passed and the listing still finds a file version under the cell's backup prefix, hidden or not
- **THEN** the platform does not report the copies expired, and names the store that still holds copies

### Requirement: A tenant can lock their cell with their own key

A tenant SHALL be able to opt in to a tenant-locked mode, in which the tenant's key wraps the cell root key.

- **No platform copy of a content key.** For a tenant-locked cell, no copy of its cell root key or of any content key SHALL be written to the cluster datastore (including Secrets), the control database (except the tenant's own wraps), a log, or any platform backup. A mount mechanism that passes a content key through a Kubernetes Secret does not meet this requirement. The cell's infrastructure key MAY be held as in standard mode, because it alone yields only inner-layer ciphertext. The cell's content-bearing scratch SHALL sit inside the inner layer or in memory-backed storage.
- **Keys.** The client's final tenant root SHALL have only tenant-controlled wraps. The client SHALL generate a recovery code with at least 128 random bits and verify a local unwrap from the saved code before enrolment. Existing platform keys SHALL remain in place until the saved-code check and verified conversion succeed. The product SHALL warn the owner that losing every unlock method, the recovery code and any contact code loses access, that, when the account holds a passkey or an app, losing every code and the use of every sign-in factor loses it even while the cell is unlocked, and that the operator cannot recover the cell.
- **Unlock methods.** The lock SHALL turn on only after the tenant enrols at least one unlock method, as the requirement on unlock methods sets out, and confirms the saved recovery code. Each unlock method SHALL add an independent wrap and SHALL preserve the verified recovery-code wrap.
- **Conversion.** Enabling the lock on an existing cell SHALL replace its cell root key, every content key and its infrastructure key. Its data, backups and stored media SHALL move under the new keys, and the old backup repository and media objects SHALL be deleted once the new ones verify.
- **Completion.** Status SHALL show `lock_complete_at` for prior platform-readable data using the observed retention and retirement of every store, including retained rollback volumes. Missing evidence SHALL leave the date unknown. Status SHALL report the old copies expired only after the date and verified absence. Owner exports retain their separate disclosure and expiry.
- **Unlock and handover.** A fresh owner session SHALL authorise an unlock or custody change. Each transfer SHALL bind the cell, operation, one-use attempt, expiry, current placement and authenticated recipient instance. A handover that expires or loses its agent SHALL leave the cell locked.
- **Planned restarts.** An upgrade, rollout or stopping hold SHALL give a bounded in-memory grant to one exact consumer sequence, including any backup, verified restore and prior runtime needed by that hold.
- **Unplanned stops.** After a crash, eviction, node failure or a restart of the node's unlock agent (including its upgrade), the cell SHALL be locked until the tenant unlocks it. Until its inner mapping is closed, the cell SHALL report `locking`: the gateway answers `CELL_LOCKED`, the unlock route answers busy with a retry hint, and the owner status shows that locking is in progress.
- **While locked.** The gateway SHALL answer requests from the recorded cell state with a coded `CELL_LOCKED` state that names the unlock route. `CELL_LOCKED` SHALL be distinct from any retryable waking state. Backups, indexing and media jobs SHALL NOT run, and SHALL report `locked`, not `failed`. Content-free health, resource and lifecycle status SHALL remain available to the operator. A restore or relocation SHALL wait for the tenant's unlock.
- **Sleep.** A tenant-locked cell SHALL NOT sleep.
- **Leaving the lock.** While the cell is unlocked, the tenant MAY return to standard mode after a fresh owner session and the unwrap ceremony. Leaving SHALL move the vault to a new standard-mode cell and delete the old locked cell, and the platform SHALL NOT receive the locked-period root. Subscription state SHALL NOT block leaving the lock, an owner export or deletion.

#### Scenario: Enabling the lock on a new cell

- **WHEN** a tenant creates a tenant-locked cell, confirms the saved recovery code, and the cell unlocks and serves
- **THEN** no content key or cell root key that the platform can unwrap appears in the cluster datastore, the control database, the logs, or any platform backup taken from then on
- **AND** the infrastructure key that does appear opens only the inner layer's ciphertext

#### Scenario: Converting an existing cell

- **WHEN** a tenant enables the lock on an existing cell
- **THEN** the cell serves under a new cell root key and new content keys, and its old backup repository is deleted after the new one verifies
- **AND** if observed retirement evidence is missing, its status shows the completion date as unknown

#### Scenario: Crash while tenant-locked

- **WHEN** a tenant-locked cell's pod crashes
- **THEN** the gateway answers its next requests with `CELL_LOCKED` and the unlock route, its backup reports `locked`, and its pod health and resource use stay visible to the operator's routine identity
- **AND** a replacement process and a previously scheduled content job cannot read content until a fresh authorised unlock

#### Scenario: Consumer that will not stop

- **WHEN** a tenant-locked cell's runtime ends unplanned and one of its consumers does not stop
- **THEN** the cell reports `locking`, the gateway answers `CELL_LOCKED`, the unlock route answers busy with a retry hint, and the operator is alerted
- **AND** the cell reports `locked` only after its inner mapping is closed

#### Scenario: Upgrade while tenant-locked

- **WHEN** cellctl upgrades a running, unlocked, tenant-locked cell
- **THEN** the backup and new runtime each receive their purpose key and the new pod serves without a second unlock
- **AND** if the candidate fails during the grant, the authorised restore and prior runtime can finish recovery

#### Scenario: Handover expires

- **WHEN** a handover does not complete within its bound
- **THEN** the cell is locked, and the expired handover cannot be replayed

#### Scenario: Restore without the tenant

- **WHEN** the operator starts a restore of a locked tenant-locked cell
- **THEN** the restore waits for the tenant's unlock and reads no backup content before it

#### Scenario: Recovery code after a lost passkey

- **WHEN** a tenant who lost their passkey recovers the account with the recovery code and the mailbox, enrols a new sign-in passkey or TOTP, and then unlocks with the recovery code
- **THEN** the cell unlocks and serves

#### Scenario: Idle tenant-locked cell

- **WHEN** a tenant-locked cell stays idle past the sleep threshold
- **THEN** it stays awake and keeps its key

### Requirement: A tenant-locked cell has at least one unlock method

A tenant-locked cell SHALL have at least one unlock method: a PRF passkey or an unlock password. Each method SHALL add one independent AES-256-GCM wrap of the cell root key, with the cell ID, purpose and version as additional data. A tenant MAY hold a passkey wrap and a password wrap together. The platform SHALL refuse to remove the last unlock method. The PRF output, the password and every secret key that either derives SHALL NOT leave the client.

#### Scenario: Two unlock methods

- **WHEN** a tenant enrols a PRF passkey and an unlock password
- **THEN** the platform stores two independent wraps, and either one unlocks the cell alone

#### Scenario: The lock without an unlock method

- **WHEN** a tenant confirms the recovery code but enrols no passkey and no unlock password
- **THEN** the lock stays off, and the cell stays in standard mode

#### Scenario: Removing the last unlock method

- **WHEN** an owner asks to remove the only remaining unlock method
- **THEN** the platform refuses, and the wrap stays

#### Scenario: Leaving the unlock dialog

- **WHEN** an owner opens Home's unlock dialog and chooses Cancel in its list of methods
- **THEN** the dialog closes, no unlock runs, and a live wait stays live

### Requirement: A PRF passkey unlocks in its own ceremony

The unlock SHALL use the same passkey credential as sign-in, under the sign-in relying party ID `evermatter.ai`. Home SHALL evaluate PRF only in the unlock ceremony and the unwrap ceremony, never at sign-in, with a per-credential random salt that the wrap stores, and user verification SHALL be required. Only Home's origin SHALL serve code that runs either ceremony. Enrolment SHALL unlock twice and check the key-check value before the wrap counts.

#### Scenario: Unlock with a PRF passkey

- **WHEN** a tenant with an enrolled PRF passkey unlocks a locked cell in a fresh owner session
- **THEN** the client unwraps the cell root key with the passkey's PRF output and sends it only to the node agent through the key channel
- **AND** the cell unlocks and serves

#### Scenario: Sign-in asks for no PRF output

- **WHEN** an owner signs in with the passkey that also unlocks the cell
- **THEN** the sign-in request carries no PRF extension, and no PRF output reaches Home

#### Scenario: A passkey that returns a different PRF output at enrolment

- **WHEN** a passkey returns a PRF output on the second enrolment unlock that does not open the wrap made from the first
- **THEN** enrolment refuses the passkey, and the existing wraps stay unchanged

### Requirement: A revoked passkey's wrap stays inert

An unlock and an unwrap ceremony SHALL each refuse a passkey wrap whose credential the sign-in capability has revoked. The wrap SHALL stay inert until an unwrap ceremony removes it.

#### Scenario: Unlock with a revoked passkey

- **WHEN** a passkey whose credential sign-in has revoked tries to unlock the cell
- **THEN** the platform does not serve its wrap, and the wrap stays stored until a ceremony removes it

#### Scenario: Unwrap ceremony with a revoked passkey

- **WHEN** a passkey whose credential sign-in has revoked starts an unwrap ceremony
- **THEN** the platform does not serve its wrap, and the ceremony cannot complete with it

### Requirement: The key-check value is defined once

The client SHALL derive the key-check value from the cell root key under its own HKDF label and keep its first 16 bytes. The platform SHALL store it once for each root, beside the root's wraps. After every unwrap, and twice at enrolment, the client SHALL compare it before any key reaches the node agent.

#### Scenario: A wrong root

- **WHEN** an unwrap yields a root whose key-check value differs from the stored one
- **THEN** the client stops, and no key reaches the node agent

### Requirement: An unlock password has a strength floor

Argon2id SHALL take the unlock password with at least m = 64 MiB, t = 3, p = 4 and a 128-bit random salt for each wrap. The wrap SHALL record its parameters. The client SHALL refuse a password below the strength floor, a configuration value with a hard minimum of an estimated 10^10 guesses. Before the tenant picks a password, the product SHALL say that the operator holds its wrap and could guess it offline.

#### Scenario: A weak unlock password

- **WHEN** a tenant picks an unlock password that the strength estimator rates below the configured floor
- **THEN** the client refuses it before any wrap is made, and says to choose a longer password

#### Scenario: The operator's view of a password wrap

- **WHEN** a tenant chooses an unlock password
- **THEN** the product states, before the wrap is made, that the operator holds the wrap and could guess a weak password offline
- **AND** the platform stores only the wrap, its salt, its Argon2id parameters and the public key of the password check key pair

### Requirement: The password wrap is served only after a password check

The client SHALL derive a password check key pair from the Argon2id output, and the platform SHALL store only its public key and SHALL NOT send it to a client. The platform SHALL serve the password wrap only after the client signs a one-use challenge with the check key. Failed checks SHALL count against a per-account daily failure budget, a configuration value between 3 and 50. Past the budget, password unlock SHALL pause until the failure window ends, and the owner SHALL get a notice.

#### Scenario: A session holder guesses the password

- **WHEN** a holder of an owner session presents wrong password signatures until the failure budget is spent
- **THEN** the platform never serves the password wrap, password unlock pauses until the failure window ends, and the owner receives a notice

#### Scenario: The right password

- **WHEN** the owner presents a valid signature over a password challenge within the budget
- **THEN** the platform serves the password wrap, and the client unwraps the cell root key

### Requirement: A locked cell's backups die with it

The escrow identity of a tenant-locked cell SHALL derive from the cell root key under its own HKDF label. Deleting a locked cell SHALL destroy its live wraps; until the control-database copies of those wraps expire, only the tenant's secrets SHALL open its backups. The platform SHALL NOT receive a locked cell's root, also when the tenant leaves the lock. Before a re-key or a leave, the product SHALL say that the old backup history is lost.

#### Scenario: The platform after the tenant leaves the lock

- **WHEN** the tenant leaves the lock and the vault moves to a new standard-mode cell
- **THEN** nothing that the platform holds opens the old cell's volume, escrow copy or snapshots

### Requirement: A locked cell's restore gets its password from the tenant

A restore of a tenant-locked cell SHALL receive the backup password only on the tenant-lock key channel. No cluster Secret SHALL hold a locked-period backup password.

#### Scenario: A restore while locked

- **WHEN** a tenant-locked cell restores a snapshot onto a new volume
- **THEN** the backup password arrives on the tenant-lock key channel, and no cluster Secret ever holds it

### Requirement: Each derivation has its own label

For the tenant lock, every key that the client or the node agent derives SHALL use HKDF with its own label: the client for each wrap, check, key-check, sign-in, ceremony and escrow key, the node agent for the content keys. The info field SHALL hold the label, the cell ID and the key version. For a code's sign-in key pair, it SHALL hold the label, the account ID and the code-key version instead. No derivation SHALL take a TOTP seed or a TOTP code as input.

#### Scenario: Labels in the client build

- **WHEN** the client's derivation table is checked
- **THEN** every label is distinct, every info field holds the cell ID and key version, except a code's sign-in key, whose info field holds the account ID and code-key version, and no derivation lists a TOTP seed or code among its inputs

#### Scenario: Labels in the node agent build

- **WHEN** the node agent's content-key derivations are checked
- **THEN** each uses a content label that no client label shares, and its info field holds the cell ID and key version

### Requirement: Enrolment warns about untested passkey providers

Enrolment SHALL accept any PRF authenticator that passes the double enrolment unlock and the key-check value, unless the deny list matches it. The tested list SHALL be deployment configuration read at run time, never a code constant. Each entry SHALL record the AAGUID, the provider, whether it is a security key and the browsers it was tested with. An authenticator not on the tested list SHALL get a warning that it is untested and that the recovery code is the backup.

#### Scenario: An untested provider

- **WHEN** a tenant enrols a PRF passkey whose AAGUID is not on the tested list, and it passes the double unlock and the key-check value
- **THEN** enrolment accepts it, and the tenant sees that it is untested and that the recovery code is the backup

#### Scenario: A provider marked tested by configuration

- **WHEN** the deployment adds a provider's AAGUID to the tested list
- **THEN** enrolment shows that provider's passkeys as tested without a code change

### Requirement: A provider is marked tested only after qualification

A provider SHALL join the tested list only after qualification with a named browser on real devices: an enrolment, an unlock that checks the key-check value, and a non-zero AAGUID. For a synced provider, qualification SHALL also unlock from a second device, because one device's PRF output is not proof of another's.

#### Scenario: A synced provider without a second-device unlock

- **WHEN** a synced provider has passed enrolment and unlock on one device only
- **THEN** its AAGUID stays off the tested list

### Requirement: A deny list refuses known-bad passkey cases

Enrolment SHALL refuse an authenticator that the deny list matches. The deny list SHALL be deployment configuration whose entries match an AAGUID, attachment, transport set, browser or combination. Until hybrid PRF qualifies, it SHALL refuse a `cross-platform` registration whose transports include `hybrid` or none of `usb`, `nfc` and `ble`. An untested security key over `usb`, `nfc` or `ble` SHALL get the untested warning. An unlock that fails to open a wrap SHALL change no wrap.

#### Scenario: A phone passkey reached through a QR code

- **WHEN** a tenant enrols from a computer with a phone passkey, and the registration reports a `cross-platform` attachment with `hybrid` among its transports
- **THEN** enrolment refuses it and tells the tenant to enrol on the phone itself or with a security key

#### Scenario: A synced passkey enrolled on the device itself

- **WHEN** a tenant enrols on a phone a passkey that the phone holds, and the registration reports a `platform` attachment with `hybrid` among its transports
- **THEN** enrolment accepts it after the double unlock and the key-check value pass

#### Scenario: An untested security key

- **WHEN** a tenant enrols a USB security key whose AAGUID is not on the tested list
- **THEN** enrolment accepts it after the double unlock and the key-check value pass, with the untested warning

### Requirement: A recovery code is mandatory

Every tenant-locked cell SHALL have one recovery-code wrap. The client SHALL offer the recovery code in two formats, a downloadable file and a text to print or copy, and SHALL verify the saved code before the lock turns on. The platform SHALL accept a code for an unlock or a custody change only inside a signed-in owner session. The platform SHALL NOT remove the last recovery-code wrap.

#### Scenario: All passkeys lost

- **WHEN** a tenant who lost every passkey recovers the account, enrols a new sign-in passkey, unlocks with the recovery code, and adds a wrap for the new passkey
- **THEN** the cell unlocks and serves, and the new passkey wrap is added with the unwrap ceremony

#### Scenario: A lock without a confirmed recovery code

- **WHEN** a tenant tries to turn the lock on without confirming the saved recovery code
- **THEN** the lock stays off, and the cell stays in standard mode

#### Scenario: Removing the only recovery-code wrap

- **WHEN** an owner asks to remove the recovery-code wrap without replacing the recovery code
- **THEN** the platform refuses, and the wrap stays

### Requirement: A contact code is optional

The tenant MAY issue one contact code, a second copy of the recovery power that a trusted person holds and gives back to the tenant. The contact code SHALL follow the recovery code's generation and wrap rules and SHALL have the same power. Before it is issued, the product SHALL say that anyone with a code and access to the tenant's email can sign in as the tenant and read the vault.

#### Scenario: The tenant uses the contact code

- **WHEN** the trusted person gives the contact code back, and the tenant recovers the account with it and the tenant's mailbox, then unlocks
- **THEN** the cell unlocks, as it would with the recovery code

#### Scenario: The contact code without the mailbox

- **WHEN** someone presents the contact code without proof of control of the tenant's email
- **THEN** account recovery refuses, and no session is issued

### Requirement: A changed code is minted anew

Replacing a code SHALL mint the new code and revoke the old code's sign-in public key in the same operation. Removing the contact code SHALL revoke its sign-in public key in the same operation. A re-key SHALL mint a new recovery code, and a new contact code if one existed, and SHALL revoke the old codes' sign-in public keys. Each code SHALL have its own key ID and code-key version.

#### Scenario: Replacing the recovery code

- **WHEN** an owner replaces the recovery code with the unwrap ceremony
- **THEN** the new code wraps the cell root key, and the old code no longer recovers the account

#### Scenario: Codes after a re-key

- **WHEN** a re-key completes
- **THEN** the owner holds new codes for the new cell, and no old code recovers the account or opens a wrap of the new cell

### Requirement: Sign-in recovers the account with a code and the mailbox

The sign-in capability SHALL recover an account with the recovery code or the contact code, together with proof of control of the account's email, and without the lost passkey or any operator-held key. Sign-in SHALL return the account ID and the code-key version only after the mailbox proof. The client SHALL sign a one-use sign-in challenge with the code's sign-in key pair. Sign-in SHALL hold no value derived from a code except that code's public key. TOTP SHALL NOT be needed for recovery.

#### Scenario: Account recovery after every passkey is lost

- **WHEN** an owner whose passkeys are all lost presents a signature from the recovery code's sign-in key and proves control of the account's email
- **THEN** the owner reaches a signed-in owner session without a passkey and without any operator-held key

#### Scenario: Recovery for an account without a cell

- **WHEN** an owner whose account has no cell recovers it with the recovery code and the mailbox
- **THEN** the client derives the sign-in key from the account ID and the code-key version that sign-in returned after the mailbox proof, and recovery succeeds

#### Scenario: The stored sign-in key

- **WHEN** the operator holds a code's sign-in public key and every stored wrap
- **THEN** no wrap opens with the public key, and checking a guessed code against it means a search of the code's 128 random bits

### Requirement: An emailed code alone signs in only without a second factor

The sign-in capability SHALL give an owner session for an emailed code alone only when the account has no passkey and no TOTP. Once either exists, sign-in SHALL also need the passkey or a current TOTP check. A lost factor SHALL go through account recovery, which needs a code and the mailbox.

#### Scenario: Emailed code with a passkey enrolled

- **WHEN** someone enters a valid emailed code for an account that has a passkey, without the passkey or a TOTP check
- **THEN** sign-in gives no session, and the reply names the passkey, TOTP and account recovery

#### Scenario: Emailed code with no second factor

- **WHEN** someone enters a valid emailed code for an account with no passkey and no TOTP
- **THEN** sign-in gives an owner session, as the privacy disclosures state

### Requirement: Custody ceremonies notify the owner

Each operation that an unwrap ceremony authorises SHALL take effect at once. Leaving the lock, wrap and code changes, an owner export and re-keying by ceremony SHALL notify the owner by email, in Home and in the cell's replies to assistants. The deletion email SHALL announce a deletion. A sign-in factor change in Home SHALL send the sign-in notice for the factor added or removed.

#### Scenario: A ceremony with a stolen passkey

- **WHEN** someone with a stolen passkey completes an unwrap ceremony and enrols a new wrap
- **THEN** the wrap is added at once, and the owner receives the notice in all three channels

#### Scenario: A deletion is announced by its own email

- **WHEN** a locked cell is deleted under a ceremony or through a matured wait
- **THEN** the account deletion email announces it, and the platform sends no lock notice for the deletion

### Requirement: Account recovery revokes sign-in and keeps wraps

An account recovery SHALL revoke every sign-in passkey, remove any enrolled TOTP, and end every session of the account. It SHALL NOT remove any wrap; only an unwrap ceremony SHALL remove a wrap. From a recovery until the owner enrols a new sign-in passkey or TOTP, no session of the account SHALL reach a cell, whatever sign-in method started it.

#### Scenario: Emailed-code session after recovery

- **WHEN** an owner recovers the account, signs out and signs in again with an emailed code alone before enrolling a new sign-in passkey or TOTP
- **THEN** the session reaches no cell, and Home asks for the enrolment first

#### Scenario: Unlock after recovery

- **WHEN** an owner recovers the account and tries to unlock or read a cell before enrolling a new sign-in passkey or TOTP
- **THEN** the request is refused, and the reply names both enrolments

#### Scenario: TOTP after recovery

- **WHEN** an owner with TOTP enrolled recovers the account
- **THEN** the TOTP enrolment is removed, and the owner enrols a new passkey or TOTP before reaching a cell, then unlocks

#### Scenario: Wraps survive recovery

- **WHEN** an account recovery revokes the owner's sign-in passkeys
- **THEN** every wrap of the cell, the old passkeys' wraps included, stays until an unwrap ceremony removes it

### Requirement: Authenticator apps are optional and hold no key

The sign-in capability SHALL let the owner enrol an authenticator app (TOTP) as a second sign-in factor. TOTP SHALL be optional: Home SHALL recommend it at sign-up and at lock turn-on, naming the emailed-code takeover path, and SHALL let the owner skip it. With TOTP enrolled, a current TOTP check SHALL gate every unlock and unwrap; a wait's cancel SHALL ask no further code. Account recovery SHALL remove an enrolled TOTP. No derivation SHALL take a TOTP seed or a TOTP code as input.

#### Scenario: Owner without TOTP

- **WHEN** an owner skips TOTP at sign-up and when turning on the lock
- **THEN** sign-in, the lock and every unlock work without it, and Home shows the recommendation again on the security page

#### Scenario: Unlock with TOTP enrolled

- **WHEN** an owner with TOTP enrolled starts an unlock ceremony without a current TOTP check
- **THEN** the unlock is refused before any wrap is served, and the reply asks for the authenticator code

#### Scenario: Cancelling a wait with TOTP enrolled

- **WHEN** an owner with TOTP enrolled cancels a live wait
- **THEN** the unwrap step serves a wrap only after a current TOTP code, unless the browser already holds the root
- **AND** the cancel request carries the ceremony proof and no TOTP code

#### Scenario: Derivation inputs

- **WHEN** the client's derivation table is checked
- **THEN** no wrap key, sign-in key, ceremony key or escrow recipient takes a TOTP seed or a TOTP code as input

### Requirement: A locked authenticator app needs two consecutive codes

While the authenticator app is locked after failed codes, the tenant lock's app checks (every app check of a lock ceremony, and Home's factor changes) SHALL accept only the app's current and next codes, and a pass SHALL clear the app's lock. Wrong pairs SHALL count toward a limit of 30 tries an hour for each owner session. Sign-in, the session's factor check and the wait start SHALL still refuse a locked app.

#### Scenario: A locked app needs two consecutive codes

- **WHEN** a session holder has spent the app's failed codes and locked it, and the owner unwraps to cancel a live wait
- **THEN** the unwrap step refuses one code and accepts the app's current and next codes, and that pass clears the app's lock
- **AND** a browser that already holds the unwrapped root signs the cancel without the unwrap step, and the cancel goes through

#### Scenario: A locked app at set-up

- **WHEN** the app is locked after failed codes and the owner, with the lock still off, enrols the first wrap or turns the lock on
- **THEN** the step accepts the app's current and next codes, and refuses one code

#### Scenario: Guessing pairs is bounded

- **WHEN** a session holder sends wrong pairs for a locked app
- **THEN** the platform refuses every pair after the 30th within an hour in that session, and compares none of them
- **AND** the owner's own session still passes with the right pair

### Requirement: An owner who lost only the app device removes it through a notified wait

Under the tenant lock, an owner with no code who fails the app check SHALL be able to remove the app through a notified wait of the other waits' length. Its start and its use SHALL need a passkey check and a fresh emailed code. Its notices SHALL name the removal. Any unwrap ceremony SHALL cancel it. A tenant SHALL have one live removal wait at most, beside any other wait. Locking the cell SHALL NOT end it; deleting the cell SHALL. It SHALL lapse after as long as it waited.

#### Scenario: The owner who lost only the app device

- **WHEN** an owner under the tenant lock who lost the app device, holds no code and still has a sign-in passkey asks to remove the app
- **THEN** the platform starts the notified wait for that removal, after a passkey check and a fresh emailed code, and the notices name the app's removal
- **AND** the cell locking does not end that wait, and once it matures, using it with the start checks again removes the app

#### Scenario: A ceremony cancels the removal wait

- **WHEN** a passkey, password or code unwrap ceremony completes while the app's removal wait is live
- **THEN** the wait ends, and the app stays

### Requirement: Custody changes need an unwrap ceremony

These operations SHALL need a fresh owner session and an unwrap ceremony: leaving the lock, enrolling a wrap, removing a wrap, replacing or removing a code, an owner export of a tenant-locked cell, deleting a tenant-locked cell, and re-keying. The only exception SHALL be the notified wait, for an owner export, deletion or re-key by an owner with no secret left. Leaving the lock has no exception.

#### Scenario: An owner session without a secret

- **WHEN** an attacker with a fresh owner session and no unlock method or code asks to leave the lock, change a wrap or code, export, delete or re-key
- **THEN** the platform refuses each request, and the cell's mode, wraps and data stay unchanged

#### Scenario: The owner leaves the lock

- **WHEN** the owner of an unlocked cell completes the unwrap ceremony and asks to leave the lock
- **THEN** the vault moves to a new standard-mode cell, the old locked cell is deleted, and the platform never holds a wrap of the old root

### Requirement: Sign-in factor changes under the lock need an unwrap ceremony

While the tenant lock is on, an owner session's sign-in factor changes in Home (removing a passkey or the app, confirming an app) SHALL need the unwrap ceremony's proof in place of the recent factor check, except the app's removal through its notified wait. If an app is confirmed, immediate removal SHALL need the app check after the proof. A passkey revoke SHALL NOT remove the last working unlock method. With the lock off, the recent factor check SHALL apply and no proof SHALL replace it.

#### Scenario: A stolen passkey under the lock

- **WHEN** an attacker with a session and a stolen sign-in passkey that holds no wrap on the cell asks, under the tenant lock, to remove the owner's app or another passkey, or to confirm an app of their own
- **THEN** the platform refuses each change at once, and the account's factors stay unchanged
- **AND** with the mailbox, which an email change under only the session's factor check can also move, the attacker can start the app's notified removal wait, which any ceremony cancels, besides the waits that the no-secret wait requirement already allows

#### Scenario: The owner removes a factor under the lock

- **WHEN** the owner unlocks the cell in Home and removes a passkey or the authenticator app
- **THEN** the removal carries the ceremony proof for that operation, and the app code when the account has a confirmed app, and succeeds
- **AND** the owner receives the factor-removed notice

#### Scenario: The passkey of the last unlock method

- **WHEN** the owner asks under the tenant lock to remove the sign-in passkey whose wrap is the cell's last working unlock method
- **THEN** the platform refuses, and the passkey and its wrap stay

#### Scenario: A recovery session adds its first factor

- **WHEN** a recovery session under the tenant lock confirms an authenticator app
- **THEN** the platform asks for the recovery checks, not a ceremony proof

#### Scenario: A proof with the lock off

- **WHEN** the tenant lock is off and a session holder sends a removal with a proof signed by a ceremony key that the session registered itself
- **THEN** the platform asks for the recent factor check, and nothing is removed

### Requirement: An unwrap ceremony proves the cell root key

In an unwrap ceremony, the client SHALL unwrap the cell root key with a passkey's PRF output, the unlock password or a code, then sign the operation's one-use challenge with the ceremony key pair that HKDF derives from that root. The signature SHALL bind the cell ID, the session, the operation and a hash of its arguments. The platform SHALL store only the public key, hold each challenge by digest, accept it once, and refuse the operation unless the signature verifies.

#### Scenario: A set-up operation's challenge

- **WHEN** the client registers the ceremony key, asks for the first tenant-locked statement, or enrols or removes a wrap
- **THEN** it signs a challenge that the platform issued: 32 random bytes, bound before issue to the tenant, the session, the cell, the operation and the argument hash
- **AND** the platform accepts the challenge once, within 5 minutes of its issue
- **AND** the platform refuses the proof's issue time more than 60 seconds ahead of its own clock, as for a client-chosen challenge, so the browser signs on the server's clock

#### Scenario: A client-chosen challenge

- **WHEN** the client signs any other ceremony operation, such as an owner export or deletion of a locked cell, or the cancel of a wait
- **THEN** the client chooses 32 random bytes and signs them with an issue time and an expiry at most 300 seconds later
- **AND** the platform refuses an issue time more than 60 seconds ahead of its own clock, and accepts the bytes once before the expiry

#### Scenario: A device clock that runs fast

- **WHEN** the owner's device clock runs several minutes ahead and the owner signs a client-chosen challenge
- **THEN** the browser takes the issue time from the server's time in the lock status plus the time elapsed on the device, and the platform accepts the proof
- **AND** the browser signs every lock proof this way, platform-issued or client-chosen

#### Scenario: A replayed ceremony

- **WHEN** a signature from an earlier unwrap ceremony is presented again
- **THEN** the platform refuses it, because the challenge was for one use

#### Scenario: A ceremony for another operation

- **WHEN** a signature over a challenge for enrolling a wrap is presented to leave the lock, or with different arguments
- **THEN** the platform refuses it, because the challenge binds the operation and a hash of its arguments

### Requirement: A re-key moves the vault to a new cell

A re-key SHALL create a new tenant-locked cell under a new client-minted root with new codes, move the old cell's export into the new cell inside the platform, and verify the import. The browser SHALL carry no content, only the new root's wraps and the new codes. At cutover, one database transaction SHALL move the gateway's account-to-cell mapping to the new cell and mark the old cell for deletion. Before the tenant confirms, the product SHALL say that the old cell's backup history is lost.

#### Scenario: Re-key after a stolen code

- **WHEN** the owner of an unlocked cell completes the unwrap ceremony with a passkey and re-keys
- **THEN** the vault serves from a new cell under a new cell root key, and no wrap or code of the old cell opens it
- **AND** the old cell is marked for deletion only in the cutover transaction, after the import is verified

#### Scenario: The cutover keeps the lock readable

- **WHEN** the cutover transaction of a re-key marks the old cell `deleted`
- **THEN** the same transaction writes the new cell's lock record, so no moment exists in which the tenant's live cell reads as unlocked and a sign-in reset can start

#### Scenario: A failed import

- **WHEN** the import into the new cell fails verification
- **THEN** one transaction marks the new cell `deleted` and clears the re-key marker, and the old cell returns to its prior state, so a cell that was `read_only` stays `read_only`
- **AND** the tenant's service credentials stay valid, because the old cell is still not deleted
- **AND** the new cell's deletion signs its deletion grant and revokes the tenant's OAuth grants, as every cell deletion does

### Requirement: A re-key's cell deletions are ordinary deletions

Every cell that a re-key or a leave marks `deleted`, at cutover, on a failed import or when a reservation expires, SHALL be an ordinary cell deletion: it SHALL sign the cell's deletion grant and revoke the tenant's OAuth grants, token families and access tokens. Before the tenant confirms, the product SHALL say that every connected app must reconnect, even if the move fails or is abandoned.

#### Scenario: The cutover is an ordinary deletion

- **WHEN** the cutover transaction marks the old cell `deleted`
- **THEN** it signs the old cell's deletion grant and revokes the tenant's OAuth grants, token families and access tokens
- **AND** the tenant's service credentials keep working on the new cell

### Requirement: The old cell is read-only during a re-key

From the start of a re-key or a leave, the old cell SHALL be `read_only` with a re-key marker that records its prior state, and its refusal of a save SHALL say that a re-key is running and when to retry. The one-cell-per-tenant index SHALL exclude marked rows, so the new cell can exist beside the old one. A second partial unique index SHALL allow at most one marked, non-deleted cell per tenant.

#### Scenario: A save during the re-key

- **WHEN** an assistant saves to a cell that carries the re-key marker
- **THEN** the save is refused, and the reply says that a re-key is running and when to retry
- **AND** the save is never kept silently or lost without that reply

#### Scenario: Two cells for one tenant during a re-key

- **WHEN** the platform creates the new cell while the old cell carries the re-key marker
- **THEN** the one-cell-per-tenant index accepts the new row, and the account-to-cell mapping keeps naming the old cell until the cutover transaction

#### Scenario: A second re-key at once

- **WHEN** a tenant already has a marked cell and a second cell row would carry the marker
- **THEN** the second partial unique index refuses the row

### Requirement: A move archive opens only in the new cell

In a re-key and in a leave, the old cell SHALL encrypt the export to the new cell's verified import recipient, looked up by the new cell's ID, not through the account-to-cell mapping. Staging SHALL hold only ciphertext, and the browser SHALL carry no content.

#### Scenario: The stored archive

- **WHEN** anyone other than the new cell reads the staged archive of a move
- **THEN** it holds only ciphertext that only the new cell's import identity opens

### Requirement: The first tenant-locked statement needs registered keys

Substrate SHALL sign a cell's first tenant-locked mode statement only after the client registers the ceremony public key, with a signature by that key over its challenge, and registers each code's sign-in public key. The requirement "An unwrap ceremony proves the cell root key" sets how that challenge is issued.

#### Scenario: A lock without a registered ceremony key

- **WHEN** a request asks for a cell's first tenant-locked statement before the ceremony public key is registered with a valid signature
- **THEN** Substrate signs no statement, and the cell stays in standard mode

### Requirement: A re-key keeps only the ceremony's method

A re-key SHALL wrap the new root only with the passkey or method that performed its unwrap ceremony. After a ceremony with a code, it SHALL wrap the new root only with the unlock method enrolled during the re-key, plus the new codes. It SHALL revoke every other passkey through the sign-in capability's revoke operation and wrap none of them for the new cell. A re-key without a secret SHALL revoke every passkey. The owner SHALL enrol again the devices that they still hold.

#### Scenario: Re-key after a stolen passkey

- **WHEN** an owner whose second passkey was stolen re-keys with the unwrap ceremony of their first passkey
- **THEN** the stolen passkey is revoked at sign-in and has no wrap on the new cell, and only the first passkey unlocks the new cell

#### Scenario: Re-key with the recovery code

- **WHEN** an owner re-keys with the recovery code and enrols a new passkey during the re-key
- **THEN** the new root has wraps only for that passkey and the new codes, and no old passkey or password opens it

#### Scenario: Passkeys after a re-key without a secret

- **WHEN** a re-key without a secret completes after the wait
- **THEN** every earlier passkey is revoked at sign-in, and only the unlock method that the owner enrolled for the new cell unlocks it

### Requirement: Turning the lock on proves the mailbox

Turning the lock on for any cell SHALL need, in the request for the first tenant-locked statement, an emailed code that the owner passed in that owner session within 10 minutes and has not used before, and a current authenticator-app code when the account has a confirmed app. The emailed code that signed the session in SHALL NOT count. The lock SHALL NOT need a passkey check. The platform SHALL notify the owner by email and in Home when the lock turns on.

#### Scenario: Enabling the lock without the emailed code

- **WHEN** an owner session asks to enable the lock on a standard cell without entering a fresh emailed code
- **THEN** the lock stays off, and the cell stays in standard mode

#### Scenario: The sign-in code does not count

- **WHEN** an owner signed in with an emailed code and asks at once to enable the lock
- **THEN** the platform refuses until the owner passes a new emailed code in that session

#### Scenario: An emailed code enables the lock once

- **WHEN** an owner's fresh emailed code has turned the lock on, or is older than 10 minutes
- **THEN** a further request to turn the lock on needs a new emailed code

#### Scenario: An account with an authenticator app

- **WHEN** the account has a confirmed authenticator app and the request carries no app code, a wrong one, or only one code while the app is locked after failed codes
- **THEN** the lock stays off

#### Scenario: Notice of a new lock

- **WHEN** the lock turns on for a cell
- **THEN** the owner receives a notice by email and in Home

### Requirement: Sign-in changes read the live cell's lock

The sign-in reset, the refusal of code-key changes and Home's sign-in factors card SHALL read the lock of the tenant's live cell. The sign-in reset SHALL NOT start or finish while that lock is on.

#### Scenario: A deleted locked cell no longer counts as locked

- **WHEN** a tenant's locked cell is deleted and its lock record remains
- **THEN** the sign-in reset, the refusal of code-key changes and Home's sign-in factors card read only the tenant's live cell's lock, so the deleted cell's record does not count

#### Scenario: A sign-in reset waits when the lock turns on

- **WHEN** a sign-in reset is waiting when the lock turns on
- **THEN** the reset cannot finish while the lock is on, and Home says so
- **AND** an attempt to finish it cancels it, and Home names the tenant lock as the reason

### Requirement: An owner with no secret left waits for notice

A re-key, owner export or deletion of a locked cell without any secret SHALL run only after a wait: 7 days by default, never under 3 days. Starting the wait and using it SHALL each need a fresh emailed code, and a passkey or authenticator-app check when the account holds either. A matured wait SHALL lapse once matured as long as it was waiting. Any unwrap ceremony SHALL cancel a live wait. The platform SHALL notify the owner by email, in Home and in the cell's replies.

#### Scenario: The states of a wait

- **WHEN** a wait starts
- **THEN** it is waiting until its due time, and matured from its due time until it is used, cancelled or lapses
- **AND** it is live while it is waiting or matured
- **AND** it is matured by the clock alone, whether or not the platform's sweep has marked it

#### Scenario: Re-key without a secret after the wait

- **WHEN** the owner of an unlocked cell who lost every unlock method and code requests a re-key, and the wait matures with no unwrap ceremony
- **THEN** the running cell provides the export, the owner's client mints a new root and new codes, and the vault moves to the new cell

#### Scenario: Notice of a live wait

- **WHEN** a request without a secret starts the wait
- **THEN** the owner receives an email and a notice in Home when the wait starts, and again when the platform's sweep marks it after its due time
- **AND** the cell's replies to assistants carry the notice on every request while the wait is live

#### Scenario: The notices name the operation

- **WHEN** the platform sends a wait's email, Home notice or reply notice
- **THEN** the notice names the operation that the wait is for: export, deletion or re-key

#### Scenario: The real owner cancels

- **WHEN** a passkey, password or code unwrap ceremony completes while the wait is waiting
- **THEN** the wait is cancelled, and the cell keeps its root, wraps and data

#### Scenario: The cancel request needs only the ceremony proof

- **WHEN** the owner of an account with a confirmed authenticator app has unwrapped the root, which needed the app code, and sends the cancel with no app code
- **THEN** the platform cancels the wait, because a cancel can only stop an operation, never run one

#### Scenario: The reply notice outlasts the use

- **WHEN** an owner's matured wait is used for an export
- **THEN** the cell's replies carry the notice on every request for the configured hours after the use, 72 by default

#### Scenario: A use before the sweep

- **WHEN** an owner uses a matured wait for an export or a re-key before the platform's sweep has marked it
- **THEN** the owner receives the use notice only, which announces the use, and the sweep never sends its notice for that wait

#### Scenario: A session cookie cannot use a matured wait

- **WHEN** a thief who holds only an owner session cookie tries to use a matured wait to export the vault
- **THEN** the platform refuses, because using a matured wait needs the start checks again

#### Scenario: A matured wait is used once

- **WHEN** an owner has used a matured wait for one export
- **THEN** a further export, deletion or re-key without a secret needs a new wait

#### Scenario: A matured wait lapses after as long as it waited

- **WHEN** a wait that was waiting for 7 days has been matured for 7 more days without a use
- **THEN** the wait lapses, and an export, deletion or re-key without a secret needs a new wait

#### Scenario: The real owner cancels after maturity

- **WHEN** a passkey, password or code unwrap ceremony completes after the wait has matured and before it is used
- **THEN** the wait is cancelled

#### Scenario: The cell locks while the wait is live

- **WHEN** the cell locks while an export, deletion or re-key wait is live
- **THEN** the wait ends, and an owner with no secret left cannot unlock the cell, so the vault is lost

#### Scenario: The cell locks after a use, before the re-key's export completes

- **WHEN** an owner has used a matured wait for a re-key, and the cell locks before the re-key's export completes
- **THEN** the re-key stops, and an owner with no secret left cannot unlock the cell, so the vault is lost

#### Scenario: The cell of a live wait is deleted

- **WHEN** the cell of a live wait is deleted, by any path
- **THEN** the wait ends in the same transaction
- **AND** the owner can start a new wait for a later locked cell

#### Scenario: No live locked cell

- **WHEN** the tenant has no live locked cell, for example after its locked cell was deleted or while it runs a standard cell
- **THEN** an owner export or deletion needs neither an unwrap ceremony nor a wait, and subscription state does not block either
- **AND** the platform answers a request to start a wait that no wait is needed

#### Scenario: An owner who lost only the passkey device

- **WHEN** an owner loses the passkey device that held the only sign-in factor, and keeps the recovery code
- **THEN** that owner signs in again through account recovery with the code, which the lock does not gate, and the recovery-code wrap unlocks the cell

#### Scenario: An owner who can use no sign-in factor and holds no code

- **WHEN** the account holds a sign-in factor, the owner can use none of them because each device is lost or the app is locked, and the owner holds no recovery or contact code
- **THEN** that owner cannot start the wait, because starting it needs a passkey or app check
- **AND** that owner cannot sign in again, because account recovery needs a code and the sign-in reset cannot start while the lock is on, so the vault is lost
- **AND** Home's page for an owner who lost every unlock method says that the request cannot start and the vault is lost

#### Scenario: An app-only owner loses the app device

- **WHEN** an owner who signs in with an authenticator app only and unlocks with a password loses the app device, the recovery code and any contact code
- **THEN** the dead end above applies, and the vault is lost

#### Scenario: A locked app outside the lock's checks

- **WHEN** a session holder spends the app's failed codes and locks it
- **THEN** sign-in, the session's factor check and the wait start refuse the app, while the lock's own checks accept two consecutive codes

#### Scenario: The lock-enable flow warns about losing every usable sign-in factor

- **WHEN** an owner turns the lock on
- **THEN** the flow says that an owner who loses the only passkey device signs in again with the recovery code
- **AND** it says that an owner who can use none of the account's sign-in factors and holds no code cannot start a request and loses the vault, and that a second passkey or an authenticator app on another device avoids this
- **AND** while the lock is on, Home's sign-in recommendation shows the same line, whichever factors the account holds

### Requirement: A locked cell refuses saves and tells the owner

While a tenant-locked cell is `locking` or `locked`, the gateway SHALL refuse a save and SHALL NOT queue it in plaintext. The reply SHALL lead with a sentence that the assistant can repeat to the owner: memory is locked, the save was not kept, and the unlock link. The control plane SHALL email the owner, without content, when the cell locks and again after 24 hours locked.

#### Scenario: A save while locked

- **WHEN** an assistant saves to a locked cell
- **THEN** the reply leads with a sentence that says memory is locked, the save was not kept, and where to unlock
- **AND** no copy of the save is stored anywhere

#### Scenario: The lock state is unknown

- **WHEN** cellctl has lost the node or the agent, so the cell's lock state is unknown
- **THEN** the gateway forwards the request and lets the cell answer, with its ordinary unavailable reply if the cell does not, and queues no save in plaintext

#### Scenario: A cell stays locked for a day

- **WHEN** a tenant-locked cell stays locked for 24 hours
- **THEN** the owner has received two content-free emails, one at the lock and one after 24 hours
