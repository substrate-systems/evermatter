# Design

## D1. Apply re-runs the review

`apply` runs the same review as `plan`, then compares what the review saw with the plan. The plan's hashes do not cover the live state that the review reads: the admission and qualification records, node readiness and the newest platform Deployment. The upgrade also needs the review's other results. The comparison covers the plan's own sha256, `tag_commit`, every values file, the live revision and tag, the hash of the dry run's manifest and `rollback_mode`.

## D2. The plan's own hash lives beside the plan

`plan` writes `plan-<tag>.json.sha256`. `apply` checks the plan file against that hash, or against `--sha256` when a person passes the hash that they approved. The steps run on one machine, because the values paths and the tag's checkout are local.

## D3. The server-side dry run is a read

In Helm 3.19.4, the pinned version, `helm upgrade --dry-run=server` returns before its first create or update. It resolves each `lookup` against the cluster, checks each object against the API server's schema, and refuses an object that exists outside the release. It runs no admission webhook and no ValidatingAdmissionPolicy, so a policy refusal still shows only at the upgrade. The dry run therefore belongs to `plan`. `kubectl exec` is no read, so the pod schema check stays in `apply`. The plan runs under the same scope as `apply`, and the scope grants the write verbs, so no credential narrower than the scope exists for the plan alone.

## D4. The plan binds the dry run's manifest

An offline `helm template` cannot serve as the bound render: the chart draws a Secret value with `randBytes` when `lookup` finds no Secret, and `helm template` finds none, so the render changes on every run. The plan hashes the dry run's manifest and hook manifests instead. The hash leaves out the release record around them (Helm's timestamp, the chart and the values), and counts each Secret by its key names. The values files carry the Secret content, and the plan hashes those files. `apply` runs the dry run again and compares that hash before the upgrade.

## D5. One approval covers one release, and the scope reaches the children through the environment

One approval covers each release, and it comes before the plan. The person approves a card (D10) and the approval gives the scope `platform-upgrade <tag>` for a limited time. The scope names no plan: the plan does not exist when the person approves, and the plan's cluster reads need the scope too, because Helm keeps its release records in Secrets. The plan still binds what `apply` changes (D1, D4); the scope binds only who may run it.

The `Runner` protocol carries no environment, so each step sets the scope in `os.environ` for every child it starts and restores it. `plan`, `apply` and `run` set it before their first cluster read. A harness that grants production access reads it from either variable.

## D6. The end command closes the approval, and a signal runs it first

`plan`, `apply` and `run` refuse to start when `EVERMATTER_UPGRADE_END_COMMAND` is unset. The command runs in a `finally`, split with `shlex` and run with no shell, with the scope words appended. Its own failure prints on standard error and never changes the step's exit code. A command prints that the approval is ended only after the end command returned 0, and otherwise prints that the approval may still be open, with the error. The command is a child of the session and never detaches. An apply can take more than 10 minutes, so a person starts it in the session's background mode, not with `nohup`, `setsid` or `disown`.

Every command that sets the scope ends it, also after a stop before the first change. That includes `plan`: the scope grants the write verbs, so a plan that left it open would leave a write grant open for a person to forget. A plan followed by an apply takes two approvals, and `run` keeps one approval from its plan to its end. `run` calls the internal apply without ending it, so it ends the approval once, at its end. A stop before the scope is set (an unreadable plan file, a wrong setting) ends nothing.

SIGTERM and SIGHUP end the approval first. The handler runs the end command at once, before it stops or waits for any child, and waits at most 4 seconds for it, so the end command must return within 4 seconds. After that time the stop goes on without it, and the end command's own process gets no signal. Then the handler sends SIGTERM to the running children, waits at most 2 seconds in all and raises `SystemExit` with the signal's status. A child that ignores SIGTERM keeps running: nothing sends SIGKILL, because a killed Helm leaves its release pending. The command does not wait for Helm, so a person reads `helm status` after any stop, and this design claims nothing about what Helm does on SIGTERM. A signal that arrives while the end command runs changes nothing.

## D7. The undo is text for a person, and no command runs it

No command undoes an upgrade. A rollback that stops half-way leaves a release that only a person can repair, and a rerun cannot tell the half-done states of Helm apart without a guess. The plan's `undo` is text instead. It names the exact `helm rollback exomem-platform <live revision at plan time> --namespace exomem-platform --wait --timeout 10m`, the platform Deployment record to write again (the previous tag and the barriers of the record before the upgrade, because `cloud-deploy` reads the newest successful record), written as "Record the platform Deployment" in the runbook says, only when `helm status` reads `deployed` with `Rollback to <revision>`; otherwise the repair step of "Undo an upgrade" comes first. `helm rollback` has no flag for a description, and writes `Rollback to <revision>`. The next plan reads the tag from the description of that revision, so it needs no `--from`. The next `card` rewrites `live.json` from the new record, because the record is newer than the file.

`helm rollback --wait` three-way-merges the cellctl Deployment, and the chart renders its replica count, so the rollback restores cellctl: the old cellctl resumes moving cells toward the release that the fleet targets, and a hold on cellctl does not survive it. The undo changes the platform only: it does not move cells back (D11). The runbook's procedure runs under a new approval, reads the rollout view first, runs the rollback, reads Helm's status, writes the record, and reads the rollout view again so that the person decides on the cells. The saved live values are evidence of what ran; `helm rollback` takes its values from the revision it restores, and nothing restores from the file. The runner double of the tests refuses a `helm rollback`, so that every test of a command proves that no command runs one.

