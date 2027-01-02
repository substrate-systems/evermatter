<!-- authority:non-specification -->

# Cloud operator restore: drill and in-place restore

**Status:** the restore drill ran on 2026-10-09 against two production cells. Both restored byte-identical, and each scratch namespace and its volume were removed and verified:

- a cell with 45 vault files, restored in 45 s and compared with its live vault;
- a cell with 9,324 vault files, restored in 97 s and compared with the vault that snapshot captured.

The restore Job's deadline is 900 s. The packaged in-place helper from PR #1641 ran successfully on 2026-10-09.
The retained release files matched that merged implementation. Its restore Job took 44 seconds; service downtime was 93 seconds.
The separate scratch drill took 49 seconds. Each proof compared 45 vault files, with zero differences and verified scratch cleanup.
These runs did not compare `/data/host` runtime state. They do not close a full vault-and-host recovery proof.
On 2026-10-13, maintained helpers restored a snapshot correlated with stopped-source references for both backup roots.
All 45 vault and 116 host entries matched; custody, service authentication and scratch cleanup passed.
The exercise did not invoke the current top-level `drill` wrapper.
The reviewed helper, its tests and the deployed-image recovery support repeatable comparison of both roots.
This proof does not close in-place failure recovery, historical rollback or acceptance of a new runtime image.

This runbook covers two operator tools for cells on Hetzner network volumes: the shared `exomem-cloud-encrypted` class and the per-cell key class that the live cellctl configures. One script, `infra/scripts/cloud_restore.sh`, runs both:

- **Restore drill.** It restores a cell's restic snapshot from object storage into a scratch namespace.
  It hashes each backup root and judges the hashes against an independently captured reference.
  The cell keeps serving: the drill never stops it, mounts its volume in a new pod or writes it.
- **In-place restore.** It replaces a live cell's contents with a chosen snapshot, after a corrupted volume or a bad change. The cell is down from the stop to the start.

cellctl itself restores a cell only after an upgrade readiness timeout or a local-storage relocation. A cell on local storage (`exomem-cloud-local`) is out of scope here; see [cloud node loss](cloud-node-loss.md). To bring the owner's own vault from another machine, use [cloud owner vault restore](cloud-operator-import.md).

## Repeat the restore drill

Use `infra/scripts/cloud_restore.sh drill` with the exact cell, selected B2 snapshot and reference documented below.
The helper already uses `cloud_restore_manifests.py`, `cloud_vault_digest.py` and `cloud_restore_volume.sh`.
Do not create another renderer or private drill script.
A reference must represent the selected snapshot's canonical version.
For canonical host proof, use a frozen reference from the selected snapshot's stopped backup interval.
Record how that reference corresponds to the snapshot; a prior run ID alone does not prove correspondence.
Capture both roots before restoring anything. The drill captures its reference before it starts the scratch restore.
Record the snapshot time, each root's count line, the verdict, downtime and verified scratch-resource absence.
Keep the result scoped to the paths and properties actually compared.
Repeat after each relevant release and backup-policy change and at the agreed recovery-check cadence.
Today's successful backup row alone does not satisfy this drill.

Use a disk scratch root for run receipts and manifests.
The helper keeps hash lists in its private run directory. Only break-glass credentials stay in memory scratch.

## What a restore covers

Restore `/data/vault` and `/data/host` together from the same snapshot. Both the operator script and cellctl replace these two paths.
In store mode the host directory holds the pages, revision history and collection rows in `collections.sqlite`.
It also holds the matching writer coordinator in `writer-leases.sqlite`. Keep their write-ahead logs with them.
The vault's collection replica lacks the page history, and the Markdown files can lag behind a save.

Tell the owner when the snapshot was taken before restoring it. They will see the earlier version of any page they edited afterwards.
A new page or row saved after that point will be absent.

The backup excludes temporary catalogue builds, pending repair copies of originals and the face index.
Names survive in the people store. Face processing stays off until the owner opts in again and a scan rebuilds the index.

The prior contents of both paths stay in `/data/.restore-prior-<run ID>` on the cell's volume. A backup never includes that directory.

## cellctl's own restore after a failed upgrade

A cell on local storage (`exomem-cloud-local`) keeps a restore point through its upgrade attempt, recorded on the cell's StatefulSet:

- `exomem.io/pre-upgrade-volume-snapshot` — the CSI `VolumeSnapshot` taken after the stop, before the target applied.
- `exomem.io/pre-upgrade-snapshot` — the restic snapshot the attempt's own backup Job reported, copied from the snapshot's read-only clone.

