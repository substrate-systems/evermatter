## ADDED Requirements

### Requirement: Unattended installs refresh a drifted supervisor

The upgrade script SHALL offer an unattended install, run as a transient user unit, that refreshes the launcher venv to the serving release when the supervisor needs it, waits for full warm, then stages and hands off the target. A refresh SHALL be due only when the supervisor's status reports `upgrade_blocker`, a newer serving release's supervisor modules differ from the launcher's, or the worker's readiness reports launcher support for original storage unproven.

#### Scenario: The supervisor reports drift and every precondition passes

- **WHEN** an unattended install starts while the supervisor reports `upgrade_blocker`
- **THEN** the script backs up and verifies the vault under the active worker's interpreter, installs the serving release into the launcher and restarts the unit once
- **AND** it waits until readiness reports the catalogue repair done and the embedding matrix warm no longer running before it stages the target and hands off
- **AND** the supervisor then reports no `upgrade_blocker`
- **AND** no step reads the vault's state through the launcher's own command-line tool

#### Scenario: The serving release predates the matrix warm field

- **WHEN** readiness after the maintenance restart reports no embedding matrix warm state
- **THEN** the script waits for the lexical repair to finish, then for a settle window sized to the matrix load measured in a large-vault rehearsal, inside the supervisor's cold-start window
- **AND** the report records the warm state as unknown

#### Scenario: The serving release ships different supervisor code

- **WHEN** the serving release is newer than the launcher's, the digest of its supervisor modules differs from the launcher's, and no blocker is reported
- **THEN** the unattended install refreshes the launcher once before it stages the target

#### Scenario: A worker rollback serves an older release

- **WHEN** the serving release is older than the launcher's and its supervisor modules differ
- **THEN** the unattended install does not refresh the launcher

#### Scenario: No refresh is due

- **WHEN** the supervisor reports no blocker, the supervisor module digests match and lifecycle support is proven
- **THEN** the unattended install stages and hands off the target without stopping the unit

#### Scenario: A blocker appears after the handoff

- **WHEN** the supervisor reports `upgrade_blocker` after a completed handoff
- **THEN** the script reports that the next unattended install restarts the unit once to update the launcher

#### Scenario: An explicit refresh names no release

- **WHEN** the operator requests a launcher refresh without naming a release
- **THEN** the script refreshes the launcher to the serving release and stages no release

#### Scenario: An explicit refresh names a release

- **WHEN** the operator requests a launcher refresh and names a release
- **THEN** the script refreshes the launcher, then stages and hands off that release

#### Scenario: The backup command meets newer state

- **WHEN** the backup command runs under an interpreter that does not recognize a format the vault's state records
- **THEN** it refuses in one line that names the active worker's interpreter

### Requirement: An unattended launcher stop requires proven preconditions

Before a launcher refresh stops the unit, the script SHALL prove the opt-in, each trigger read from its named source, a ready supervisor with no transition in flight, a distinct active interpreter with its release intact, the main process as sole listener, no full lexical repair, a resolving launcher install, a verified private offline copy of the installed launcher, a verified backup under the active interpreter, and quiet ingress over a bounded window. A failed precondition SHALL stop nothing.

#### Scenario: The install runs without the opt-in

- **WHEN** an upgrade without the unattended or refresh option meets a supervisor that reports `upgrade_blocker`
- **THEN** nothing stops and the script names the refresh option

#### Scenario: A precondition fails

- **WHEN** a refresh is due and any precondition fails, such as an unconfigured or stale backup, a running full lexical repair, a second listener or a launcher install that does not resolve
- **THEN** the unit keeps serving, the script names the failed check, and the owner-only report and doctor show it

#### Scenario: Ingress is quiet before the stop

- **WHEN** a refresh is due and every other precondition passes
- **THEN** the script stops the unit only after consecutive status reads over a bounded window show no active and no queued requests
- **AND** the stop gives late calls the supervisor's graceful-shutdown interval
- **AND** a call that outlasts the interval loses its connection and its client retries

#### Scenario: The stop cannot be signalled or proven

- **WHEN** the unit's control group cannot be read before the stop, or the stop is definitively rejected before dispatch
- **THEN** nothing stops, no transition receipt remains, and the report names the check and shows the unit unchanged

