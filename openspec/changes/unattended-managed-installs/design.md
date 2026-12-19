## Context

A managed Linux service has two interpreters. The launcher venv runs the supervisor and the upgrade operator, and `scripts/upgrade.sh` calls the operator with it. Each worker release runs from its own venv under `releases/`. A worker upgrade never replaces the launcher. So a fix to the supervisor reaches a host only when its launcher is updated, and that update is the offline maintenance procedure in `docs/managed-service-upgrades.md`.

This has three consequences for an install that runs with no operator present:

- When a worker records a state format that the launcher's release does not know, `upgrade_blocker()` in `service_manager.py` reports it. The operator refuses in `service_upgrade.py` before staging, and the supervisor refuses again in its upgrade path. The backup command under the launcher refuses too, because `_vault()` in `vault_backup_cli.py` calls `require_vault_state_ready`.
- The upgrade path pauses ingress, then drains for up to 30 seconds. On a timeout it discards the standby and returns `ok: false`. `upgrade.sh` then points at `--resume`, which answers "no transition to resume" because nothing was recorded.
- Every failure after the old worker stops discards the standby. `_warm_standby` warms nothing on resume, so `--resume` always starts the target cold.

Items 2 and 3 change the supervisor. Item 1 delivers them, so its logic lives in bash in the checkout, not in `service_upgrade.py`, which runs under the launcher that may be stale. `scripts/_unattended-upgrade.sh` holds the run, `scripts/upgrade.sh` sources it, and `scripts/_service-common.sh` holds the helpers that it shares with the installer.

## Goals / Non-Goals

**Goals**

- An install rule runs a release from start to verified handoff without an operator, including a launcher refresh when the supervisor needs one.
- A long finite request delays a handoff instead of failing it.
- A failure past the stop costs one `--resume` and no second warm.
- Every outcome that needs the operator leaves a report on local surfaces: the failed unit, the owner-only report and a doctor check. Nothing pushes an alert.

**Non-Goals**

- No automatic resume. A failure past the stop stops and reports.
- No change to the state verdict requirement. The supervisor's own read still guards orchestration.
- No new control channel, public route or remote trigger.
- Recall during a parser-version re-derive pass after an upgrade is out of scope. It gets its own change, because it touches a different boundary and needs a measurement and a real-model proof first.

## Boundary with active changes

`restore-fast-runtime-and-install-parity` owns the managed-install manifest, the CLI provenance contract and the check that every visible command matches the served release (`install-readiness`). This change does not alter that contract. It only moves the existing post-switch calls into one bash function that the handoff path and `upgrade.sh --resume` both run. That change is not modified.

`make-vault-store-canonical` D15 step 1 makes a managed upgrade migrate a file-mode vault to store mode, after a product backup to its configured target. This change adds no migration. Its backup check is a precondition for the launcher stop only. When D15 step 1 lands, its migration runs inside the handoff that this change stages, after the launcher refresh. D15 may reuse the verified-backup check from D3, but neither change depends on the other. That change is not modified.

## Decisions

### D1. Refresh the launcher from bash, run detached, on triggers read from named sources

`upgrade.sh --unattended` runs these steps:

1. Re-execute itself as a transient user unit with `systemd-run --user`, without `--collect`. The unit name derives from the service id, so a rehearsal service and the live service cannot collide. Before each new run, `systemctl --user reset-failed <name>` clears the previous run, so a failed unit stays visible until then. The caller waits for the unit and prints its report. A killed caller leaves the unit running.
2. Read the supervisor's `--status`. Decide whether a refresh is due (D2).
3. When a refresh is due, check every precondition (D3), back up and verify (D4), then run the maintenance (D5).
4. Wait for full warm after the maintenance restart (D6).
5. Stage the target and hand off, exactly as an ordinary managed upgrade does.
6. Re-read `--status`. When a blocker appears after the handoff, print that the next unattended upgrade restarts once to update the launcher.

The maintenance writes the existing transition receipt (`exomem_create_transition_receipt`) before the stop and updates its phase at each step. `upgrade.sh --refresh-launcher --resume-stopped-transition` changes the launcher only after it proves unit and listener exit. With a protected stop in `dispatch-possible`, the same command can first finish the stop while the unit still serves (D13). Other unattended or refresh runs hold while the receipt requires recovery. The hold names the resume command and keeps the original report (D8).

`upgrade.sh --refresh-launcher` runs the same maintenance on request, without a trigger: steps 1, 3 and 4, with the preconditions of D3. It refreshes the launcher only. It stages and hands off a release only when the caller also names one with `--package-version`. An operator who refreshes after a worker rollback therefore does not hand off the release that was rolled back.

The rule never calls the launcher's own CLI for a state read. The backup runs under the active worker's interpreter (`status.active.python`).

Rejected alternatives:

- Install the target into the launcher. No rehearsal ever ran a target release as a supervisor.
- Route the supervisor's state reads through the target's interpreter. It still needs one launcher update to ship, so it is a possible follow-up, not a replacement.
- Swap venvs or point the unit at a release venv. It rewrites the unit, ties the supervisor to release retention and breaks script shebangs.
- Re-execute the CLI under the active interpreter. It hides which release touched the vault.
- Refresh the launcher on every upgrade. It costs a cold restart per release.