If the upgraded cell misses its readiness deadline, cellctl restores in this order and never starts an image on an unrestored volume:

1. **From the attempt's clone.** A restore Job on the cell's node mounts the clone read-only and replaces `/data/vault` and `/data/host` with the snapshot's copies. Files the target created under those paths go with them; the volume root, including `lost+found`, is untouched.
2. **From the attempt's surviving snapshot.** If the clone is gone but the pre-upgrade VolumeSnapshot remains ready, cellctl rebuilds the clone. It waits for the clone to bind, then runs the clone restore Job.
3. **From the attempt's restic snapshot.** When neither a clone nor a ready VolumeSnapshot remains, the Job falls back to `pre-upgrade-snapshot`. Never substitute `last_backup_snapshot`: that row column may name an older nightly snapshot, not this attempt's.
4. **`RESTORE_FAILED`.** With neither restore point left, cellctl records `RESTORE_FAILED`, pauses the rollout and keeps the cell stopped at zero replicas until the owner looks.

A `forward-only-held` cell (upgrade phase `exomem.io/upgrade-phase: forward-only-held`) keeps the attempt's VolumeSnapshot and clone until the rollout resumes; clearing the pause releases them before the next attempt asks for its clone. After a successful clone restore, cellctl deletes the clone and the VolumeSnapshot while the restore hold still owns them.

### Repair a restore that reports `RESTORE_STORE_INCOMPLETE`

The restore Job found that the restore point lacks a part of the cell's store, or that the store is damaged. cellctl keeps
the cell at zero replicas and does not restore that copy again. `cloud_restore.sh` refuses a cell that carries a hold,
and a drill needs the cell's running container, so do these steps:

1. Choose another snapshot of the cell. Start with `last_backup_snapshot` from the read-only query in the export runbook's
   "Select the source and snapshot", if it is not the refused restore point. A snapshot from before the failed attempt
   loses the saves made after it. Tell the owner which time it holds.
2. On the K3s server, as root and from a checkout of the reviewed release, set `CELL_ID` and `SNAPSHOT`, then run the
   first block. It pauses cellctl and starts the restore Job, which replaces the volume's contents and then judges them.
   It judges the store only when the release runs with `cellctl.storeBackupChecks: true`: expect `store checks: true`,
   otherwise stop. Expect `restored:` with the snapshot's ID at the end.
3. After `restored: no` with no log of the Job, the Job did not start and nothing changed: repeat the block. After
   `restored: no` with a log, repeat the first block with an older snapshot. With none left, resume cellctl with
   `kubectl -n exomem-cloud scale deployment cellctl --replicas=1`. The cell stays stopped.
4. Run the second block in the same shell. It refuses to run without a finished restore. It marks the hold's own restore
   point as restored, which means that the volume is good, and resumes cellctl. cellctl then starts the cell on its
   earlier image, ends the hold and clears the code.
5. Expect the cell Ready. Recall one note through its connector, then make one governed write and read it back.
6. Remove the mark: `kubectl -n "$NS" annotate statefulset cell exomem.io/restored-snapshot-`.
7. Find why the restore point was refused before you resume the rollout or permit another store attempt.

```bash
: "${CELL_ID:?the cell ID}" "${SNAPSHOT:?the ID of the good snapshot}"
export ADMIN_KUBECONFIG=/etc/rancher/k3s/k3s.yaml
TOOLS=$(mktemp -d /dev/shm/cell-repair.XXXXXX)
printf '#!/bin/sh\nexec k3s kubectl "$@"\n' > "$TOOLS/kubectl" && chmod 700 "$TOOLS/kubectl"
export PATH="$TOOLS:$PATH"
kubectl() { command kubectl --kubeconfig "$ADMIN_KUBECONFIG" "$@"; }
# A cell has exactly one namespace, under the old or the new name.
NS=$(kubectl get namespace -l "exomem.io/cloud-cell=$CELL_ID" -o name | sed -n 's|^namespace/\(e[xv][om]-cell-.*\)$|\1|p')
echo "$NS"   # expect one name; otherwise stop here
echo "store checks: $(kubectl -n exomem-cloud get deployment cellctl \
  -o 'jsonpath={.spec.template.spec.containers[*].env[?(@.name=="CELLCTL_STORE_BACKUP_CHECKS")].value}')"   # expect true
kubectl -n exomem-cloud scale deployment cellctl --replicas=0
kubectl -n exomem-cloud wait --for=delete pod -l app.kubernetes.io/name=cellctl --timeout=120s
kubectl -n "$NS" get pods   # expect no pod in phase Running
JOB=$(python3 -I infra/scripts/cloud_restore_manifests.py in-place --kubeconfig "$ADMIN_KUBECONFIG" \
    --cell-id "$CELL_ID" --snapshot "$SNAPSHOT" --field-manager cloud-operator-restore)
RESTORED=
while kubectl -n "$NS" get "job/$JOB" >/dev/null; do
  kubectl -n "$NS" wait --for=condition=complete "job/$JOB" --timeout=20s 2>/dev/null && RESTORED=$SNAPSHOT && break
  kubectl -n "$NS" wait --for=condition=failed "job/$JOB" --timeout=1s 2>/dev/null && break
done
kubectl -n "$NS" logs "job/$JOB" --tail=5
echo "restored: ${RESTORED:-no}"
```