The plan offers no undo across a `one-way` barrier or while the independent cell image floor is selected, and says why. It also offers none when no platform Deployment record exists to write again. The command never invents a downgrade: it refuses a tag older than the live release. The plan's output names which case applies, so a person needs no inspection of the live platform to tell.

## D8. Only Helm's not-found result means a first install

`helm status`, `helm get manifest` and `helm get values` print `Error: release: not found` for a missing release and another error for every other failure. The review reads that fixed Helm line as a closed token. Any other failure stops the review.

## D9. The values file is built outside the command

The plan hashes `EVERMATTER_PLATFORM_VALUES` and checks nothing about its image pins. A check of each pinned digest against the signed release evidence of the tag needs a machine-readable per-tag source. The repository has none: the release verifier checks a signed proof online, image by image, and keeps no table of the digests that a tag pins. The check is deferred work.

## D10. The card reads no cluster

`card <tag>` is what the person approves, so it must not need the approval. It reads git and GitHub only. The live tag is the `ref` of the newest successful platform Deployment, which is what the last upgrade wrote, so the card labels it as recorded and not read from the cluster. The chart changes are the changed files under `infra/helm/platform`, counted by the first directory under it. The image changes are the digest pins in `values.yaml` that differ between the two tags; a pin that the private values hold shows nowhere, and the card says so. The undo line uses the open one-way barriers, which git holds, and the cell image floor, which the card reads from `EVERMATTER_PLATFORM_VALUES` on the local machine when it is set. It merges the target tag's values with that file and tests the two keys that the chart's cellctl template tests, `operatorDeploy.enabled` and `operatorDeploy.minimumRelease`. The card prints nothing from the file. Without the file, or when it cannot be read, the card says the undo is unchecked. The card holds no undo steps and names no record tag: it says whether the undo is supported and points to the plan and the runbook. When the newest record already names the target tag, the card says so and that the approval then covers only the undo, and prints no upgrade card. `plan` reads the floor from the render, which is the truth, and shares the functions that choose the rollback mode and word the refusal. The plan checks the rest against the cluster. `run` stops before any change when the plan's live tag differs from the recorded one that the card showed, unless the person passed `--from`.

## D11. `run` reads the canary the way `cloud-deploy` reports it, and never undoes

`cloud-deploy` ends every run with one line, `cloud-deploy: <CODE>`, and exits non-zero when the stop is a failure. `run` reads the stop code in the last such line of the run's log and does not parse anything else. It treats `CANARY_ON_TARGET` and `CELL_IMAGE_CURRENT` with a success conclusion as a pass, and `CANARY_WAIT_TIMEOUT` and `ROLLOUT_PAUSED` with a failure conclusion as a failed canary. Every other result (a cancelled or replaced run, a registry or Substrate failure, an unverified image, an unreadable log) says nothing about the canary, and `run` says so. The dispatch prints no run id, so `run` reads the newest run id before the dispatch and takes the newest run above it. The stop codes and the line prefix are constants in `cloud_deploy.py`, which `run` imports.

`run` never undoes. `cloud-deploy` has set the fleet's cell image to the new release before the canary result exists, and Substrate refuses an older cell image (`NOT_NEWER`). After a platform undo, the next `cloud-deploy` run is for the newest release and stops at `CELL_IMAGE_CURRENT`, because the fleet already targets it. A canary timeout or a pause can also come from the cell release, so the platform may not be the cause. On a failed canary, `run` exits 1, says that the platform runs the new tag, and prints the plan's undo text. A person reads the runbook's checks of the cells, then gets a new approval.

Three facts bound the time of `run`. The approval covers the plan (its reads set no timeout and are unmeasured) and the apply (Helm's 10-minute timeout and up to three waits of 3 minutes for the CSI node rollout, cellctl and the gateway). The canary wait reads only GitHub and ends at 100 minutes, because the workflow's own limit is 90 and a scheduled run can hold its queue, so an approval that expires during it changes nothing. The end command still runs at the end. A read of the run list or of the log that fails is read again up to 5 times in a row, and the next failure ends the wait. When the wait ends for any reason, `run` exits 1 and prints that the platform runs `<tag>`, that the canary outcome is unknown, and the plan's undo text.

## D12. Debt: the plan's Secrets reader

The plan's reads need get and list on Secrets in the platform namespace, because Helm stores its release records there. A later change can narrow that read. This change does not build that reader.

## D13. A state file tells the approval card which tag runs

An approval card that a harness shows needs the live tag, and the card of D10 must not read the cluster. `$EVERMATTER_UPGRADE_DIR/live.json` holds `live_tag` and `recorded_at` (UTC). `apply` and `run` write it after each completed upgrade, with the tag that runs afterwards. After a manual undo, the next `card` writes the previous tag, because the record is newer. A failed upgrade changes no tag, and a failed write prints a note and never changes the outcome of a change that is done. `card` seeds the file from the newest platform Deployment record, as of the record's creation time, only when the file is absent or older than that record, so a stale or missing file heals itself. A file that does not parse counts as absent. Each write goes to a temporary file in the same folder at mode 0600 and is renamed into place, so a reader never sees half a file.