### D2. Refresh triggers

A refresh is due when any of these holds:

- **Blocked supervisor.** The supervisor's `--status` reports `upgrade_blocker`.
- **Newer, changed supervisor code.** The serving release's version is newer than the launcher's, and its supervisor revision differs from the launcher's. A worker rollback therefore never refreshes the launcher downward. The revision is a digest of the shipped supervisor and operator modules: `service_manager.py`, `service_ingress.py`, `service_upgrade.py`, `local_ingress.py` (the local listener the supervisor serves) and `artifact_lifecycle.py` (the lifecycle ids the supervisor passes to workers). The script computes it in each venv from the installed module files, under `status.active.python` for the serving release and under the launcher for the launcher. It imports nothing, so a launcher of any age reports a digest. Nobody bumps a number by hand. A comment-only edit to one of these modules costs one extra restart, which is cheaper than a forgotten bump.
- **Missing lifecycle support.** The worker's `/health/ready` reports the `original_storage` block with reason `launcher_support_unproven`.

The five-file digest is a cost choice, not a complete set. The supervisor also runs code it does not cover: `state_migration`, the collection store's `handoff_state`, `authority`, `connection`, `capability` and `schema`, `writer_lease`, `governance.raw_protection`, `server_auth` and `auth_sessions` through `local_ingress`, and the third-party pins. A digest over that real set would change on nearly every release, which is the rejected option of refreshing on every upgrade. A fix outside the five files reaches a host through `upgrade.sh --refresh-launcher`, which refreshes the launcher to the serving release and stages nothing, or through an edit to one of the hashed files.

A lifecycle refusal from the operator is not a trigger. It cannot fire through `upgrade.sh`, because the operator and the supervisor share the launcher.

Rejected: refresh only when blocked. A supervisor fix would then wait for the next format drift, which may never come.

### D3. The automatic stop and its preconditions

**What it prevents.** Without it, every later release is refused until an operator runs the maintenance by hand. Supervisor fixes never reach the host.

**What it costs when it fires wrongly.** Every client connection drops and the service warms cold, which on a large vault takes minutes. An in-flight request is cut. In the worst case the service stays down until the operator returns.

**Who pays.** The owner and their agents lose the service for that time.

So the stop runs only when every check below passes. The requirement "An unattended launcher stop requires proven preconditions" states this list, and "A failed launcher refresh retains recovery and reports" states D5's failure handling and D8. A failed check stops nothing. The run exits 1, names the check and writes the report of D8.

1. The caller passed `--unattended` or `--refresh-launcher`.
2. Each trigger is read from its named source in D2, never inferred.
3. The supervisor reports `phase: ready`, with no pending or in-flight transition.
4. `status.active.python` differs from the launcher, and its release directory is intact.
5. The unit's main PID is the only listener on the service port.
6. No full lexical repair is running.
7. A dry-run install of the serving release into the launcher resolves (`uv pip install --dry-run`).
8. The installer rebuilds the launcher's complete package set offline from the private cache described below. A failed proof leaves the unit running.
9. The backup of D4 succeeds and verifies.
10. Ingress is quiet: consecutive status reads over a bounded window show active 0 and queued 0. Otherwise the run stops nothing.

The unit has `KillMode=control-group`, `Restart=always` and `RestartSec=5` (`scripts/exomem-managed.service`). A plain `systemctl stop` sends SIGTERM to the supervisor and the worker at once, and the worker's own uvicorn grace is 2 seconds (`timeout_graceful_shutdown` in `server.py`).

On SIGTERM, uvicorn finishes its graceful shutdown and gives active calls the supervisor's 10-second grace. Uvicorn then restores the earlier signal action and raises SIGTERM again. A supervisor with a matching protected unit stop catches that replay so it can close ingress and record the result before stopping the worker. If ingress fails to drain, the supervisor leaves the repair fallback in place. A legacy supervisor exits on the replay and systemd stops the remaining processes.

The protected stop uses the single systemd job in D13. A serving worker from before stop reservation cannot prove its vault and state root, so the launcher never stops it. An unattended run that finds one stages the release through the ordinary handoff and leaves the refresh for a later run. The worker that the handoff starts records the proof that the refresh needs.

The protected stop gives the supervisor's 10-second grace to calls that start after the last quiet read. A call that outlasts the grace loses its connection and retries. A cut write's outcome stays uncertain until its client reads again.

Rejected: a new `pause` control command. It would save only that late call that outlasts 10 seconds. It also reaches a host only after a refresh, so the first refresh would still need the quiet check.

### D4. Backup check

The run uses the unit's vault and state paths. It takes `EXOMEM_VAULT_BACKUP_CONFIG` from the unit's `service.env` when set. Otherwise it uses the invoking shell's backup configuration and resolves its relative paths from the invoking directory. The active worker's interpreter runs both checks in isolated mode (`-I`):

1. `backup run --json` succeeds.
2. `backup status --json` shows a last backup at or after the run's start, with no findings.

An unconfigured backup means no stop. A refresh with no restorable snapshot would risk the vault on a maintenance that a person did not watch.

