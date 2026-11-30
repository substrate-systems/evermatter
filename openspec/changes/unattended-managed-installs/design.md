## Context

A managed Linux service has two interpreters. The launcher venv runs the supervisor and the upgrade operator, and `scripts/upgrade.sh` calls the operator with it. Each worker release runs from its own venv under `releases/`. A worker upgrade never replaces the launcher. So a fix to the supervisor reaches a host only when its launcher is updated, and that update is the offline maintenance procedure in `docs/managed-service-upgrades.md`.

This has three consequences for an install that runs with no operator present:

- When a worker records a state format that the launcher's release does not know, `upgrade_blocker()` in `service_manager.py` reports it. The operator refuses in `service_upgrade.py` before staging, and the supervisor refuses again in its upgrade path. The backup command under the launcher refuses too, because `_vault()` in `vault_backup_cli.py` calls `require_vault_state_ready`.
- The upgrade path pauses ingress, then drains for up to 30 seconds. On a timeout it discards the standby and returns `ok: false`. `upgrade.sh` then points at `--resume`, which answers "no transition to resume" because nothing was recorded.
- Every failure after the old worker stops discards the standby. `_warm_standby` warms nothing on resume, so `--resume` always starts the target cold.

Items 2 and 3 change the supervisor. Item 1 delivers them, so its logic lives in bash in the checkout (`scripts/upgrade.sh`, `scripts/_service-common.sh`), not in `service_upgrade.py`, which runs under the launcher that may be stale.

## Goals / Non-Goals

**Goals**

- An install rule runs a release from start to verified handoff without an operator, including a launcher refresh when the supervisor needs one.
- A long finite request delays a handoff instead of failing it.
- A failure past the stop costs one `--resume` and no second warm.
- Every outcome that needs the operator leaves a report that reaches them.

**Non-Goals**

- No automatic resume. A failure past the stop stops and reports.
- No change to the state verdict requirement. The supervisor's own read still guards orchestration.
- No new control channel, public route or remote trigger.
- Recall during a parser-version re-derive pass after an upgrade is out of scope. It gets its own change, because it touches a different boundary and needs a measurement and a real-model proof first.

## Boundary with active changes

`restore-fast-runtime-and-install-parity` owns the managed-install manifest, the CLI provenance contract and the check that every visible command matches the served release (`install-readiness`). This change does not alter that contract. It only moves the existing post-switch calls into one bash function that the handoff path and `upgrade.sh --resume` both run. That change is not modified.

`make-vault-store-canonical` D15 step 1 makes a managed upgrade migrate a file-mode vault to store mode, after a product backup to its configured target. This change adds no migration. Its backup check is a precondition for the launcher stop only. When D15 step 1 lands, its migration runs inside the handoff that this change stages, after the launcher refresh. D15 may reuse the verified-backup check from D3, but neither change depends on the other. That change is not modified.

## Decisions

### D1. Refresh the launcher from bash, run detached, on the supervisor's own report

`upgrade.sh --unattended` runs these steps:

1. Re-execute itself as a transient user unit with `systemd-run --user --collect` under a fixed unit name. The caller waits for the unit and prints its report. A killed caller leaves the unit running.
2. Read the supervisor's `--status`. Decide whether a refresh is due (D2).
3. When a refresh is due, check every precondition (D3), back up and verify (D4), then run the maintenance (D5).
4. Wait for full warm after the maintenance restart (D6).
5. Stage the target and hand off, exactly as an ordinary managed upgrade does.
6. Re-read `--status`. When a blocker appears after the handoff, print that the next unattended upgrade restarts once to update the launcher.

The maintenance writes the existing transition receipt (`exomem_create_transition_receipt`) before the stop and updates its phase at each step. A run killed after the stop leaves that receipt. `upgrade.sh --refresh-launcher --resume-stopped-transition` completes the maintenance only when the receipt proves that the unit and its listeners are stopped, the same authority the installer's bootstrap resume uses.

`upgrade.sh --refresh-launcher` runs the same maintenance on request, without `--unattended`.

The rule never calls the launcher's own CLI for a state read. The backup runs under the active worker's interpreter (`status.active.python`).

