## ADDED Requirements

### Requirement: Protected work contexts isolate previously delivered material

A verified protected work context SHALL bound accessible inputs,
targets, cached data and queued effects. An integration SHALL isolate
retained messages, tool results and loaded methods by that context. Crossing a tenant boundary or a
configured isolation wall within a workspace SHALL start a clean context. If a client cannot supply a trusted context
binding, Evermatter SHALL confine the client to its configured work context
or refuse the cross-boundary switch.

#### Scenario: An agent used protected context before switching

- **WHEN** an agent that read private material enters a different tenant
- **THEN** the new context cannot read or reuse prior messages, outputs, or skills
- **AND** a trusted embedded product's connection can select the new workspace from a clean authorised context
- **AND** a direct client reaches the new workspace through that workspace's own connector

#### Scenario: A member can separately access both matters

- **WHEN** a member searches from the verified context of the first matter
- **THEN** the request can use that matter's content and authorised shared knowledge
- **AND** the member's access to the second matter cannot contribute to this result

#### Scenario: An agent works on two isolated matters in one workspace

- **WHEN** a member with access to two matters switches across their configured isolation wall
- **THEN** the second context cannot use retained messages, tool results, or loaded skills from the first matter

#### Scenario: A direct connector cannot prove a clean context

- **WHEN** a client without a trusted context binding asks to use a workspace other than the one its grant names
- **THEN** Evermatter refuses the request and the grant stays bound to its configured workspace
- **AND** the member can reach the other workspace through a separate connection

#### Scenario: Two members use the same context identifier

- **WHEN** two members of one workspace declare the same context identifier and one of them selects a walled matter
- **THEN** the other member's requests cannot use that matter selection

### Requirement: One connection resolves a verified workspace

Evermatter SHALL identify the actor, client, and active workspace through
verified authority. A trusted context supplier's connection MAY serve
several authorised workspaces; a direct connection SHALL serve the one
chosen when it connected. A request SHALL bind to one workspace or an
authorised transfer. An ambiguous selection SHALL return a bounded page of
authorised choices before any content. An invalid binding SHALL fail
without routing to another vault.

#### Scenario: An account belongs to two workspaces

- **WHEN** a member switches from one workspace to another through a trusted embedded product's connection
- **THEN** the next request uses the selected workspace's authority, policy, and data
- **AND** a cached result from the prior workspace cannot answer it
- **AND** other conversations on the connection retain their own authorised selections

#### Scenario: An account can select from many workspaces

- **WHEN** an account with many eligible memberships needs to choose a workspace
- **THEN** the first page contains a bounded number of authorised choices
- **AND** subsequent pages and the final selection check current membership

#### Scenario: A client supplies the wrong workspace

- **WHEN** an integration claims a workspace outside the actor's current authority
- **THEN** Evermatter refuses the request without revealing that workspace's existence or content

#### Scenario: An embedded product acts for a member

- **WHEN** a registered product presents its own credential and a member's token
- **THEN** Evermatter takes the actor from the verified member token
- **AND** the product reaches only the workspaces that the member can use

#### Scenario: A product presents a token issued to another client

- **WHEN** a registered product presents a member token that was issued to a different client
- **THEN** Evermatter refuses the request and returns no content

#### Scenario: A request names no member on a members' cell

- **WHEN** a cell that serves members receives a request with no signed actor, or with only the cell bearer
- **THEN** the cell refuses the request instead of serving it as the workspace owner

### Requirement: Vault owners can configure visibility within their authority

Tenant administrators SHALL manage workspace membership through the
account service. Vault owners SHALL configure local scopes and disclosure
rules within their authority. Workspace policy MAY
require protected material to use closed defaults. Initial personal vault
policy SHALL allow ordinary recall. Initial enterprise capture SHALL be
private to its authorised scope, with explicit admission for shared
capture. Protected scopes SHALL constrain ordinary owner requests.

#### Scenario: A person saves to a new personal vault

- **WHEN** the person saves a note and has configured no protective scope
- **THEN** the note is available for that person's ordinary recall without a classification step

#### Scenario: A member makes an enterprise capture with no shared target

- **WHEN** an enterprise member saves without selecting a shared target
- **THEN** the saved item is private to the configured author scope
- **AND** no shared workspace result includes the saved item

#### Scenario: An owner protects one area of a personal vault

- **WHEN** a vault owner enables a restriction on one area and uses a connection excluded from it
- **THEN** eligible knowledge elsewhere in the vault remains available
- **AND** the protected area and its derived observations remain unavailable to that connection

### Requirement: Effective membership changes order with workspace effects

Evermatter SHALL order effective membership changes with each affected
workspace's committed effects. An effect under a superseded membership
SHALL be refused when removal committed first. Membership removal SHALL
remain pending until the serving vault confirms enforcement.

#### Scenario: A membership removal races a queued write

- **WHEN** the workspace commits a membership removal after the write was admitted and before the write commits
- **THEN** the pending write cannot commit under the superseded membership
- **AND** the same order applies to sealing a release

