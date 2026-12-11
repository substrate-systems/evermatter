## 1. Workspace authority

- [ ] 1.1 Resolve workspaces through the existing authenticated principal and a single membership authority. Prove concurrent work contexts can use one connection without changing each other and an unverified claim cannot route. Verify bounded selection for an account with many eligible memberships.
- [ ] 1.2 Enforce member and scope rules through the shared admission path. Prove personal defaults, scoped governance, and rejection of owner shortcuts on protected content.
- [ ] 1.3 Bind caches, queues, and resumption to workspace authority. Prove removal and effect ordering with an admitted write and a sealed-export attempt. Check stale results and queued effects after revocation.

- [ ] 1.4 Prove a hard-boundary switch between tenants and between two isolated matters after loading context. Prove a search in either context excludes the other matter despite dual eligibility. Check embedded and direct clients.
- [ ] 1.5 Accept version 2 origin claims only on a cell configured for them, and refuse a claim whose operation differs from the dispatched command. Prove version 1 claims behave as before.
- [ ] 1.6 Scope implicit and explicit mutation retry to the actor, workspace and context. Prove two members on one client get two writes and never each other's result.
- [ ] 1.7 Deliver signed membership revisions through the private command and apply them under the writer lease. Prove lost-receipt reconciliation, refusal of an older revision, and unavailability for a newer one.
- [ ] 1.8 Key context-bound state by actor, context and matter. Prove a continuity token, cached brief, served context or loaded method from one matter cannot answer in another.

## 2. Shared material and private memory

- [ ] 2.1 Prove personal and enterprise first saves, one canonical shared item, and private, matter, and tenant exclusions on reads and writes.
- [ ] 2.2 Compare twin workspaces across retrieval, graph, methods, records, exports, and media. Vary only the hidden corpora and verify equivalent authorised observations.
- [ ] 2.3 Run the design’s launch-scale fixture and routing latency targets. Measure both vault modes against the existing find/recall and connector budgets. Verify incomplete coverage on both surfaces.
- [ ] 2.4 Partition private memory by author across pages, collection rows, media, sources and their derived data. Prove key-match admission with 1,000 member partitions, and that a removed member's memory is visible to no member.
- [ ] 2.5 Compute keyword statistics over the admitted set. Prove twin workspaces return equal ranking order, on armed and unarmed vaults.

## 3. Directed release

- [ ] 3.1 Use existing exact approval and receipts for a directed release. Prove export and import denial, draft review, version binding, and absence of protected source metadata.
- [ ] 3.2 Prove interrupted publication and retry. Revoke source authority before sealing and destination authority before import. Lose the publication receipt and verify one outcome under current authority.
- [ ] 3.3 Demonstrate the complete workflow through a direct connector and a trusted embedded client with two tenants. Include a denied request, a sealed export awaiting receipt, and a release that the destination serves only to the approved audience.
- [ ] 3.4 Carry a sealed release as ciphertext to a live import route with one recipient registration for each transfer. Prove that a payload carrying a link, memory reference or source frontmatter is refused at seal.

## Workflow follow-up

- Record proof for physical placement, backup, restore, and operator access before changing a deployment boundary.
- Migrate an existing vault only under a separately authorised plan.