Rejected alternatives:

- Install the target into the launcher. No rehearsal ever ran a target release as a supervisor.
- Route the supervisor's state reads through the target's interpreter. It still needs one launcher update to ship, so it is a possible follow-up, not a replacement.
- Swap venvs or point the unit at a release venv. It rewrites the unit, ties the supervisor to release retention and breaks script shebangs.
- Re-execute the CLI under the active interpreter. It hides which release touched the vault.
- Refresh the launcher on every upgrade. It costs a cold restart per release.

### D2. Refresh triggers

A refresh is due when any of these holds:

- The supervisor reports `upgrade_blocker`.
- The serving release declares a supervisor revision newer than the launcher's release. The revision is an integer that the package ships, beside the supervisor code that it describes. A release bumps it when its supervisor or operator changes. A launcher that predates the field counts as revision 0. This release declares revision 1, so each launcher refreshes once after this release serves.
- The `original_storage` block of `/health/ready` reports that lifecycle support is missing.

The supervisor revision is a value the code defines, because only a code change can change the supervisor. It is not a category set and needs no vocabulary registry.

A lifecycle refusal from the operator is not a trigger. It cannot fire through `upgrade.sh`, because the operator and the supervisor share the launcher.

Rejected: refresh only when blocked. A supervisor fix would then wait for the next format drift, which may never come.

### D3. The automatic stop and its preconditions

**What it prevents.** Without it, every later release is refused until an operator runs the maintenance by hand. Supervisor fixes never reach the host.

**What it costs when it fires wrongly.** Every client connection drops and the service warms cold, which on a large vault takes minutes. An in-flight request is cut. In the worst case the service stays down until the operator returns.

**Who pays.** The owner and their agents lose the service for that time.

So the stop runs only when every check below passes. The requirement "An unattended launcher stop requires proven preconditions" states this list, and "A failed launcher refresh stops and reports" states D5's failure handling and D8. A failed check stops nothing. The run exits 1, names the check and writes the report of D8.

1. The caller passed `--unattended` or `--refresh-launcher`.
2. The supervisor itself reported the trigger of D2. The script never infers drift on its own.
3. The supervisor reports `phase: ready`, with no pending or in-flight transition.
4. `status.active.python` differs from the launcher, and its release directory is intact.
5. The unit's main PID is the only listener on the service port.
6. No full lexical repair is running.
7. A dry-run install of the serving release into the launcher resolves (`uv pip install --dry-run`).
8. The backup of D4 succeeds and verifies.
9. Ingress is idle. A supervisor with the `pause` command pauses ingress and reports active and queued requests at zero within a bounded wait. On a timeout it resumes ingress and the run stops nothing. A supervisor without it gets the quiet check described below.

This release adds the `pause` command to the private control socket. A supervisor that predates it cannot pause on request. For such a supervisor, `--unattended` and `--refresh-launcher` both use the quiet check: consecutive status reads over a bounded window must show active 0 and queued 0. Otherwise the run stops nothing.

The quiet check can race one request that arrives between the last read and the stop. Its cost: that one late request may be cut, and its client retries. A cut write's outcome stays uncertain to that client until it reads again. The alternative is worse: a refresh that waits for a person would leave every host on its stale supervisor, often for days. After the first refresh, the launcher has the `pause` command, and every later refresh uses the paused check.

### D4. Backup check

The run exports `EXOMEM_VAULT_PATH`, `EXOMEM_STATE_ROOT` and `EXOMEM_VAULT_BACKUP_CONFIG` from the unit's `service.env`, through the existing `exomem_unit_env_value` and `exomem_export_setting` helpers. Then, under the active worker's interpreter:

1. `backup run --json` succeeds.
2. `backup status --json` shows a last backup at or after the run's start, with no findings.

An unconfigured backup means no stop. A refresh with no restorable snapshot would risk the vault on a maintenance that a person did not watch.

### D5. The maintenance as code

The maintenance is the runbook's offline procedure, run by the script:

