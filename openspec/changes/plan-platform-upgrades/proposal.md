# Proposal

## Why

The platform upgrade command reviews and upgrades in one run. A person who approves a production upgrade cannot approve the review's result and then run it later, and nothing binds the approval to what the review saw. A failed read of the live release also counts as a first install, so an unreachable cluster lets the review go on to a dry run that it cannot judge. After a failed canary, the undo is a list of manual steps that leaves the platform record at the new tag, and nothing tells the person that the rollback restores cellctl and does not move cells back.

## What Changes

- **A plan step that only reads.** `platform_upgrade.py plan <tag>` runs every review step: export, render, the diff against the live release, the admission checks, the secret contracts, the barriers and Helm's server-side dry run, which sends no write. It runs no `kubectl exec`. It runs under the same scope as `apply`. It writes `plan-<tag>.json` with the tag's commit, the live revision and tag, the hash of each values file, the hash of the dry run's manifest, the barriers crossed, the schema check's result and the undo. It prints the plan's sha256 and a summary.
- **An apply step.** `platform_upgrade.py apply <plan.json>` needs `EVERMATTER_UPGRADE_END_COMMAND`. It checks the plan against the tag, the values, the live release and a fresh dry run, and stops at the first difference. Then it runs the schema check in the cellctl pod and the upgrade. It runs the end command after a success or a failure, and first after a SIGTERM or a SIGHUP.
- **One approval for each release.** `plan`, `apply` and `run` set `EVERMATTER_UPGRADE_SCOPE` and `BWS_PROD_SCOPE` to `platform-upgrade <tag>` in every child process, from the first child process. The scope names no plan. Each of the three commands ends the approval when it ends, so `plan` then `apply` takes two approvals and `run` keeps one.
- **A card that reads no cluster.** `platform_upgrade.py card <tag>` prints what the person approves: the tag, the live tag as the last platform Deployment records it, the chart and image-pin changes between the two tags from git, and the undo.
- **A state file for the approval card.** `$EVERMATTER_UPGRADE_DIR/live.json` holds the live tag and the time that the command learned it. `apply` and `run` write it after each completed upgrade, and `card` seeds it from the newest record when it is absent or older.
- **One attended command.** `platform_upgrade.py run <tag>` plans, applies that plan and waits for the `cloud-deploy` run that the upgrade dispatched. On a failed canary it exits 1 and prints the plan's undo text. It never undoes, because `cloud-deploy` has already moved the cells' target.
- **An undo as text.** The plan's `undo` holds the exact `helm rollback` command, the record to write again and what the rollback does to cellctl. No command runs it: the runbook's "Undo an upgrade" is a manual procedure under a new approval.
- **An unreadable live release stops the review.** Only Helm's own `release: not found` means a first install. Any other failed read stops the review at `review` with the command's error.
- **The original form stays.** `platform_upgrade.py <tag>` reviews and upgrades in one process, as before, and says that it runs without a plan or a scope.

## Capabilities

### Modified Capabilities

None. This change adds requirements to `cloud-release-automation`. The requirement "A person upgrades the platform with one reviewed command" lives in the active change `automate-cloud-releases`; that change now says that its presence rule covers `card`, `plan`, `apply` and `run`.

## Impact

- `infra/scripts/platform_upgrade.py`, `tests/test_platform_upgrade.py`, the runbook section "Upgrade with the command" and the requirement in `automate-cloud-releases`. `infra/scripts/cloud_deploy.py` gains four constants (three stop codes and the log line prefix) that `run` imports; its behaviour does not change.
- The harness reads the scope variables to bind a production grant. The harness owner builds that check; this change only sets the scope.
