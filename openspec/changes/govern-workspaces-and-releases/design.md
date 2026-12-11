## Context

The governance kernel already composes scope and disclosure decisions.
`add-governed-vault-consolidation` adds a ceiling for verified connectors
and preserves it across restore. The canonical store and visibility join
own the admitted data view. The existing `cross-domain-bridges` contract
serves an approved view under the source vault's live policy. This change
adds workspace membership and publication of a destination-owned copy.

## Goals / Non-Goals

One account can discover and use its authorised workspaces. A trusted
embedded product reaches them through one connection; a direct client uses
one connection for each workspace. Each workspace sets its own collaboration rules. The same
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
connector keeps the workspace that the member chose when connecting. Ask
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
removal commits, an effect by the removed member cannot commit.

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
in each author's private namespace within the workspace. Determine whether metadata, indexes, caches, audit access, and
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

The source party approves exact bytes for a named destination workspace
and purpose. The source vault seals an export only if the
versions, approval, and export authority still hold in its transaction.
Revocation and sealing serialise under the writer lease. The seal re-reads
the current policy and membership there, and a revocation removes the
approval under the same lease, so the seal either precedes it or sees it.
This commit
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
authority. The receiving item lands only in the scope and audience that
the destination's import permission names; after handover the
destination's policy governs it. Keep source linkage in the source audit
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
adds no workspace layer inside a tenant. Matters, walls, shared material and
private memory are configuration inside the tenant's vault. One cell still
serves exactly one vault. A cell holds a second member only when version 2 is switched on and the
vault's compiled policy is default-closed, which enterprise provisioning
sets. Otherwise the cell refuses a membership revision that names a second
member: an unswitched cell treats every request as the owner, and an open
policy shows a new member every object that carries no private owner. The
check also holds while the cell runs: a cell whose current revision lists
more than one member reports every content request unavailable while
version 2 is off, and names that setting as the fix. A separately authorised migration can prepare an existing
vault for members.

**A direct connector stays in one workspace and one matter.** A remote MCP
client cannot prove that a conversation is clean, so a tenant switch inside
one conversation is unsafe. The control plane binds each direct-connector
grant to one workspace, which the member selects from a bounded page of
authorised choices at consent. A second workspace needs a second connector.
The control plane does not move an existing grant to another workspace,
because every conversation on that grant would switch at once. The grant ID
is the connector's `context_id`. The first matter that the member selects
binds the grant, and crossing a wall needs a new connection.

**An embedded product proves two identities that belong together.** The
operator issues the product a product credential, a credential kind that
belongs to a product and not to one tenant. The product presents it with
the member's own token, which the control plane issued to that same product
when the member authorised it. The gateway verifies both on every request,
refuses a member token issued to another client, and takes the actor from
the member token. The member's memberships decide which tenants the product
reaches. A request with the product credential and no member token gets no
content. Only the operator marks a product as a trusted context supplier.
Only such a product can declare a `context_id` for each request and switch
tenants or walls within one connection.

**The gateway signs the actor, the context and the request.** Version 2 of
the signed origin claims adds `actor`, `context_id`, `membership_revision`
and, for MCP requests, `request_sha256`, the digest of the forwarded body.
Upload, download and session proofs already bind their ticket or target
digest. A cell accepts version 2 only when an operator switches it on.
A switched cell refuses version 1 proofs, proofs without an actor and
requests that carry only the cell bearer, for every proof purpose, because
each of these would otherwise act as the workspace owner. An unswitched
cell keeps version 1 unchanged and refuses version 2.

**System requests carry no member.** Four proof purposes carry no actor:
membership revision delivery, the import-recipient lookup, the release
transfer on a source cell and the release import on a destination cell. The
protocol fixes this closed set. Each purpose authorises only its own routes,
each proof binds the one revision, import or transfer it acts on, and none
maps to the owner's audience. A switched cell therefore still receives its
first revision, its imports and its releases.

**Each member is its own audience.** The cell maps each signed actor to an
audience of its own. Every identity key, memo and cache that depends on the
caller includes the actor, so two members with equal permissions never share
a verdict. The owner of a personal workspace keeps the current owner
principal and ordinary recall.