1. Record the launcher's current version as the rollback version.
2. Create the transition receipt.
3. Stop the unit. Prove that the main PID, the listener and the whole service cgroup are gone.
4. Back up `service.env` and the unit file beside themselves.
5. Install the serving release (`status.active.version`) into the launcher with the matching profile.
6. Verify the unit, reload the user manager and start the unit.
7. Check `--status`, `/health/ready`, and that unauthenticated `/mcp` returns 401.

When step 5 fails, the run reinstalls the rollback version with `uv --offline` from the cache, then starts and verifies. The offline install cannot fail on an unreachable index. When the start or the check fails, the run leaves the unit stopped, as the runbook requires. It never starts an older worker over state that may have moved.

### D6. Wait for full warm before staging

After the maintenance restart, the run waits until `/health/ready` reports the warm finished: the catalogue repair done and the embedding matrix warm. Only then does it stage the target. A standby warm beside a worker that is still repairing competes with that repair, and a running full lexical repair blocks the stop in D3.

### D7. No automatic resume

The run never resumes as part of the maintenance or the handoff. A failure past the stop stops and reports. The report names the cause-specific step from the runbook before `--resume`. For a migrator outcome `timed_out`, it says to wait for the lease time-to-live. For `unsafe`, it names the rename of the superseded store.

Item 3 makes that manual resume cheap. `upgrade.sh --resume` runs the private `--resume`, then the post-switch steps: the managed-install manifest, the CLI sync and the diarizer sidecar. One bash function holds these steps, and the handoff path calls the same function. So a resume after a failure completes everything a successful handoff would have done.

Rejected: resume once automatically before reporting. A second automatic attempt on a state the first attempt did not understand can make the operator's diagnosis harder.

### D8. Stop and report

Every outcome that leaves work for the operator writes an owner-only report and fails the transient unit. The report file sits in the runtime directory with mode 600. It names the outcome, the failed check or step, the journal unit, the rollback version and the next step. A doctor check, `upgrade.unattended`, reads the latest report, as `upgrade.hook_refresh` does for hook refresh. The failed unit, the journal and doctor are the local alert surfaces that the recall canary already uses. A deployment's own notifier watches the failed unit. An exit status alone is not a report.

### D9. Drain retries keep the standby

The ingress records each active finite request's start time. Before it pauses, the supervisor waits until no finite request is older than a few seconds. It then pauses and drains as today.

A failed drain resumes ingress and keeps the standby. Calls that queued during the attempt go to the serving worker. The supervisor retries up to 3 attempts within a patience window equal to the standby warm budget. A standby that waits re-proves its graph snapshot under the existing requirement. When the attempts or the window run out, the supervisor discards the standby and the existing worker keeps serving.

The handoff record gains `drain: {attempts, holders}`. `holders` lists at most 5 requests as `{call, age_s}`. The ingress derives each label only at a failed drain and only for those holders: the method and path, plus the JSON-RPC tool name for `POST /mcp`. It never records arguments. A label it cannot derive reads `unknown`.

`upgrade.sh` reads `--status` after a failure. On `phase: ready` it prints "still serving; retry" with the holder. On `recovery-required` it points at `upgrade.sh --resume`. `_transition_budget()` in `service_upgrade.py` grows by the patience window, so the operator does not report a failure while drain attempts continue.

Rejected alternatives:

- A longer drain. The 45-second queue budget would expire the calls that queued behind the pause.
- An operator `cutover` command. It needs a person at the moment of cutover, which an unattended install does not have.
- Cancel the long request. It breaks "Upgrades retain operation ownership".

### D10. A failure before promotion keeps a live standby

A failure after the stop and before `promote_standby` keeps the standby when it is alive. These failures are the stop proof, the cleanup, the migrator and the collections rerun. `stop()` already skips the standby. The record says `standby: retained`.

`--resume` promotes a retained standby that still reports cutover readiness. It first repeats the stop proof and any migrator. When the migrator ran (`migrated=True`), the standby re-proves its snapshot before promotion. The record then says `promoted_retained`. A standby that died or lost readiness gives a cold start, recorded as `cold:<reason>`. A failed promotion still discards the standby. A supervisor shutdown discards a retained standby, because it is a child of that supervisor.

Rejected: a cold start that adopts the standby's detached catalogue. It splits one warm across two processes and their failure modes.

