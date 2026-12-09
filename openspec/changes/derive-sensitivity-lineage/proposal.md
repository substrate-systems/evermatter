# Proposal

## Why

Pages and Records rows carry sensitivity class labels, but no policy can read them. An owner cannot open the vault to a connector, a confined agent or a shared audience and keep classified material out of it. A label alone is not enough: a note written from a labelled page, a row that binds it and a binary that belongs to it carry the same material.

## What Changes

- Add a `sensitivity` scope selector that selects items by their effective sensitivity classes, in store mode.
- The store derives lineage for every item: its own classes plus the classes of every item that its inheriting claims name. The store thread keeps it in every store vault.
- The kernel reads stored effective classes as a subject input. An item whose classes the store cannot prove is withheld; when the store cannot prove lineage for the vault, a filtering read refuses with the retry outcome.
- A removed item's classes stay under its retired names in durable store data.
- Records rows, their earlier versions and binaries join lineage.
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

The change adds an owner object (owner version 14) with two durable tables outside it, database triggers on `page_admission` and `item_rows`, a page step in the store derivation, a row tick on the store thread, and a lineage reader in the request snapshot. A page commit is unchanged. A row write adds one debt row in its item transaction. Behaviour changes only when an owner adds a class scope. The change edits `make-vault-store-canonical` in place: its tasks 11.1 and 11.2 move here, and two of its requirements drop the sensitivity wording that this change replaces.