### D4a. Keep the installed launcher as a private local cache

A freeze loses the wheel source. Even an exact pin from the original index can supply different files today. The installed files supply the rollback set. The shared uv cache can disappear during recovery.

1. Check that the launcher has a dedicated virtual environment and a stable base interpreter.
2. Exclude the worker, vault, state, service configuration and runtime from that directory.
3. Exchange disposable directories in the launcher parent and runtime to prove the actual rename boundary.
4. Check free blocks and inodes before copying. Allocate a private recovery reserve before the stop.
5. Copy the environment into private scratch. Use copy-on-write where available and independent copies otherwise.
6. Compare the original and copied trees by relative path, type, permissions, link target and file content.
7. Verify the copied interpreter, complete freeze and launcher version offline.
8. Flush each copied file and its directories from the leaves up.
9. Publish the copy, tree digest, directory identity, version and freeze in the private runtime.
10. Flush the record and both parent directories before recording the stop.

Keep the existing forward dry run. The new preflight makes no package download or full profile install. Its only large write is the copy. Count the launcher's entries and round each file up to filesystem blocks, including independent copies of hard links. Allow for directory entries and filesystem metadata. Require room for the copy, the recovery reserve and another launcher of headroom for ongoing writes. Recheck that headroom after copying and clean up incomplete copies on failure.

Take the operator lock before copying and check that no transition or stop already has authority.
Record the launcher, private scratch and copy directory identities before copying any package.
On the next fresh run, reclaim only abandoned copies whose identities still match.
Read the offline inventory without the forward install's package configuration or cache.

The dry run proves resolution only. A larger incoming profile can exhaust disk space after the stop. Treat that as a failed forward install. Protect recovery independently of the size of the incoming profile. Preallocate space for the receipt and report in the private runtime, including spare directory entries for temporary files. Release it before recording a forward success, starting offline rollback or writing the failure record on a signal. On explicit resume release it before the first runtime write. Recreate it before retrying a forward install. If that fails, restore offline. The exchange needs no second copy. Test a larger profile failing with a full volume. The old launcher must still start and the failure must remain visible.

This reserve protects the recovery writes on the runtime volume. It cannot cover arbitrary concurrent writes, other volumes or a service that requires extra space to start. D8 reports a failed restart.

Preserve internal links and the base interpreter binding. Refuse editable installs, external import and package namespace paths, external package links, special files and nested mounts. Never share writable file inodes with the launcher or uv. Keep the copy until the transition closes. Insufficient space, unsupported layouts and failed checks leave the service running. The operator must replace unsupported packages before retrying. This prevents a false restoration when the original source disappears. A refresh needs up to one extra environment on disk.

A custom finder can load external code only when the launcher first imports a package.
Reject additional path hooks and package finders except the virtual environment and distutils shims from uv and setuptools.
Do not treat third-party packages under the base interpreter as standard library namespaces.

Copy and verify both trees before reserving the worker. During the reservation, read both trees again before publication. This catches changes during the backup and quiet checks. The reservation lasts longer for large launchers.

After a failed install, verify the saved identity and digest. Exchange the stopped launcher with the copy in one Linux rename operation. The original path keeps its interpreter, entry points and absolute references.
Check all bytes before exchange. A failed start can populate the Python bytecode cache.
Keep its digest separate. If only that cache changes, invalidate cached bytecode with a verified source file before restarting.
Include temporary cache files left by an interrupted Python write. Treat sourceless bytecode as installed package content.
On stopped resume, disable site initialization until the active worker can read the settings and verify the binding.
Check the restored copy before loading any launcher packages.
Flush both parent directories after the exchange, including on resume. Verify the restored tree, complete freeze and version before recording rollback and starting the service.

Use the same recovery in the script and in the operator's explicit resume. Read resume settings from the active worker because an interrupted install can leave the launcher without its package. Verify the restored tree and package set even when a receipt already records the rollback and the unit remains stopped. If an interruption left the saved directory at the launcher path, finish verification there. Never exchange it back or retry the forward install over that copy. Keep the unit stopped and report any failed verification. Older transitions with only a freeze retain their existing offline recovery.

A reboot can start the restored launcher before the script records the exchange.
Verify the serving generation, the exchange identities, installed files and package list without clearing live caches.
Report the failed install and restored version even when the new boot supersedes the stop.

Update the failed-refresh requirement, task 4.4 and the managed upgrade runbook together. Direct the operator to explicit resume for a private copy. Reserve offline uv commands for older freeze-only transitions.

Prove the restore with real packages from different sources. Include an extra package and a changed profile. Remove the shared cache and indexes, replace a wheel with another build of the same version and leave an extra file. Verify the original contents and absence of the extra file. Interrupt recovery after exchange and resume it. A damaged copy must prevent startup.

#### D4b. Establish the unit state before inspecting the launcher on resume

An unavailable unit state says nothing about whether a replacement runs.
Even reading the installed version can load stale startup bytecode.
Keep the launcher's path as the unit identity. Use the independent worker for every status request during resume.
Read its path from the existing active record with site initialization disabled.
Require a separate worker environment as at preflight.

