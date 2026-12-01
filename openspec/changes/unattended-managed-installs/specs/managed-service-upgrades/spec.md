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

Before a launcher refresh stops the unit, the script SHALL prove the opt-in, each trigger read from its named source, a ready supervisor with no transition in flight, a distinct active interpreter with its release intact, the main process as sole listener, no full lexical repair, a resolving launcher install, a working offline install of the launcher's package set, a verified backup under the active interpreter, and quiet ingress over a bounded window. A failed precondition SHALL stop nothing.

#### Scenario: The install runs without the opt-in

- **WHEN** an upgrade without the unattended or refresh option meets a supervisor that reports `upgrade_blocker`
- **THEN** nothing stops and the script names the refresh option

#### Scenario: A precondition fails

- **WHEN** a refresh is due and any precondition fails, such as an unconfigured or stale backup, a running full lexical repair, a second listener or a launcher install that does not resolve
- **THEN** the unit keeps serving, the script names the failed check, and the owner-only report and doctor show it

#### Scenario: Ingress is quiet before the stop

- **WHEN** a refresh is due and every other precondition passes
- **THEN** the script stops the unit only after consecutive status reads over a bounded window show no active and no queued requests
- **AND** the script sends SIGTERM to the supervisor's captured main process alone, so in-flight calls get its graceful-shutdown grace while the worker still answers them
- **AND** once that process has exited, the script stops the unit before the unit's automatic restart begins
- **AND** only a call that starts after the last read and outlasts that grace is cut, and its client retries

#### Scenario: The stop cannot be signalled or proven

- **WHEN** the unit's control group cannot be read before the stop, or no signal reaches the captured main process
- **THEN** nothing stops, no transition receipt remains, and the report names the check and shows the unit unchanged

#### Scenario: Ingress stays busy

- **WHEN** active or queued requests remain throughout the bounded window
- **THEN** nothing stops and the report names the busy ingress

### Requirement: A failed launcher refresh stops and reports

A launcher refresh SHALL record a transition receipt before the stop. A failed launcher install SHALL reinstall the previous launcher version from the local cache without network access. A failed start or verification SHALL leave the unit stopped and SHALL NOT start an older worker. Each outcome that needs the operator SHALL write an owner-only report, fail the transient unit until the next run and appear in doctor. No transition SHALL resume automatically.

#### Scenario: The launcher install fails

- **WHEN** the install into the stopped launcher fails
- **THEN** the script reinstalls the previous launcher version from the local cache without network access, starts the unit and verifies it
- **AND** the report names the failed install and the restored version

#### Scenario: The restart does not verify

- **WHEN** the unit fails to start or to verify after the maintenance
- **THEN** the unit stays stopped, no older worker starts, and the report names the journal unit and the next step
- **AND** that next step is the explicit resume of the refresh with the run's own options

#### Scenario: A later run meets a refresh that left the unit stopped

- **WHEN** an unattended or refresh run starts while the receipt of an earlier refresh exists and the unit is stopped
- **THEN** it refuses before any other check and names the explicit resume of the refresh
- **AND** the earlier report still shows the unit stopped, so doctor keeps failing

#### Scenario: The caller ends during the install

- **WHEN** the process that started the unattended install exits after the unit stopped
- **THEN** the transient unit continues the install
- **AND** a run that ends after the stop leaves a transition receipt from which an explicit resume of the refresh completes it

#### Scenario: A signal ends the run

- **WHEN** SIGTERM or SIGINT ends the run while one of its commands is in flight
- **THEN** the run writes a failed report that names the step it reached, whatever status that command exits with
- **AND** past the stop, the unit stays stopped and the report names the explicit resume of the refresh

#### Scenario: A step fails after the handoff

- **WHEN** the target handoff completes and a later step of the run fails
- **THEN** the report shows that the new release serves and names that step
- **AND** doctor does not describe the run as one that left the serving release unchanged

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
- **WHEN** the supervisor starts with an incomplete upgrade record
- **THEN** it does not launch the prior release and offers explicit roll-forward recovery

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
