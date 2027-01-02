## ADDED Requirements

### Requirement: Single-host writer coordination

Evermatter SHALL coordinate a vault's writers only on the one machine that owns the vault. Other machines reach the vault through that machine's connector. Without writer-lease coordination configured, reads and writes SHALL behave as they did before coordination existed. A coordinated service SHALL use a stable vault identifier and a unique replica identifier when it requests authority to mutate the vault.

#### Scenario: Uncoordinated installation

- **WHEN** no writer-lease coordinator is configured
- **THEN** reads and writes behave as they did before writer-lease coordination existed

#### Scenario: Coordinated service starts

- **WHEN** the single-host topology, a loopback coordinator URL, a vault identifier and a replica identifier are configured
- **THEN** the service participates in writer-lease coordination for that vault

### Requirement: Single-host coordinator origin

`EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host` SHALL be the one coordinated deployment mode. It SHALL require a configured credential-free literal loopback HTTP coordinator origin. Other URL components, hostname aliases and non-loopback addresses SHALL refuse configuration. Coordinator requests SHALL bypass proxies and SHALL NOT follow a redirect to another origin.

#### Scenario: Single-host cannot silently become remote authority

- **WHEN** single-host configuration supplies a remote or credential-bearing origin, or the coordinator redirects to another origin
- **THEN** configuration or the coordinator request refuses before contacting that other authority

### Requirement: A configuration for several machines refuses at start

A coordinator URL without the topology, or the topology `multi-host`, SHALL refuse with `WRITER_LEASE_MULTI_HOST_UNSUPPORTED` when the service or a command reads its lease settings, before it requests a lease. A standby worker SHALL refuse when it starts, not at promotion. The refusal SHALL name `EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host` with a loopback `EVERMATTER_WRITER_LEASE_URL` on the owning machine, and the connector for every other machine.

#### Scenario: A configuration for several machines refuses at start

- **WHEN** a service starts with a coordinator URL and no topology, or with the topology `multi-host`
- **THEN** it refuses to start with `WRITER_LEASE_MULTI_HOST_UNSUPPORTED`
- **AND** the refusal names `EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host` with a loopback `EVERMATTER_WRITER_LEASE_URL` on the owning machine, and the connector for every other machine
- **AND** it says to stop every writer, let file sync finish and verify that the owner holds every writer's committed history before switching
- **AND** it points to the deployment procedure for switching the connector
- **AND** it requests no lease and changes no vault byte

#### Scenario: A standby worker refuses before it warms

- **WHEN** a standby worker starts with a coordinator URL and no topology, or with the topology `multi-host`
- **THEN** it refuses with `WRITER_LEASE_MULTI_HOST_UNSUPPORTED` before it warms, while the previous worker still serves

### Requirement: Single-host session authority

Single-host coordination SHALL preserve the existing local session authority, FastMCP OAuth storage, signing key and identity when no shared OAuth storage URL is configured. An explicit shared OAuth storage URL SHALL retain its existing selection and validation.

#### Scenario: Existing local sessions survive single-host coordination

- **WHEN** one managed service enables single-host coordination on a literal loopback origin and rebuilds its authentication provider
- **THEN** its existing durable sessions and OAuth client registrations remain usable in their original storage
- **AND** existing revocation and identity checks remain in force

### Requirement: Single-host doctor

Doctor SHALL check the lease settings and the local coordinator, and SHALL require shared-auth checks only when shared OAuth storage is configured. Invalid configuration SHALL remain visible as a failure. Doctor SHALL verify coordinator bearer enforcement through authenticated and credential-free native lease status requests.

#### Scenario: Single-host doctor

- **WHEN** doctor probes a valid single-host deployment without shared OAuth storage
- **THEN** it checks the local coordinator and lease settings without requiring a shared auth service
- **AND** authenticated lease status succeeds and credential-free lease status returns native HTTP 401
- **AND** anonymous success, another HTTP status, or unavailable transport fails the diagnostic visibly

### Requirement: Exactly one active writer

The coordinator SHALL grant at most one unexpired writer lease for a vault at a time. Only the process holding the current lease SHALL execute mutations. A follower MAY serve reads only where the vault's read admission permits them. For a store-mode vault, only the state root holding the standing claim SHALL serve its pages. A second root SHALL NOT serve the Markdown projection as a follower.

#### Scenario: Two processes request authority