Keep every observation before proof independent of launcher startup, including nested subprocesses.
The hosted-root validator always runs under the same worker interpreter that checked placement, including with a positive supervisor PID.

First resolve outstanding stop reservations under D13. In particular, a supervisor in cleanup-held has no ready worker.
Verify the exact held cleanup intent, supervisor and binding with the worker interpreter.
Retire only that matching intent and wait for the supervisor to admit a worker.
If a proof fails, leave the intent alone. A later timeout preserves the transition receipt for retry.
This step permits no launcher inspection.

Then choose one path before reading the launcher version, revision or imports.

1. For a stopped unit, prove stop authority, empty processes and listeners, and the original binding.
   For an installed rollback, verify the restored copy and discard changed source-backed caches under D4a.
   For an incomplete exchange, identify the two directories before deciding whether to finish the exchange.
   Keep the existing forward-install and legacy receipt checks.
2. Otherwise, obtain ready status through the worker interpreter. Match its release, runtime, launcher, port and worker to the receipt and unit.
   Require a positive supervisor PID and prove the replacement through the existing independent unit and worker checks.
   Check the listener and readiness. Recheck the same worker generation through the worker interpreter.
   Only then inspect launcher imports and identity. Retain the final generation and import checks before acceptance.
   Never clean caches or start the unit on this path.
3. If neither proof succeeds, report unknown state and leave the receipt, image and unit alone.
   A transient manager failure costs the operator another resume attempt. It cannot authorize launching unchecked code.

Use the same worker status path when retiring an obsolete stop or resuming cleanup.
Keep the existing start and final readiness checks. Do not retry an installation merely to resolve an uncertain observation.

Exercise a stopped rollback with a failed state lookup and a stale startup cache.
Verify no launcher startup, no restart and an intact rollback receipt. Restore observation and resume successfully.
Exercise the running replacement, held cleanup and previous-boot cases with the same status reader.
Verify hosted placement with an unavailable launcher and a working validator in the independent interpreter.

#### D4c. Retire the published copy only on a proven launcher

The published copy and its rollback set in the runtime directory are retired by one check. The exit trap's scratch removal and the reclaim of abandoned, never-published copies stay outside it.

The proof is one fact: the installed half of the launcher's digest equals a digest that the rollback set records. Only the installed half counts, because the serving interpreter writes bytecode and a stopped restore clears caches; both change only the generated half. The rollback set records the snapshot's digest when it is published. When the receipt records `forward_install` and the started launcher's readiness is verified, the script syncs the launcher and appends its installed digest to the same record; one walk serves both the append and the check. The supersede path records no forward install, so it appends nothing. The proof therefore lives as long as the copy, survives the receipt clear, and lets the next fresh run retire a copy that no receipt owns. A file that vanishes during the walk counts as generated when it is a source cache, and otherwise makes the check retry once.

Each caller runs the check before it marks or clears the receipt. On success it marks the receipt `copy_retired`, retires the copy and set, and then clears the receipt. A missing copy and set pass the check. Resume reads the rollback set only when the receipt lacks that mark, so a crash after retirement leaves a receipt that resume finishes for a forward install and for a rollback alike. On failure under a receipt nothing changes: the copy, the rollback set and the receipt stay, and the run reports a failed refresh whose next step is the explicit resume. Two callers retire the copy and name the failed check in the report instead, because no install can have run before them: a withdraw that finds a captured receipt whose stop was prepared but never armed, and a supersede while an ordinary stop record is still outstanding. An install runs only after its stop record is cleared.

When the receipt records `forward_install` but no digest was appended, because a reboot or crash came before acceptance, resume verifies the serving launcher's readiness and installed package set, then appends its digest and retires the copy as the success path does. Otherwise the explicit resume, never the timer, finishes that state. When a verified replacement serves a launcher that matches no recorded digest, resume decides before it marks the receipt superseded. It runs the exact-worker protected stop of D13 on that replacement and continues down the stopped path: verify the copy, restore it, start and verify. The script already stops a proved replacement unattended after a failed refresh (D5), so the same stop serves here. That decision lives only in the run. If the resume dies after the stop and before the restore, the next resume takes the ordinary stopped path and installs forward, as after a crash during an install. It ends on a verified launcher whose digest the set then records.

A rollback set from an older release that holds only a freeze records no digest. Resume keeps the older freeze-only recovery for it. A fresh run retires any published copy and set, with a digest or freeze-only, when no receipt or stop record exists, because no transition owns it and nothing can restore from a set without a receipt. When the launcher's installed files match no digest that the set records, the report names that mismatch, so the unknown state stays visible.

Why: the review findings about the copy were interrupted steps that left states no path owned, in both directions. One deleted the copy while a changed launcher served. Others left copies behind until space ran out. A proof kept with the copy, checked before the receipt changes, serves both: it never retires a copy that a changed launcher still needs, and every copy has a path that retires it.

### D5. The maintenance as code

The maintenance is the runbook's offline procedure, run by the script:

1. Record the launcher's version and the proved rollback set from D4a.
2. Record the transition receipt in the installed unit's private runtime directory.
3. Stop the unit with the sequence of D3. Prove that the main PID, the listener and the whole service cgroup are gone.
4. Back up `service.env` and the unit file beside themselves.
5. Install the serving release (`status.active.version`) into the launcher with the matching profile.
6. Reload the user manager, verify the loaded binding, and start the unit.
7. Check the running binding, `--status`, `/health/ready`, and the unauthenticated `/mcp` returns 401.