#### Scenario: Ingress stays busy

- **WHEN** active or queued requests remain throughout the bounded window
- **THEN** nothing stops and the report names the busy ingress

### Requirement: Managed upgrades reserve the serving worker before a stop

The operator SHALL verify support and reserve a protected stop before writing a receipt or detaching streams. New long work SHALL wait while a stop waits or holds its reservation. A matrix warm SHALL give up unless a search waits for it. A backfill SHALL end after its batch. A full rebuild and an in-place reconcile's read-only walk SHALL give up at a safe checkpoint. Work that outlasts the wait SHALL prevent reservation. The worker SHALL keep unfinished repairs.

#### Scenario: Background work ends for the stop

- **WHEN** a matrix warm with no search waiting, a passage-terms backfill or an in-place lexical repair runs while a stop waits
- **THEN** the warm gives up, the backfill ends after its batch, and the repair ends after its pass
- **AND** the stop goes ahead, and what is left starts again in the next worker

#### Scenario: A full lexical rebuild gives up its temporary catalogue

- **WHEN** a stop waits while a full lexical rebuild fills its temporary catalogue from scratch or from a copy
- **THEN** the rebuild stops between pages or at a checkpoint before or after the copy or its integrity check, and removes the temporary catalogue
- **AND** the serving catalogue stays in place and the next worker retries the rebuild

#### Scenario: An in-place rebuild still walks the vault

- **WHEN** a stop waits while an in-place rebuild walks the vault before changing the catalogue
- **THEN** the walk gives up without starting the write

#### Scenario: Background work outlasts the wait

- **WHEN** a reconcile has begun to write and still runs at the end of the bounded wait
- **THEN** the upgrade declines the stop, leaves the current worker and streams serving, and reports what holds the stop
- **AND** the attempt leaves no stop receipt

#### Scenario: The stop wins the reservation

- **WHEN** a new matrix warm or full lexical repair tries to start after the upgrade reserves the stop
- **THEN** the worker defers that work, including a lexical flight that could escalate
- **AND** the reservation covers signal dispatch through proof of exit

#### Scenario: A file-mode worker can lose its final repair write

- **WHEN** the stop operator is about to dispatch a protected stop for a file-mode worker
- **THEN** the operator first persists a repair fallback that the replacement can read
- **AND** only the exact outgoing worker can reduce it after proving that its request and repair producers stopped
- **AND** a failure to persist the fallback leaves the worker serving

#### Scenario: The launcher cannot prove the serving vault

- **WHEN** the effective unit setting or running worker disagrees with the backup's vault or state root, or the running worker has no placement proof
- **THEN** the launcher refuses both backup and stop for that binding
- **AND** an earlier worker without placement proof keeps serving
- **AND** an unattended run that found such a worker stages the release through the ordinary handoff and reports that the launcher refresh waits for a later run
- **AND** when the supervisor reports an upgrade blocker, or the operator requested the refresh, the run changes nothing and names offline launcher maintenance or the unattended run as the next step

#### Scenario: The upgrade ends while stopping

- **WHEN** the upgrade cancels before it can dispatch a stop, or recovery proves that dispatch was never possible
- **THEN** it withdraws the reservation and any stop receipt, and lets the last serving artifact continue or recover
- **WHEN** the stop may have been dispatched and exit is unproven
- **THEN** the reservation still applies to the old worker and status names the recovery step

#### Scenario: The serving release predates stop reservation

- **WHEN** the upgrade verifies the serving artifact predates stop reservation
- **THEN** it uses the existing managed path and reports that it cannot reserve a stop on that release
- **WHEN** the artifact supports stop reservation and the upgrade cannot prove the identity or support of the stop path
- **THEN** the old release keeps serving and the upgrade reports the failed proof

#### Scenario: The launcher refresh stops a protected unit

- **WHEN** the verified worker and unit support reservation and a launcher refresh holds it
- **THEN** one systemd job stops the bound unit after giving the supervisor its graceful shutdown interval
- **AND** the launcher proves its cgroup is empty before it changes the launcher
- **AND** a replacement within the bound unit honours the reservation until the stop is proved or withdrawn
- **AND** other managed unit changes wait for the stop to settle, including after launcher death

#### Scenario: The replacement uses the serving placement