```bash
: "${NS:?the namespace from the first block}" "${RESTORED:?the first block finished no restore}"
point() { kubectl -n "$NS" get statefulset cell -o "jsonpath={.metadata.annotations.exomem\.io/$1}"; }
POINT=$(point pre-upgrade-snapshot)
[ -n "$POINT" ] || POINT=$(point pre-upgrade-volume-snapshot)
[ -n "$POINT" ] && kubectl -n "$NS" annotate --overwrite statefulset cell "exomem.io/restored-snapshot=$POINT" \
  && kubectl -n exomem-cloud scale deployment cellctl --replicas=1
```

### Handle a backup that reports `BACKUP_STORE_DAMAGED`

The backup Job read the cell's whole store and its writer coordinator and found a broken page, or a broken page
stopped the reading. The Job kept the new snapshot, because it holds the newest saves, and pruned nothing, so the
older snapshots stay. The cell still serves, and each later backup reports the same code. An upgrade of a cell on a
network volume ends at its backup, on the volume that it had. A cell on local storage upgrades beside its backup, so
its upgrade goes on. If that fails, cellctl puts the cell's own clone back with the damage that it had. A planned move
ends at its backup and leaves the cell stopped, see "If the move fails" in [cloud dedicated
host](cloud-dedicated-host.md). The cell's row shows only `BACKUP_FAILED` or `MOVE_BACKUP_FAILED`. The exact code is
in cellctl's log and in the backup Job's termination message.

1. Do not delete a snapshot. If the cell stands on a move mark, remove the mark first. The rollout tries the cell's
   upgrade again after each backoff, and on a network volume each try stops the cell for the length of a backup. Pause
   the rollout if the repair takes longer than that.
2. For a cell on local storage, stop here: keep it serving and ask the maintainers. The restore Job replaces the
   volume before it judges the copy, and no drill can test the copy first, so a bad copy would leave the cell stopped
   without its newest saves.
3. For a cell on a network volume, take `last_backup_snapshot` from the read-only query in the export runbook's
   "Select the source and snapshot". Run a drill of it, as "Run a drill" says. A copy from before
   `cellctl.storeBackupChecks: true`, or from an older cell image, was never judged and can hold the same damage. The
   drill refuses such a copy. Then keep the cell serving and ask the maintainers.
4. After a good drill, tell the owner which time the copy holds: a restore loses the saves made after it. Then restore
   it, as "Restore a cell in place" says.
5. Expect the next backup to pass. It prunes again by itself.

### Handle a backup that reports `BACKUP_STORE_INCOMPLETE`

The snapshot does not hold the store, its manifest or its coordinator, or the volume itself has lost one. The Job forgot
that snapshot. Each later backup reports the same code, so the newest saves have no copy outside the cell until it is
repaired. The row shows only `BACKUP_FAILED`. The exact code is in cellctl's log and in the Job's termination message.

1. Do not stop, upgrade or move the cell: its running process can hold the only complete copy.
2. Look whether the cell's state directory holds `collections.sqlite`, `writer-leases.sqlite` and
   `.state-migration.json`.
3. With all three present, read the Job's log and wait for the next backup.
4. With one missing, or after a second failed backup, keep the cell running and ask the maintainers. A restore of
   `last_backup_snapshot` loses the saves made after it.

## How the script runs

