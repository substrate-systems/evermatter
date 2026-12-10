# Design

## Context

A page or Records row holds its own sensitivity classes in its `sensitivity` field, in registry token form. Governance cannot read them: no scope selects by class, and a note written from a labelled page holds no label. The governance kernel decides every restricted read through `_scope_matches`, and a stored scope set answers for a page while its currency proof holds. This change adds stored lineage and lets the kernel read it as a subject input.

Terms:

- **Item**: a stored page, a Records row, a row's history companion, or a binary.
- **Claim**: a citation through a relation that carries the closed behaviour `inherits_sensitivity`, as the citing item states it.
- **Effective classes**: an item's own classes plus the effective classes of every item its claims name.
- **Class scope**: a scope with a `sensitivity` selector. **Class policy**: a policy with at least one.
- **Unproven**: an item whose effective classes the store cannot prove at the request's snapshot.
- **Lineage unsettled**: the store cannot prove lineage for the vault.

## Goals / Non-Goals

Goals: a filtering caller under a class policy receives no item that holds the class and no item written from one, on every registered read; every read equals the same read on the vault without the withheld items; unknown stays visible to the owner.

Non-goals: per-version history classes, a mask or owner unlink, an owner operation that drops a retired name, `sources` as a Records tool argument, and case-blind path selectors. Each is deferred.

## Decisions

### D1. The store keeps lineage; the kernel reads it

One owner object, owner version 14, holds the derived tables. Only the store thread writes them.

- `sensitivity_items(item_id, key, content, generation)`: one row per item. `key` is the page path, `row:<row_id>`, or `history:<row_id>`. `content` is the page hash or row version the lineage was derived from. `generation` rises when the effective classes change.
- `sensitivity_support(item_id, class, basis)`: one row per class an item holds. `basis` is the closed set `own`, `cited`. A reserved unknown marker that no registry token can equal stands for "unknown".
- `sensitivity_names(lookup_key, item_id, prior)`: the lookup keys an item answers to. `prior` marks a key kept from a path the item had before a move.
- `sensitivity_claims(stater, lookup_key, reverse)`: the claims an item states. `reverse` puts the claim on the other item.
- `sensitivity_edges(citer, target, stater, lookup_key)`: resolved claims. An edge records the claim that made it, so a stater's re-derivation and a lost name each remove only their own edges.
- `sensitivity_work(kind, item_id, class)`: pending rechecks.

Two tables sit outside the owner object. `sensitivity_retired(lookup_key, class)` is durable store data: no pass rebuilds it, and a store-mode rollback keeps it and exports it with the audit trail. `sensitivity_owed(key, cited)` holds debt rows that database triggers on `page_admission` and `item_rows` write, so any build that changes an item leaves the debt, including a build without lineage.

`store_meta` holds a pages stamp, one rows stamp per collection, the claim-rules digest and a readiness mark.

Lineage holds every registered class, whatever the policy, so a simulate under a prospective policy is exact and a new class scope needs no build.

Alternatives: a read-time class view composed at every deciding route (rejected: about 30 composition sites and frontmatter citations that graph edges do not resolve); labels copied into page bytes at write time (rejected: a label added later cannot reach existing citers).

### D2. Claims resolve by name and take every match

One function reads an item's claims; it names no relation and no class. A claim names every item that answers to one of its lookup keys (the conservative path, stem and title keys of the graph's dependency lookup, identities, canonical references and prior paths) and every matching retired name. An ambiguous claim, a namesake and a reused path therefore only add classes.

### D3. Growth is synchronous; a removal is proven lazily

The page step runs in the derivation transaction after the graph rows. For each item it derives, refreshes or removes, it replaces own classes, claims, names and edges, then gives each new class to every transitive citer in one recursive statement. A lost class queues a recheck work row. One store-thread tick handles one recheck per transaction: it takes the class holders that reach the item, keeps those reachable from an `own` holder, a retired name or a holder outside that set, and deletes the rest. A cycle with no support therefore loses the class whole. Invariant at every committed snapshot: every citer holds every class its target holds.

Alternatives: three sliced phases with a `suspect` mark (rejected: one transaction per recheck is simpler, and a hub's cone fits in one transaction under the store thread's slice); growth over a budget across ticks (rejected: it adds an unsettled state on every hub label for no measured gain; the drill decides whether a budget returns).

### D4. The store thread settles row debt

A trigger records each row write's debt in the item transaction. The row derivation records the classes and claims of earlier versions on the row's history companion. The store thread settles pending rows in its background tick.

Under a class policy, a restricted writer can settle the collection's row debt in its item transaction. The store checks the debt queue against the existing bulk write limit before it derives any rows. It then repeats the release check against the updated lineage. A row with unproven classes remains withheld.

### D5. The kernel withholds what it cannot prove

`MetadataSubject` gains `sensitivity`, which is `None` when not supplied. Under a class scope, `None` or the unknown marker raises `MembershipUnresolved`. A class scope's match is not selection for the residual scope. A parent evaluated for inheritance, the writer's own new bytes and the home check pass an explicit empty tuple, each with a one-line reason. The connector boundary's placement tests compare scope sets without class scopes, so a class scope restricts only.

A request-scoped lineage reader supplies stored classes through `prefetch(keys)`, one statement per key chunk, and compares the stored `content` with the page hash in hand. The facts batch joins the same columns. With no class scope, nothing reads lineage.

### D6. A changed class queues the row

The transaction that changes an item's effective classes adds the page's path and its scope children to the scope-set queue. The existing queue check refuses the row until the scope-set pass re-derives it with the new classes. The row's `sensitivity_generation` records the generation for inspection only.

### D7. Unsettled lineage refuses, and a write's reply withholds

A filtering read under a class policy refuses with the retry outcome when a page debt row remains, the readiness mark is absent, the claim-rules digest differs, or the request overlay exceeds its bound. A pending page whose bytes add a class, a claim or a name puts its transitive citers in the request overlay, withheld for that request.

### D8. Only the owner removes a class label under a class policy

The write boundary compares the stored own classes with the proposed bytes and refuses a removal by any other principal by name.

## Risks / Trade-offs

- Store-thread and item-transaction costs are unmeasured. The store-load drill's class layouts measure them; the plan names a fallback for each bar.
- Name-based resolution over-restricts where names collide. It cannot under-restrict.
- A vault rebuilt from Markdown alone loses retired names, and file mode keeps no lineage.
- History over-restricts: a row that ever cited a classified source keeps its earlier versions restricted.

## Migration Plan

The owner version bump runs the owner pass once per store vault, queues a debt row for every Records row and sets the readiness mark when both drain. Behaviour changes only when an owner adds a class scope. Undo: the owner removes the class scope. After a code revert, the older build reads `sensitivity` as an unknown selector field and blocks the policy; its derivations leave debt rows that a roll-forward clears.
