## MODIFIED Requirements

### Requirement: Routine operator access cannot reach tenant content

The operator's everyday cluster identity SHALL be able to read:
- workload status and events;
- endpoint and isolation-policy metadata;
- resource use;
- the content-free logs that cells and controllers emit.

It SHALL NOT be able to read Secrets, or to exec, attach, port-forward, proxy or add ephemeral containers in any cell namespace. The documented operator procedures SHALL use this identity by default. The identity SHALL work from the operator's own machine over the private network, and no file on any node SHALL hold its credential outside the cluster datastore. No routine procedure SHALL require a login to a node. The admin SHALL be able to revoke the routine credential without waiting for it to expire. From outside the cluster's pods, the cluster API port SHALL be reachable only from cluster nodes and from administrator machines over the private network.

#### Scenario: Operator inspects a failing cell

- **WHEN** the operator uses the everyday identity to view a cell's pod status, events or logs
- **THEN** the request succeeds and returns no vault content

#### Scenario: Operator verifies artifact isolation

- **WHEN** the operator reads EndpointSlices, NetworkPolicies, ValidatingAdmissionPolicies and their bindings to verify a selected cell’s broker route
- **THEN** metadata inspection succeeds through the everyday identity, which retains no Secret, connect-subresource or mutation permission

#### Scenario: Logs stay content-free under real use

- **WHEN** a tenant writes a unique canary string, then searches and reviews it, and the operator reads that cell's and the controllers' logs
- **THEN** the canary string appears in none of them

#### Scenario: Operator mistakenly opens a shell in a cell

- **WHEN** the everyday identity requests exec, attach, port-forward, proxy or an ephemeral container in a cell namespace
- **THEN** the API server denies the request

#### Scenario: Operator requests a tenant Secret

- **WHEN** the everyday identity requests any Secret
- **THEN** the API server denies the request

#### Scenario: Routine check without a node login

- **WHEN** an operator or an agent checks cell health, resource use or controller errors
- **THEN** the documented procedure uses the everyday identity from the operator's machine, and no node login occurs

#### Scenario: Revoked routine credential

- **WHEN** the admin revokes the routine credential and a holder sends a new request more than a minute later
- **THEN** the API server rejects the request

#### Scenario: API reached from outside the private network

- **WHEN** a host that is not a cluster node, and not an administrator machine on the private network, opens a connection to the cluster API port
- **THEN** the connection does not complete

### Requirement: Break-glass access is deliberate and audited

Every credential that can yield any of the following SHALL be an admin-tier credential:
- node root;
- cluster administration;
- the cluster datastore or its snapshots;
- provider control of a node, through its API, rescue system or console;
- escrow decryption;
- registry write;
- repository administration: rulesets, branch protection, environments and Actions secrets.

That covers:
- node SSH keys;
- the break-glass identity;
- the K3s server token and CA material;
- snapshot restore credentials;
- the provider API token;
- Terraform state and its backend credentials;
- the escrow identity;
- registry and package write tokens;
- GitHub credentials with repository administration permission;
- every secret-store entry that holds one of these.

Admin-tier custody SHALL require the operator's physical presence for the operator and recovery credentials that sit outside the running services:
- Node SSH SHALL accept only FIDO2 security-key logins that need a touch for each login. A certificate SHALL certify only such a key.
- Every other operator or recovery credential SHALL be encrypted at rest to an identity that needs a touch for each decryption, or SHALL sit behind the operator's own provider-account login with a hardware second factor.
- No routine-agent environment, and no secret store that the routine or deploy identities can read, SHALL hold an admin-tier credential in plaintext.

Two kinds of admin-tier credential are exempt from the presence check, each within its stated boundary:
- the release publisher: the repository's release workflow MAY publish images with its run-scoped token, only on release refs; the token expires with the run, and the release attestation records each image it publishes;
- service credentials inside the runtime: a running service MAY hold the credential it needs, such as the CSI controller's provider token or the K3s server token on the server node, where only node root or cluster administration can reach it.

The inventory of admin-tier credentials SHALL record each exemption with its permissions and access boundary.

The provider account owner can still regain control of a server through the provider console. Descriptions SHALL state that limit, not claim to gate it.

The break-glass credential SHALL be issued on demand, through an audited certificate request, only inside a presence-checked node session or by a unit that such a session started, until that unit stops. It SHALL expire within about one hour, and SHALL NOT be the default in any operator procedure.