Both tools run on the K3s server, the node that holds `/etc/rancher/k3s/k3s.yaml`, as root, from a checkout of the reviewed release. The script refuses to start on any other node. They run every read, write and log as that admin kubeconfig, including the scratch namespace's removal, which works after break-glass has expired. They use break-glass ([cloud operator access](cloud-operator-access.md#break-glass-mint-a-one-hour-identity)) for exec alone, because cell admission admits exec into cell and scratch pods only for it. The script mints its own one-hour opening with `infra/scripts/cloud_break_glass.sh`, just before its first exec. The opening names the scratch namespace while that exists. An in-place restore binds the cell's own namespace only at its first exec there, the free-space check after the scratch namespace is gone and every other check has passed, so a restore refused before then costs the tenant no restart. A drill never execs into the live cell, so its opening never reaches it. Before each exec, the script mints the next opening when the current one lapses within 15 minutes, or when it is not bound in that exec's namespace. On each round of a long wait, such as the restore Job or the cell's start, it mints the next opening for the same namespaces when the current one would lapse before the round ends. A named namespace therefore keeps a live binding, and the reaper deletes none of its pods during the run. When the run exits, it shortens each binding it made to `0s`, so the reaper restarts the cell on its next pass, while you watch, not up to 55 minutes later.

The script copies its release files to `/var/lib/exomem-restore/<run ID>` and runs that copy as a transient systemd unit, `exomem-restore-<run ID>`.
A dropped SSH session cannot interrupt it, and a later change to the checkout cannot reach it.
The run log is `/var/lib/exomem-restore/<run ID>/run.log`.
It holds counts, durations and names of Kubernetes objects, never private file names or content.
Hash lists stay in `/var/lib/exomem-restore/<run ID>/hashes`, with access restricted to root.
The script removes them after a pass.

The cell can run on another node than the server:

- A drill reads the live or prior backup roots through the node's container runtime.
  It supports only a cell that runs on the K3s server.
  For any other cell it stops before the scratch restore, with `the cell runs on node <name>`.
- An in-place restore works for a cell on any node. Its helper pod and its restore Job take the cell's own placement, so the cell's volume stays on the cell's node during the downtime.
- The scratch restore and its verify pod run on a node with no taint, as the export does, so they stay off a dedicated cell's node.

The renderer is `infra/scripts/cloud_restore_manifests.py`, which the [export runbook](cloud-operator-export.md) also uses. It calls cellctl's own `render_cell_manifests` and `render_restore_job` from the same checkout, and it renders the helper pods. The hasher and the drill's judge are in `infra/scripts/cloud_vault_digest.py`. It hashes a regular file by content, a symlink by its target text without following it, and stops on any unreadable directory. The helper pod runs `infra/scripts/cloud_restore_volume.sh` to move the backed-up paths aside and to move them back.

Each backup root must exist as a directory itself. A missing, unreadable or linked root fails hashing.
An empty host directory can pass; an empty vault cannot.
Hashes cover regular file bytes, symlink targets and special entry types.
They do not compare directory metadata, permissions or ownership. Verify custody and writability separately after recovery.

Both tools refuse to start in these cases:

- the script does not run on the K3s server;
- the time is inside the nightly backup window that the live cellctl Deployment is configured with (`cells.backupWindow`, 02:00-05:00 UTC by default);
- the node has less than 2 GiB of memory available;
- the cell's volume is not in a Hetzner class that the live cellctl configures, or it is in the local class;
- the cell has no stored object-store key and no `cell-object-store-key` Secret.

The backup window check runs at the start and again just before the stop. It does not stop a run that goes on into the window. A restore that runs into the window keeps cellctl paused, so no cell backs up until cellctl resumes. Start a restore early enough to finish before the window opens.

## Before you start

1. Record the reason, the cell ID and the snapshot in the operator channel.
2. Select the snapshot with the read-only query in the export runbook's "Select the source and snapshot".
3. Put the reviewed release on the node, as below, with `COMMIT` set to the reviewed commit.
4. Note the release digests that the run log prints first. Compare them with `sha256sum` of the same files at `COMMIT`.

The control database records only the latest snapshot, `last_backup_snapshot`. This runbook does not cover listing older snapshots.

On the operator machine, from a checkout that has the reviewed commit:

```bash
set -o pipefail
: "${NODE:?ssh destination of the node, as root}"
: "${COMMIT:?the reviewed commit}"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || echo 'not a full commit ID; stop' >&2
# shellcheck disable=SC2029 # the remote command is built here on purpose; COMMIT was checked above
git archive --format=tar "$COMMIT" infra/scripts infra/cellctl/src infra/key-custodian/src \
  | ssh "$NODE" "install -d -m 700 /root/exomem-release-$COMMIT && tar -C /root/exomem-release-$COMMIT -xf -"
```

Run the steps below on the node, as root, in `/root/exomem-release-$COMMIT`.

