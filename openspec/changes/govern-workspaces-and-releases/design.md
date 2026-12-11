## Context

The governance kernel already composes scope and disclosure decisions.
`add-governed-vault-consolidation` adds a ceiling for verified connectors
and preserves it across restore. The canonical store and visibility join
own the admitted data view. The existing `cross-domain-bridges` contract
serves an approved view under the source vault's live policy. This change
adds workspace membership and publication of a destination-owned copy.

## Goals / Non-Goals

One account can discover and use its authorised workspaces through one
connection. Each workspace sets its own collaboration rules. The same
request contract applies to embedded products and direct clients.

The initial delivery proves the contract with separate managed vaults.
Deployment placement, shared-backend migration, and industry compliance
certification require their own evidence. The proposal authorises no live
migration.

## Decisions

### Resolve identity before data access

A tenant is an administrative boundary. A workspace is a verified working
context bound to one tenant and a canonical vault. A vault is a storage and
recovery unit. Configured scopes within a workspace can describe members,
matters, shared material, and restricted content.

The Evermatter account service is the single authority for account
membership and workspace routing. Tenant administrators add and remove
members through that service. The workspace's canonical vault owns the
effective membership revision. The account service submits changes to
that vault. Vaults accept binding revisions from the account service and
have no second authoring path. Vault administrators use the existing
governance operations to manage content scopes and rules within the
workspace. These rules can restrict a member's access and cannot admit a
non-member. Reuse authenticated principal and originating client
bindings. Treat a workspace ID as a
selector within the actor's current authority. A service transport
credential needs a verified end-user binding to act for a member.

Bind each selection to the working context that issued it. Concurrent
conversations on the same connection can use different workspaces. An
embedded integration supplies its verified context automatically. A direct
connector can reuse a selection in the same authenticated context. Ask
for a selection when a client cannot establish that context or the
selection is ambiguous. Return a bounded page of authorised choices
with continuation. Revalidate each page and selection against current
membership. A stale continuation restarts the selection.

Entering another tenant, or crossing an isolation wall in a workspace,
starts a new context. A wall is a configured rule that requires a
separate work context, including two matters the same person can access
individually. The new context drops messages, tool outputs, and loaded
methods from the prior one. Embedded integrations
apply this before assembling prompts or dispatching tools. An external
client must establish a trusted clean-context binding to switch at a hard
boundary. A client with no such capability receives access confined to
its configured work context. Existing connector authority and audience
checks still apply. The selected vault validates a workspace-bound
authority from the account service for the actor, client, protected work
context, and operation. Admission in a protected context can use material
in that context and any explicitly shared material it can access. The
actor's separate memberships and matter rights never add contributors
or targets to the current context.

Keep one policy path behind MCP and REST. A direct administrative ingress
has only its separately authorised maintenance scope.

### Order effects and membership changes in the serving vault

The account service records a removal as pending until the vault commits
the new membership revision. It stops issuing new bindings for that
member while the removal is pending. The vault applies the revision
through its existing writer. Reads use current admission. The final egress check is the read's
authorisation point and rejects a response bound to a retired revision.
A response authorised before removal can already be in transit. Writes,
queued effects, and release sealing validate membership and the bound
context in the transaction that commits the effect. A removal and a
mutation in the same workspace therefore have a single order. After the
removal commits, an effect bound to the old revision cannot commit.

The service acknowledges effective removal once every serving route
honours the canonical revision. A route without current authority
reports unavailable. Persist pending work and reconcile the same removal
identity after a lost receipt. The account service remains the sole
membership author, and each vault keeps one effective revision.

### Reuse one policy kernel and share eligible content once

Store vault scopes as configuration administered through existing
governed operations. Compose workspace membership with the connector
ceiling and the vault's content policy. Admit contributors before
search candidate selection, ranking, graph expansion, aggregation, and
context assembly. Apply the same decision to write targets and indirect
effects such as queued work and media delivery. Existing hidden-dependent
identity and collision rules need an admitted projection or a
workspace-local namespace before their routes can serve strict
workspaces. A route without that proof reports unavailable independently
of hidden contents. Legacy deployments keep their existing contract.