**Private memory lives in the author's private namespace.** A member's
captures without a shared target land in that member's private namespace
and carry the member as their private owner. Shared material is an explicit
scope. An object in it has no private owner and stays shared when its
author leaves. The private owner is set at capture and changes only
through an administrator's governed reassignment. A derived unit, relation
or row records each origin with that origin's private owner. A reader sees
it when at least one of its origins is admitted to that reader, and every field on it comes from admitted origins only: its list of
sources, any text taken from them, and every figure, such as support or a
count.
One member's private copy of a shared fact therefore changes nothing that
another member sees. The attribute covers every canonical object
kind that the store admits: pages, collection rows, media and sources. The
store indexes it, so admission costs one key match for each object, not one
scope check for each member. Write-path collision checks run within the
writer's own namespace or within shared material, so they never reveal
another member's private paths. A member's writable targets come from the
policy kernel: the member's own private namespace and each shared scope
whose write rule admits the member's audience. A removed member's private
memory stays in the vault and is visible to no member. A tenant
administrator can reassign or delete it through governed operations.
Provisioning gives an enterprise workspace a default-closed policy with a
residual scope, so the empty-policy fast path never applies to it.

**The cell owns walls.** The gateway binds only the workspace and the
context. A member selects a matter in the cell, which returns a binding for
the actor, the client, the `context_id` and the workspace. Two members or
two products with equal context IDs therefore never share a binding. A binding lasts until its grant ends, and the cell never moves a context to
another walled matter. Each actor holds a bounded number of live bindings.
At the bound the cell refuses a new context and never evicts a live one. A
trusted product can close a context, and the cell then refuses that context
ID for the rest of the grant. Closed context IDs count toward a second
bound. When either bound is full, the cell refuses a new context with an
error that tells the member to reconnect the product, which starts a new
grant and clears both. A context that holds one walled matter denies every other
walled matter, also when the member can use each one separately.

**One request input carries the workspace authority.** The cell computes,
once for each request, the actor, the actor's private-owner key, the
context, the matter and the membership revision, and the scopes that these
deny. Every admission shortcut reads that input, whether or not the
connector ceiling is armed: the unrestricted check, the write ceiling, the
empty-policy fast paths, the release view and every caller identity. State
kept for a reader uses the same key: recall continuity tokens, served
context, working-set state, cached briefs and loaded methods. The cell
refuses a token or a cache entry from another actor or context.

**Membership revisions travel as signed full documents.** The account
service signs each revision with its own key purpose. A revision names the
tenant and the cell and lists every member, with a monotonic number and a
random revision ID. A private gateway command delivers it, and the cell
applies it under the writer lease and returns a receipt. The cell refuses a
revision with a bad signature, for another tenant or cell, or not newer than
its current one. After a lost receipt, the service reconciles by revision
ID. A restored cell reports its revision when it becomes ready, and the
service delivers the current revision again. The gateway signs only a
revision that the cell confirmed. At commit, under the writer lease, the
cell checks that the actor is a member at the cell's current revision. The
request's own revision can be older. A request whose revision is newer than
the cell's reports unavailable. A change to one member therefore never
refuses another member's work.

**Retry state belongs to one actor.** The implicit and explicit mutation
retry namespaces include the actor, the client, the workspace and the
context. Two members who send the same command through one client get two
writes.

**Strict workspaces need the canonical store.** A file-mode vault reports
strict routes as unavailable. Keyword ranking for a restricted reader uses the admitted-corpus
statistics that the keyword store already keys by the admitted page set and
builds incrementally. Hidden pages, other members' private pages, walled
matters and denied scopes therefore cannot change the order of visible
results. Each member has its own admitted set, so the scale fixture
measures that build; totals kept per partition are an optimisation to add
only if that measurement misses the gate. A route that cannot compute an
admitted result reports unavailable. The tool surface contract data
declares which tools support strict workspaces.

