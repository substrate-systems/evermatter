## 1. Correct the runbook and the failure message

- [ ] 1.1 In `docs/managed-service-upgrades.md` under "Budgets", state that a candidate that misses its warm budget is discarded while the existing worker keeps serving, as the code and the scenario "Standby misses its warm budget" say. Only `"standby": "unsupported"` takes the one-worker path. Proof: the runbook text matches `service_manager.py` and the spec scenario; strict OpenSpec gate and privacy gate pass.
- [ ] 1.2 In the rehearsal steps, build the copy's launcher at the live launcher's version. Proof: the runbook's step 2 names the live launcher version.
- [ ] 1.3 After a failed managed upgrade, make `scripts/upgrade.sh` read `--status`: on `phase: ready` print "still serving; retry" with the drain holder, and on `recovery-required` point at `upgrade.sh --resume`. Proof: a `tests/test_platform_upgrade.py` case for each phase.

## 2. Retain the standby after a failure before promotion (D10)

- [ ] 2.1 Keep a live standby after a stop-proof, cleanup, migrator or collections-rerun failure, recorded as `standby: retained`. Keep the failed step in the transition record as `failed_step`, instead of losing it when `phase` becomes `failed`. Discard it at supervisor shutdown and after a failed promotion. Proof: fault injection in `tests/test_service_manager.py`: a stop-proof failure after the standby is ready keeps it and `--status` names the failed step; shutdown discards a retained standby; `test_a_failed_promotion_retains_recovery_state_and_stops_every_owned_process` still passes.
- [ ] 2.2 Make the private `--resume` promote a retained standby that still reports cutover readiness, after it repeats the stop proof and any migrator. Re-prove after the migrator ran. Record `promoted_retained`, or `cold:<reason>` for a cold start. Proof: `tests/test_service_manager.py`: `--resume` promotes with no second warm; a migrator failure promotes with `migrated=True` and a re-proof; a dead retained standby cold-starts with its reason.
- [ ] 2.3 Add `upgrade.sh --resume` for managed units. Move the post-switch steps (managed-install manifest, CLI sync, diarizer sidecar) into one bash function that the handoff path and the resume both call. Proof: a `tests/test_platform_upgrade.py` case in which a resume runs the post-switch steps once.

## 3. Retry a drain and keep the standby (D9)

- [ ] 3.1 Record each active finite request's start time in the ingress. Derive labels only at a failed drain, for at most five holders, without arguments; an underivable label reads `unknown`. Proof: `tests/test_service_ingress.py` covers ages, labels, the cap and the absence of arguments.
- [ ] 3.2 Wait before each pause until no finite request is older than the threshold. Resume ingress and keep the standby after a failed attempt. Retry up to three attempts within the patience window, then discard. Record `drain: {attempts, holders}`. Grow `_transition_budget()` by the patience window. Proof: `tests/test_service_manager.py` replaces `test_a_failed_drain_discards_the_standby_before_resuming`, and covers the attempt bound and queued calls served after a failed attempt. `tests/test_managed_service_e2e.py` runs a real request that outlasts one drain; expect one standby spawn, a completed handoff and a holder recorded without arguments.

## 4. Refresh a drifted launcher unattended (D1 to D8, D11)

- [ ] 4.1 Compute the supervisor revision in bash as a digest of the installed `service_manager.py`, `service_ingress.py`, `service_upgrade.py`, `local_ingress.py` and `artifact_lifecycle.py`, under each venv's interpreter, without importing them. Proof: a `tests/test_platform_upgrade.py` case in which matching modules give no trigger and one changed module gives a trigger.
- [ ] 4.2 Add a worker-side readiness field for the embedding matrix warm, with the states `running`, `finished`, `skipped` and `failed`. Proof: a readiness test for each state; the full-warm wait in 4.4 reads it.
- [ ] 4.3 Make `_vault()` in `vault_backup_cli.py` refuse drifted state in one line that names the active worker's interpreter. Proof: a `tests/test_service_upgrade.py` case for the drift report and the one-line refusal.
- [ ] 4.4 Add `upgrade.sh --unattended` and `--refresh-launcher` in bash, in `scripts/upgrade.sh` and `scripts/_service-common.sh`: the transient unit named from the service id and reset before each run, the triggers read from their sources, the preconditions including the cached rollback dry-run and the quiet check, the backup check with the exported `service.env` variables, the maintenance with its transition receipt, the offline rollback install, the full-warm wait and the post-handoff blocker message. Proof: `tests/test_platform_upgrade.py` covers refusal without the opt-in, a stale or unconfigured backup, the install rollback, a rollback that does not resolve from the cache, a failed start that leaves the unit stopped, and the quiet check with a request that keeps the window busy.
- [ ] 4.5 Write the owner-only report for every stop-and-report outcome, leave the transient unit failed until the next run, and add the doctor check `upgrade.unattended`. Proof: a `tests/test_platform_upgrade.py` case per outcome and a doctor test for absent, healthy and failed reports.
- [ ] 4.6 Document `--unattended`, `--refresh-launcher`, `--resume`, the triggers, the preconditions, the quiet check, the local report surfaces and the absence of a pushed alert in `docs/managed-service-upgrades.md`. Proof: strict OpenSpec gate and privacy gate pass.

## 5. Script the copied qualification (D12)

- [ ] 5.1 Add the rehearsal script. Reuse the isolation preflight of `scripts/store_mode_rehearsal.py`, and refuse to start without free space for the copy. Build the launcher at the live or a named version, copy vault and state, run the unattended install, run the probe loop through the 45-minute window, and judge the four checks into one report. Remove the copy after a passing run; keep it as evidence after a failed run. Proof: a short isolated run on a generated vault produces a report with every check named; the preflight refuses a live path and a full disk; a failed run keeps its copy.
- [ ] 5.2 Rehearse on a copy whose launcher runs an older release: `upgrade.sh --unit-file <transient unit> --unattended --package-version TARGET`. Expect one restart, `upgrade_blocker` null, a completed handoff and all four checks passing. Repeat with a serving release that does not resolve; expect no stop.
- [ ] 5.3 Rehearse on a copy whose launcher holds this release, so the supervisor runs items 2 and 3. Expect all four checks to pass.

## 6. Closure

- [ ] 6.1 Run a full blind review of the exact batch, because it touches live systems and guards. Resolve the findings and merge with green PR checks.
- [ ] 6.2 Release, and verify that the next unattended install refreshes the launcher when a trigger fires and completes the handoff. Synchronize the delta and archive with `openspec archive`; run the strict gate before and after.