Break-glass SHALL reach one cell per opening: only the namespaces the opening names, each that cell's namespace or one of its scratch namespaces. No standing binding SHALL grant the break-glass group any role. Each opening SHALL bind only its own certificate user, which names the cell, to a role that grants exec on pods and the pod read that exec needs, and nothing else. That role SHALL grant no read of Secrets, volume claims, Jobs or StatefulSets, and no write, attach, port-forward, ephemeral container, RBAC, admission, certificate, impersonation or namespace right. Within one hour of a namespace's last opening, the cluster SHALL delete its bindings and restart the pods that ran there, so that no session or process of an opening survives. No identity SHALL change a break-glass binding except to shorten its lifetime, and no identity other than the reaper SHALL delete one, except by deleting its namespace. Admission SHALL refuse a binding whose subject is a break-glass user unless it binds that role, and a binding of that role outside the namespaces of the cell its user names, to a group or to more than one subject, or with a lifetime over 55 minutes, or created with a finalizer or an owner reference. Admission SHALL also refuse any binding whose subjects name the break-glass group. The CSR API SHALL sign no client certificate for longer than one hour.

The issuing request, the approval, every API request made with the credential, and every node session SHALL be submitted to the access record. Each entry carries user or key identity, verb or command class, resource, namespace and time. No entry SHALL record Secret values or vault content. Request URIs SHALL lose their query parameters before they leave the node. Request and response bodies are recorded only for namespaces, PersistentVolumeClaims and StatefulSets, and the shipped fields SHALL be checked to carry no Secret values or content.

Where the cluster can enforce it at admission, exec, attach, port-forward and ephemeral containers in cell namespaces SHALL be denied to every identity outside the break-glass group.

#### Scenario: Break-glass credential expires

- **WHEN** an hour has passed since a break-glass credential was issued
- **THEN** the API server rejects it

#### Scenario: Break-glass access ends within the hour

- **WHEN** an hour has passed since a break-glass opening for one cell, no later opening is live in that namespace, and a shell that the opening started is still active
- **THEN** the opening's bindings are gone, the cell's pods have restarted, the shell has ended, and the credential can open no new session, whatever its certificate's expiry

#### Scenario: A binding deleted by hand

- **WHEN** anyone changes a live break-glass binding other than by shortening its lifetime, or anyone other than the reaper deletes one other than by deleting its namespace
- **THEN** admission denies it, and the restart still follows the opening

#### Scenario: An opening ended early

- **WHEN** an operator shortens a live binding's lifetime to the present
- **THEN** admission admits the change, and the reaper ends the opening on its next pass

#### Scenario: A credential from an earlier opening

- **WHEN** a break-glass credential from an earlier opening is used while a later opening is active
- **THEN** the API server denies it every connect operation, because no binding names its user or its group

#### Scenario: Break-glass beyond its cell

- **WHEN** an opening's credential requests exec in another cell, a Secret in another namespace, a pod or Job creation, a scale, or a change to RBAC or admission
- **THEN** authorization denies the request

#### Scenario: A forged break-glass binding

- **WHEN** anyone creates a binding of the break-glass role to a group, in the namespace of a cell other than the one its user names, or with a lifetime over 55 minutes, or created with a finalizer or an owner reference, or any binding that names the break-glass group
- **THEN** admission denies it

#### Scenario: A long certificate request

- **WHEN** a certificate request through the CSR API asks for a client certificate valid for a year
- **THEN** the signed certificate expires within one hour

#### Scenario: Break-glass exec into a cell

- **WHEN** the break-glass identity opens an exec session in a cell namespace
- **THEN** the access record receives who, which pod and when, without the command line or the session's content

#### Scenario: Admission enforcement for other identities

- **WHEN** cluster admission can match these CONNECT subresources, and any identity outside the break-glass group requests exec, attach, port-forward or an ephemeral container in a cell namespace
- **THEN** admission denies the request

#### Scenario: Node login without the operator's presence

- **WHEN** a process holding the operator's SSH configuration and routine credentials, but not the operator's authenticator, tries to open a node shell
- **THEN** the node refuses the login

#### Scenario: Automation reaches for an admin credential

- **WHEN** automation with the operator's routine credentials tries to obtain the provider API token, the K3s server token or a snapshot restore credential
- **THEN** it finds no plaintext copy in any environment or store it can read, and decrypting the operator's copy needs the operator's touch

#### Scenario: Release publishing stays unattended

- **WHEN** the release workflow publishes an image on a release ref
- **THEN** it authenticates with its run-scoped token and needs no touch, and the image carries the release attestation

### Requirement: The product states its privacy boundary truthfully

User-facing descriptions of Exomem Cloud privacy SHALL claim, for a given cell, only the properties whose requirements are in force in production for that cell and its mode.

For every cell, the claimable properties are:
- tenants cannot reach one another's data;
- the internet-facing edge cannot read durable tenant keys;
- the operator cannot see content by accident, and deliberate access leaves an audit trail;
- data on the cell's volume and in backups is encrypted at rest.