### D11. The backup command names the interpreter that can read the state

When `unrecognized_compatibility_ids` is non-empty, `_vault()` refuses in one line that names the active worker's interpreter. This helps a person who meets future drift. The unattended rule never depends on it, because it never uses the launcher's CLI.

### D12. A rehearsal script for copied qualification

"Managed installation uses copied qualification" stays as it is. The standing rule meets it through a script that runs the runbook's rehearsal end to end:

1. Refuse unless every path, port and environment variable is isolated from the live service.
2. Build the copy's launcher at the live launcher's version, or at a version the caller names.
3. Copy the vault and state through SQLite's backup API, and write the copy's environment file from the runbook template.
4. Start the transient unit, wait for it to settle, and run `upgrade.sh --unit-file <transient unit> --unattended --package-version TARGET`.
5. Run the probe loop through the 45-minute window and judge the four checks.
6. Write one report that keeps every decline, error and unknown attribution, and exit 1 on a hold.

The closest existing tool is `scripts/store_mode_rehearsal.py`. Its isolation preflight fits, so the new script reuses it. Its run does not: it serves a store-mode migration through the stdio door, with no supervisor, no handoff and no observation window.

### Primary sources

This design follows the "Runtime authority and security" pattern. NVIDIA's "Where Security Fits in an AI Agent Stack" (2026-08-21) says that the harness proposes, the runtime decides, and every external effect crosses enforcement. OpenAI's "Control Room" (2026-11-09) describes an independent stop that fails closed when control is unavailable. Here, the automatic launcher stop runs only on the supervisor's own report and on script-checked preconditions, never on an agent's inference. On any failed check the script stops and reports instead of improvising.

## Risks / Trade-offs

- A refresh fires and the start fails, so the service stays down until the operator returns. Mitigation: the preconditions, the offline rollback install and the report of D8.
- A retained standby holds memory after a failure until `--resume` or shutdown. Mitigation: the service already budgets two workers for the standby warm.
- A long-held request keeps delaying a release. Mitigation: the patience window bounds the delay, and the record names the holder.
- The first refresh after this release uses the quiet check, because the supervisor it replaces cannot pause on request. One late request may be cut, and its client retries.

## Migration / Rollout

1. Ship the release. Hosts keep their launcher.
2. The next `upgrade.sh --unattended` on each managed host sees the newer supervisor revision and refreshes the launcher, with the quiet check. The launcher then holds this release's supervisor and its `pause` command.
3. From then on, `upgrade.sh --unattended` refreshes the launcher with the paused check whenever a trigger of D2 fires.

Rollback: install the previous worker release with `upgrade.sh`. The launcher refresh is reversible through the same maintenance with an older version. No stored data changes.

## Proof plan

- Item 3: fault injection in `tests/test_service_manager.py`. The stop proof fails after the standby is ready, and `--resume` promotes it with no second warm. A migrator failure promotes with `migrated=True` and a re-proof. A failed promotion still discards (`test_a_failed_promotion_retains_recovery_state_and_stops_every_owned_process`). A dead retained standby gives a cold start with its reason. A shutdown discards a retained standby.
- Item 2: `tests/test_managed_service_e2e.py` runs a real request that outlasts one drain. Expect one standby spawn, a completed handoff and a holder recorded without arguments. `tests/test_service_manager.py` replaces `test_a_failed_drain_discards_the_standby_before_resuming` and covers the attempt bound and queued calls served after a failed attempt. `tests/test_service_ingress.py` covers labels and ages.
- Item 1: `tests/test_platform_upgrade.py` covers refusal without the flag, a stale backup, the install rollback and a failed start that leaves the unit stopped. `tests/test_service_upgrade.py` covers the drift report.
- Items 2 and 3 reach the supervisor only through the launcher. One copy rehearsal whose launcher holds this release proves them in place. A rehearsal on the serving release does not run them.
- Item 1: a copy rehearsal with an older launcher runs `upgrade.sh --unit-file <transient unit> --unattended --package-version TARGET`. Expect one restart, `upgrade_blocker` null, a completed handoff and all four rehearsal checks passing. Repeat with a serving release that does not resolve; expect no stop.
