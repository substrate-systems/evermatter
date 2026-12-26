## ADDED Requirements

### Requirement: A person plans a platform upgrade and nothing changes

The platform upgrade command SHALL offer `plan <tag>`, which runs every review step, including Helm's server-side dry run, and changes nothing. It SHALL run no `kubectl exec`. It SHALL write `plan-<tag>.json` and SHALL print the plan's sha256. The plan SHALL record the tag and its commit, the live tag and revision, the barriers crossed, the hash of each values file, the hash of the dry run's manifest, the schema check's result and the undo.

#### Scenario: A plan makes no write

- **WHEN** a person runs `plan` for a tag with no DSN set
- **THEN** the dry run runs, no exec or other changing command runs, and `schema_check` reads `deferred to apply`

#### Scenario: A plan runs the schema check only when it needs no cluster

- **WHEN** `EVERMATTER_CELLCTL_DSN` is set
- **THEN** the plan runs the schema check against the control database and records its result in `schema_check`

#### Scenario: A plan reads under the release scope and ends the approval

- **WHEN** a person runs `plan` for a tag
- **THEN** every command that it starts carries the scope `platform-upgrade <tag>`, the end command runs once at its end, and the `apply` that follows needs a new approval

### Requirement: The plan hash covers what Helm applies and nothing that varies per run

The hash of the dry run's manifest SHALL cover the manifest and hook manifests and SHALL count each Secret by its key names. It SHALL NOT cover Helm's timestamp or the chart and values that Helm prints.

#### Scenario: A chart draws a Secret value anew

- **WHEN** two dry runs differ only in the value of a Secret
- **THEN** the hash is the same and an apply of the plan passes

#### Scenario: A Deployment's image differs

- **WHEN** a dry run differs from the plan in a Deployment's image
- **THEN** `apply` stops at `plan-manifest` before any change

### Requirement: A plan names the undo

The plan's `undo` SHALL be text for a person that no command runs. It SHALL give the exact `helm rollback` command to the live revision, the record to write again with its barriers, and the fact that the rollback restores cellctl. It SHALL say that no undo is supported, and why, when the upgrade crosses a `one-way` barrier, selects the independent cell image floor, or has no platform Deployment record to write again.

#### Scenario: A plan crosses a one-way barrier

- **WHEN** a plan crosses a `one-way` barrier
- **THEN** its `undo` says that no undo is supported, gives no `helm rollback` command and names the runbook step that applies

### Requirement: An apply holds the platform to its plan

The platform upgrade command SHALL offer `apply <plan.json>`. Before any change, it SHALL check the plan's own sha256, the tag's commit, every values file, the live revision and tag, and a fresh dry run's hash against the plan, and it SHALL stop at the first difference.

#### Scenario: The platform moved since the plan

- **WHEN** the live revision, a values file, the tag's commit or the plan file differs from what the plan records
- **THEN** `apply` stops before any change, names the difference, and prints that nothing was changed, and prints that the approval is ended only after the end command returned 0, and otherwise that it may still be open

### Requirement: One approval covers one release

`plan`, `apply` and `run` SHALL set `EVERMATTER_UPGRADE_SCOPE` and `BWS_PROD_SCOPE` to `platform-upgrade <tag>`, with no plan hash, in the environment of every child process from the first child process. Each SHALL refuse to start, before any read or change, when `EVERMATTER_UPGRADE_END_COMMAND` is unset or cannot start, and no step SHALL detach from its caller.

#### Scenario: The end command is unset

- **WHEN** a person runs `plan`, `apply` or `run` with no `EVERMATTER_UPGRADE_END_COMMAND`
- **THEN** the command stops at `settings` before it runs any command, and prints one `approval:` line that says the approval is not ended

#### Scenario: The end command cannot start

- **WHEN** a person runs `plan`, `apply` or `run` with an end command that has unbalanced quotes or a first word that is no installed program
- **THEN** the command stops at `settings`, names the variable and what is wrong with it, runs no command, and prints one `approval:` line with the end command as set and the scope words

### Requirement: The command that holds the scope ends it however it ends

Every exit of `plan`, `apply` and `run` SHALL either run `EVERMATTER_UPGRADE_END_COMMAND` with the scope words appended, or print one `approval:` line that says the approval is not ended and names that command. A command SHALL wait at most 4 seconds for the end command, print that the approval is ended only after it returned 0, and run it first after a SIGTERM or SIGHUP. `run` SHALL run it once, when its apply returns.

