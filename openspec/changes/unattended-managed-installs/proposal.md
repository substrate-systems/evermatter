## Why

An owner can run a standing rule that installs each new release on a managed Linux service without being present. Four behaviours can delay or interrupt the upgrade.

1. **Launcher drift refuses every later release.** The supervisor runs from the launcher venv, which a worker upgrade never replaces. When a newer worker records a state format that the launcher's release predates, the supervisor reports `upgrade_blocker` and refuses every upgrade. The fix is a manual offline maintenance procedure of about forty lines. Supervisor fixes also reach a host only through that procedure, so they never arrive on their own.
2. **A drain that runs out of time gives up.** The supervisor pauses ingress and waits 30 seconds for finite requests. One long request makes the upgrade fail and discards the warmed standby. The script then points the operator at `--resume`, which answers "no transition to resume".
3. **A failed handoff throws away a ready standby.** Every failure after the old worker stops discards the standby, even when the failure happened before promotion and the standby is still ready. `--resume` then starts the target cold.
4. **An upgrade can stop a worker after long background work begins.** The worker waits for that work to finish on shutdown. A readiness sample before the stop leaves a gap in which a repair can start.

The backup command under the launcher also refuses on drifted state, so an unattended rule that backs up first fails before it reaches the upgrade.

## What Changes

- `scripts/upgrade.sh --unattended` runs an install that needs no operator. It runs as a transient user unit, so a closed caller does not end it. When the supervisor reports drift, it backs up the vault with the active worker's interpreter, verifies the backup, refreshes the launcher to the serving release, waits for full warm, and then stages and hands off the target.
- The launcher refresh is the runbook's maintenance procedure as code. It runs only when the supervisor reports `upgrade_blocker`, when a newer serving release's supervisor modules differ from the launcher's by digest, or when the worker's readiness reports launcher support for original storage unproven. `scripts/upgrade.sh --refresh-launcher` runs the same maintenance on request. It stages a release only when the caller also names one.
- The automatic stop runs only after a fixed list of preconditions passes, including quiet ingress and a working offline install of the launcher's current package set. A failed precondition stops nothing and names the check. A failure after the stop leaves the unit stopped, writes an owner-only report and leaves the transient unit failed, which doctor and the journal show. Nothing pushes an alert.
- A handoff or launcher refresh reserves a stop on a supported worker. A matrix warm gives up unless a search waits for it. A full lexical rebuild drops its temporary catalogue whether it builds from scratch or reuses a copy. An in-place reconcile gives up during its read-only walk and can hold the stop once it writes. New long work waits for the reservation to clear.
- A failed drain resumes ingress and keeps the standby. The supervisor retries the drain up to three times within a patience window and records which calls held it, without their arguments.
- A failure after the old worker stops and before promotion keeps a live standby. `--resume` promotes that retained standby after it repeats the stop proof and any migrator, so a resume needs no second warm. The transition record keeps the step that failed.
- `scripts/upgrade.sh --resume` completes a recorded transition and then runs the post-switch steps: the managed-install manifest, the CLI sync and the diarizer sidecar. Nothing resumes automatically.
- The backup command refuses drifted state in one line that names the active worker's interpreter.
- The worker's readiness reports the embedding matrix warm, so the script can wait for full warm.
- A rehearsal script runs the runbook's copied qualification end to end, so the standing rule can meet "Managed installation uses copied qualification" without a person.
- The runbook corrects its description of a standby that misses its warm budget, and its rehearsal builds the copy's launcher at the live launcher's version.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `managed-service-upgrades`: adds the unattended launcher refresh and stop reservation. Drain retries keep the standby. A failure before promotion retains the standby for `--resume`.

## Impact

Code: `scripts/upgrade.sh`, `scripts/_unattended-upgrade.sh`, `scripts/supervisor-revision.py`, `scripts/_service-common.sh`, `src/exomem/managed_runtime.py`, `src/exomem/service_manager.py`, `src/exomem/service_ingress.py`, `src/exomem/service_upgrade.py`, `src/exomem/vault_backup_cli.py`, `src/exomem/doctor.py`, `src/exomem/server_runtime.py` and `src/exomem/runtime_readiness.py` (the matrix warm field) and a new rehearsal script under `scripts/`. Docs: `docs/managed-service-upgrades.md`. Tests: `tests/test_service_installers.py`, `tests/test_unattended_install.py`, `tests/test_managed_install_rehearsal.py`, `tests/test_doctor.py`, `tests/test_service_upgrade.py`, `tests/test_service_manager.py`, `tests/test_service_ingress.py` and `tests/test_managed_service_e2e.py`.

The supervisor changes in items 2 and 3 reach a host only after its launcher runs the release that contains them. The unattended refresh delivers them, because this release changes the supervisor modules.

No public tool, MCP schema or vault state format changes. The transition record gains optional fields that older readers ignore. The active release record gains the stop protocol and the placement digest, which a launcher from before stop reservation refuses. The upgrade guide names the step for a launcher downgrade below this change. The managed runtime records outstanding stop reservations in its private directory.

Not in scope: recall during a parser-version re-derive pass after an upgrade. That work gets its own change.