Eligible members read a shared canonical item. Store member-specific memory
in scoped records within the workspace where deployment accepts that
boundary. Determine whether metadata, indexes, caches, audit access, and
backup operators need stronger physical separation before sharing a storage
or serving process. The initial proof uses separate managed vaults for
tenants and scoped member views within each vault.

New and existing personal vaults keep ordinary owner recall under their
policy. An owner may apply a scope with a closed default to chosen
material. New enterprise captures default to their authorised private
scope. An explicit shared target and its write policy admit shared
captures. An organisation can add a closed scope or an isolation wall
for a matter. Both use the same policy kernel.
Resolve the effective boundary and affected actors in the existing policy
preview before changing configuration.

### Publish a versioned item after both sides admit the transfer

Use existing exact egress approval, provenance, and write-receipt
mechanisms. The active agent may draft a bounded lesson using source
material only when its access and model provider are admitted. A synthetic
example is draft material that a reviewer can check. The kernel checks the
approval and the exact representation. It cannot decide that a
paraphrase is safe.

The source party approves exact bytes for a named destination workspace,
scope, audience, and purpose. The source vault seals an export only if the
versions, approval, and export authority still hold in its transaction.
Revocation and sealing use the same authority revision fence. This commit
authorises handover and is the source's release point. A source
revocation after that point stops new exports under the grant.

The destination admits and classifies the exact payload in its own
transaction. It checks its import permission and receiving audience
against current policy before the item is visible. The transfer route
accepts a source-sealed payload only into an authorised destination
boundary. It exposes nothing to the destination audience before commit.
If destination admission fails, report failure and keep its item absent.

Use one transfer ID and durable receipts for both commits. Retrying
completed commits returns the outcome through the caller's current
authority. The receiving item carries a ceiling no wider than the
approved audience and purpose. Keep source linkage in the source audit
view. After handover, withdrawal of the receiving item is a destination
operation. Revocation cannot recall copies already read or exported.

Both directions use the same operation with independent policy. An
administrator can prohibit all transfers across a boundary. Sharing
approved material within one workspace uses its existing scoped read
policy and needs no copy.

### Build decisions

These decisions settle how the build meets the contract above. Each
names the existing mechanism it reuses or the reason a new one is needed.

**A workspace is one tenant, one cell and one vault.** The first delivery
adds no workspace layer inside a tenant. A tenant gains members. Matters,
walls, shared material and private memory are configuration inside the
tenant's vault. One cell still serves exactly one vault.

**A direct connector stays in one workspace.** A remote MCP client cannot
prove that a conversation is clean, so a tenant switch inside one
conversation is unsafe. The control plane binds each direct-connector grant
to one workspace, which the member selects from a bounded page of
authorised choices at consent. A second workspace needs a second
connector. The control plane does not move an existing grant to another
workspace, because every conversation on that grant would switch at once.

**An embedded product proves two identities.** It presents its registered
service credential and the member's own token from authorising that
product. The gateway verifies both on every request and takes the actor
from the member token. The member's memberships decide which tenants the
product reaches. A registration that the operator marks as a trusted
context supplier can declare a `context_id` for each request. Only such a
product can switch tenants or walls within one connection.

**The gateway signs the actor, the context and the operation.** Version 2
of the signed origin claims adds `actor`, `context_id`, `operation` and
`membership_revision`. A cell accepts version 1 unchanged. It accepts
version 2 only when an operator configures it to. The cell refuses a claim
whose operation differs from the dispatched command.

**Members are audiences in the existing policy kernel.** The cell maps a
signed actor to its own audience. The owner of a personal workspace keeps
the current owner principal and ordinary recall.

**Private member memory is a partition by author.** Each canonical object
that the store admits records its author actor as an immutable governed
attribute: pages, collection rows, media and sources. Derived units,
relations and rows take the attribute of their origin. The store indexes it,
so admission is a key match for each object, not one scope check for each
member. A removed member's partition stays in the vault and is visible to
no member. A tenant administrator can reassign or delete it through
governed operations. Provisioning gives an enterprise workspace a
default-closed policy with a residual scope, so the empty-policy fast path
never applies to it.