When step 5 fails, the run restores the launcher from D4a's private cache, then starts and verifies the recorded worker. Precondition 8 already proved that this install works without an index. A failure during startup or verification stops a proved replacement with the protected stop. Report the unit stopped after proving exit. If proof is missing, preserve the unit and report its observed state with the explicit recovery step.

### D6. Wait for full warm before staging

After the maintenance restart, the run waits until `/health/ready` reports the warm finished: the catalogue repair done and the embedding matrix warm. Today the matrix warm is only a log line (`embedding matrix warm finished` in `server_runtime.py`). This change adds a worker-side readiness field for it, with the states `running`, `finished`, `skipped` and `failed`. The wait ends on any state but `running`, inside the cold-start budget, and the report shows a `skipped` or `failed` warm. A serving release that predates the field reports none. Then the run waits for the lexical repair to finish, then for a bounded settle window inside the cold-start budget, and the report records the warm state as `unknown`. The settle window is sized to the matrix load measured in a large-vault rehearsal, not a guess. Only then does the run stage the target. A standby warm beside a worker that is still repairing competes with that repair, and a running full lexical repair blocks the stop in D3.

### D7. No automatic resume

The run never resumes as part of the maintenance or the handoff. A failure past the stop stops and reports. The report names the cause-specific step from the runbook before `--resume`. After a failed handoff, the script reads the supervisor's `--status`: the failed step from `pending.failed_step` (D10), and the collections migrator's outcome from the failed transition's handoff record. For the outcome `timed_out`, the report says to wait for the writer lease time-to-live. For `unsafe`, it names the rename of the superseded store. For any other failure, it names the failed step and `upgrade.sh --resume`. A later unattended run that finds the transition still waiting writes the same report and stages nothing.

Item 3 makes that manual resume cheap. `upgrade.sh --resume` runs the private `--resume`, then the post-switch steps: the managed-install manifest, the CLI sync and the diarizer sidecar. One bash function holds these steps, and the handoff path calls the same function. So a resume after a failure completes everything a successful handoff would have done.

Rejected: resume once automatically before reporting. A second automatic attempt on a state the first attempt did not understand can make the operator's diagnosis harder.

### D8. Stop and report

Every outcome that leaves work for the operator writes an owner-only report and fails the transient unit. The report file sits in the runtime directory with mode 600. It names the outcome, the failed check or step, the journal unit, the rollback version and the next step. The next step names any event recovery still needs and the command that can proceed after it. For a refresh that left the unit stopped, use `upgrade.sh --refresh-launcher --resume-stopped-transition` with the run's own options. A doctor check, `upgrade.unattended`, reads the latest report, as `upgrade.hook_refresh` does for hook refresh. The failed unit stays failed until the next run resets it (D1).

Nothing pushes an alert. The failed unit, the owner-only report, the journal and the doctor check are local surfaces, the same kind the recall canary uses. An exit status alone is not a report.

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

The transition record keeps the step that failed. Today the failure path overwrites the record's `phase` with `failed` (`self.records.phase("failed", ...)` in the upgrade path), so the step is lost. The record gains a `failed_step` field, written with the failure, so the report of D8 and `--status` can name the cause-specific step.

Rejected: a cold start that adopts the standby's detached catalogue. It splits one warm across two processes and their failure modes.

### D11. The backup command names the interpreter that can read the state

When `unrecognized_compatibility_ids` is non-empty, `_vault()` refuses in one line that names the active worker's interpreter. This helps a person who meets future drift. The unattended rule never depends on it, because it never uses the launcher's CLI.

### D12. A rehearsal script for copied qualification

"Managed installation uses copied qualification" stays as it is. The standing rule meets it through a script that runs the runbook's rehearsal end to end:

1. Refuse unless every path, port and environment variable is isolated from the live service, and unless the scratch filesystem has free space for the vault, the state and one release environment.
2. Build the copy's launcher at the live launcher's version, at a version the caller names, or from a local wheel the caller names. The wheel lets a rehearsal run this release's supervisor before the release is on the package index.
3. Copy the vault and state through SQLite's backup API, and write the copy's environment file from the runbook template.
4. Link the copy's unit file into the user manager's runtime directory and start it. A transient unit vanishes when it stops, and the launcher refresh stops and starts the unit. Wait for the unit to settle, and run `upgrade.sh --unit-file <linked unit file> --unattended --package-version TARGET`.
5. Run the probe loop through the 45-minute window and judge the four checks.
6. Write one report that keeps every decline, error and unknown attribution, and exit 1 on a hold.
7. Remove the copy after a passing run. After a failed run, keep the copy as evidence and name its path in the report.

The closest existing tool is `scripts/store_mode_rehearsal.py`. Its isolation preflight fits, so the new script reuses it. Its run does not: it serves a store-mode migration through the stdio door, with no supervisor, no handoff and no observation window.

### Primary sources

