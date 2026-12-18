## 1. Budgets

- [x] 1.1 End the cutover deadline at the stop's first signal
- [x] 1.2 Bound the held-upload cleanup and the migrator each by `MIGRATION_SECONDS` from the start of their own step
- [x] 1.3 Report the stop, migrator, warm and cold-start budgets in the supervisor's status, and read them in `service_upgrade._transition_budget()`

## 2. Escalation

- [x] 2.1 Add an opt-in kill time to `stop_owned_process`; pass it only from the upgrade's stopping step
- [x] 2.2 Read `EVERMATTER_UPGRADE_STOP_GRACE_SECONDS` (a floor under the cutover's remainder) and `EVERMATTER_UPGRADE_STOP_PROOF_SECONDS`, warning and using the default out of range
- [x] 2.3 During the proof window, SIGKILL each newly observed owned descendant once

## 3. Proof

- [x] 3.1 Unit tests: a long drain leaves the stop and the migrator their budgets; no other stop sends SIGKILL; out-of-range settings warn and default; the polling client waits out a raised proof window, and falls back to its own budgets when status lacks them
- [x] 3.2 End-to-end test: a real worker that ignores SIGTERM during an upgrade is killed, the standby is promoted, and a write is served; construct the supervisor with a short cutover so the test does not wait the default
- [x] 3.3 Update the budgets table in `docs/managed-service-upgrades.md`

## 4. Delivery

- [ ] 4.1 Run the strict OpenSpec gate, merge and release
