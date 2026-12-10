# Proposal

## Why

Pages and Records rows carry sensitivity class labels, but no policy can read them. An owner cannot open the vault to a connector, a confined agent or a shared audience and keep classified material out of it. A label alone is not enough: a note written from a labelled page, a row that binds it and a binary that belongs to it carry the same material.

## What Changes

- Add a `sensitivity` scope selector that selects items by their effective sensitivity classes, in store mode.
- The store derives lineage for every item: its own classes plus the classes of every item that its inheriting claims name. The store thread keeps it in every store vault.
- The kernel reads stored effective classes as a subject input. An item whose classes the store cannot prove is withheld; when the store cannot prove lineage for the vault, a filtering read refuses with the retry outcome.
- A removed item's classes stay under its retired names in durable store data.
- Records rows, their history and binaries join lineage. Row history keeps the collection floors that applied to it.
- Under a class policy, only the owner removes a class label.
- The owner sees lineage state, causes and counts in `memory_settings`, `store-mode status` and `doctor`.

## Capabilities

### New Capabilities

- `sensitivity-lineage`: the stored effective classes of every item, how they follow changes, and how unproven items are withheld.

### Modified Capabilities

- `governance-kernel`: the `sensitivity` selector, `UNRESOLVED` for unproven classes, the residual scope, the seventh effect of a restricted read and the cache key rule.
- `epistemic-graph`: the pending lineage set becomes unproven lineage.
- `sensitivity-classification`: the disclosure statement names a class scope in force, and only the owner removes a label under a class policy.

## Impact

The change adds an owner object (owner version 14) and two tables outside it. Database triggers record derivation debt. The store thread derives lineage, and request snapshots use it for release checks. A restricted write can derive its row proof before commit when the pending row count and version gaps fit the write limits. Release behaviour changes when an owner adds a class scope. This change takes over tasks 11.1 and 11.2 and the corresponding sensitivity requirements from `make-vault-store-canonical`.
