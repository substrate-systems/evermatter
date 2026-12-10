## ADDED Requirements

### Requirement: A store-mode export drains first and carries its proof in the exported copy

Before it enumerates a store-mode vault, every export SHALL project the store's queued intents onto the vault under the writer lease, and SHALL refuse with `VAULT_STORE_PROJECTION_PENDING` when an intent cannot be projected. A held item SHALL NOT refuse the export. Only the exported copy's replica SHALL carry a drained-export proof: the claim, the drained store revision, the path and SHA-256 of every page the store owned at that revision, and the held paths.

#### Scenario: A drained export has no projection differences

- **WHEN** a store-mode vault with queued projections is exported
- **THEN** every queued page is projected onto the vault before enumeration
- **AND** the exported tree has no projection difference from the store at the proof's revision

#### Scenario: A held item travels beside its page

- **WHEN** an export meets a page with an item held for the person
- **THEN** the store's version is exported at the page's path, the held bytes are exported beside it, and the proof names the held path

#### Scenario: The live store never carries the proof

- **WHEN** an export completes and the live vault later hands its store metadata to another copy
- **THEN** neither the live store nor the live replica holds a drained-export proof

#### Scenario: The operator export drains a private copy

- **WHEN** the operator prepares a restored scratch vault in store mode for export
- **THEN** the preparer drains from a private copy of the restored store and coordinator database
- **AND** the restored store, WAL, marker, instance and fence stay unchanged

#### Scenario: A forged proof adopts only the owner's own Markdown

- **WHEN** an owner edits an exported tree and rewrites its proof to match
- **THEN** an import adopts that owner's Markdown as canonical and gains no other authority

#### Scenario: An intent that cannot be projected refuses the export

- **WHEN** an export meets a queued intent that the projector cannot settle
- **THEN** the export refuses with `VAULT_STORE_PROJECTION_PENDING` and exports nothing