This design follows the "Runtime authority and security" pattern. NVIDIA's "Where Security Fits in an AI Agent Stack" (2026-08-21) says that the harness proposes, the runtime decides, and every external effect crosses enforcement. OpenAI's "Control Room" (2026-11-09) describes an independent stop that fails closed when control is unavailable. Here, the automatic launcher stop runs only on triggers read from their named sources and on script-checked preconditions, never on an agent's inference. On any failed check the script stops and reports instead of improvising.

### D13. Reserve the stop at the work boundary

A readiness read gives a snapshot. A full repair can start after that read and before the signal. Reading repair state on the health path can itself wait for a repair lock. Both stop paths need the same reservation at the point where work starts.

Reuse the private managed runtime directory for a versioned, owner-only lock file. Create one stable inode for the unit and never replace it. The worker records its protocol, process identity and lock identity in that private directory before it admits work. The launcher can read this record with a legacy supervisor. Public health stays identity-free. Verify worker identity against the serving socket and process before using the record. Use the existing operator lock to serialize launcher runs.

A protected refresh reserves a stable installed binding. Supported unit reconfiguration, including changes to the helper or vault binding, takes the existing operator lock and checks for an outstanding stop intent. After `dispatch-possible`, the binding stays reserved across launcher death until recovery records definitive rejection or a settled stop with exit proof. Apply this rule to the installer and each supported unit writer before enabling reservation. A direct change to the unit through systemd outside the managed operator needs separate coordination. An already committed systemd stop acts on the bound unit name. The grace helper runs for a live main process after a successful start. When systemd stops a replacement that is still starting, the unit reservation holds new work and systemd can clean up the cgroup directly.

Acquire a shared lock at the matrix producer, including loads requested by recall, startup and write catch-up. Hold it until the matrix thread finishes. A held startup load keeps a retry with the worker's existing recovery loop. It reports a hold until a real load finishes.

A lexical flight takes the same lock before it claims work. A targeted pass can discover it needs a full pass, so it shares the lock through that decision and through publication or durable deferral. It keeps existing durable receipts until verification. Where the target cannot reconstruct pending work from those receipts and catalogue state, record the obligation before the flight releases its claim. Work offered while the stop holds the lock can remain in an existing durable receipt or be found again by a later read. It can report queued only after it has a durable receipt. On withdrawal, the current worker retries deferred work. After promotion, the target replays the receipts and checks catalogue authority before clearing the obligation. A worker that uses the store catalogue leaves the retired file catalogue inactive.

Before a file-mode stop can dispatch, persist a full-repair fallback in the existing lexical repair record. This covers a late observation if the outgoing worker dies or cannot persist its final repair work. If the launcher cannot make the record durable, the worker keeps serving. After the ingress and repair producers stop, the exact outgoing worker can replace that fallback with the outstanding repair obligation. Preserve a broader obligation already in the record. When the shutdown cannot prove quiescence, the fallback survives. A worker that positively identifies the store catalogue needs no file-mode fallback.

The plain supervisor takes an exclusive lock after it drains ingress, before it creates a receipt or detaches streams. When the serving worker proves its placement, verify the supervisor's own placement before reading vault compatibility. Verify the planned child environment before draining. Hold that environment through preparation and startup. A standby also proves its vault and state directory from its own process. The offline migrator and held-upload cleanup check that placement in their own process before they enter maintenance. Record only the placement digest in the transition receipt and accepted worker record. Explicit resume and automatic worker restart prove the recorded placement before continuing. A cold start proves it too while a stop intent or launcher refresh receipt is open, because those records guard the stop-to-start window. Any other cold start proves the placement from the unit's current environment, starts the worker on it and records its digest, so an operator's move of the vault or state directory takes effect at the next unit start. A mismatch before stop keeps the current worker serving. Use the offline procedure if the supervisor's placement differs or the target cannot report placement. A serving worker from before placement proof keeps the existing upgrade path. The launcher takes the same lock after the backup, offline-install proof and ingress checks, before it creates a receipt. Contention keeps the current worker serving and reports the hold. A standby that exits before stream detachment cannot authorize a stop.

A compatible store-mode rollback can use a worker that predates stop reservation. The supervisor probes placement through that release's own settings loader. It launches the predecessor in the same working directory with the proved paths. The predecessor's guarded entry point checks placement after loading its settings and before opening vault state. The supervisor binds the proof to the process that answers on the private standby socket. It rechecks the live process and target if resume retains that standby. The active release record retains the placement digest. The same guard proves placement again after a worker crash, and on a supervisor restart it proves the recorded or the newly recorded placement as above.

Record one owner-only stop intent under the lock with phase `prepared`. Existing transition receipts name its attempt but cannot dispatch a stop. Immediately before dispatch, persist `dispatch-possible`. A producer checks the matching intent under its shared lock. This protects the worker if the stop holder loses its lock before exit can be proved. Plain handoff binds the intent to the owned worker. A launcher refresh binds it to the verified unit, boot, cgroup and configured binding. A replacement within that same unit must also honour it.

Cancel a `prepared` attempt by withdrawing its receipt and intent without sending a signal. If withdrawal fails, a retry verifies the same serving worker and finishes withdrawal before starting a new attempt. If the supervisor died, ordinary startup verifies the old invocation's exit and recovers the last serving artifact after withdrawal.