## Run a drill

1. Set `CELL_ID` and `SNAPSHOT` from the authorization record.
2. Start the drill: `infra/scripts/cloud_restore.sh drill "$CELL_ID" "$SNAPSHOT" live`. Expect a run ID.
3. Note the `run_id` it prints.
4. Show progress with `infra/scripts/cloud_restore.sh follow "$RUN_ID"`. Repeat until `ActiveState=inactive`.
5. Read the last log line. Expect `verdict=pass scratch_cleanup=yes rc=0`.

A drill judges what the reference has not changed since the snapshot.
It reads the snapshot's time from the restore Job's log, and each reference entry's change time (ctime) from the capture.
Each entry with a ctime before that time must be in the restore with the same content.
A later change, and an entry that the reference no longer has, are reported and do not fail the drill.
A serving cell writes runtime state after a backup, so a `live` drill passes when the backup holds what the cell held then.

Each root prints a count line, then its verdict:

```
== judge /data/vault
judged=11709 changed_since=0 removed_since=0 moved_since=0 excluded=0 missing=0 differ=0
/data/vault verdict=pass judge_exit=0
```

- `judged`: the reference entries that the rule compared with the restore.
- `changed_since`: reference entries with a ctime at or after the snapshot's time, not judged.
- `removed_since`: restored entries that the reference lacks, not judged.
- `moved_since`: pairs of a reference entry and a restored entry with the same content and file name at different paths. A directory renamed after the snapshot gives one pair for each file, because a rename does not change its files' ctimes. Each pair counts in `judged` and does not fail the drill.
- `excluded`: entries that match the backup's exclude patterns, not judged.
- `missing` and `differ`: judged entries that the restore lacks or holds with other content. Any of them fails the drill.

The verdict is `pass`, `fail` or `inconclusive`:

- `fail`: a judged entry is missing or different, or the judge could not run. A judge that could not run logs `judge failed: <error class>`. A bad judge argument exits 2 with a usage message, and the verdict is still `fail`.
- `inconclusive`: the vault root judged no entry, so the drill proved nothing. The run ends with `rc=1`.
  This happens when the snapshot is older than every entry, or after a recursive ownership change that moved every ctime.
  Run the drill again with a newer snapshot.
- The host root may judge nothing and still pass.

