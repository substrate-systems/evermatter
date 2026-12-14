## Why

`make-vault-store-canonical` makes the collection store the canonical home of a vault's pages in two steps, which its design D15 sets out. Step 1 makes store mode the default. Step 2 retires file mode: Windows passes acceptance, every Cloud cell migrates, and the file-mode sync machinery goes.

The open tasks of that change mixed both steps, so the change could not archive when step 1 ships. This change takes the work of step 2, and the gates of public Stage 2 retrieval that wait beyond step 1.

## What Changes

- Move the tasks of D15 step 2 here from `make-vault-store-canonical`, with their text and evidence: native Windows acceptance (was 6.3, whose evidence lines stay under 6.3 there), the Cloud cell projection decision (was 6.2), Cloud cell migration (was 7.5), Cloud cell backup and restore (was 10.9), the removal of the in-vault collection replica (was 10.13) and the deletion of the file-mode modules (was 8.1).
- Move the gates of public Stage 2 retrieval here: the outcome comparison of unit-level links (was 5.4) and the run of the outcome evaluation before public Stage 2 retrieval ships (the second half of 7.3).
- Add the steps of D15 step 2 that had no task: the releases of `VAULT_STORE_FIRST_START_V1` and `VAULT_STORE_CLOUD_V1`, the release notes of condition 4, and the lift of `VAULT_STORE_WINDOWS_UNSUPPORTED` after Windows acceptance.
- Hold the owner's read and save budgets that section 7 of `make-vault-store-canonical` continues after the switch.
- `make-vault-store-canonical` keeps D15 step 1, its gates and its switch. It archives when those gates hold, its task 5.7 closes, and its section 11 has moved to `derive-sensitivity-lineage`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None yet. The tasks add these spec deltas when they are built:

- 1.3: `hosted-tenant-cell`, whose re-admission requirement gains the fleet default's rule.
- 1.5: the register requirement of `canonical-vault-store`, and `hosted-vault-portability`, `structured-collections` and `machine-local-state-placement`, the four capabilities that D17 names.
- 1.6: the removal of the requirements that only describe file-mode sync, starting with `live-index-freshness`.

`skip_specs` comes off `.openspec.yaml` when the first of these deltas lands.

## Impact

- `openspec/changes/make-vault-store-canonical/tasks.md`: each moved task becomes a ticked line that names this change.
- This change starts with no code. Its tasks change the service, the Cloud cells and the specs when they are built.