Withdraw after dispatch only on a definitive rejection. A lost reply leaves dispatch unproven, even if a status read finds no stop job. For an ordinary launcher refresh in the same boot, explicit resume observes any existing job and leaves an unresolved intent in place. If the recorded worker has exited and no job remains, resume can retire the attempt after it verifies the replacement. Exact failure cleanup can retry dispatch while its worker generation remains bound and replacement admission is held.

After a reboot, resume checks the recorded boot, attempt and loaded binding. An inactive unit needs an empty cgroup and unbound listeners. A reused process number cannot identify a worker from the previous boot. After exit proof, resume persists the stopped phase and its advice before clearing the intent. If a replacement is already serving, verify its worker and the bound listener. Record that the old stop was superseded before clearing its intent and receipt. Explicit resume can finish either cleanup step after interruption. The replacement keeps serving. A new refresh takes a fresh backup and prepares a new stop. If the launcher died, doctor uses the intent or persisted report to give the matching resume step.

For a protected launcher refresh, dispatch one systemd stop job for the bound unit. The managed installer deploys a bounded `ExecStop` helper. Installers lock the unit name even when they use different service roots. A triggered refresh of an existing unit can install the same helper and its managed drop-in under the operator lock. Reload the user manager without restarting the service. Before backup and dispatch, verify that the loaded unit and running processes match the backup's vault, state root, and listener. Record the verified helper's digest in the intent. Check the installed helper again before submitting a stop job, including on resume. Use the same shipped drop-in for new and existing units. A foreign `ExecStop` or failed verification holds the refresh and reports the loaded definition to reconcile. Preserve the previous working definition on a failed deployment.

Read the manager's inherited placement and the loaded unit's assignments and environment files in systemd order. Require explicit paths for refresh so optional glob matches cannot introduce unchecked placement. The supervisor and verifier use the same bounded regular-file reader. Validate any hosted placement against the resolved state directory. The launch supplies the managed worker's canonical placement. Its working-directory `.env` supplies other settings. Before it opens state, the worker compares its effective placement against any bound launcher receipt. It then records the effective placement digest with its PID and generation. The launcher checks that private record. If an earlier worker has no proof, keep it serving. Use the ordinary worker handoff when the supervisor supports it. If the supervisor reports an upgrade blocker, use the offline launcher maintenance procedure. Standalone startup still applies its working-directory `.env`.

Record the installed launcher and active worker interpreters, release and supervisor digest when the forward install or offline rollback completes. Keep the two outcomes distinct in the receipt. Before starting the unit, prove that its loaded command selects the verified launcher package. New units use isolated Python. A legacy command needs a positive import-placement proof. Repeat the check against the running process before accepting startup. For a stopped unit, explicit resume verifies the recorded install and proves the control group and listeners are empty before retrying an interrupted start. Verify the running release if the recorded worker already serves. A forward install continues through warm-up. An offline rollback completes after it verifies that the previous release serves and reports that the refresh failed. Retire an obsolete stop after replacement verification and start any later refresh with a fresh backup.

The runtime receipt remains authoritative after the original stop intent clears. Install, restart, and handoff check the same receipt even when the caller uses another state root. An explicit resume can adopt a verified older receipt when the runtime has none. Publish the runtime receipt durably before retiring that older copy. The launcher records the replacement's generation before checking its endpoints and rechecks it after they answer. Failure cleanup can target only that recorded worker and records its own attempt. An unanswered dispatch keeps that attempt for explicit resume.

A dispatched exact cleanup can still stop the bound unit after its worker exits. The supervisor holds new worker admission and reports `cleanup-held` until recovery clears that intent. Explicit resume proves the recorded process generation has exited, the loaded binding still matches, and systemd has no queued stop job. It then retires the obsolete intent and keeps the forward receipt. The held supervisor starts its worker and the launcher verifies it normally. If a replacement is already serving, resume verifies it before retiring the intent.

The helper checks the authorised intent, reads the selected main process from systemd and signals it by process descriptor. It gives the supervisor its configured grace after the signal. Before dispatch, verify that the loaded stop timeout covers both bounded helper setup and the grace. Helper installation raises a short timeout and preserves a longer loaded timeout. If a competing definition leaves the timeout too short, restore the previous helper files and leave the worker serving. The stop job then applies the existing bounded control-group cleanup and suppresses automatic restart. Before replacing the launcher, prove that the stopped control group has disappeared or successfully read every child process list and prove they are empty. The managed restart command takes the operator lock and checks pending transitions before it restarts the unit. The helper uses only the interpreter's standard library and the existing systemd tools, so a supported worker can use it with a legacy supervisor. [systemd 255 service units](https://www.freedesktop.org/software/systemd/man/255/systemd.service.html) · [Linux process-descriptor signalling](https://man7.org/linux/man-pages/man2/pidfd_send_signal.2.html)