#### Scenario: A stop before the scope is set

- **WHEN** a command stops on an argument error, `-h`, an end command that cannot run, a tag that is no release tag, a plan file that is unreadable or changed, or a SIGTERM or SIGHUP before it sets the scope
- **THEN** the command runs no end command, because it holds no scope, and prints one `approval:` line that says the approval is not ended and gives the end command with the scope words, or `platform-upgrade <tag>` when it knew no release tag

#### Scenario: A stop in the settings after the scope is set

- **WHEN** a command stops on a missing or conflicting setting, or on a `--from` that is no release tag, after it set the scope
- **THEN** the end command ran once with the scope words, and the command prints that the approval is ended

#### Scenario: The apply fails

- **WHEN** the upgrade does not become Ready within its timeout
- **THEN** every command carried the scope, the end command ran with the scope words, and the exit code reports the failure

#### Scenario: The end command fails

- **WHEN** the end command exits non-zero, is not installed, or does not return in time
- **THEN** the command prints that the approval may still be open, with the error, never prints that it is ended, and keeps the step's exit code

#### Scenario: A signal ends the run

- **WHEN** a SIGTERM or SIGHUP arrives while Helm upgrades
- **THEN** the end command runs at once, even while a child ignores SIGTERM, then the running child gets SIGTERM, and the command exits with the signal's status within seconds. The command leaves Helm running, and with `--atomic` Helm may roll back by itself, so a person reads `helm status` afterwards

#### Scenario: A signal arrives while the end command runs after the step

- **WHEN** a SIGTERM or SIGHUP arrives while the end command runs after the step has finished
- **THEN** the process stops at once with the signal's status and says that the approval may still be open

### Requirement: A person reads the approval card before approving

`card <tag>` SHALL read no cluster and set no scope. It SHALL print the tag, the live tag from the newest successful platform Deployment record, labelled as recorded, the chart and image-pin changes between the two tags from git, the barriers to cross, and one line that says whether the undo is supported and points to the plan and the runbook for its steps. It SHALL judge the cell image floor from the private values file when set, and otherwise say the undo is unchecked.

#### Scenario: The card needs no approval

- **WHEN** a person runs `card` for a tag
- **THEN** only git and read-only GitHub calls run, and the output says that the live tag is not read from the cluster

#### Scenario: A one-way barrier lies between the tags

- **WHEN** a one-way platform barrier is open between the recorded tag and the target
- **THEN** the card says that the undo is not supported

#### Scenario: The private values select the cell image floor

- **WHEN** the private values file selects `operatorDeploy.minimumRelease`, or is not set
- **THEN** the card says that the undo is not supported, or says that it is unchecked

#### Scenario: The platform already runs the tag

- **WHEN** the newest successful record names the tag that the card is for
- **THEN** the card says that the platform already runs it and that an approval covers a rerun of `run <tag>`, which applies the same release again, or the manual undo, and prints no upgrade card

### Requirement: One attended command runs the upgrade and the canary

`run <tag>` SHALL plan, apply that plan, end the approval, wait up to 100 minutes for the `cloud-deploy` run that the upgrade dispatched, and read the stop code in its log. It SHALL never undo the upgrade. On any outcome that is not a pass it SHALL exit 1, name the tag that the platform runs and print the plan's undo text. When the wait ends with no outcome, it SHALL say that the canary outcome is unknown.

#### Scenario: The canary passes

- **WHEN** the run ends in success with `CANARY_ON_TARGET`
- **THEN** `run` exits 0 and ends the approval once

#### Scenario: The wait carries no scope

- **WHEN** `run` waits for the canary, also when the person exported either scope variable in their shell
- **THEN** the end command has run once already, and no child process of the wait receives `EVERMATTER_UPGRADE_SCOPE` or `BWS_PROD_SCOPE`

#### Scenario: A signal arrives during the wait

- **WHEN** a SIGTERM or SIGHUP arrives while `run` waits for the canary
- **THEN** `run` runs no second end command, stops its children, says that the canary outcome is unknown with the tag that the platform runs and the plan's undo text, and exits with the signal's status

#### Scenario: The fleet already targets the image