**A release uses an export approval.** An export approval is a new policy
kind, kept in its own policy tuple, so bridges never serve it. It names the
destination workspace, the purpose, the draft's content fingerprint and a
version snapshot of each source the draft used, as `ReleaseGrant.bridge_of`
does. Policy can switch exports off, which refuses every seal whatever the
approvals say. An approval seals one transfer: the transfer record that the
seal writes names the approval, the seal refuses an approval that any kept
record names, and a used approval never re-arms, after expiry or failure
included. A new release needs a new approval.

**An import permission admits a release.** An import permission is a new
destination policy kind. It names the source workspace, the purpose, and
the scope and audience where the item lands. Policy can switch imports off.
Without a permission for that source and purpose, the destination refuses
the import. The import runs as a release-import principal whose only
writable scope is the permission's scope, never as the source actor or the
owner. The imported item has no private owner.

**The seal refuses source identity.** The seal refuses bytes in which any of
the source vault's reference resolvers finds a target: a wikilink, a
Markdown link or embed to a vault path, a memory reference or a collection
row reference. It also refuses source frontmatter and any download or media
grant.

**The control plane carries every transfer step.** Cells never call out.
The agent never holds the destination's cell or Pod identifiers. The control plane is in the trust base: it routes every request and
supplies every proof. Encryption keeps the lesson out of the transfer store
and the relay's logs; it does not defend against a hostile control plane.
The steps:

0. A destination administrator creates the import permission. A source
   approver creates the export approval for that destination and purpose.
   A member asks the control plane to start the release, naming the
   approval, its destination workspace and its purpose. The account service
   mints a random transfer ID. It refuses a destination that the source
   workspace may not release to, and a second transfer for one approval:
   starting a transfer spends the approval there, and that refusal still
   holds after the source restores an older backup.
1. The control plane asks the destination for a per-transfer age recipient,
   naming the source workspace and the purpose (release-import purpose).
   The destination refuses when no import permission admits that source
   and purpose, so the transfer ends before anything is sealed.
   Otherwise it creates the key, keeps it on its data volume and answers
   the public recipient.
2. The control plane delivers the ticket to the source (release-transfer
   purpose): the transfer ID, the approval ID, the destination workspace,
   the purpose, the recipient and the expiry. The proof binds the body, so the ticket needs no signature of
   its own.
3. The member's release request names the transfer ID and seals. Under the
   writer lease the seal re-reads the current policy and membership. It
   refuses unless all of these hold:
   - the ticket has not expired;
   - the approval it names is present, and no kept transfer record names it;
   - the approval's destination and purpose equal the ticket's;
   - exports are switched on;
   - the bound source versions are unchanged;
   - the requester is a member at the current revision with authority to
     release.

   In the same transaction it writes the transfer record, which names the
   approval. Inside the ciphertext it puts a manifest: the transfer ID, both
   workspaces, the content SHA-256 and the purpose. A request before the ticket reports that the transfer is still
   being prepared and names the retry.
4. The control plane collects the ciphertext from the source
   (release-transfer purpose) and delivers it to the destination
   (release-import purpose). That proof binds the transfer ID and the source
   workspace. The destination decrypts it and checks the manifest against
   them and against its import permission. It then imports in its own
   transaction, idempotently by transfer ID, and answers imported or failed.
5. The control plane reports that outcome to the source (release-transfer
   purpose). The export moves from sealed-awaiting-receipt to imported or
   failed.

**Transfer state survives restarts.** The source keeps the ticket, the
ciphertext and the transfer record in a non-rebuildable state family on its
data volume, outside the vault, so a restart or a restore keeps them. The
destination keeps the per-transfer key the same way. Its record of each
transfer ID's outcome outlives both the item and the key, so a retry after
a lost receipt answers the first outcome. The source discards the ciphertext
once it holds the outcome. The destination discards the key after the
import or at expiry, and records an expired transfer as failed. An export
with no reported outcome stays sealed-awaiting-receipt, an unknown that the
approver sees, and never becomes failed by itself. The source keeps the
destination's workspace and cell identifiers out of everything its tenant
can read, except the approval its approver wrote.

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