The guard runs on managed Linux workers. It adds one non-blocking lock per new matrix load or lexical flight. A health poll takes none. A read or save that starts background work keeps its current wait budget. An upgrade can briefly defer while targeted repair holds its claim. Measure this at the store load target and during file-mode repair. A lost intent can strand a worker during cutover. A stale matching intent defers that background work and requires recovery. A private standby stays outside the serving unit's repair claim until it takes ownership. Verify legacy status from the actual installed artifact. A missing identity on a release with the protocol holds the upgrade before it stops anything.

Use the existing control and report paths. Include protocol support in the launcher revision when it requires a refresh. A verified legacy worker uses the existing procedure with an unprotected outcome. A supported worker and supervisor use the protected plain path. With a supported worker and a legacy supervisor, the supported ordinary operator names the launcher refresh before it requests a handoff. The refresh can reserve the stop with either supervisor when the worker and the loaded unit support it. An old operator can only offer the behavior that shipped with it.

A file-mode worker can record deferred repair while it shuts down. When the current worker supports the reservation, require a file-mode target that can replay the record. Check before warming the standby and again before reserving the stop. An incompatible target leaves the current worker serving and names the required support. A store-mode target uses canonical store retrieval and can leave the file repair record for a later file-mode worker to recover.

Use real process locks and barriers before either stop can send a signal. Prove the version pairings, both orders of acquisition and file-mode targeted escalation, with publication after withdrawal and after promotion. Kill the worker during its escalation decision and after its durable deferral. In an isolated systemd unit, prove replacement, missing helpers, cancellation in `prepared`, and launcher loss before and after the stop job reaches systemd. Exercise a late call that outlasts the worker's timeout but finishes within the supervisor's grace. Race an operator rebind against dispatch and against a lost-reply recovery after killing the launcher. Measure identity and durable record time inside the stop budget, with health sampled during lock contention. Run the store-mode load proof at 20,000 pages and 2.4 saves per second. Run the real lexical repair proof in file mode. [Store-mode load target](../make-vault-store-canonical/design.md#d13-store-page-facts-decide-admission-by-scope-set)

## Risks / Trade-offs

- The D4c check reads the whole launcher once more on the rare withdraw path while the exclusive stop lock is held, delaying matrix loads and lexical flights for one read. Clearing the stop record first would leave a captured receipt that resume cannot finish, so the read stays inside the lock.

- A refresh fires and the start fails, so the service stays down until the operator returns. Mitigation: the preconditions, the offline rollback install and the report of D8.
- A retained standby holds memory after a failure until `--resume` or shutdown. Mitigation: the service already budgets two workers for the standby warm.
- A long-held request keeps delaying a release. Mitigation: the patience window bounds the delay, and the record names the holder.
- A release that changes a hashed supervisor module costs one cold restart at the next unattended install. A comment-only edit costs the same.
- A call that starts after the last quiet read and outlasts the supervisor's 10-second grace is cut. Its client retries.
- A supervisor fix outside the five hashed files waits for `--refresh-launcher` or for an edit to a hashed file.

## Migration / Rollout

1. Ship the release. Hosts keep their launcher until a trigger of D2 fires.
2. Each `upgrade.sh --unattended` refreshes the launcher when a trigger fires, then stages the target.

Install a compatible previous worker with `upgrade.sh`. A file-mode worker with stop reservation can only hand off to a release that recovers deferred search repair. The first release with stop reservation therefore has no earlier file-mode target it can use for a managed rollback. Keep the current worker serving and stage a compatible repair release. A store-mode rollback still uses the normal state compatibility checks. Keep the placement-aware launcher when a guarded predecessor serves. `upgrade.sh --refresh-launcher` requires the serving worker to provide its own placement proof.

## Proof plan

- Item 3: fault injection in `tests/test_service_manager.py`. The stop proof fails after the standby is ready, `--status` names the failed step, and `--resume` promotes the standby with no second warm. A migrator failure promotes with `migrated=True` and a re-proof. A failed promotion still discards (`test_a_failed_promotion_retains_recovery_state_and_stops_every_owned_process`). A dead retained standby gives a cold start with its reason. A shutdown discards a retained standby.
- Item 2: `tests/test_managed_service_e2e.py` runs a real request that outlasts one drain. Expect one standby spawn, a completed handoff and a holder recorded without arguments. `tests/test_service_manager.py` replaces `test_a_failed_drain_discards_the_standby_before_resuming` and covers the attempt bound and queued calls served after a failed attempt. `tests/test_service_ingress.py` covers labels and ages.
- Item 1: `tests/test_unattended_install.py` covers refusal without the flag, a stale backup, the digest trigger, an offline rollback install that fails, busy ingress, the install rollback and a failed start that leaves the unit stopped. A readiness test covers each matrix warm state. `tests/test_service_upgrade.py` covers the drift report.
- Items 2 and 3 reach the supervisor only through the launcher. One copy rehearsal whose launcher holds this release proves them in place; before the release is on the package index, the rehearsal script installs that launcher from a local wheel (`--launcher-wheel`). A rehearsal on the serving release does not run them.
- Item 1: a copy rehearsal with an older launcher runs `upgrade.sh --unit-file <linked unit file> --unattended --package-version TARGET`. Expect one restart, `upgrade_blocker` null, a completed handoff and all four rehearsal checks passing. Repeat with a serving release that does not resolve; expect no stop.