- **WHEN** the run ends in success with `CELL_IMAGE_CURRENT`
- **THEN** `run` never says that the canary passed, says that no canary ran because the fleet already targets the image, exits 1 and prints the plan's undo text

#### Scenario: The card and the render disagree on the undo

- **WHEN** the plan's `rollback_mode` differs from the undo judgement that the card gave for the newest record, also when `--from` names the live tag
- **THEN** `run` stops before any change, names both modes and the record, and ends the approval

#### Scenario: A step fails after the upgrade

- **WHEN** the verify, the record or the dispatch fails after `helm upgrade` succeeded
- **THEN** `run` exits 1 and prints the tag that the platform now runs, that no canary started, and the plan's undo text

#### Scenario: The canary fails

- **WHEN** the run fails with `CANARY_WAIT_TIMEOUT` or `ROLLOUT_PAUSED`
- **THEN** no rollback runs, `run` exits 1, prints the plan's undo text, and the end command runs once

#### Scenario: The outcome says nothing about the canary

- **WHEN** the run was cancelled, ended in another failure, or printed no stop line
- **THEN** `run` rolls nothing back, exits non-zero and says that the run says nothing about the canary

#### Scenario: The canary does not finish in time

- **WHEN** the run has not ended after 100 minutes
- **THEN** `run` exits 1, says that the canary outcome is unknown and which tag the platform runs, and prints the plan's undo text

#### Scenario: GitHub fails while the run waits

- **WHEN** a read of the run list or of the log fails or gives no answer within its time limit
- **THEN** `run` reads again up to 5 times in a row, and the next failure ends the wait with the canary outcome unknown

### Requirement: A person undoes an upgrade by hand

The runbook SHALL give a manual procedure to undo an upgrade, under a new approval of the release's scope: read the rollout view, run the rollback, read Helm's status, write the previous platform Deployment record by the manual fallback, and read the rollout view again. It SHALL say that the rollback restores cellctl. No command of the platform upgrade script SHALL run `helm rollback`.

#### Scenario: A canary fails after the upgrade

- **WHEN** a person follows the procedure after an upgrade that a plan allowed to undo
- **THEN** Helm runs the previous tag, `cloud-deploy` reads the previous tag from the newest record, and the next plan needs no `--from`

#### Scenario: The rollback fails

- **WHEN** the rollback fails or times out
- **THEN** the procedure says to repair the release by hand and to write the record only when Helm runs the previous tag, and to end the approval first when the repair fails

#### Scenario: A step of the procedure stops

- **WHEN** a person stops after any step that follows the approval, including when Helm's own `--atomic` rollback has already run
- **THEN** the procedure says to end the approval before they stop

#### Scenario: No command rolls Helm back

- **WHEN** `card`, `plan`, `apply` or `run` runs, whatever its outcome
- **THEN** no `helm rollback` runs

### Requirement: An unreadable live release stops the review

The platform upgrade command SHALL treat a live release as absent only when Helm's own result says `release: not found`. A failure of any other kind SHALL stop the review at `review` with the command's error, before the dry run and before any change.

#### Scenario: The cluster is unreachable

- **WHEN** Helm cannot reach the cluster while the review reads the live release
- **THEN** the command stops at `review` with Helm's error and runs no dry run

#### Scenario: The release does not exist

- **WHEN** Helm answers `release: not found`
- **THEN** the review treats the run as a first install

### Requirement: The command keeps the live tag in a state file for the approval card

`apply` and `run` SHALL write `live.json` in `EVERMATTER_UPGRADE_DIR`, with `live_tag` and `recorded_at` in UTC, after each completed upgrade. `card` SHALL write it only when the file is absent or older than the newest platform Deployment record. Each write SHALL go to a temporary file in the same folder at mode 0600 and be renamed into place.

#### Scenario: An upgrade completes

- **WHEN** `apply` records the platform Deployment for the new tag
- **THEN** `live.json` names the new tag

#### Scenario: A person undid the upgrade

- **WHEN** a person writes the previous record again and then runs `card`
- **THEN** `live.json` names the previous tag

#### Scenario: The card finds a newer file

- **WHEN** `card` runs and the file is not older than the newest record
- **THEN** the card leaves the file as it is

#### Scenario: The file cannot be written

- **WHEN** the write fails after the platform changed
- **THEN** the command prints a note, and the exit code and the `cloud-deploy` dispatch do not change