- **WHEN** two processes concurrently request the writer lease for the same vault
- **THEN** at most one receives writer authority and the other remains a follower subject to read admission

#### Scenario: Independent vaults

- **WHEN** processes request leases for different vault identifiers
- **THEN** the leases do not block one another

### Requirement: Lease lifecycle and automatic takeover

The active writer SHALL renew its bounded lease before expiry. Another process on the owning machine, such as a restarted service or a service on another state root that shares the coordinator, SHALL be able to acquire the lease after the previous lease expires or is explicitly released.

#### Scenario: Healthy writer renews

- **WHEN** the active writer renews before the lease deadline
- **THEN** it remains the writer and the lease deadline advances

#### Scenario: Writer disappears

- **WHEN** the active writer stops renewing and its lease expires
- **THEN** another process can acquire a new lease and become writer

#### Scenario: Graceful shutdown

- **WHEN** the active writer explicitly releases its lease
- **THEN** another process can acquire immediately

### Requirement: Stale-writer fencing

Every successful acquisition SHALL return a monotonically increasing fencing token for that vault. A process SHALL validate current lease ownership at the mutation boundary and SHALL refuse a mutation when its token or ownership is stale.

#### Scenario: Former writer returns after takeover

- **WHEN** a former writer attempts a mutation after another process acquired a newer lease
- **THEN** the former writer is rejected before the mutation leaf executes

### Requirement: Uniform mutation gate

Every command declared as write-capable in the shared command registry SHALL pass through the same lease gate on MCP, REST, and CLI surfaces before its leaf executes. Read-only commands SHALL not require a lease.

#### Scenario: Follower invokes a write through any surface

- **WHEN** a follower invokes a registry command whose write metadata is true through MCP, REST, or CLI
- **THEN** Evermatter rejects it before calling the command leaf with a stable `WRITER_LEASE_REQUIRED` error

#### Scenario: Follower invokes a read

- **WHEN** a follower invokes a read-only command
- **THEN** Evermatter executes it without acquiring writer authority

### Requirement: Fail-closed mutations and available reads

When coordination is enabled and the coordinator cannot authoritatively confirm ownership, Evermatter SHALL fail closed for mutations while continuing to serve local reads.

#### Scenario: Coordinator is unreachable

- **WHEN** a mutation is requested while the coordinator is unreachable
- **THEN** Evermatter rejects it with a stable `WRITER_COORDINATOR_UNAVAILABLE` error and does not execute the leaf

#### Scenario: Read during coordinator outage

- **WHEN** a read-only command is requested while the coordinator is unreachable
- **THEN** Evermatter serves the read from the local vault

### Requirement: Role and lease health visibility

Evermatter SHALL expose machine-readable coordination status containing whether coordination is enabled, the local role, vault and replica identifiers, current holder, lease expiry, fencing token, and coordinator health without exposing vault content or coordinator credentials.

#### Scenario: Operator checks a follower

- **WHEN** coordination status is requested on a healthy follower
- **THEN** the response identifies the current writer and reports the local role as `follower`

#### Scenario: Operator checks an uncoordinated instance

- **WHEN** status is requested without coordination configured
- **THEN** the response reports coordination disabled and the local role as `standalone`

### Requirement: Provider-neutral coordinator contract

The lease client SHALL communicate through a documented HTTP JSON contract that the shipped coordinator or another strongly consistent service on the owning machine can implement. Requests SHALL authenticate when a token is configured, and the contract SHALL exchange coordination metadata only, never vault content.

#### Scenario: Self-hosted coordinator

- **WHEN** an operator supplies a compatible coordinator on the owning machine's loopback origin and its credentials
- **THEN** Evermatter coordinates writers without depending on a specific cloud provider

### Requirement: Store mode requires a single-host coordinator

A vault in store mode keeps its pages in the collection store, whose capability fence, head exchange and takeover live in the coordinator. It SHALL be served or activated only under a single-host coordinator: a configured one, or the vault's own. The service and the activation command SHALL read this answer from one check. Coordination SHALL reuse the existing lease, fence, and store-head protocol without changing governance, deadlines, or supported-reader admission.

#### Scenario: Store mode refuses a configuration for several machines

- **GIVEN** a vault is in store mode or is about to enter it
- **WHEN** the writer-lease settings name a coordinator URL without a topology, or the topology `multi-host`
- **THEN** the service refuses to start the vault and the activation command refuses, each with `WRITER_LEASE_MULTI_HOST_UNSUPPORTED` naming `EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host` with a loopback `EVERMATTER_WRITER_LEASE_URL`
- **AND** no vault byte changes

