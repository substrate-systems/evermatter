## Why

A managed upgrade can end in `recovery-required` when the old worker's clean shutdown outlasts the cutover budget: its exit stays unproven, and requests are refused until the upgrade is resumed. No forwarded request is in flight by then, because the drain finishes before the first signal. The worker is still settling background work, such as derivation, projection and its lease handback.

1. The drain and the stop share the cutover deadline. A drain that waits for slow requests leaves the stop only the remainder.
2. The stop sends SIGTERM and waits. On a loaded host, that background work can take longer than the remainder, and the stop never escalates.
3. The offline migrator also draws on the same deadline, so a long stop would leave it no time either.

The upgrade path runs unattended. A stop that is only slow must not end in an outage that lasts until someone notices.

## What Changes

- The cutover budget bounds the upgrade only up to the stop's first signal.
- The stop of the old worker gets its own budget. It sends SIGTERM, waits a grace period, then sends SIGKILL to the worker's process group and each owned descendant, and waits for proof of exit for a bounded window.
- The offline migrator gets its own budget, which starts when the stop has proven exit.
- The supervisor reports its budgets in its status, and the operator tooling's polling deadline reads them there.
- Only the upgrade's stopping step escalates. Every other stop of an owned process keeps SIGTERM only.
- When the proof window ends without proof, the outcome is today's: the transition stays failed and the operator resumes it.

## Capabilities

### Modified Capabilities

- `managed-service-upgrades`: the stop and the migrator have their own budgets after the cutover, and the stop escalates to SIGKILL. The requirement "A stopped worker's replacement is awaited under the cold-start budget" changes one sentence, but its full text exceeds the strict gate's 500-character limit, so its unchanged rules move into their own requirements, restated without change (design D6). The scenario "A stream survives promotion" is corrected to name the reattach budget, which already bounds it.

## Impact

- `src/evermatter/service_manager.py`: the cutover block, the stopping step, `stop_owned_process` (an opt-in kill time), and the migrator's budget.
- `src/evermatter/service_upgrade.py`: `_transition_budget()` reads the budgets from the supervisor's status.
- `src/evermatter/service_manager.py` `status()`: reports the stop, migrator, warm and cold-start budgets.
- `docs/managed-service-upgrades.md`: the budgets table.
- Tests: `tests/test_service_manager.py` for the budgets and the opt-in escalation, and `tests/test_managed_service_e2e.py` for a real worker that ignores SIGTERM during an upgrade.
- No stored data, no schema, no new process.