- **WHEN** a managed handoff has a proved serving vault and state directory
- **THEN** the supervisor verifies the replacement's placement before it stops the serving worker
- **AND** the offline migrator and held-upload cleanup verify that placement before entering maintenance
- **AND** explicit resume and automatic restart verify that placement before opening state
- **AND** a cold start verifies it while a stop intent or launcher refresh receipt is open

#### Scenario: The operator moves the vault or state directory

- **WHEN** the unit starts with no transition, stop intent or launcher refresh receipt open, and its environment gives a placement other than the accepted worker record
- **THEN** the supervisor proves the new placement in the worker's interpreter, starts the worker on it and records its digest
- **AND** the journal notes the change without naming the paths
- **WHEN** a crashed worker's restart finds a changed placement
- **THEN** the supervisor refuses that restart and stops, and the unit's next start records the new placement

#### Scenario: An installed launcher is interrupted during startup

- **WHEN** an explicit resume finds a verified forward install or offline rollback in the receipt
- **THEN** the launcher resumes after proving a safe start or verifies its already-serving replacement
- **AND** verification binds the loaded command and live process to the verified launcher package
- **AND** before opening state, the worker verifies its effective placement against the launcher receipt
- **AND** resume uses the verified install without repeating it
- **AND** a forward install proceeds through warm-up
- **AND** a verified offline rollback confirms the previous release serves and reports the failed refresh

#### Scenario: The target cannot recover deferred search repair

- **WHEN** the current file-mode worker supports stop reservation and the target cannot replay its pending repair
- **THEN** the upgrade leaves the current worker serving and names the missing recovery support
- **WHEN** the target serves the same vault from the canonical store
- **THEN** the retired file catalogue issues no repair and does not block the protected stop

### Requirement: A failed launcher refresh retains recovery and reports

The script SHALL keep the runtime receipt across reboots until verification or explicit recovery completes. On install failure it SHALL restore the verified launcher offline. Cleanup SHALL stop only a proved replacement through protected stop. When the operator must act, the run SHALL write an owner-only report, fail the transient unit until the next run and appear in doctor. Recovery SHALL require explicit resume.

#### Scenario: The launcher install fails

- **WHEN** the install into the stopped launcher fails
- **THEN** the script exchanges the failed environment with the verified copy, checks the restored launcher, starts the unit and verifies it
- **AND** the report names the failed install and the restored version

#### Scenario: The restart does not verify

- **WHEN** the unit fails to start or to verify after the maintenance
- **THEN** the run proves the unit is stopped or uses protected cleanup on the exact replacement
- **AND** the report records the observed unit state and names the journal unit and the explicit resume
- **AND** if proof is incomplete, the replacement stays under the existing unit and the receipt remains active

#### Scenario: Resume after an interrupted launcher restore

- **WHEN** an exchange restored the launcher before the script recorded the rollback
- **THEN** explicit resume verifies the saved environment at the original path and continues the rollback
- **AND** the script neither exchanges the failed environment back nor retries the forward install

#### Scenario: A changed launcher serves after an interrupted refresh

- **WHEN** a reboot or crash leaves a launcher serving whose installed files match no digest that the rollback set records, and the receipt records no `forward_install`
- **THEN** no run retires the private copy, the rollback set or the receipt
- **AND** the run reports a failed refresh that names the explicit resume
- **AND** explicit resume stops the verified replacement through protected stop, restores the saved copy and starts and verifies it
- **AND** a resume that dies after that stop and before the restore leaves the next resume to install forward and verify, as after a crash during an install

#### Scenario: A reboot before a recorded forward install is accepted

- **WHEN** the receipt records `forward_install` and a reboot or crash lands before the script appends the started launcher's digest
- **THEN** explicit resume verifies the serving launcher's readiness and installed package set, appends its digest, retires the copy and set and clears the receipt
- **AND** it keeps the new launcher serving and reports the refresh as completed

#### Scenario: A copy that no transition owns

- **WHEN** a fresh refresh finds a published copy and rollback set but no receipt or stop record
- **THEN** it retires them, because no transition can restore from a set without a receipt
- **AND** when the launcher's installed files match no digest that the set records, the report names that mismatch

#### Scenario: A crash after the copy is retired