#### Scenario: Store mode refuses an install with no coordinator

- **GIVEN** a vault is in store mode or is about to enter it
- **WHEN** no writer-lease coordinator is configured in the process environment, and the vault has none of its own
- **THEN** the service refuses to start the vault and the activation command refuses, each with `COLLECTION_STORE_COORDINATION_REQUIRED`

### Requirement: A new local vault has its own coordinator

On Linux, the commands that create a vault for a person SHALL create it in store mode without a lease setting. Only they, and the owner's release of a store claim, SHALL make the vault's coordinator database, in its state directory, with a random vault identifier that the store fence records. Each local process that opens the vault SHALL serve that database on loopback and serve the store. A process whose environment names a coordinator SHALL start none.

#### Scenario: A new vault without lease settings

- **WHEN** a person runs `evermatter init` in an environment with no lease setting, then starts a server, saves, stops it and starts it again
- **THEN** the vault is in store mode from its creation, the save succeeds and the restarted server reads it

#### Scenario: A command saves with no server running

- **WHEN** no server runs, and a person saves with a one-off command or in the terminal UI
- **THEN** the save succeeds, and the next process can write

#### Scenario: A new vault stays on files

- **WHEN** a creating command cannot put the new vault in store mode, or runs on another platform than Linux without a configured coordinator
- **THEN** it creates the vault on files and says so in one sentence with the reason
- **AND** where a deleted vault left its store behind for that folder, it creates nothing and says so, whichever coordinator guards that store

#### Scenario: Another coordinator is configured later

- **WHEN** the settings name a coordinator that does not serve the vault's own database, or name another vault identifier
- **THEN** the service refuses to start with `VAULT_STORE_OTHER_COORDINATOR`, which names the database and the vault identifier to use
- **AND** no vault byte changes

#### Scenario: A creating command ends before the vault is in the store

- **WHEN** `evermatter init` is killed after it made the coordinator database, and the person runs it again
- **THEN** it refuses and names one command, and that command puts the vault in the store under the same vault identifier

#### Scenario: One lease database serves several vaults

- **WHEN** a lease database holds the store fences of several vaults
- **THEN** a process answers for the vault that the database was made for, or else for the configured vault identifier
- **AND** where neither decides, it refuses and names the identifiers

### Requirement: A vault with its own coordinator follows its folder

The coordinator database SHALL record the folder that the vault was last opened in. A process whose folder has its store claim in another state directory of the same computer SHALL take that state over only when no other has the claim, its recorded folder no longer holds this vault, no process holds its lease, its store is whole, and the found folder holds the store's last saves. Otherwise it SHALL refuse and name the owner's command that releases the claim.

#### Scenario: The vault's folder is renamed

- **WHEN** a person renames or moves the vault's folder on one computer and opens it in its new place
- **THEN** it opens as before, with its pages, Records and Planning collections
- **AND** the next process finishes a takeover that a kill interrupted

#### Scenario: The vault's folder is copied

- **WHEN** a person opens a copy while the first folder still holds the vault, or opens it on a computer without its state
- **THEN** the copy is refused, and the named command makes it a vault of its own without a coordinator setting
- **AND** the refusal says that the pages are in the Markdown files
- **AND** the first vault keeps its store, and the copy's Records and Planning collections can be used

#### Scenario: An older copy is opened after the last folder is gone

- **WHEN** the folder that the vault was last opened in no longer holds it, and a person opens a copy that lacks a later save of a page or a record
- **THEN** the copy is refused, and no page of the store and no file of the copy changes
- **AND** the refusal names the last folder, the place of the saved pages, and the command that goes on with the copy
- **AND** it warns against putting another copy in the last folder's place
- **AND** the vault opens with its newest pages once the last folder is back

#### Scenario: A renamed folder holds a person's edits

- **WHEN** a person renames the folder and edits a page or adds one before opening the vault
- **THEN** it opens, and it takes the edits in as any edit by hand
- **AND** an edited log page, or a page put back to an earlier saved version, is refused as an older copy is, and the refusal says how to open the folder

### Requirement: A new vault that stays on files gets no coordinator

