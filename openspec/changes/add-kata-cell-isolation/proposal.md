# Run a Cloud cell canary under Kata

## Why

Cloud cells on the same host share its kernel. A Kata virtual machine gives a cell a separate guest kernel and can limit the reach of a compromised workload.

## What Changes

- Qualify Kata with the existing encrypted filesystem in an isolated K3s cluster. Use one disposable cell on a dedicated test host and a separate qualified host for recovery.
- Pin the runtime and placement in admission. The controller cannot change a qualified cell's runtime or select an unqualified host.
- Account for VM overhead in scheduling and namespace quota. Estimate capacity in the one-cell trial and verify it at the proposed occupancy before tenant rollout.
- Verify a fresh backup of the stopped cell before switching. Rehearse same-volume rollback and recovery from a Kata backup after losing the host.
- Leave Kata off by default. If a selected cell cannot start in Kata, keep it unavailable and report the failure. The operator must authorize a return to the default runtime.

## Capabilities

### New Capabilities

### Modified Capabilities

- `cloud-platform-operations` adds runtime qualification, placement and recovery for Kata cells.

## Impact

The canary uses the existing K3s host role, Helm admission policy, cellctl renderers and backup and restore Jobs. It uses disposable claims and trial-only backup and export staging destinations with scoped credentials and grants. This proposal authorizes no installation, purchase or live rollout.