Once the per-cell key hierarchy, its content-scratch rule, the access record, the tenant access log and the admin tier are in force for the cell, these become claimable:
- routine and deploy credentials cannot reach content;
- reaching content needs the operator's physical presence;
- access through the cluster API and node logins is recorded off the server, where received events cannot be erased, and is shown to the tenant;
- the cell's data is encrypted under keys for that cell alone;
- deleting the cell destroys the live copies of those keys; the date shown is when the platform backups taken before then expire, and the status says the copies expired only once the platform has also confirmed that none of the cell's encrypted data remains.

For a cell in tenant-locked mode, the active volume and its backups use the tenant's key. Once the tenant lock runs in production for the cell, the descriptions MAY claim: "Your stored memory, backups and exports are encrypted with keys only you hold. While unlocked, our servers process it and could read it." The word "exports" SHALL stay out of that claim until owner exports are encrypted to the tenant; until then, owner exports retain the disclosure below. For a converted cell, the claim SHALL wait until the old platform-readable copies are reported expired, after `lock_complete_at` and the retirement checks in `cloud-cell-key-custody`.

The descriptions SHALL also disclose that:
- the edge and the gateway see requests and responses in transit;
- in standard mode, the operator holds the cell's keys on the serving infrastructure and could deliberately read content;
- root on a node can suppress or forge events before they leave it, so the record shows what it received, not everything that happened;
- the provider account owner can regain control of a server through the provider console;
- in tenant-locked mode, while the cell is unlocked, a deliberate attack on the node that runs it can still reach its content;
- in tenant-locked mode, losing every unlock method, the recovery code and any contact code while the cell is locked loses the vault, and, when the account holds a passkey or an app, losing every code and the use of every sign-in factor loses it even while the cell is unlocked;
- in tenant-locked mode, anyone with a code and access to the tenant's email can sign in as the tenant and read the vault;
- anyone with access to the tenant's email alone, when the tenant has set up no passkey and no authenticator app, can sign in as the tenant and read the vault while the cell is unlocked;
- in tenant-locked mode, the operator, and anyone who holds a control-database backup, holds an unlock password's wrap and check public key and could guess the password offline, while anyone else guesses online within a daily failure budget;
- in tenant-locked mode, a holder of an owner session can keep password unlock paused day after day, while passkeys and codes still unlock;
- in tenant-locked mode, the operator serves the unlock page and issues the node agent's identity, so a deliberate operator could force a lock and capture the key at the next unlock;
- in tenant-locked mode, anyone who holds an owner session can read the cell while it is unlocked, and so can the operator, because the cell takes the owner's identity from the gateway;
- in tenant-locked mode, a re-key or leaving the lock moves the vault to a new cell, and the old cell's backup history is lost;
- code merged to the repository can reach a release, so anyone with merge rights could ship code that reads content, through a path that is public and permanent;
- leftover bytes of a deleted cell's wrapped keys can sit in platform backups taken after deletion until their space is reused; they open nothing once the cell's encrypted data is gone, and the date does not bound them;
- an owner export's archive sits in platform storage, readable by the operator, until the export expires (its configured retention, 24 hours by default) or a newer export replaces it.

They SHALL NOT claim:
- that the operator is technically unable to access tenant data while cells run without hardware memory encryption and attestation;
- that the access record is complete.

#### Scenario: Privacy copy review

- **WHEN** Cloud privacy copy is published or changed
- **THEN** every claim maps to a property in force for the cells it describes, and every disclosure for those cells' modes is present
- **AND** no claim says that the operator cannot access tenant data, or that the record holds every access

#### Scenario: Tenant-locked claim before encrypted exports

- **WHEN** copy for a tenant-locked cell says that exports are encrypted with keys only the tenant holds, while owner exports are not yet encrypted to the tenant
- **THEN** the copy review rejects the claim

#### Scenario: Claim made before its mechanism ships

- **WHEN** copy claims that access is shown to the tenant, while the tenant access log does not yet run in production
- **THEN** the copy review rejects the claim

## ADDED Requirements

### Requirement: The access record retains what its sources submit

The platform SHALL ship these events off the serving node to an access record within five minutes:
- the cluster audit events for exec, attach, port-forward, proxy and ephemeral containers;
- Secret reads;
- every create, update or delete of RBAC objects, admission policies and their bindings;
- certificate signing requests;
- node session events: logins with their key or certificate identity, privilege escalation and session end.