The log holds counts only. The names behind each count are in `/var/lib/exomem-restore/<run ID>/hashes/judge-<root>/`, one file per count.
Before you treat a `fail` as a defective backup, check one listed entry by hand.
Compare its ctime with the snapshot's time, and look for a same-named file under `removed_since.txt` that the cell may have renamed or deleted.
A clock difference between the backup node and the cell node can misjudge an entry changed close to the snapshot's time.
When the restore Job's log has no snapshot time, the drill logs `!! the restore Job's log has no snapshot time` and ends `verdict=fail`.
A drill supports only cells whose backup reads the stopped cell's volume, which is every cell that this runbook covers.
The capture timestamps describe a sequential scan, not an atomic view of a running cell.

A drill against `prior:<id>` reads both roots that an earlier restore kept in `/data/.restore-prior-<id>`.
Use it when independent capture evidence shows that those roots correspond to the selected snapshot.
An owner import that kept only a vault cannot provide the missing host reference.

`scratch_cleanup=no` means the script could not verify that the scratch namespace and its volume are gone. The log names what remains. Delete it by hand only after you check that it carries the `exomem.io/scratch-of` label for this cell.

## Restore a cell in place

**Warning:** do not deploy the platform chart (the `helm upgrade` in [platform deploy](cloud-platform-deploy.md)) while a restore runs. The chart sets cellctl back to one replica, and cellctl then starts the cell on a half-restored volume. The script cannot prevent this.

1. Run a drill against `live` first. Expect `verdict=pass` and a count line for each root.
2. Get the record of the items that were removed for good, as [Before an older copy opens](cloud-item-removal.md#before-an-older-copy-opens) says. Put it at `$CASES` on the K3s server. Then start the restore: `infra/scripts/cloud_restore.sh restore "$CELL_ID" "$SNAPSHOT" "$CASES"`. The run refuses a snapshot from before a removal. Choose a later one then.
3. Note the `run_id` it prints.
4. Show progress with `infra/scripts/cloud_restore.sh follow "$RUN_ID"`. Repeat until `ActiveState=inactive`.
5. Read the last log line. Expect `phase=finished verdict=pass scratch_cleanup=yes rc=0`.
6. Through the cell's connector, recall a note that the snapshot holds. Expect an answer.
7. Make one governed write, then read it back. Expect the write to succeed.

The run checks the scratch restore before the cell stops.
It compares the in-place restore before startup; a failure then triggers recovery and costs downtime.

1. It restores the snapshot into scratch and hashes each backup root.
   A failed Job, failed hash or empty vault stops the run before downtime.
   It measures the restored size and verifies that the scratch namespace and volume are removed.
2. If the runtime runs, it checks through the running cell that the volume has the restored size plus 2 GiB free.
3. It refuses when cellctl is already paused, when the cell is not scaled to one, when the cell carries a hold, or when a Job runs in its namespace.
4. It pauses cellctl and checks for a hold or Job again. Then it scales the cell to zero and waits until no pod runs in the namespace.
5. A helper pod, placed where the cell runs, checks the free space again. Then it moves the backed-up paths into `/data/.restore-prior-<run ID>`.
6. It applies cellctl's restore Job to the cell's own namespace, with the cell's placement, and waits for the Job to succeed or fail.
7. A helper pod hashes each restored root. Each root must match the scratch restore before startup.
8. It scales the cell to one and waits up to 30 minutes for Ready. Then it resumes cellctl.

The cell is down from the `stopped at` line to the `serving again at` line in the log.

## If a run fails

The last log line names the phase where the run stopped. The script recovers by phase before it exits:

| Phase | What changed | What the script does |
|---|---|---|
| `checks` | nothing on the cell | removes the scratch namespace |
| `stopping` | cellctl paused, cell maybe stopped | starts the cell and resumes cellctl |
| `moved`, `starting` | prior contents moved aside, restore maybe partial | stops the cell, moves the prior contents back, starts the cell, resumes cellctl |
| `served` | the restored cell serves | resumes cellctl only, and never rolls back |

To abort a run, stop its unit: `systemctl stop exomem-restore-<run ID>`. The script starts the recovery for its phase when its current command returns, within five minutes. A second stop does not interrupt the recovery. A run also stops this way when it outlasts its time limit: 50 minutes for a drill, 150 minutes for a restore.

A failed or inconclusive run keeps its hash lists in `/var/lib/exomem-restore/<run ID>/hashes` for diagnosis.
Delete that directory after recording the evidence. The restore Job's reason appears after `!! restore Job did not succeed`.

### Recover by hand

The script leaves the cell stopped and cellctl paused when it cannot roll back, because a partly restored vault must not serve. The log then says `rollback did not run`. A run that was killed outright, by SIGKILL or a node restart, ran no recovery at all. The last `==` line in its log shows the step it reached. Such a run also leaves behind:

- its break-glass kubeconfig in `/dev/shm/exomem-break-glass-<run ID>`, valid for up to an hour, and its RoleBindings, which the reaper deletes once their TTL lapses;
- its restore Job and its helper pod `cell-restore-helper`, which the steps below delete;
- its scratch namespace, if it stopped before the downtime.

Run these steps on the K3s server, as root, in `/var/lib/exomem-restore/<run ID>`, the frozen copy of the release that the run used. The rollback takes the backed-up paths from cellctl's `BACKUP_PATHS` and runs the same `cloud_restore_volume.sh` that the script runs.

1. If the log has a `serving again at` line, do not roll back: the restored cell already served. Resume cellctl with `kubectl -n exomem-cloud scale deployment cellctl --replicas=1`, then go to step 7.
2. Mint a break-glass identity for the cell and set up `kubectl` and `opening` as the import runbook's step 5 does.
3. Set `CELL_ID` and `RUN_ID`, the failed run's ID, then run the first block below. It stops the cell and deletes the run's restore Job and helper pod.
4. Read the pod list that the block prints. Expect only pods in phase `Succeeded` or `Failed`. If another pod remains, wait and list again with `kubectl -n "$NS" get pods`.
5. Run the second block. It starts a helper pod where the cell runs and moves the prior contents back. Expect `rolled back; continue`.
6. Start the cell and cellctl as the import runbook's step 7 does. Expect the cell Ready and cellctl running.
7. Run the third block, which removes the run's break-glass directories. If it prints the scratch namespace, remove that namespace as the export runbook's last block does.

```bash
: "${CELL_ID:?the cell ID}"
: "${RUN_ID:?the ID of the failed run}"
cd "/var/lib/exomem-restore/$RUN_ID" || echo 'no such run directory; stop' >&2
NS="exo-cell-$CELL_ID"
manifests() { python3 -I infra/scripts/cloud_restore_manifests.py "$@"; }
kubectl -n "$NS" scale statefulset cell --replicas=0
kubectl -n "$NS" delete job -l "$(manifests restore-job-selector)" --cascade=foreground --wait=true
kubectl -n "$NS" delete pod cell-restore-helper --ignore-not-found --wait=true
kubectl -n "$NS" get pods
```

```bash
manifests helper-pod --kubeconfig "$ADMIN_KUBECONFIG" --cell-id "$CELL_ID" --name cell-restore-helper \
    --field-manager cloud-operator-restore \
  && kubectl -n "$NS" wait --for=condition=Ready pod/cell-restore-helper --timeout=180s \
  && read -r -a paths <<< "$(manifests backup-paths)" \
  && opening -n "$NS" exec -i cell-restore-helper -- sh -s rollback "$RUN_ID" "${paths[@]}" \
    < infra/scripts/cloud_restore_volume.sh \
  && echo 'rolled back; continue'