`init` SHALL ask every reason to keep a new vault on files before it makes a lease database: the owner's setting, a sync tool on the folder, and saved state on a network drive. The container images other than the Cloud image SHALL set the owner's setting, because their home goes away with the container. `store-mode release` SHALL make a lease database only after it has found the named claim, and never where the saved state is on a network drive.

#### Scenario: The owner configures a coordinator later

- **WHEN** `init` leaves a vault in a synced folder on files, and its owner then starts Evermatter with a configured coordinator
- **THEN** it opens and saves under that coordinator

#### Scenario: A home that two computers mount

- **WHEN** the saved state of a new vault would be on a network drive
- **THEN** the vault stays on files, and `init` names the drive

### Requirement: The vault's folder and its store agree without a server

Each process SHALL write the pages that it saves into the folder soon after each save, and a command or the terminal UI before it ends. The next process SHALL write what a killed one left. Before a process reads or saves, it SHALL take in what a person edited by hand while no process ran; a server's first request starts no further file after ten seconds of reading and settling, and the server takes in the rest beside its requests.

#### Scenario: A command saves and ends

- **WHEN** a one-off command saves a page and no server runs
- **THEN** the page's file is in the folder when the command ends

#### Scenario: A file is edited while nothing runs

- **WHEN** a person edits a page's file and then asks for that page
- **THEN** the answer has the edit
- **AND** only that take-in asks for the lease, not the read

#### Scenario: A file is edited while another process holds the lease

- **WHEN** a person edits a page's file, and one open chat is idle while another process that saved last holds the lease
- **THEN** the chat takes the edit in and answers with it

### Requirement: The store of a vault with its own coordinator stays writable

The store on this computer SHALL be the only original of a vault that brought its own coordinator. A sync tool on the vault's folder SHALL stop no save, no rollback and no release of the vault, in store mode and after a return to files. Moving the pages into the store SHALL still refuse in a synced folder, and a synced state directory SHALL still refuse each store write.

#### Scenario: A sync tool is switched on

- **WHEN** a person switches on a sync plugin in the vault, or moves the vault into a synced folder
- **THEN** pages and Records still save
- **AND** a rollback ends, and Records still answer and save after it

#### Scenario: A synced folder opens on a second computer

- **WHEN** a second computer opens the synced folder and runs the release that the refusal names
- **THEN** the release succeeds while the sync tool is there, and the second computer saves
- **AND** the same holds when the folder has the replica and lacks `mode.json`

#### Scenario: A vault is made in a synced folder

- **WHEN** `init` runs in a folder that a sync tool already has
- **THEN** the vault is on files, no store is made, and its Records are Markdown files

### Requirement: A vault with its own coordinator writes its lost replica again

In a vault that brought its own coordinator, a published replica that is gone or damaged, or an older one whose last commit this store has or that has none, SHALL be written again, also by a process that was open when it went. A replica of the same store with a commit that this store does not have, and a readable replica with a later decision of another state root, SHALL stop the writers. A store that set such a later decision of another store instance aside SHALL NOT go on with its own records.

#### Scenario: The generated folder is deleted

- **WHEN** a person deletes the folder of the published replica, or restores an older one, or its file is damaged
- **THEN** the next save succeeds and the replica is published again, also in a chat that was open

#### Scenario: The vault was released to another computer

- **WHEN** the folder comes back to the first computer, its rollback fails, and a person asks it to go on with its own records
- **THEN** it refuses and says that another store holds the vault, most likely on another computer
- **AND** the second computer goes on saving pages and Records

#### Scenario: An older state directory is restored

- **WHEN** a person restores an older state directory and the vault's replica holds a later record
- **THEN** saves refuse, and the replica with that record stays

### Requirement: Processes that share a vault's own coordinator pass the lease on request

Processes that open a vault through its own coordinator SHALL ask each other for the writer lease when a request needs it. The holder SHALL release it between requests, never while a request of its own runs, and SHALL keep it while no process asks. A request that only reads pages SHALL answer without it. A request that does not get the lease in its wait SHALL refuse as retryable and keep the person's input. A configured install and a Cloud cell SHALL keep their exclusive holder.

#### Scenario: Two open chats save

- **WHEN** two servers serve one such vault and each is asked to save
- **THEN** both saves succeed and each server reads the other's page

#### Scenario: The holder is killed

- **WHEN** the process that holds the lease is killed and another process is asked to save
- **THEN** that save succeeds after at most the wait for the lease to expire