- **WHEN** a run retires the copy and rollback set and stops before it clears the receipt
- **THEN** explicit resume, finding the receipt marked `copy_retired`, treats the missing copy and set as already retired, for a forward install and for a rollback, and finishes clearing the receipt
- **AND** a resume that must restore from a set that is missing under a receipt without that mark refuses and reports it

#### Scenario: Another operator meets an unfinished launcher refresh

- **WHEN** an install, restart, handoff, or fresh refresh finds an earlier launcher receipt in the runtime
- **THEN** it holds the requested change and names the explicit resume of the refresh
- **AND** this applies even when the caller uses a different external state root

#### Scenario: The caller ends during the install

- **WHEN** the process that started the unattended install exits after the unit stopped
- **THEN** the transient unit continues the install
- **AND** a run that ends after the stop leaves a transition receipt from which an explicit resume of the refresh completes it

#### Scenario: A signal ends the run

- **WHEN** SIGTERM or SIGINT ends the run while one of its commands is in flight
- **THEN** the run writes a failed report that names the step it reached, whatever status that command exits with
- **AND** past the stop, the bound receipt and the report identify the explicit resume of the refresh

#### Scenario: A step fails after the handoff

- **WHEN** the target handoff completes and a later step of the run fails
- **THEN** the report shows that the new release serves and names that step
- **AND** doctor does not describe the run as one that left the serving release unchanged

### Requirement: Exact cleanup keeps its worker binding

Failure cleanup SHALL target the worker generation the launcher verified. The supervisor SHALL hold worker admission while exact cleanup can dispatch. Before retiring a same-boot cleanup, resume SHALL verify the unit binding, original worker exit and absence of a stop job. It SHALL retain the forward receipt. A held supervisor SHALL resume worker startup after retirement. Resume SHALL verify an already-serving replacement before retirement.

#### Scenario: An exact cleanup loses its reply and its worker exits

- **WHEN** a protected cleanup loses its reply and the recorded worker exits while no stop job remains
- **THEN** explicit resume verifies the loaded binding and retires the obsolete intent
- **AND** it keeps the forward-install receipt through replacement verification

## MODIFIED Requirements

### Requirement: Upgrades retain operation ownership
The system SHALL let forwarded finite requests finish before stopping their worker. It SHALL NOT automatically replay a request that was forwarded or treat a client disconnect as proof that an operation stopped.

A drain attempt that misses the drain budget SHALL resume admission and keep the standby. The supervisor SHALL retry up to three attempts within a patience window equal to the standby warm budget, then discard the standby.

#### Scenario: Mutation is active
- **WHEN** a mutation is executing as an upgrade begins
- **THEN** the upgrade waits for its complete response before stopping the worker
- **AND** the mutation executes once

#### Scenario: Client disconnects after dispatch
- **WHEN** a client disconnects after its operation reached the worker
- **THEN** that operation remains part of the drain until the upstream response completes

#### Scenario: Drain deadline expires
- **WHEN** finite requests do not finish within the drain budget
- **THEN** the attempt aborts before signalling the worker and reopens admission to that worker
- **AND** the standby stays warm for the next attempt

#### Scenario: A request outlasts one drain attempt
- **WHEN** a finite request holds the first drain attempt and finishes before the next one
- **THEN** a later attempt drains and the handoff completes with one standby spawn
- **AND** the handoff record names the request that held the first attempt, without its arguments

#### Scenario: A long request is in flight when a drain attempt would start
- **WHEN** a finite request older than the short threshold is in flight
- **THEN** the supervisor waits within the patience window before it pauses ingress

#### Scenario: The standby exits before the drain completes
- **WHEN** the standby exits while an attempt waits for a long request, or while it pauses and drains ingress
- **THEN** the supervisor stops no worker and promotes nothing, and the previous worker keeps serving in phase `ready`

#### Scenario: A drain holder is recorded
- **WHEN** a drain attempt fails
- **THEN** the handoff record reports the attempts and at most five holders, each with its age and a label naming the method, the path and, for an MCP call, the tool
- **AND** no label includes the call's arguments, and a label that cannot be derived reads `unknown`

#### Scenario: The operator polls through the retries
- **WHEN** the operator tooling polls a transition whose drain is being retried
- **THEN** its deadline covers the patience window as well as the warm, cutover and cold-start budgets