#### Scenario: An owner invites a member into an existing personal workspace

- **WHEN** a membership revision names a second member for a workspace that was not provisioned for members
- **THEN** the cell refuses the revision
- **AND** the owner's existing memory stays unavailable to the invited person

#### Scenario: A revision arrives for another workspace

- **WHEN** a cell receives a signed revision that names another tenant or cell, or that fails its signature check
- **THEN** the cell refuses the revision and keeps its current membership

#### Scenario: A member leaves a workspace

- **WHEN** the workspace commits a revision that removes a member
- **THEN** no member can read the removed member's private memory
- **AND** the removed member's shared contributions stay available to members
- **AND** a tenant administrator can reassign or delete that memory through governed operations

#### Scenario: Another member changes while a write is pending

- **WHEN** a revision changes a different member while a member's write is pending
- **THEN** that write commits under the member's unchanged membership

### Requirement: Private memory shares only permitted workspace context

Evermatter SHALL support canonical workspace material that eligible members
can reuse and private material that only permitted principals can access.
At every entry point, it SHALL enforce membership, scope and disclosure
before decoding content, computing observable results, or applying effects. Admission SHALL also cover targets, derived data, caches and
resumed sessions. Hidden-dependent collision, ambiguity and timeout
outcomes SHALL be excluded from strict-workspace routes.

#### Scenario: Two members reuse one approved guide

- **WHEN** two members of a workspace are authorised to use one shared guide and neither can use the other's private memory
- **THEN** both can use the same canonical guide
- **AND** changing one member's private memory cannot change the other member's visible results, references, totals, or error details

#### Scenario: A firm imposes an access wall inside its workspace

- **WHEN** a member belongs to the firm but is excluded from a matter
- **THEN** recall, graph traversal, methods, writes, exports and delegated jobs apply that exclusion

#### Scenario: Two members send the same command through one client

- **WHEN** two members of one workspace send the same mutation with the same retry key through one client
- **THEN** each member gets their own write and their own result
- **AND** neither member receives the other's recorded result

#### Scenario: Hidden content would change keyword ranking

- **WHEN** two workspaces differ only in content that a member cannot access
- **THEN** that member's keyword results arrive in the same order in both workspaces
- **AND** this holds when the inaccessible content is another member's private memory, a walled matter or a denied scope

### Requirement: Incomplete workspace results identify missing coverage

A request that cannot verify its coverage SHALL report incomplete or
unavailable results. A complete empty result SHALL require known coverage
of the admitted set. A route with no supported admitted view SHALL report
unavailable with equivalent results for different hidden contents.

#### Scenario: An admitted view is incomplete

- **WHEN** the current store cannot compute a complete admitted result
- **THEN** the reply identifies missing coverage without revealing protected objects
- **AND** the client cannot treat absence from that reply as confirmed absence

### Requirement: A permitted release publishes only the approved lesson

A transfer SHALL require source policy to permit export, a one-transfer
approval of the exact representation for a destination and purpose, and a
destination import permission. The approval SHALL bind source versions and
the content fingerprint. The item SHALL land where the permission names.
The release SHALL give no access to the source or its metadata. Policy MAY
disable transfers in either direction.

#### Scenario: A reviewer clears a general lesson for another workspace

- **WHEN** an authorised reviewer approves a derived lesson for a named destination and its import rules admit it
- **THEN** one destination item is published with the approved representation, in the scope and audience that the destination's import permission names
- **AND** the recipients cannot resolve protected source identifiers or discover hidden source metadata

#### Scenario: An approval releases once

- **WHEN** a second transfer, or a transfer to another destination, uses an approval
- **THEN** the source refuses to seal it

#### Scenario: Policy forbids all export through the boundary

- **WHEN** an otherwise authorised owner attempts a release through that boundary
- **THEN** Evermatter refuses before providing a destination with any content or source metadata

### Requirement: Export and publication check authority at their commit points

Evermatter SHALL verify source approval and authority when it seals an
export for handover. The destination SHALL verify its current import
and audience policy when it publishes. A failed or pending import SHALL
be visible as such. Retrying a completed transfer SHALL retain a single
destination item and use current authority to report its outcome.

#### Scenario: Source approval changes before handover

- **WHEN** the approved draft, a bound source version, the destination, or source authority changes before export is sealed
- **THEN** the source cannot seal an export under the earlier approval

#### Scenario: Destination policy changes before import

- **WHEN** a sealed export arrives after the destination withdraws import permission
- **THEN** the import fails and no destination item becomes visible

#### Scenario: Source policy changes after authorised handover

- **WHEN** a valid source export is sealed and the source later revokes its grant
- **THEN** the revocation blocks new exports under that grant
- **AND** it does not retract the authorised handover or a destination-owned copy

#### Scenario: The receipt is lost after publication

- **WHEN** the authorised request retries the exact release after a lost receipt
- **THEN** Evermatter reports the original outcome without publishing a second copy
- **AND** later distribution follows the destination's current policy