**The cell owns walls.** The gateway binds only the workspace and the
context. A member selects a matter in the cell, which returns a binding
for the actor, the `context_id` and the workspace. Two members' equal
context IDs therefore never share a binding. A context that holds one
walled matter denies every other walled matter, also when the member can
use each one separately.

**One request input carries the workspace denials.** The cell computes the
denied scopes for the actor, context, matter and membership revision once
for each request. Every admission shortcut reads that input, whether or not
the connector ceiling is armed: the unrestricted check, the write ceiling,
the empty-policy fast paths, the release view and every cache identity.
State kept for a reader uses the same key: recall continuity tokens,
served context, working-set state, cached briefs and loaded methods. The
cell refuses a token or a cache entry from another context.

**Membership revisions travel as signed documents.** The account service
signs each revision with its own key purpose. A revision carries a
monotonic number and a random revision ID. A private gateway command
delivers it to the cell, which applies it under the writer lease and
returns a receipt. After a lost receipt, the service reconciles by revision
ID. The gateway signs only the last revision that the cell confirmed. At
commit, under the writer lease, the cell checks that the actor is a member
at its current revision. A claim with a revision newer than the cell's
reports unavailable. A change to one member never refuses another member's
work.

**Retry state belongs to one actor.** The implicit and explicit mutation
retry namespaces include the actor, the workspace and the context. Two
members who send the same command through one client get two writes.

**Strict workspaces need the canonical store.** A file-mode vault reports
strict routes as unavailable. Keyword ranking computes its statistics over
the admitted set only, so hidden pages cannot change the order of visible
results. A route that cannot compute an admitted result reports
unavailable. The tool surface contract data declares which tools support
strict workspaces.

**A release uses its own grant kind.** A transfer grant names the
destination workspace, scope, audience, purpose and content fingerprint.
In-vault bridges never serve it. The seal refuses bytes that carry links,
memory references or source frontmatter, because the destination must not
resolve source identity. The account service creates a random transfer ID.
The gateway carries only ciphertext. The destination cell decrypts the
payload through a live import route that reuses the recipient-key shape of
the existing import path, with one recipient registration for each
transfer. The account service pushes the import as its release-transport
identity with its own proof purpose. The destination evaluates the import
under its own import policy, never as the source actor.

## Risks / Trade-offs

- A route can leak through an indirect producer. Compare twin workspaces
  that vary only in protected content, including positive allowed results.
- A session, cache, or queued job can retain old authority. Bind it to the
  workspace and current policy and recheck when it is used.
- Shared storage reduces duplication but broadens the trusted operator
  boundary. Keep separate storage when a deployment requires independent
  operators, keys, or recovery. Measure cost before sharing physical state.
- A wording-only review misses identifying content. Show the reviewer the
  exact payload and destination, and require a new approval when either
  changes. Show distinct source and destination states so a sealed export
  cannot look like a delivered lesson.

## Acceptance at launch scale

Use a synthetic account fixture with 1,000 workspaces, up to 1,000 members
per workspace, and 32 concurrent requests. Exercise the existing
`find-recall-efficiency` 2,000- and 8,000-page fixtures for personal and
enterprise content. These are pilot acceptance targets. Use synthetic
identities and an independent membership revision for each workspace.

Measure origin workspace resolution, including verification and
membership lookup, at p95 below 5 ms warm and 20 ms cold. Measure matched
personal and enterprise reads against the existing exact-category gate
and preserve the existing `connector-request-budget` deadline. Routing
work must stay bounded as unrelated workspace and member counts grow.

## Migration Plan

1. Prove single-account routing and per-member visibility in disposable workspaces.
2. Prove the existing write and approval mechanisms can publish one version safely.
3. Exercise matching allowed and denied workflows through both supported surfaces.
4. Enable newly configured workspaces after both isolation and usefulness checks pass.
5. Keep existing vault defaults and use separately authorised migration for existing data.