#### Scenario: Calls queue during a failed attempt
- **WHEN** calls queue behind a pause whose drain attempt fails
- **THEN** the serving worker answers them after ingress resumes, each forwarded once

#### Scenario: Every drain attempt expires
- **WHEN** finite requests hold every drain attempt or the patience window ends
- **THEN** the standby is discarded, the existing worker keeps serving, and the record shows the attempts and holders
- **AND** the operator tooling reports that the service is still serving and names a holder, not a recovery

### Requirement: Only one worker owns state during an upgrade
The system SHALL prove the previous worker and its owned descendants have exited before running offline migration or starting its replacement. The upgrade SHALL preserve the configured vault, external state root, issuer and OAuth authority.

A failure after the previous worker stops and before promotion SHALL keep a live standby, retained without state ownership. A failed promotion or a supervisor shutdown SHALL discard it.

#### Scenario: Old child survives shutdown
- **WHEN** an owned child remains alive after the worker exits
- **THEN** offline migration and replacement startup remain blocked until that child is stopped and its exit proven

#### Scenario: Replacement fails
- **WHEN** migration or replacement readiness fails after the old worker stopped
- **THEN** a durable recovery record identifies the incomplete transition
- **AND** neither an old release nor a second worker is silently started

#### Scenario: A failure before promotion keeps the standby
- **WHEN** the stop proof, cleanup, migrator or collections rerun fails after the old worker stopped while the standby is alive and has not been promoted
- **THEN** the standby stays alive without state ownership and the handoff record shows it as retained
- **AND** the transition record keeps the step that failed

#### Scenario: A promotion fails
- **WHEN** the promotion of the standby fails
- **THEN** the standby is discarded and its exit proven, as before

#### Scenario: The supervisor shuts down with a retained standby
- **WHEN** the supervisor stops while it holds a retained standby
- **THEN** the standby is stopped and its exit proven

### Requirement: Upgrade control is private and recoverable
The system SHALL expose upgrade control only through an owner-restricted local channel, serialize transitions and retain their outcome independently of the control client's connection.

A resume SHALL promote a retained standby that still reports cutover readiness, and SHALL run only on an explicit operator request.

#### Scenario: Remote control attempt
- **WHEN** a public HTTP client attempts to invoke an upgrade command
- **THEN** no upgrade control route or executable-selection surface is available

#### Scenario: Operator disconnects
- **WHEN** the operator connection closes after an upgrade is accepted
- **THEN** the supervisor completes or records the failed transition and reports its state to a later status request

#### Scenario: Supervisor restarts mid-transition
- **WHEN** the supervisor starts with a record that could have dispatched a stop
- **THEN** it offers explicit roll-forward recovery before launching a worker
- **WHEN** the supervisor proves that dispatch was never possible
- **THEN** it clears the prepared attempt and recovers the last serving artifact

#### Scenario: Resume promotes a retained standby
- **WHEN** an operator resumes a transition whose retained standby still reports cutover readiness
- **THEN** the resume repeats the stop proof and any migrator, then promotes that standby without a second warm
- **AND** the handoff record shows the standby as promoted from retention

#### Scenario: The migrator ran before the resume promotes
- **WHEN** the resume runs the migrator before it promotes a retained standby
- **THEN** the standby re-proves its state before promotion

#### Scenario: The retained standby cannot be promoted
- **WHEN** the retained standby has exited or no longer reports cutover readiness at resume
- **THEN** the resume starts the target cold and the handoff record names the reason

#### Scenario: A resume completes the post-switch steps
- **WHEN** a resume through the upgrade script completes a recorded transition
- **THEN** it writes the managed-install manifest, syncs the command-line tool and builds the diarizer sidecar, as a successful handoff does

#### Scenario: A failure past the stop is reported, not resumed
- **WHEN** an unattended install's handoff fails after the old worker stopped
- **THEN** nothing resumes the transition automatically, and the report names the cause-specific step to take before the resume
- **AND** for a collections migrator that timed out, that step is to wait for the writer lease time-to-live
- **AND** for a collections migrator that left the store unsafe, that step is the rename of the superseded store
- **AND** for any other failure, the report names the failed step