kubectl -n "$NS" delete pod cell-restore-helper --ignore-not-found --wait=true
```

```bash
rm -rf -- "/dev/shm/exomem-break-glass-$RUN_ID" "/dev/shm/exomem-break-glass-$RUN_ID.new"
kubectl get namespace "exo-scratch-$CELL_ID-$RUN_ID" --ignore-not-found -o name
```

## After a restore

Keep `/data/.restore-prior-<run ID>` until cellctl's next scheduled backup of the cell succeeds and the owner accepts the restore. Then remove it as the import runbook's step 9 removes its prior directory. Remove `/var/lib/exomem-restore/<run ID>` after you record the run.

## Restore one original

Use this when `cell-originals-damaged` fires and the owner asks for one stored original from a backup.
The cell's fixity check restores a `missing` or damaged original from a kept copy only: an offer, or a copy that a failed repair kept.
It reports `missing` or `corrupt_no_copy` when it has no kept copy and no candidate in the cell matches the original's SHA-256.
The owner's attention item names the original's path, its kind, its expected SHA-256 and the candidate copies it found.

The procedure offers the backup's bytes to the running cell.
An offer Job reads one snapshot and writes one file into the cell's fixity state. It mounts no vault.
The cell's own fixity pass then restores the original and every filing that shares its bytes.
The cell keeps serving. The procedure needs no exec, no break-glass identity, no scratch restore and no restart.
The cell must run a release that contains `evermatter cell-original-offer`, because the Job uses the cell's own image.

The kind decides what the expected SHA-256 covers:

- `file`: the file's bytes.
- `blob`: a pool blob's decompressed member. The Job decompresses it.
- `text`: the text that a Source page fences. The operator does not restore a `text` original, and the Job refuses it. Ask the owner to import the text again.

1. Get the original's vault-relative path, kind and expected SHA-256 from the owner. Keep them out of every record.
2. Set up `kubectl` and `ADMIN_KUBECONFIG` as the export runbook's setup block does.
3. Set `CELLCTL_PYTHON` as the export runbook does, and run every block from the reviewed release's checkout root.
4. Set `CELL_ID`, `SNAPSHOT`, `ORIGINAL` (the vault-relative path), `KIND` (`file` or `blob`) and `EXPECTED` (the SHA-256). Choose a snapshot that holds the original. Set `NOT_BEFORE` to the time that the `floor` command prints in [Before an older copy opens](cloud-item-removal.md#before-an-older-copy-opens). When it prints none, stop.
5. Read the cell's `originals.unresolved` and note it: `kubectl get --raw "/api/v1/namespaces/exo-cell-$CELL_ID/pods/cell-0:8766/proxy/health/ready" | "$CELLCTL_PYTHON" -I -c 'import json, sys; print("originals", json.dumps(json.load(sys.stdin).get("originals")))'`. Expect `originals` with an `unresolved` count.
6. Run the first block. Expect `offer ready`. The block refuses inside cellctl's backup window, because the backup's prune takes restic's exclusive lock.
7. Wait for the cell's next fixity pass, up to one hour. A pass that was already running can miss the offer, so allow a second pass.
8. Run the second block. It removes the Job and its Secret, then prints the cell's `originals` readiness. Expect `unresolved` lower by at least one than the reading in step 5, because a shared pool object lowers it by each filing that reads it.
9. If the count is unchanged after two passes, ask the owner for the finding's `kept_copy` route entry.
   - `refused` with `hash_mismatch`, `not_regular` or `unreadable`: the offered copy was unusable. Run the procedure again with an offer from another snapshot.
   - `refused` with `companion_retired` or `read_back_failed`: the filing cannot be restored this way. Record it and stop.
   - `failed` with a code such as `OSError`: the pass could not read the offered copy into place, for example for want of space. The next pass tries again. Check the volume's free space, then wait for one more pass.
   - `code` with a value: the copy verified, but the pass could not write it into place, for example for want of space on the volume or a busy vault. The next pass tries again. Check the volume's free space, then wait for one more pass.
   - No `kept_copy` entry: an offer that the pass never saw, a copy that someone removed from the volume, or one that the sweep removed in a tiny window. Run the procedure again.

The first block stores the request in a Secret, so the Job's spec and log never name the path.
The Job tries the snapshot's pool object for the digest first, then the file at the path. It keeps the first copy that hashes to the expected SHA-256.
It prints one line: `offer ready`, or `offer refused: <code>`. Read it with `kubectl -n "exo-cell-$CELL_ID" logs job/original-offer`.

- `no_matching_copy`: the snapshot holds no copy that matches. Run the second block, choose another snapshot, and run again.
- `older_than_removal`: the owner removed an item for good after this snapshot. Run the second block, then choose a later snapshot. When every snapshot with the original is older, the original cannot be restored.
- `snapshot_unreadable`: restic cannot read the snapshot. Check `SNAPSHOT`, then check that no prune or other exclusive lock holds the repository.
- `not_enough_space`: the cell's volume has too little free space for the copy. Grow the volume first.
- `interrupted`: the cell's server restarted and cleared the offer's staging file. Run the Job again.
- `invalid_request` or `unsupported_kind`: a value in step 4 is wrong. Correct it.

```bash
: "${CELLCTL_PYTHON:?reviewed cellctl Python required}"
: "${CELL_ID:?}" "${SNAPSHOT:?}" "${ORIGINAL:?}" "${KIND:?}" "${EXPECTED:?}" "${NOT_BEFORE:?}"
NS="exo-cell-$CELL_ID"
manifests() { "$CELLCTL_PYTHON" -I infra/scripts/cloud_restore_manifests.py "$@"; }
wait_for_offer() {
  local state
  for _ in $(seq 360); do
    state=$(kubectl -n "$NS" get job/original-offer -o jsonpath='{.status.succeeded}/{.status.failed}') || return 1
    case "$state" in 1/*) return 0 ;; */[1-9]*) return 1 ;; esac
    sleep 10
  done
  return 1
}
manifests outside-backup-window --kubeconfig "$ADMIN_KUBECONFIG" \
  && OFFER_SNAPSHOT="$SNAPSHOT" OFFER_PATH="$ORIGINAL" OFFER_KIND="$KIND" OFFER_SHA256="$EXPECTED" \
     OFFER_NOT_BEFORE="$NOT_BEFORE" \
     manifests original-offer-job --kubeconfig "$ADMIN_KUBECONFIG" --cell-id "$CELL_ID" \
       --field-manager cloud-operator-restore \
  && wait_for_offer
