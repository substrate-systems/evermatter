## 1. Workspace authority

- [ ] 1.1 Resolve workspaces through the existing authenticated principal and a single membership authority. Prove concurrent work contexts can use one connection without changing each other and an unverified claim cannot route. Verify bounded selection for an account with many eligible memberships.
- [ ] 1.2 Enforce member and scope rules through the shared admission path. Prove personal defaults, scoped governance, and rejection of owner shortcuts on protected content.
- [ ] 1.3 Bind caches, queues, and resumption to workspace authority. Prove removal and effect ordering with an admitted write and a sealed-export attempt. Check stale results and queued effects after revocation.

- [ ] 1.4 Prove a hard-boundary switch between tenants and between two isolated matters after loading context. Prove a search in either context excludes the other matter despite dual eligibility. Check embedded and direct clients.
- [ ] 1.5 Accept version 2 origin claims only on a cell switched on for them, and bind each MCP request's body digest. Prove a switched cell refuses version 1 proofs, proofs without an actor, bearer-only requests and a changed body for every proof purpose, and an unswitched cell refuses version 2. Prove each of the four system proof purposes reaches only its own routes and subject and never the owner's audience.
- [ ] 1.6 Scope implicit and explicit mutation retry to the actor, workspace and context. Prove two members on one client get two writes and never each other's result.
- [ ] 1.7 Deliver signed full membership revisions through the private command and apply them under the writer lease. Prove lost-receipt reconciliation; refusal of a forged revision, one for another tenant or cell, and an older one; unavailability for a newer one; and that a cell refuses a revision naming a second member while version 2 is off or its compiled policy is open, and that a cell with more than one member reports content requests unavailable after version 2 is switched off.
- [ ] 1.9 Prove that a write commits when a revision changes a different member while it is pending, that two members or two products with one context ID never share a matter binding; and that at either binding bound the cell refuses a new context without evicting a live one and tells the member to reconnect the product.
- [ ] 1.8 Key context-bound state by actor, context and matter. Prove a continuity token, cached brief, served context or loaded method from one matter cannot answer in another.

## 2. Shared material and private memory

- [ ] 2.1 Prove personal and enterprise first saves, one canonical shared item, and private, matter, and tenant exclusions on reads and writes.
- [ ] 2.2 Compare twin workspaces across retrieval, graph, methods, records, exports, and media. Vary only the hidden corpora and verify equivalent authorised observations.
- [ ] 2.3 Run the design’s launch-scale fixture and routing latency targets. Measure both vault modes against the existing find/recall and connector budgets. Verify incomplete coverage on both surfaces.
- [ ] 2.4 Keep private memory in each author's namespace across pages, collection rows, media, sources and their derived data. Prove that a search with 1,000 member partitions stays within the exact-category gate of the one-member fixture; that a removed member's private memory is visible to no member while their shared contributions stay; that an administrator can reassign or delete it; that write-path collision checks reveal no other member's paths; and that one member's private copy of a shared relation changes no source list, text or figure that another member sees.
- [ ] 2.5 Rank a restricted reader's keywords from the admitted-corpus statistics. Prove twin workspaces return equal ranking order on armed and unarmed vaults, with the hidden part in another member's private memory, a walled matter or a denied scope, and add a 32-member concurrent keyword case to the 2.3 run.

## 3. Directed release

- [ ] 3.1 Use existing exact approval and receipts for a directed release. Prove export and import denial, draft review, version binding, and absence of protected source metadata. Prove bridges never serve an export approval, the approval binds source versions, and one approval seals one transfer to its named destination only.
- [ ] 3.2 Prove interrupted publication and retry. Revoke source authority before sealing and destination authority before import. Lose the publication receipt and verify one outcome under current authority. Restart the source after the seal and the destination between steps. An export with no outcome stays sealed-awaiting-receipt, and its approval never re-arms.
- [ ] 3.3 Demonstrate the complete workflow through a direct connector and a trusted embedded client with two tenants. Include a denied request, a sealed export awaiting receipt, and a release that the destination serves only to the audience its import permission names.
- [ ] 3.4 Encrypt a sealed release and its manifest to a per-transfer recipient key that the destination keeps on its data volume. Import it through a live route as the release-import principal under the destination's import permission, with every step carried by the control plane's transfer requests. Prove that the seal refuses every target the source vault's reference resolvers find, source frontmatter and any download or media grant. Prove that the item lands in the permitted scope with no private owner, and that a manifest that does not match the transfer, the source workspace or the permission is refused. Prove that a destination Pod restart between seal and import keeps the release importable, and that a release request before its ticket reports pending. Prove that the seal refuses an expired ticket and an approval that a kept transfer record names, including after a restore of the governance store alone, and that the destination refuses a recipient request without a matching import permission.

## Companion control plane

These behaviours belong to the control plane's own specification change, which proves them:
- Return the same error for a workspace outside the member's authority as for one that does not exist.
- Sign only a membership revision that the cell confirmed, and deliver the current revision again to a restored cell.
- Bind a product credential and a member token issued to that same product, and refuse a product credential without a member token.
- Keep durable transfer state and retry each transfer step until an outcome. List the destinations a source workspace may release to, refuse to start a transfer to any other, and refuse a second transfer for one approval.

## Workflow follow-up

- Record proof for physical placement, backup, restore, and operator access before changing a deployment boundary.
- Migrate an existing vault only under a separately authorised plan.
