## Why

Finished work ships switched on, and a switch that does nothing is removed. Three settings break that rule.

- `EXOMEM_CLAIM_LEVEL` builds an index of the claims that pages state. Nothing in the product reads that index, so the setting costs work and keeps a second copy of page text for no gain.
- `EXOMEM_CLAIM_POLARITY_NLI` admits a stance verifier that has no caller. The review queue takes its labels from the sensing readings, which have their own setting.
- `collections.sql_queries` is on by default for a personal install and off in a Cloud cell, although a Cloud cell runs the same limited worker for one owner.

## What Changes

- **The claim index is gone.** The setting, the index and its producer are removed. Claim text extraction stays, because the sensing tier reads it.
- **No copy of page text stays behind.** An index that an earlier opt-in left is removed whole, with its journal files: when the service starts, when a page is deleted, moved or withheld, and when reconcile runs. It is derived and has no reader, so nothing is lost.
- **The stance verifier's gate is gone**, with its v2 label map, its admission path and its doctor check. The repository pin, its digest check and the local-only loader stay, because the sensing instrument uses them. The sensing setting is the one gate for a model that labels pairs.
- **SQL and saved views are on by default in a Cloud cell.** The owner's explicit setting still wins, and a configuration that cannot be read keeps SQL off.
- **A Hosted cell keeps SQL off by default.** That mode is being retired, and no limit per owner is verified for it in this repository.

A value left in a retired variable does nothing.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `frozen-verifiers`: the sensing setting is the gate, and the label map is the one that sensing uses.
- `governed-sql-queries`: the default is on for a Cloud cell.
- `machine-local-state-placement`: the retired claim index is removed.
- `multilingual-recall`: the claims sidecar no longer holds vectors.
- `command-surface`: one scenario named the removed setting.

## Impact

- Code: `claims.py`, `embeddings.py`, `index_sync.py`, `semantic_drain.py`, `audit.py`, `reconcile.py`, `doctor.py`, `server_runtime.py`, `runtime_resources.py`, `query_engine/governed_sql.py`.
- The `claims` component stays in the closed vocabulary of the durable index receipts. Earlier batches and earlier versions share that vocabulary, so a rollback still reads them. The component now owes only the removal.
- `evermatter doctor` no longer prints `verifier.frozen_stance`.
- Two active changes, `add-sensed-epistemic-model` and `ship-models-as-shared-onnx`, modify the same frozen-verifier requirement. Their deltas now name the sensing setting, so archiving them does not bring the old gate back.
- Not measured: no run of SQL in a real Cloud cell is recorded, and nobody has checked that the SQL worker's memory limit fits beside the service within the cell's limit. Task 4.1 runs both after the release.
- Undo: an earlier version with its setting on indexes the claims of pages written from then on; nothing reads that index. The Cloud default is undone per cell with `collections.sql_queries` set to `false`.