OFFERED=$?
kubectl -n "$NS" logs job/original-offer --tail=1 2>/dev/null
[ "$OFFERED" = 0 ]
```

The second block deletes the Job and the Secret that holds the request.
Run it when the first block fails, too: it removes what the first block left, and the next run needs that.
It then reads the readiness answer through the API server's proxy, so it opens no exec session.
If the proxy read times out, read the count on the cell's node as [cloud dedicated host](cloud-dedicated-host.md#cell-originals-damaged) step 3 says.

```bash
: "${CELLCTL_PYTHON:?reviewed cellctl Python required}"
: "${CELL_ID:?}"
NS="exo-cell-$CELL_ID"
kubectl -n "$NS" delete job/original-offer secret/original-offer --ignore-not-found --wait=true \
  && kubectl get --raw "/api/v1/namespaces/$NS/pods/cell-0:8766/proxy/health/ready" \
  | "$CELLCTL_PYTHON" -I -c 'import json, sys; print("originals", json.dumps(json.load(sys.stdin).get("originals")))'
```

Record the date, the cell ID, the snapshot ID and the offer's outcome line.

## Record

Record:

- the date, the cell ID, the run ID, and the snapshot ID and time;
- the release commit and the digests the log prints first;
- the break-glass CSR names the log prints;
- the reference source, capture timestamps and evidence of correspondence with the snapshot;
- each root's restored, reference, identical, differing and extra entry counts;
- the restore duration and the restored bytes;
- for an in-place restore, the `stopped at` and `serving again at` times;
- the last log line.

Never record vault file names or content.