The access record SHALL be object storage whose object versions no user can delete or shorten before a configured retention of at least one year. The credential on the nodes SHALL be able to write to it, but not to delete. The shipper SHALL write a heartbeat at a configured interval, and a missing heartbeat SHALL count as a gap. The record SHALL NOT contain Secret values or vault content.

The record proves that a received event exists and when the shipper went silent. It SHALL NOT be described as complete. Root on a node can omit, alter or forge events before they leave it.

#### Scenario: Break-glass use is recorded off the node

- **WHEN** the break-glass identity opens an exec session in a cell
- **THEN** the event is in the access record within five minutes

#### Scenario: Erasing the record

- **WHEN** any user credential, including the account owner's, tries to delete or shorten a record object within its retention
- **THEN** the storage provider refuses

#### Scenario: Shipper stopped

- **WHEN** the shipper stops for longer than its heartbeat interval
- **THEN** the record shows a gap for that period

### Requirement: Tenants see the operator access the record received

The platform SHALL derive each cell's access log from the access record into the control database.
The control plane SHALL serve it while the cell is locked, stopped or deleted, until the log's retention ends.
Received entries SHALL appear within ten minutes of receipt. The log SHALL list:
- every received connect-subresource or Secret event in the cell's namespace;
- every received node session on the node that hosted the cell at that time;
- every break-glass credential issued while the cell ran;
- every image or configuration change to the component that derives the log;
- every gap in the record;
- every control-database entry that the next requirement describes.

Each received entry SHALL give time, identity tier (routine, deploy, admin, or service for a credential that a running service holds), action and target.
It SHALL show a stated reason only where a content-free structured source supplies one; otherwise the reason SHALL be unavailable.
It SHALL NOT collect free-text reasons or copy arbitrary annotations into a reason.
It SHALL NOT contain vault content, and it SHALL render every field as text.
The log SHALL state that its received entries list what the record received.

#### Scenario: Break-glass exec into a tenant's cell

- **WHEN** the operator opens a break-glass exec session in a tenant's cell namespace
- **THEN** that tenant's access log shows the session within ten minutes, with time, tier and target, and another tenant's log does not show it
- **AND** it shows the reason only from a content-free structured source, or reports that the reason is unavailable

#### Scenario: Locked cell's access log

- **WHEN** a tenant opens the access log of their locked or stopped cell
- **THEN** the control plane serves it

#### Scenario: Fresh access after cell deletion

- **WHEN** a former owner presents the log-only recovery code issued before deletion, within the log's access window
- **THEN** a browser challenge exchanges it for a separate session with only the recorded old owner, tenant and cell's retained-log access
- **AND** the session cannot reach another tenant's log or any Cloud, MCP, billing or provisioning route
- **AND** later re-admission does not widen that session's access

#### Scenario: Recovery code is not saved

- **WHEN** an owner deletes the account without saving the log-only recovery code, or later loses it
- **THEN** deletion still completes and the interface states that later log access cannot be recovered by email
- **AND** no contact information or address fingerprint is retained to recover that access

#### Scenario: Record gap

- **WHEN** the access record has a gap while a cell runs
- **THEN** that cell's access log shows the gap as a gap, not as an access
### Requirement: The log lists control-database entries apart from the record

A database trigger SHALL write an append-only entry for each owner export, signed import grant and cell deletion, whatever role wrote the row. The log SHALL list them apart from received entries, saying they catch mistakes, not a compromised control plane. Each entry SHALL show kind, time, signed state and path: "Marked by the application", "Not marked by the application" or "Path unknown: recorded before this log existed". The mark shows the path, not the author. It SHALL NOT hold a grant.

#### Scenario: Control-plane issuance

- **WHEN** an owner export, an operation grant for an import or a deletion is recorded for a cell
- **THEN** that cell's access log lists it from the control database, labelled "Marked by the application" when the write carried the application's transaction setting and "Not marked by the application" otherwise, because the mark shows the path of a write, not who made it, with the limit that it catches mistakes, not a compromised control plane
- **AND** another tenant's log does not show it
- **AND** the entry holds no grant token

#### Scenario: Entries that predate the trigger

- **WHEN** the trigger is deployed
- **THEN** earlier exports, signed import grants and deletions are filled in from their rows' own times, and their path shows as "Path unknown: recorded before this log existed"
- **AND** a time that the database never recorded shows as unavailable

#### Scenario: A hand-run statement that sets the mark

- **WHEN** a database role other than the application's sets the application's transaction setting and records an export
- **THEN** the log labels the entry "Marked by the application", because the mark shows the path of a write, not who made it

#### Scenario: An import without a signed grant

- **WHEN** an import runs while grant enforcement is off and no grant is signed
- **THEN** the log does not list it, and says that imports without a signed grant are not listed

