<!-- authority:non-specification -->

# Managed Linux service upgrades

Managed mode keeps the public HTTP listener and accepted connections in a stable
supervisor while replacing its private worker. It is opt-in for a Linux or WSL
`systemd --user` release service. macOS, Windows, direct HTTP and stdio installs
keep their existing behavior.

Install a release that includes `evermatter.service_manager`, then enable the mode:

```sh
bash scripts/install-service.sh --release --seamless --profile standard
```

The first enablement uses the existing stopped-transition proof and changes the
public listener owner once, so connected clients must reconnect for that
bootstrap. On an existing unit, the installed `service.env` is the authority:
the installer reads its vault, state root, OAuth issuer and other variables and
leaves its bytes unchanged. It refuses configuration changes during bootstrap.
A fresh managed install reads the requested dotenv file.

If first enablement renders the managed unit but fails to start or verify it,
the installer leaves the service stopped with its legacy transition receipt.
Correct the cause, then repeat the same bootstrap options with
`--resume-stopped-transition`:

```sh
bash scripts/install-service.sh --release --seamless --profile standard --resume-stopped-transition
```

Repeat any original `--service-root` and `--package-version` pins. This entry
is refused unless the exact installer receipt proves that the managed unit and
its prior listeners are stopped. If the manager already recorded an active
launcher release, resume pins to that exact version; a different explicit
`--package-version` is refused before installation. A pending manager worker
transition also blocks installer recovery. Once bootstrap succeeds, the receipt is
cleared and the installer cannot re-enter a managed unit. Later worker failures
use the private `--resume` command below, not this bootstrap option.

Later worker releases are staged in a new venv under `<service-root>/releases`
while the old worker serves. The launcher venv at `<service-root>/.venv` is not
replaced. Run:

```sh
bash scripts/upgrade.sh --profile standard
bash scripts/upgrade.sh --package-version 0.80.0 --cli-sync always
```

### Which dependency versions the service installs

The installed launcher runs the upgrade. An older launcher can still resolve newer dependencies even when the worker package contains a lock.
Once the worker serves a release with lock support, refresh the launcher with `--refresh-launcher`.
An unattended upgrade also refreshes it when a trigger fires.
The next staging run reports the profile, dependency source and lock digest on standard error and saves them in `dependencies.json` beside the release.
A release without a lock resolves dependencies from its package metadata.

The managed Linux installer, launcher refresh and rehearsal use the same profile locks.
Configure a package mirror as uv reads it: in `uv.toml`, or with `UV_DEFAULT_INDEX`, `UV_INDEX` or find-links.
When uv reports a source other than PyPI and every pin of the release's hashed requirements export resolves through it, the install uses that export.
Otherwise it uses the lock with direct download URLs, which older releases also carry.
The mirror must serve the pinned wheels, including the CUDA build for profiles that use PyTorch.
For GPU work on Linux, check that the driver supports the CUDA version of the wheel.
The Linux lock selects the CUDA build of torch that `pyproject.toml` pins.

For a personal candidate that has not been published, the staging module also
accepts a local wheel directly. Supply the full source commit that produced the
wheel; staging copies the artifact into its owner-only release directory and
records the declared revision, artifact digest, original filename, and verified
installed interpreter/package identity in `provenance.json` beside it.

```sh
EVERMATTER_UV="$PWD/.uvbin/uv" <operator-python> -m evermatter.service_upgrade --runtime-dir <runtime-dir> \
  --wheel /absolute/path/to/evermatter-0.80.0-py3-none-any.whl \
  --source-revision <40-hex-commit> --profile standard
```

Run it from the checkout root. `EVERMATTER_UV` names the checkout's pinned uv, which an
installed interpreter does not find by itself. Leave it out when the checkout has no
`.uvbin/uv` and the pinned version is on `PATH`.

`<operator-python>` must come from a tested checkout or newly installed
interpreter that contains this staging feature. The manager's existing launcher
interpreter creates the release environment, unless its SQLite is too old for
two processes that write one store. Staging then asks uv for the Python that
`src/evermatter/service_python.py` names, in `.venv-python` beside the
launcher's environment. uv's shared Pythons, which other programs start
through, do not change. Staging keeps the launcher's Python when uv cannot
provide the newer one. `evermatter doctor` reports the SQLite that the service
runs as `service.sqlite`; an old one is a warning, never a failure.
`--wheel` and `--package-version` are mutually exclusive. A local wheel is a
candidate, not a public release; it uses the same managed handoff once staging
has verified it. `scripts/upgrade.sh` does not forward wheel sources yet.

The script discovers the managed unit, asks its private control socket to
switch to the staged version, verifies the reported active release, then uses
the existing CLI sync and managed-install manifest helpers. `--cli-sync auto`
updates an existing uv-managed CLI, `always` installs it if needed, and `never`
leaves it alone. Failed staging leaves the old worker serving and removes the
release directory it created, also when wheel verification fails.

Once the target is confirmed active, the operator also re-runs `install-hook`,
from the newly promoted release, for every local Claude Code profile that
already wires the retrieve nudge hook: the default `~/.claude` plus any
sibling `~/.claude-*` profile whose `settings.json` (resolved through a
symlink, if it is one) names `evermatter-retrieve-nudge.sh`. A profile that never
wired the hook is left untouched. This never fails or rolls back the upgrade
itself -- a per-profile error, such as the installer's own refusal of a
group-writable config, is reported under `hook_refresh` in the upgrade result
and surfaced by `evermatter doctor` (`upgrade.hook_refresh`), not raised. Set
`EVERMATTER_DISABLE_UPGRADE_HOOK_REFRESH` to opt out.

On Linux, every upgrade also fetches the optional read engine, `evermatter-core`, of the same release. It stays off
until you switch it on. When it cannot be fetched, the upgrade goes on, the service reads through Python, and the
status names the reason: [The read engine of a service](release.md#the-read-engine-of-a-service).

The engine reads pages in a vault of either layout. In the root layout, which a new vault has unless you chose the other
one, Python still answers for a page that lies in the vault's own folder and is named by its path, and for a skill there.

For status or recovery, read the runtime directory from the rendered unit's
`--runtime-dir` argument and use the launcher's interpreter:

```sh
<launcher-python> -m evermatter.service_upgrade --runtime-dir <runtime-dir> --status
<launcher-python> -m evermatter.service_upgrade --runtime-dir <runtime-dir> --resume
```

The private control socket is owner-only. A failed transition after the old
worker stops leaves a recovery record and the public ingress unavailable;
`--resume` rolls forward the recorded target after process-exit proof, and
waits out the same cold-start budget for the replacement to report ready. Do
not start an older release over a possibly migrated state root. Supervisor or
host restarts interrupt public connections and require normal client
reconnection.

A failure after the stop and before promotion keeps a running standby, and the
handoff record shows `"standby": "retained"`. The `pending` record names the
step that failed in `failed_step`. `--resume` repeats the stop proof and any
migrator, then promotes that standby, recorded as `promoted_retained`. A
retained standby that exited or lost cutover readiness is discarded, and the
resume starts the target cold, recorded as `cold:<reason>`. A failed promotion
or a supervisor shutdown stops the retained standby.

A handoff that is taking minutes is not the same thing as a failed one. Read
`--status` before reaching for `--resume`: a transition still in flight reports
`phase: upgrading` with a `transition` id and a `pending` record naming the
step it is on, and its outcome appears under `last_transition` when it
finishes. Resuming a transition that is still running is refused, but a repair
the replacement is doing in the background is the kind of work that outlasts
an impatient operator's first look.

Changing the stable supervisor, bind host, port or `service.env` is an offline
maintenance operation. Prepare the replacement package, environment file or
unit edit first. Complete at least one normal `scripts/upgrade.sh` worker
handoff before changing the launcher venv: the private status must show a ready
worker whose active interpreter differs from the launcher, with no pending
transition. If the launcher still owns the active worker, stage the same
currently serving release first with
`bash scripts/upgrade.sh --package-version VERSION` and the matching profile.
From the checkout, capture the current
MainPID and listener, stop the unit, and prove they and the entire service
cgroup are gone before touching the launcher venv or installed configuration:

```sh
set -euo pipefail
. scripts/_service-common.sh
unit="$(evermatter_unit_file)"
evermatter_service_is_managed "$unit"
service_id="$(evermatter_service_id "$unit")"
launcher="$(evermatter_service_python "$unit")"
runtime_dir="$(evermatter_managed_runtime_dir "$unit" "$launcher")"
status_json="$("$launcher" -m evermatter.service_upgrade --runtime-dir "$runtime_dir" --status)"
printf '%s\n' "$status_json" | "$launcher" -c '
import json
import sys

status = json.load(sys.stdin)
active = status.get("active")
if status.get("phase") != "ready" or status.get("pending") is not None or not isinstance(active, dict):
    raise SystemExit("managed service is not ready for maintenance")
if active.get("python") == sys.argv[1]:
    raise SystemExit("stage the current worker release with scripts/upgrade.sh before launcher maintenance")
' "$launcher"
port="$(evermatter_service_port "$unit")"
main_pid="$(evermatter_service_worker_pid "$service_id")"
listeners="$(evermatter_listener_pids "$port")"
[[ "$main_pid" =~ ^[1-9][0-9]*$ && "$listeners" == "$main_pid" ]]
group="$(systemctl --user show "$service_id" --property ControlGroup --value)"
systemctl --user stop "$service_id"
evermatter_assert_service_stopped "$main_pid" "$port" "$service_id"
"$launcher" - "$group" <<'PY'
import sys
from pathlib import Path

group = Path(sys.argv[1])
if not group.is_absolute() or group == Path("/") or ".." in group.parts:
    raise SystemExit("invalid service cgroup; maintenance refused")
root = Path("/sys/fs/cgroup") / str(group).lstrip("/")
if root.exists():
    for members in root.rglob("cgroup.procs"):
        if members.read_text().strip():
            raise SystemExit("service cgroup still has processes; maintenance refused")
PY
env_file="$(evermatter_service_binding_path "$unit" "$launcher")"
cp -p "$env_file" "$env_file.before-maintenance"
cp -p "$unit" "$unit.before-maintenance"
```

Keep the unit stopped if any proof fails. The backups preserve `service.env`'s
owner-only permissions. Replace a reviewed `service.env` only now, using
`install -m 600 PATH_TO_REVIEWED_ENV "$env_file"`; use
`systemctl --user edit --full evermatter.service` (`exomem.service` on an install
that has not moved) for unit changes. A changed vault or state root takes effect at this start. The
supervisor proves the placement that the unit's environment gives, starts the
worker on it and records it, and the journal notes the change. While a stop
intent or a launcher refresh receipt is open, the supervisor keeps the recorded
placement instead, and the journal reports that the replacement uses a
different vault or state directory. Finish that refresh with its resume command
first. For a supervisor package update, install into the stopped
launcher interpreter with `./.uvbin/uv pip install --refresh-package evermatter --python "$launcher" "evermatter==VERSION"`; worker releases continue to use
`scripts/upgrade.sh`. A launcher from a release before stop reservation refuses
the active record that a newer supervisor wrote, because the record carries
`stop_reservation_protocol` and `worker_placement`. Downgrade the launcher only
to a release with stop reservation. To go below it, remove those two keys from
`"$runtime_dir/active.json"` while the unit is stopped, then start the unit. Validate the edited unit with
`systemd-analyze verify "$unit"`, then run `systemctl --user daemon-reload`
and `systemctl --user start evermatter.service` (or `exomem.service` on an install
that has not moved). Check managed `--status`,
`/health/ready`, and that unauthenticated `/mcp` still returns 401 before
accepting the maintenance. Changing OAuth issuer or signing keys requires
clients to authorize again. If startup fails, leave the unit stopped and
inspect the journal and retained state before another change; do not silently
start an older release over migrated state.

## Refresh the launcher unattended

The offline procedure above restarts the unit, so it needs an operator at the terminal. When
the launcher has drifted from the release that serves, `scripts/upgrade.sh` can run the same
procedure as one command, with the same proofs. An unattended install then hands off the
target release.

```sh
bash scripts/upgrade.sh --unattended
bash scripts/upgrade.sh --refresh-launcher
bash scripts/upgrade.sh --refresh-launcher --package-version VERSION
bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition
bash scripts/upgrade.sh --resume
```

`--unattended` refreshes the launcher only when a trigger below fires, then stages and hands
off the target release. With no trigger, it stages and hands off the target release as a
plain `scripts/upgrade.sh` does, and stops nothing.

`--refresh-launcher` skips the trigger check and always refreshes. It refreshes the launcher
only and stages no release. Add `--package-version VERSION` to stage and hand off that
release after the refresh. Finish an interrupted refresh with the scripts that began it, and
update them afterwards. The refresh needs a serving worker that proves its placement.
While the worker predates stop reservation, `--refresh-launcher` changes nothing and names
`bash scripts/upgrade.sh --unattended` as the next step. Keep the current launcher when it
guards a predecessor that predates placement proof.

A file-mode worker with stop reservation needs a rollback target that can recover deferred
search repair. If the upgrade reports that the target lacks this support, the current worker
keeps serving. Stage a release that includes the repair and supports stop reservation. The
first release with this support has no earlier managed rollback target in file mode. A
store-mode rollback still follows the usual state compatibility checks.

Both options take the same `--profile` and `--unit-file` as an ordinary upgrade, and both
are for managed units only. The launcher receives the release that serves now, with the
extras of `--profile`.

Either option starts the run as a transient user unit named
`<name>-unattended-upgrade-<service id>.service`, so a closed terminal does not end it
between the stop and the start. `<name>` is `evermatter` for a new install or one moved to the
new names, and `exomem` for an install that keeps the old names. The script runs `systemctl --user reset-failed` on that unit
before each run, and starts it without `--collect`. A run that stops leaves its unit failed
until the next run resets it. A second run is refused while the first is active, also when
the first started under the names from before a move.

A managed upgrade holds the default unit's installer lock until it exits, so the move to the
new names refuses while an upgrade runs. An unattended upgrade hands the lock to its transient
run, which holds it until the run exits. The move also refuses while an unattended run from
an earlier release is active. After a move, the move resets a failed run unit under the old
names; that run's journal and report keep its outcome.

### Triggers

A refresh is due when any one of these holds. The script reads each from its own source.

- `upgrade_blocker`: the supervisor's `--status` reports one, as "A supervisor older than the
  vault's state" describes.
- `supervisor_revision`: the serving release is newer than the launcher's, and the installed
  `service_manager.py`, `service_ingress.py`, `service_upgrade.py`, `local_ingress.py` and
  `artifact_lifecycle.py` differ between the two venvs. The digest also includes
  `managed_stop.py`, `read_door.py`, `read_door_ingress.py`, `read_door_supervisor.py` and
  `read_engine_supervisor.py` when the release ships them. The script reads the files without importing
  them. The refresh installs the release that serves when the run starts, so after an upgrade the
  launcher stays one release behind until the next one or `--refresh-launcher`. A rollback keeps the newer launcher.
- `launcher_support_unproven`: the worker's `/health/ready` reports `original_storage` held for
  that reason.

A fix outside those modules reaches a host through `--refresh-launcher`, which installs
the serving release into the launcher and stages nothing.

### Preconditions

Before these checks, a run reads any earlier stop attempt. If dispatch was impossible,
it withdraws the prepared attempt. If dispatch might have started, the run exits and
names the resume command. The report keeps the recorded state and recovery step.

The script then checks these in order. A failed check stops nothing, writes the report and
exits 1.

1. The supervisor is ready, with no transition in flight and no transition receipt left by an
   earlier run.
2. The active worker runs from its own intact release directory, not the launcher.
3. The active worker supports stop reservation. A worker from an earlier release cannot prove
   its vault and state root, so the run keeps it serving and leaves the launcher as it is.
   With no `upgrade_blocker` and no `--refresh-launcher`, the run stages the release through
   the ordinary handoff, exits 0, and the report says that the refresh waits for a later
   run. The worker that the handoff starts records the proof, so the next run refreshes the
   launcher. Otherwise the run stops nothing and the report names the step to take.
4. The unit's main process is the only listener on its port.
5. No full lexical repair is running.
6. The launcher can install the serving release and its profile dependencies (`uv pip install --dry-run`).
7. The script saves a private copy of the launcher in the managed runtime. It verifies
   the files, interpreter, version and package list offline. The launcher needs a dedicated
   virtual environment on the runtime filesystem and a writable parent directory.
   Install wheels that keep their code inside that environment. Editable packages and external
   import paths prevent the refresh. The script supports the standard import hooks from uv and setuptools.
   Replace packages that install other import hooks before retrying. Allow space for a full copy and ongoing writes.
   The script checks space before copying and reserves room for recovery records before shutdown.
   If a check fails, the unit keeps running.
8. A new vault backup completes with no findings. The script uses the active worker's
   interpreter and reads `EVERMATTER_VAULT_PATH` and `EVERMATTER_STATE_ROOT` from `service.env`.
   It also reads `EVERMATTER_VAULT_BACKUP_CONFIG` there and falls back to the invoking
   environment when the service setting is empty. The usual setting aliases apply.
9. The quiet check: consecutive status reads over a bounded window show no active and no
   queued request. A request in flight keeps the window busy and the run stops.

### The stop and the refresh

The script verifies the user unit's loaded stop helper. For an existing managed unit, the refresh can install its helper and
reload the unit definition while the supervisor serves. The script then reserves the stop.
A matrix load gives up for the stop unless a search waits for it. A lexical rebuild can
drop its temporary catalogue and keep the serving one. If work outlasts the wait, the
script keeps the worker serving and names the hold.

1. Read the unit's control group. A value that cannot prove the stop afterwards ends the run,
   and nothing stops.
2. Create the transition receipt and capture the main process.
3. Submit one systemd stop job. The loaded helper gives the supervisor time to answer its
   in-flight calls before systemd cleans up the unit.
4. Prove the process, the listener and the unit's cgroup are gone.
5. Copy `service.env` and the unit to `.before-maintenance` files.
6. Install the serving release into the launcher, then start the unit.
7. Check `--status`, `/health/ready` and that unauthenticated `/mcp` answers 401. The wait
   for `phase: ready` lasts as long as the supervisor's own cold-start window.
8. Wait for the lexical repair and matrix warm to finish. A `deferred` matrix stays pending.
9. For `--unattended`, or when `--package-version` names a release, stage the target
    release and hand off through the managed upgrade path.

A serving release that predates `matrix_warm` cannot report that state. The script waits for
the lexical repair, then for a settle window, and records the warm state as `unknown`.
The window, `EVERMATTER_UNATTENDED_SETTLE`, has a floor value that no measurement set. Size it
from a rehearsal on a large vault before you rely on it.

When the launcher install fails, the script restores the old launcher offline, starts the
unit and verifies it. The report names the failed install and the restored version.
A failed reinstall leaves the unit stopped.

Keep both `launcher-rollback` and `unattended-rollback.txt` in the private runtime until
recovery finishes. The resume command below verifies the saved copy and completes an
interrupted exchange at the original launcher path. Before restarting a stopped rollback,
the script checks the restored files and package list again.
It reads settings through the active worker before loading launcher packages. If a failed start changed the
bytecode cache, the script clears the caches that Python can rebuild from verified source files.
If recovery reports a changed copy,
restore the original copy and record before you resume. The restore works even if the package index, mirror settings and shared cache disappear.
If a reboot starts the restored launcher, resume verifies it in place and reports the failed install.
The next fresh refresh discards abandoned copies only after verifying ownership.

The script removes the copy and its record only when the launcher's installed files match a
digest that the record keeps. The record keeps the digest of the saved copy. When the
refreshed launcher serves and passes its checks, the script adds that launcher's digest to
the record. Bytecode that Python writes or clears does not count as a change. The script marks
the receipt before it removes the copy, so resume can finish after a crash at that point.

A reboot or crash can leave a launcher serving that matches no recorded digest while the
receipt records no install. No run then removes the copy, the record or the receipt, and the
report names a failed refresh and the resume command. That resume stops the serving
replacement through the protected stop, restores the saved copy, then starts and verifies
the unit. The report then names the restored version. If the script cannot prepare the
protected stop, the replacement keeps serving and the report repeats the resume command.

A reboot can also land after the receipt records the forward install and before the script
adds the launcher's digest. Resume then checks the serving launcher's readiness and package
list against the receipt. When both match, resume adds the digest, removes the copy and
reports the refresh as completed. A changed package list fails the resume and keeps the copy
and the receipt.

A fresh refresh that finds a copy and record with no receipt and no recorded stop removes
both, because nothing can restore from them. When the launcher matches no digest in the
record, the report's `detail` says so.

Only older transitions with a freeze alone need the shared cache. Resume uses the recorded
cache path when present and reinstalls that package list offline.

A failed start or check
stops the proved replacement through protected grace. The report says `stopped` after
exit proof and shows `serving` or `unknown` when the run cannot prove a safe stop.

The receipt stays in the installed unit's runtime directory while recovery is pending.
The report's `next_step` gives the explicit resume command and the failed run's options.
After correcting the cause, run `bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition`.
When a stop reply was lost, resume checks the binding and observes any recorded systemd
job. If no job appears and the original worker remains, leave the receipt in place.
Resume after systemd shows a stop job, after the recorded worker exits, or after the next
planned reboot. The report's `next_step` gives this condition with the recovery command.

A target handoff can also fail after the refresh. When the old worker still serves, the
report says so: run the install again. When the status cannot be read, the report says
`unknown`. When the old worker stopped, the supervisor waits in `recovery-required`, and
nothing resumes on its own. The report's `next_step` names the step to take before
`bash scripts/upgrade.sh --resume`:

- For the collections migrator outcome `timed_out`, wait for the writer lease time-to-live.
- For the outcome `unsafe`, rename the superseded store, as "A migrator that timed out or
  left the store unsafe" describes.
- For a failure after a move into the store, the report also names the way back to files, as
  "When no worker starts after the move" describes.
- For any other failure, the report names the step that failed. Fix its cause first.

A later unattended run that finds the transition still waiting writes the same report and
stages nothing.

A step after the handoff can fail too, such as the CLI sync. The new release serves by then.
The report says `serving_new_release` and names the step `post_switch`. Run the install
again to repeat those steps.

If SIGTERM or SIGINT ends the run, read `unit_state` and `next_step` in the failed report.
The report says `stopped` after exit proof. It can say `serving` or `unknown` when the
run cannot prove a safe stop for the replacement.

### Where a stopped run shows

Nothing pushes an alert. The run leaves these local surfaces, and an operator or a scheduled
job must read them.

- The transient unit stays failed. `systemctl --user status
  <name>-unattended-upgrade-<service id>.service` shows it, and its journal holds the run's
  output. The report's `run_unit` names it.
- The report, `unattended-install.json` in the managed runtime directory, is an owner-only
  file (0600) in an owner-only directory. It names the outcome (`running`, `completed`,
  `deferred` or `failed`), the step that the run reached or failed at, the state of the unit (`unchanged`,
  `serving`, `serving_new_release`, `stopped` or `unknown`), the next step and the warm
  state. A later successful run replaces the failure report. A run that finds a bound
  recovery receipt preserves the earlier report and gives the explicit resume command.
- `evermatter doctor` shows the report as `upgrade.unattended`: `fail` while a run has left
  the service stopped or could not confirm that it runs, `warn` for a refusal that changed
  nothing, a failure after the switch or a run that never wrote its end, `pass` otherwise.

### A busy service defers the run

Before a stop, the stopper holds new background work back and waits up to 60 s for the
running units to end. A matrix load gives up unless a search waits for it. A passage-terms
backfill or an in-place repair ends after the batch or pass it is writing. A full lexical rebuild
can give up between pages, or before or after copying and checking its temporary catalogue.
The next worker retries it. An in-place reconcile can give up during its read-only walk.
The stop waits once the reconcile begins to write. The stop does not wait for a picture
or recording that is being read: its job goes back to the queue, and the next worker reads the
file again. If work still runs after the wait,
the stopper lets it resume and changes nothing. An unattended run then ends with exit
status 75, and its report says `deferred` with `unit_state` `unchanged` or `serving`. The run is not broken: the
next scheduled run retries, systemd records the transient unit as succeeded, and
`evermatter doctor` reports `pass`. The report's `deferred_since` keeps the start of a
run of deferrals. After 24 hours of deferrals, doctor reports `warn`: run the install at
a quiet time. The report's `detail` names the work that held the stop, and so does a failed
handoff, under `last_transition.handoff.background_work` in `--status`.

A report with `unit_state: stopped` means the service is down. Read the journal of the
service id named in the report, then follow `next_step`.

### Settings

The waits below are for rehearsal and tests. The defaults are safe for a host.

| Variable | Default | Meaning |
|---|---|---|
| `EVERMATTER_UNATTENDED_QUIET_READS` | 5 | Consecutive quiet status reads that the quiet check needs. |
| `EVERMATTER_UNATTENDED_QUIET_INTERVAL` | 2 | Seconds between those reads. |
| `EVERMATTER_UNATTENDED_QUIET_WINDOW` | 60 | Seconds the quiet check waits, in whole intervals. |
| `EVERMATTER_UNATTENDED_TERM_WAIT` | 30 | Seconds to wait for the main process after SIGTERM. |
| `EVERMATTER_UNATTENDED_SETTLE` | 120 | Seconds to settle when the release has no `matrix_warm` field. |
| `EVERMATTER_UNATTENDED_POLL` | 2 | Seconds between readiness reads while waiting. |

The warm and verify waits use the unit's `EVERMATTER_COLD_START_SECONDS`.

## Rehearse a release on a copy

Rehearse each release on a copy of the live vault and state before you install
it. The rehearsal runs the same handoff on a throwaway managed service, so it
shows what the live switch will do. The checks judge what callers see, not
whether a repair runs. Install the release only when all four pass:

- `handoff.ready_after_ms` is under 120000 (two minutes).
- `/health/ready` stays ready for 45 minutes after the switch.
- Full lexical repairs recover before the fixed window ends. A declined pass
  may recover through existing bounded retries and catch-up. The target must
  publish a replacement and restore authoritative current-catalogue admission;
  these can happen in separate repair steps. The final in-window health
  observation must report retrieval ready and admitted, and repair idle, with
  no observed target recovery left unresolved.
- During each full lexical repair in that window, one MCP read and one MCP write succeed,
  and neither returns `MUTATION_BUSY` or `VAULT_LOCK_TIMEOUT`.

A failed check holds the install. A repair that holds `/health/ready` at
`not_ready` fails, and so does a write refused to its caller. Run the same read
and write in the live install window; there, use a write that is safe to repeat
and that the vault accepts, such as recording an episode.
`ready_after_ms` counts from the old worker's stop, so it includes the state
migrator when `handoff.migration.state` is `ran`.

Start the fixed observation window after both the handoff completes and the
target reports ready.

Preserve every declined attempt, error, unmatched event and unknown attribution.
Failed or unproved recovery still holds installation. Repair idle alone proves
neither currentness nor an empty internal queue. Use authoritative admission
and the final in-window readiness proof to establish the recovered state.

Keep an earlier report and its verdict when an authorized criterion changes.
Write a separate assessment against the revised criterion. Reuse evidence only
while its relevant artifact, runtime, workload and conditions match; refresh
the affected proof when they change.

`scripts/managed_install_rehearsal.py` runs the steps below for an unattended install and judges the four
checks. Run `python scripts/managed_install_rehearsal.py --target-version VERSION --memory-max SIZE --out DIR`
from a checkout whose environment has the product installed. The script behaves as follows:

- It refuses to start unless every path and port is isolated from the live service, and unless the scratch
  filesystem has room for the vault copy, the state copy and the release environments.
- It builds the copy's launcher at the live launcher's version, at `--launcher-version`, or
  from the local wheel that `--launcher-wheel PATH` names. Use the wheel to rehearse a
  supervisor change before its release is on the package index: build the wheel from the
  checkout with `uv build --wheel`. The report records the wheel's file name and SHA-256.
  The wheel's version must not be older than the serving release. An unattended install
  otherwise refreshes the copy's launcher to the serving release before the handoff.
- It copies the vault and the state through SQLite's backup API.
- It runs `upgrade.sh --unit-file <unit> --unattended --package-version VERSION` against the copy.
- It writes `report.json` in `--out`, with every decline, error and unknown attribution it saw.
- A pass removes the copy. A hold keeps the copy and names its path in the report.

The script links its unit file into the user manager's runtime directory instead of using `systemd-run`.
A transient unit disappears when it stops, and the unattended launcher refresh stops and starts the unit.
It also gives the copy a backup config in its own scratch root, because the unattended install requires a
configured backup. The numbered steps below stay the manual route.

The copy needs disk for the vault and the state directory, plus the launcher,
the worker and one staged release environment. The throwaway service needs
memory for two workers during the standby warm. Set its `MemoryMax` from the
serving worker's resident size.

The first start on a copy always repairs the catalog once. The freshness
checkpoint covers each page's absolute path and change time, and a copy keeps
neither. Let the current release settle on the copy first. Only the switch that
follows tells you about the candidate.

The supervisor verifies its systemd identity, so the throwaway service runs as
a transient user unit. Keep its paths short: the control sockets under the
runtime directory have a 104-byte limit.

1. Create the scratch root: `install -d -m 700 /tmp/xr /tmp/xr/{managed,home,logs,lease,cwd,state}`.
2. Create the launcher with `uv venv /tmp/xr/launcher`, then install the live launcher's version with the profile extras.
3. Create the worker with `uv venv /tmp/xr/worker`, then install the serving version with the profile extras.
4. When no import or bulk apply is running, copy the vault to `/tmp/xr/vault`.
5. Compute the copy's state key with the key command below.
6. Create the state leaf: `install -d -m 700 /tmp/xr/state/KEY`.
7. Copy the live vault state directory into the state leaf with the state copy command below.
8. Set `vault_identity` in `/tmp/xr/state/KEY/.state-migration.json` to `KEY` with a JSON editor.
9. Write `/tmp/xr/rehearsal.env` with mode 600 from the template below.
10. Pick two free loopback ports as `PORT` and `LOCAL_PORT`.
11. Unless `/tmp/xr/home/local-token` exists from this `rehearsal.env`, issue a local session with the issue command below.
12. Start the transient unit with the `systemd-run` command below.
13. Wait until `curl http://127.0.0.1:PORT/health/ready` answers 200 and the latest repair event is `lexical_repair_finished`.
14. Run `/tmp/xr/launcher/bin/python -m evermatter.service_upgrade --runtime-dir /tmp/xr/managed --status` and confirm `phase: ready` with no pending transition.
15. In a second terminal, run `rm -f /tmp/xr/stop-probes`, then start the probe loop below.
16. Note the log-selection time, then switch with the `service_upgrade` command below.
17. Read `last_transition.handoff` in the printed result; expect the completed handoff record.
18. After handoff completes and target readiness returns 200, record the observation start; expect both conditions to hold.
19. Poll `/health/ready` and read subsequent repair events for 2700 seconds from that start; expect all four checks to pass.
20. Create `/tmp/xr/stop-probes` and let the current pair finish; expect the caller loop to stop after the window.
21. Count failed reads and writes with the check command below; expect 0 and 0.
22. Stop the unit: `systemctl --user stop exomem-rehearsal.service`.
23. To rehearse the next release from this one, keep `/tmp/xr`. Otherwise remove it: `rm -rf /tmp/xr`.

Read the live launcher's version for step 2 with `<launcher-python> -m evermatter --version`,
and the serving version for step 3 from `active.version` in the private status.
The copy's launcher runs the supervisor, so a launcher at the serving version
would hide a supervisor change that the live launcher does not have.

Use the pre-switch time only to select handoff logs. The fixed 45-minute
observation window starts after the completed handoff and target readiness.

```sh
/tmp/xr/worker/bin/python -c 'from pathlib import Path; from evermatter.state_paths import vault_state_key; print(vault_state_key(Path("/tmp/xr/vault")))'
```

The service writes its state while you copy it. The state copy command copies
each SQLite database through SQLite's backup API, so each copy is consistent. It
tells a database by its file header, skips SQLite's side files and rebuild
temporaries (both `*.rebuild-*` and `.graph-rebuild-*`), and skips files that
disappear during the copy. A rebuild temporary left by a crash can hold a hot
journal, and a read-only open of it fails:

```sh
/tmp/xr/launcher/bin/python -I - LIVE_STATE_DIR /tmp/xr/state/KEY <<'PY'
import contextlib, shutil, sqlite3, sys
from pathlib import Path
src, dst = Path(sys.argv[1]), Path(sys.argv[2])
for path in sorted(src.rglob("*")):
    target = dst / path.relative_to(src)
    try:
        if path.is_symlink():
            continue
        if path.is_dir():
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            continue
        if path.name.endswith(("-wal", "-shm", "-journal")) or "rebuild-" in path.name:
            continue
        with path.open("rb") as handle:
            database = handle.read(16) == b"SQLite format 3\0"
        if database:
            live = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=120)
            copy = sqlite3.connect(target)
            with contextlib.closing(live), contextlib.closing(copy):
                live.backup(copy)
            continue
        shutil.copy2(path, target)
    except (FileNotFoundError, sqlite3.OperationalError):
        if path.exists():
            raise  # a locked or unreadable database must stop the copy, not shorten it
        target.unlink(missing_ok=True)
PY
```

Write the environment file from this template, not from a copy of the live
file. It gives the copy its own paths and leaves out every variable that reaches
a live or external system. Replace only the marked live values, so the timings
match, and leave out a marked line that the live file does not set. Use the live
model cache path for `HF_HOME`, or for `HF_HUB_CACHE` when the live file sets
that; the hub stays offline:

```sh
EVERMATTER_VAULT_PATH=/tmp/xr/vault
EVERMATTER_STATE_ROOT=/tmp/xr/state
EVERMATTER_LOG_DIR=/tmp/xr/logs
EVERMATTER_WRITER_LEASE_STATE_DIR=/tmp/xr/lease
HOME=/tmp/xr/home
XDG_STATE_HOME=/tmp/xr/home/.local/state
XDG_CONFIG_HOME=/tmp/xr/home/.config
XDG_DATA_HOME=/tmp/xr/home/.local/share
EVERMATTER_REST_API_KEY=NEW_RANDOM_VALUE
EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
EVERMATTER_ASR_PREWARM=0
EVERMATTER_DISABLE_CLIP=1
HF_HUB_OFFLINE=1
HF_HOME=LIVE_VALUE
EVERMATTER_PRELOAD_MODELS=LIVE_VALUE
EVERMATTER_PRELOAD_RERANKER=LIVE_VALUE
EVERMATTER_STANDBY_WARM_SECONDS=LIVE_VALUE
EVERMATTER_COLD_START_SECONDS=LIVE_VALUE
EVERMATTER_LOCAL_PORT=LOCAL_PORT
EVERMATTER_GITHUB_USER_ID=LIVE_VALUE
EVERMATTER_GITHUB_USERNAME=LIVE_VALUE
EVERMATTER_JWT_SIGNING_KEY=NEW_RANDOM_VALUE
```

Generate each `NEW_RANDOM_VALUE` separately, for example with `openssl rand -hex 32`.
Keep `rehearsal.env` with a kept copy. A new signing key invalidates
`/tmp/xr/home/local-token`, so delete that file when you change the key.
When the live file sets no owner identity, use any numeric id and any login.

The last four lines let the copy's own local session call MCP tools on
`LOCAL_PORT`, so the read and write checks run as the owner. The signing key is
new, so no live token is valid on the copy.

The issue command runs in a subshell from the empty working directory, so a
`.env` file elsewhere cannot override the copy's signing key or storage:

```sh
( cd /tmp/xr/cwd && set -a && . /tmp/xr/rehearsal.env && /tmp/xr/worker/bin/evermatter auth issue-local --client rehearsal --output /tmp/xr/home/local-token )
```

The probe loop sends one MCP read and one MCP write, then waits 30 seconds.
It continues through staging and the full 45-minute observation window. Create
the stop marker only after that window ends; the loop finishes its current pair.
It writes one line per call, `TIME read|write RESPONSE`, and each write records
a disposable episode in the copy. The `save_episode` tool
ships in 0.149.0 and later, so rehearse from 0.149.0 or a newer release.
Run the loop:

```sh
TOKEN=$(cat /tmp/xr/home/local-token); : > /tmp/xr/calls.log
while [ ! -e /tmp/xr/stop-probes ]; do
  NOW=$(date -u +%H:%M:%S)
  for CALL in "read {\"name\":\"search_memory\",\"arguments\":{\"query\":\"rehearsal probe\"}}" "write {\"name\":\"save_episode\",\"arguments\":{\"subject\":\"Rehearsal probe\",\"summary\":\"Disposable rehearsal write at $NOW UTC.\",\"worked_on\":[\"rehearsal probe\"]}}"; do
    BODY=$(curl -s -m 120 -X POST "http://127.0.0.1:LOCAL_PORT/mcp" -H "authorization: Bearer $TOKEN" \
      -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
      -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":${CALL#* }}" | tr -d '\n')
    printf '%s\n' "$NOW ${CALL%% *} ${BODY:-no-response}" >> /tmp/xr/calls.log
  done
  sleep 30
done
```

The check parses each reply with `jq` and looks for success, not for each kind
of failure. A read passes when its `result` has `isError` false and no object
in it has `success` false. A write passes when its `structuredContent` names the
saved episode (an `episode` starting `ep-`) and holds no `error`. A refused call
still returns a normal `result`, so the absence of an error is not proof that a
call succeeded. A search refused while an index rebuilds is one example. A line
that is not JSON fails. The check command prints one count line for reads and
one for writes; expect `0 failed of N`, where N is the number of probe pairs.
No output means the check did not run, for example because `jq` is missing:

```sh
awk '$2 == "read"' /tmp/xr/calls.log | jq -Rnr '[inputs | sub("^[^{]*"; "") | try (fromjson | .result | .isError == false and ([.. | objects | select(.success == false)] | length == 0)) catch false] | "reads: \(map(select(not)) | length) failed of \(length)"'; awk '$2 == "write"' /tmp/xr/calls.log | jq -Rnr '[inputs | sub("^[^{]*"; "") | try (fromjson | .result.structuredContent | (.episode // "" | startswith("ep-")) and .error == null) catch false] | "writes: \(map(select(not)) | length) failed of \(length)"'
```

The worker also inherits the user manager's environment. Run `systemctl --user
show-environment` first, and add `-p UnsetEnvironment=NAME` to the unit for each
variable there that reaches a live or external system.

```sh
systemd-run --user --collect --unit=exomem-rehearsal.service -p Type=simple -p MemoryMax=MEMORY_LIMIT -p KillMode=control-group -p SendSIGKILL=yes -p TimeoutStopSec=30 -p EnvironmentFile=/tmp/xr/rehearsal.env -p WorkingDirectory=/tmp/xr/cwd /tmp/xr/launcher/bin/python -m evermatter.service_manager serve --runtime-dir /tmp/xr/managed --worker-python /tmp/xr/worker/bin/python --host 127.0.0.1 --port PORT --unit-name exomem-rehearsal.service
```

```sh
HOME=/tmp/xr/home UV_CACHE_DIR=LIVE_UV_CACHE EVERMATTER_DISABLE_UPGRADE_HOOK_REFRESH=1 /tmp/xr/launcher/bin/python -m evermatter.service_upgrade --runtime-dir /tmp/xr/managed --package-version VERSION --profile standard
```

`UV_CACHE_DIR` keeps staging on the existing package cache instead of the empty
home. For a candidate that is not published, pass `--wheel` and
`--source-revision` in place of `--package-version`, as for a live upgrade. The
candidate stages under `/tmp/xr/releases`, never under the live service root.

The log is JSON lines. Read these events and messages after the noted time:

- A `lexical_repair_started` event with `fields.kind` `full` starts a full
  repair. Preserve its finish result, including a declined attempt. A later
  full repair can publish and a `targeted` or `catch_up` step can restore
  authoritative admission. Check the recovery criterion above within the same
  fixed window. A `published` result alone does not prove admission.
- `standby built a detached lexical catalogue` and `adopted retrieval catalog
  healed=` show that promotion adopted the standby's catalog.
- `managed retrieval catalog delegated to background repair` or `maintained
  retrieval catalog warm-up failed` explain a slow or failed adoption.

The rehearsal runs without other writers. During a live full repair, a bulk
writer outside the service makes every publication of that repair abort. Pause
bulk writers for the live install window.

The rehearsal does not cover a collection store schema change or the move of
file collections into the store. Both need the writer lease coordinator, and
the copy runs without one so that it cannot reach the live coordinator.

## Release retention

After the target is confirmed active, the operator removes the release
directories that the service no longer needs. It keeps the serving release, the
release that the promotion replaced, and every release that `active.json` or
`transition.json` in the runtime directory records. The launcher venv lives
outside `releases/` and is never removed. The operator removes only directories
that the service user owns, that are not symlinks, and whose names are 32
lowercase hexadecimal characters. It keeps every other entry. An unreadable or
malformed manager record stops retention before it removes anything. A removal
failure or an interrupt never fails the operator's result. An interrupted
`scripts/upgrade.sh` stops itself, but the promoted release keeps serving: check
`--status`, then run `scripts/upgrade.sh` again to finish the CLI sync.

The manager's records are the only proof of use. A process outside those
records is not protected, and a later upgrade can remove the release it runs.
Never run a canary, a hand-pinned unit or a script from a release interpreter.
Give each such process its own independent interpreter.

`scripts/upgrade.sh` prints one summary line from the `release_retention`
report in the upgrade result:

```text
Release retention: removed 3 freed_bytes 2147483648 failures 0 skipped no
```

`removed` counts the deleted directories, and `freed_bytes` is the allocated
space they released. `at_least` before that number means that a failed or
interrupted removal freed space it could not count. `failures` counts the
directories it could not remove; the next upgrade tries them again. `skipped`
names why retention stopped early, for example `interrupted` or an unreadable
record.

`scripts/upgrade.sh` runs the `evermatter.service_upgrade` module installed in the
launcher venv. Retention therefore reaches a host only after an offline
launcher upgrade, described above. Until then, the summary line reads
`Release retention: this operator predates release retention`. To remove unused
releases before the launcher upgrade, run the operator from a newer interpreter.
It stages and promotes a worker release like `scripts/upgrade.sh`, but it skips
the CLI sync and the managed-install manifest helpers:

1. Install this release in an interpreter outside the service, such as a tested checkout's venv.
2. Read the runtime directory from the rendered unit's `--runtime-dir` argument.
3. Read the profile from `service_profile` in `~/.config/evermatter/managed-install.json`
   (`~/.config/exomem/managed-install.json` on an install that has not moved).
4. From the checkout root, run `EVERMATTER_UV="$PWD/.uvbin/uv" <operator-python> -m evermatter.service_upgrade --runtime-dir <runtime-dir> --profile <profile>`.
   Leave `EVERMATTER_UV` out when the checkout has no `.uvbin/uv` and the pinned version is on `PATH`.
5. Read the printed JSON result: it contains a `release_retention` report.

## The standby sequence

A worker release is no longer replaced cold. The supervisor first spawns the
candidate as a **standby** beside the worker that is still serving. The standby
binds its own private socket, **proves** the maintained lexical catalog current
read-only, warms the rebuildable in-memory caches, **adopts** the published graph
snapshot, builds the semantic corpus context, and loads models when preload is
allowed. It takes no writer
lease, publishes nothing, schedules no drain, media or watcher work, and owns no
descendants. In particular it never reconciles or requests repair of the lexical
catalog: that is a publication, and the worker still serving is this vault's
single repair owner. A catalog that is not current leaves `lexical` waiting until
that owner publishes one — which the warm budget covers and its expiry records.
The old worker serves throughout.

The exception is a catalog the candidate can never prove: one whose schema or
semantic identity is an earlier release's (a release that bumps the lexical
catalog schema, for instance). The serving worker keeps that catalog current for
its own code, so waiting would only burn the warm budget. The standby instead
builds its own release's catalog into a lexical rebuild temp beside the live one,
holding the temp's advisory lock for its whole life. The build takes no
publication barrier and changes no byte the serving worker owns; `lexical` is
ready once it exists, and a stopped standby cancels and removes it. At promotion,
once it owns the vault, the standby adopts that temp in place of the live catalog
and records `lexical_catalogue: adopted` (or `rebuild-after-promotion` when it
could not, leaving the ordinary repair to rebuild). The promoted worker's warm
then re-parses exactly the pages whose file signature changed since the build and
admits retrieval, without a whole-catalog rebuild. Adoption replaces a private
state file, so promotion also rebuilds the private-identity inventory once, in
the background, off the request thread. A catalog at the current schema that
merely lags is still the serving worker's to repair, as above.

Only when the standby reports cutover readiness does the supervisor pause
ingress, drain, stop the old worker and prove its descendants exited, run the
offline migrator if the target declares a state migration, promote the standby
over its private control surface, and resume. The unavailable window is the
drain plus the promotion, not a cold start.

The cutover budget ends at the stop's first signal, because until the old
worker is signalled the supervisor can still abandon the upgrade and give
admission back to a worker that is serving. Past that signal no worker serves,
and each later step has a budget of its own. The stop sends SIGTERM to the old
worker's process group and owned descendants, waits a grace, then sends SIGKILL
to each process still alive and waits a proof window for the exit. Ingress
stays paused through it. The held-upload cleanup and the offline migrator then
each get their own budget from the start of their step. Once the old worker has
stopped, the wait for the replacement to report ready — the promoted standby, or
a cold one-worker start — runs under the cold-start budget. Ending that wait
early buys nothing: it turns "unavailable for another minute" into "unavailable
until an operator resumes", and the resume waits on the same replacement. A
candidate that *exits* before readiness, or that answers with a different
release, still fails immediately; only a live candidate on the right release is
waited out.

`/health/ready` reports this as a `cutover` block beside the serving `status`:

```json
{
  "status": "ready",
  "cutover": {
    "components": {
      "lexical": "ready",
      "graph_snapshot": "waiting",
      "semantic_corpus": "waiting"
    },
    "cutover_ready": false,
    "applicable": true,
    "standby": true,
    "carried_from_standby": []
  }
}
```

`applicable` is true on a standby and on a worker promoted from one. A process that
is neither, such as a Cloud cell, a one-worker service or a cold-started worker,
never hands over to a replacement. It reports `"applicable": false`, an empty
`components` object and `cutover_ready` false. That says only that the process has
no cutover. Its own warm-up still shows in the readiness `reasons` and `retrieval`
fields.

Adoption is what makes the promoted worker's first governed write incremental:
it proves the inherited sidecar against disk and makes that checkpoint this
process's delta origin, instead of the whole-vault pass a replacement used to
pay for a lineage it could advance. The `cutover` block reports it as
`adoption: {"residue": N, "reason": "adopted"}`. A non-zero `residue` is an
adoption that succeeded *and* owes the drain that many pages — the deferred
writes the outgoing worker left behind. The standby only *records* that debt:
queueing the repair and withdrawing the availability marker are writes to state
the serving worker still owns, so they happen at promotion, and the handoff
record reports `residue_applied`. From then on, reads that require a current
projection refuse until that repair lands. A refused adoption names its
reason instead (for example `residue_exceeds_drain_limit`), leaves
`graph_snapshot` waiting, and the candidate is discarded on budget expiry.

`embeddings` joins `components` only when the process's mode and overrides allow
a model preload (`EVERMATTER_PRELOAD_MODELS=1`). A standby answers its own probe as
serving-ready while it warms; `cutover_ready` is what the supervisor polls, and
`components` is what an operator reads to see which component a candidate is
waiting on.

`semantic_corpus` is in the set because the gate that admits governed writes
waits on it. Building it is a read — it walks and parses Markdown and caches in
memory, takes no lock and publishes nothing — so a standby may do it beside the
worker that still owns the vault. On the 0.85.0 upgrade it was not in the set:
the cutover itself took 1.6 s and the promoted worker then refused every
governed write for about thirty seconds with
`MUTATION_WARMING warming_component=semantic_corpus` while it built a corpus its
own standby could have built. A cutover that hands back a worker which refuses
writes has moved the outage, not removed it.

### What a promoted worker does not repeat

A promoted worker runs its own warm-up, and subtracts from it whatever its
standby already finished in the same process and promotion either re-verified or
cannot invalidate. `carried_from_standby` on the `cutover` block and on the
promotion record names what was subtracted, and the worker's `warm complete` log
line repeats it. A `current` graph promotion carries both `graph_handoff` and
`startup_validation`. The worker arms its normal file watcher after taking ownership.
Promotion then replays the source proof and binds it to that observer.
The watcher seeds from disk and replays its buffered events without repeating the graph proof.
If that observer stops or changes before startup finishes, the worker proves the sources again.

If the proof finds a bounded set of changed pages, `residue_applied` records
the number queued for repair. Graph reads wait for the drain to publish those rows.
If observation or proof cannot complete, `startup_validation` is `pending`.
Startup proves the graph origin through the normal recovery path.
Any canonical writes that reach graph dispatch in the meantime queue their graph work.
When the canonical floor and checkpoint agree, a full graph rebuild can replace a damaged metadata table.
If startup encounters fatal SQLite corruption while reading the graph, graph reads stay fenced and rebuild debt remains.
The startup log reports `graph_sidecar_requires_replacement`.
Touching or rewriting the same file, or changing its companions, does not release this fence.
Offline replacement requires closed readers and writers, a distinct main file, and compatible WAL or journal state.
Restore or replace the damaged graph family offline before downgrading from a worker that recorded this fault.
Older releases ignore the recorded data-family attestation.
A quarantine can settle an exact checkpoint after the drain proves the held page's
admission and topology. The graph retains that page's last-readable rows. The
write reports pending graph repair, and the doctor reports the quarantine.
What remains after a
carried promotion is the retrieval catalog check and any model the standby's
preload policy did not load. When promotion adopted a catalog the standby built
detached, `carried_from_standby` names `catalogue_handoff` and not `lexical`: the
promoted warm re-parses the pages that changed since that build in place of the
whole-catalog repair, then warms the lexical caches the standby deliberately
did not build over the old catalog.

A worker that starts cold — no standby, no promotion — carries nothing and runs
every warm-up step, unchanged. If a cutover is fast but the writes after it are
slow or refused, `carried_from_standby` is the first field to read: an empty
list after a promotion means the worker is paying the whole warm again.

### Budgets

| Budget | Default | Override |
| --- | --- | --- |
| Standby warm | 300 s | `EVERMATTER_STANDBY_WARM_SECONDS` in the unit's environment file |
| Cutover (pause to the stop's first signal) | 40 s | supervisor `transition_timeout` |
| Drain of active finite requests | 30 s per attempt, up to 3 attempts | within the cutover budget |
| Drain retries (patience window) | the standby warm budget | `EVERMATTER_STANDBY_WARM_SECONDS` |
| Wait for background work, before the stop | 60 s | none |
| Stop grace (SIGTERM to SIGKILL) | what remains of the cutover, never under 10 s | `EVERMATTER_UPGRADE_STOP_GRACE_SECONDS` sets the floor, 5 to 120 |
| Stop proof window (after SIGKILL) | 60 s | `EVERMATTER_UPGRADE_STOP_PROOF_SECONDS`, 10 to 600 |
| Held-upload cleanup, and the offline migrator | 15 s each, from the start of its step | none |
| Replacement readiness after the stop | 300 s, never under 120 s | `EVERMATTER_COLD_START_SECONDS` |
| Detached stream reattachment | 40 s | ingress `reattach_budget` |

A stop setting outside its range logs one warning that names the setting and
its range, and the supervisor uses the default. After a drain of its whole
30-second attempt, the 10-second grace floor ends 40 seconds after the pause,
inside the 45-second queue timeout. A call that queued at the pause can then
still reach the promoted standby. Only the upgrade's stop sends SIGKILL. The
in-place restart, the migrator's stops, the standby discard, the stop before a
store-default migration and the supervisor's own shutdown send SIGTERM only.
When the proof window ends without proof of exit, the transition fails with
the exit unproven, and the operator runs `--resume`. A killed file-mode worker
leaves a full lexical repair for the next worker, as after a crash.

The standby warm budget (300 s unless the unit sets it) is the ceiling on how
large a vault this handoff covers: the detached build measured 54-60 s at
4.6k pages, so a vault several times larger needs a longer
`EVERMATTER_STANDBY_WARM_SECONDS` before a schema-bumping upgrade.

The cold-start budget sizes every wait that begins after the previous worker
has stopped: the supervisor's own start, the promotion of a standby, and the
cold one-worker start — in a fresh upgrade and in `--resume` alike. It is one
window, so an operator who lengthens it for a large vault lengthens all of
them. A promoted worker that is still building a component it could not warm as
a standby — a retrieval catalog delegated to background repair, for instance —
answers `/health/ready` with `not_ready` for as long as that repair takes, and
that is what this budget has to cover.

Admission is unchanged through the longer wait: ingress stays paused, and a
request that outlasts its own 45-second queue budget is answered explicitly as
undispatched rather than held. It is never left queued without a bound.

A drain attempt that a long request holds does not discard the standby. The
supervisor gives admission back to the serving worker, which answers the calls
that queued behind the pause, and keeps the standby warm. Before each attempt it
waits until no finite request has run longer than 5 seconds, then pauses and
drains again. It makes at most 3 attempts inside a patience window equal to the
warm budget. When the attempts or the window run out, it discards the standby
and the existing worker keeps serving. The handoff record shows the attempts
and up to 5 requests that held the last failed attempt, each named by method,
path and, for an MCP call, its tool, never by its arguments:

```json
{"handoff": {"standby": "discarded", "reason": "the drain was held",
             "drain": {"attempts": 3,
                       "holders": [{"call": "POST /mcp search", "age_s": 52.4}]}}}
```

`scripts/upgrade.sh` then reports that the service is still serving and names
the first holder; run the upgrade again once that call has finished.

A candidate that does not reach cutover readiness inside the warm budget is
discarded, and the existing worker keeps serving. The handoff record shows
`"standby": "discarded"` and names the component the candidate was waiting on.
The upgrade then ends without a stop: it reports that the current worker is
still serving, and nothing falls back to a cold start. Only a release that
predates standby mode, reported as `"standby": "unsupported"`, takes the
one-worker sequence: stop, migrate, then start the replacement cold.

### Polling a transition

`upgrade` is acknowledged, not awaited: the supervisor answers immediately with
`{"ok": true, "accepted": true, "transition": "<id>"}` and runs the sequence in
the background, because a standby warm is minutes long and holding the control
connection open for it would turn any client read timeout into a false failure
while promotion proceeded regardless. Poll `--status` for the outcome: it
carries `transition` (in flight) and `last_transition` (the finished record,
including the handoff). `scripts/upgrade.sh` does this for you, with a deadline
covering the warm, the drain retries' patience window, the cutover, the stop's
grace and proof window, the migrator and the cold-start budgets — a client that
gives up sooner would report a failure for a handoff that was still going to
succeed. The client reads those budgets from `budgets` in `--status`, so the
unit's settings reach it. A status from an older supervisor has no `budgets`,
and the client then computes them from its own defaults and environment.

### The migration record

The offline state migrator runs only when the staged target declares a state
migration: the supervisor compares the descriptor set the candidate package
requires with the set the vault's state manifest was published with. When they
match and the manifest is complete, the step is recorded as skipped:

```json
{"handoff": {"standby": "ready",
             "migration": {"state": "skipped", "reason": "declared_none"},
             "promotion": {"snapshot": "current",
                           "startup_validation": "carried",
                           "revalidated": true, "reproved": true}}}
```

`handoff.unavailable_ms` is the window nobody was served in — pause to resume —
and is the number to compare across releases. `handoff.ready_after_ms` is the
part of it spent waiting for the replacement. It is measured from the old
worker's stop, so it includes the offline migrator's own run when a migration
ran; `migration.state` says whether it did. When it is close to
`unavailable_ms`, the cutover itself was cheap and the replacement's own warm
is what the outage was.

Both fields appear on a failed handoff too, and there `handoff.replacement_waiting`
carries what the replacement last reported waiting on — a readiness reason such
as `retrieval_unavailable`, with the lexical repair phase when there is one, or
the cutover component it was still warming. Together they separate a
replacement that burned the whole window on a background repair from one that
died two seconds after the stop, which need different responses. Both are
recorded from the readiness contract's own fixed vocabulary and are
observations only: no budget, wait or outcome depends on them. A failure before
the old worker stopped carries neither, because there was no replacement to
measure.

If the handoff fails while stopping the worker or later, the handoff and
pending transition record the failed step and exception class.

`replacement_waiting` is a separate field from `handoff.waiting`, which keeps
its own meaning: the component a *standby* was warming when it was discarded.
An upgrade can record both — a candidate discarded on its warm budget, then a
one-worker replacement that never reported ready — and that combination is
precisely the one worth reading closely, so neither value overwrites the other.

`migration.state` is `ran` with the reason (`descriptors_changed`, or the
manifest state that was not complete) when it runs. `promotion.snapshot` is
`current` when the checkpoint this process adopted is the one on disk,
`advanced` when it moved and promotion could not re-prove it, and
`rebuild-after-promotion` when promotion cannot seal the inherited proof.
Promotion still proceeds and startup takes over graph recovery.
It is `unproven` when the standby could not prove the snapshot, for example
because the graph sidecar uses an older schema.
`promotion.proof_declined` records the standby's reason.

`promotion.revalidated` says promotion checked the graph checkpoint.
`promotion.reproved` says it ran the source proof after arming observation.
A migration runs the whole proof because it may have rewritten state.
Otherwise the proof starts with the standby's guarded reads, even when the
checkpoint pair matches. Each round rechecks membership and every page guard.
It re-reads pages whose guards moved or cannot bind the bytes.
On Windows, a guard checks the page's bytes again.

The supervisor sends the budget of its promotion request as `request_seconds`
in the request body, at most 30 s. The re-proof may spend 40% of that budget,
so at most 12 s, and it stops at the first page it reaches after that. A decline
records its reason in `promotion.reproof_declined`, such as `proof_deadline_passed`.
The promoted worker then proves its own graph origin during startup. On a
synthetic 13,000-page vault, on a host at load 8, the re-proof of one moved
page took 2.2 to 2.6 s.

Requests wait at the supervisor during the re-proof, and none is refused. The
re-proof adds its own time to `ready_after_ms` and `unavailable_ms`, and up to
12 s when it declines. Without it, the promoted worker refused every write as
warming while it ran the handoff in full, about 100 s on a large vault.

The supervisor runs from the launcher venv, so a supervisor that predates
`request_seconds` stays in place after a seamless upgrade. It caps the request
at 10 s and sends no budget, and the re-proof then has 4 s. The 12 s bound takes
effect after the offline maintenance that changes the stable supervisor.

### A collection store schema change

A release that changes only the collection store's schema records `migration`
as `skipped` with the reason `declared_none`, because the store schema is not a
state migration. The new worker migrates the store itself once it acquires the
writer lease. Until then, the old worker keeps the lease and serves.

A release from before the schema change cannot open the migrated store. When
the vault's marker routes collections to the store, or the store records a
pending intent, the supervisor compares the
newest store schema that an upgrade target reads with the schema of the live
store. It refuses a target that cannot read the live store before the serving
worker stops, so that worker keeps serving. Releases 0.114.0 through 0.118.x read
only up to schema 10, so the supervisor refuses them on a store at schema 11.
0.119.0 and later read schema 11 and stay valid targets.

The supervisor runs this check, so the supervisor's release decides it. A
supervisor started on 0.120.0 or earlier does not have the check. After a
seamless upgrade replaces its worker, it still accepts 0.114.0 through 0.118.x
until the service unit restarts. After an export to files, no collection routes
to the store, so the check refuses nothing and an earlier release is the way
back.

Started by hand on a migrated store, a release from 0.114.0 through 0.118.x
cannot open it. On a vault with a collection store fence, every write on that
host then refuses with `WRITER_LEASE_REQUIRED`. Roll forward to recover.

0.119.0 changed the store schema, and 0.120.0 is the first release that migrates
a store from an earlier release. Back up the store with the earlier release
before the upgrade, as "A release that changes the collection store's schema" in
`docs/deployment.md` describes.

### A supervisor older than the vault's state

Shared original storage and held-upload cancellation also require lifecycle
support from the launcher and the upgrade operator. A new worker alone cannot
activate either format. The worker accepts support only through its launch
arguments; an inherited environment setting cannot supply it. Update an older
launcher through the offline maintenance procedure, or with
`bash scripts/upgrade.sh --unattended` ("Refresh the launcher unattended"), before you convert
originals or cancel held uploads. Until then, a conversion refuses with
`ORIGINAL_POOL_LIFECYCLE_REQUIRED` and moves nothing.

A new archive records that it starts in shared original storage. The first
worker start with launcher support turns that storage on before the worker
serves a request. A standby has no launcher support, so a promoted worker
turns it on at promotion. Behind an older launcher, the worker keeps the new
archive in ordinary storage and keeps the record. Its startup log and the
`original_storage` block of `/health/ready` name the fix: update the launcher,
then restart the service. Originals filed before then keep their ordinary
files.

An archive can keep its originals in shared storage while its state does not
record that format, for example after a plain folder copy or a Cloud import.
A worker with launcher support records the format at its start. Behind an
older launcher, the worker refuses to start with
`SHARED_ORIGINALS_LAUNCHER_UPDATE_REQUIRED`, because an older release would
read the archive's originals as missing. Update the launcher, then restart the
service.

#### Rollback floor for shared original storage

An archive or Cloud cell created on this release or a later one records
shared original storage once that storage turns on. A release without shared
storage then refuses it at startup. To recover, roll forward to this release
or a later one. To move the archive to an earlier release instead, make a
compatibility export, as "Downgrade to a release without shared storage" in
`docs/deployment.md` describes.

An upgrade never changes the format of an existing archive or cell. Only the
owner's conversion moves an existing archive into shared storage. Until that
conversion, shared storage never stops an archive created before this release
from returning to an earlier release.

An upgrade that removes cancellation support first stops the serving worker
and its descendants. The current interpreter then finishes cancellation
markers within the maintenance budget. The supervisor inspects the target
again before admission. Interrupted cleanup retains the format requirement
and the compatible interpreter for recovery.

Cancellation cleanup retires only its temporary-upload requirement. It cannot
remove any other recorded format requirement.

A standalone server, including a Cloud cell, is its own launcher, so it can
convert originals and cancel held uploads without this update. An older
release refuses an archive in shared original storage, and no offline cleanup
removes that format. An older release also refuses a vault that recorded the
cancellation format. Before you start an older release on that
vault, stop the server, then run
`evermatter maintain --vault VAULT --migrate-state --offline --cleanup-held-upload-cancellations`.

A worker records each optional state format that it uses in the vault's state
manifest, for example the schema of a migrated collection store. The supervisor
runs from the launcher venv, which a seamless upgrade does not replace. A
supervisor whose release predates such a format cannot read the state manifest
with its own catalogs.

Serving is not orchestrating, and the two read the manifest differently. To
start a worker, the supervisor asks the target interpreter for its own state
verdict: the release that recorded the format can always read it, so a restart
of the service starts the worker that wrote the state even when the launcher's
release predates that format. A target that reports it cannot use the state is
refused before it starts. A target too old to report a verdict falls back to
the supervisor's own read; where that read also fails, the supervisor declares
the migration and the worker's own state gate decides under the target's
interpreter.

Orchestrating an upgrade is stricter: the supervisor refuses before it stages
a release. A supervisor that has this check reports the case under
`upgrade_blocker` in `--status`. The staging operator then refuses before it
stages a release, and the supervisor refuses an upgrade request with the same
message. The message names the supervisor's release and the formats that it
does not recognize. The current worker keeps serving.

A supervisor without the check refuses the same upgrade with "target
interpreter verification failed; current admission unchanged".

To recover in both cases:

1. Install the serving release into the launcher venv. Run `bash scripts/upgrade.sh --unattended`, which does it and then
   runs the upgrade. Or run `bash scripts/upgrade.sh --refresh-launcher`, which does it and stages nothing, or follow the
   offline maintenance described above by hand.
2. If you refreshed with `--refresh-launcher` or by hand, run `bash scripts/upgrade.sh` again with the release you want.

The upgrade then runs, and `--status` shows `upgrade_blocker` as `null`.

### Moving file collections into the store at a handoff

From the release that enables `collections-migrate-v1`, a seamless upgrade can
move the vault's file Records and Planning collections into the collection
store. A target that keeps that release fence off declares no such migration,
and its upgrade runs as the sections above describe.

The supervisor decides whether to ask for this step, so the launcher's release
decides it. A seamless upgrade replaces only the worker. Upgrade the launcher
offline to a release with this step before you rely on it.

The step has four parts:

- The standby pre-imports every file collection into private staging under the
  vault's state directory, as the last part of its warm. It takes no lease and
  changes no vault file. It does this only when the supervisor tells it that
  this handoff can run the step: the target declares the migration and the
  operator credential file is usable. Otherwise it removes the staging that an
  earlier warm left. Its cutover component, `collections_migration`, is ready
  once the pre-import ran, however it ended. A pre-import that fails or finds
  nothing to move leaves no staging.
- After the old worker stops, the supervisor runs the migrator only if the
  target declares the migration, the operator credential file is usable, and
  the vault holds the staging or a published store that the migration has not
  finished.
- The migrator compares every collection with what the standby imported. When
  nothing changed, it keeps the staging. When a collection changed, it imports
  all of them again inside its budget.
- The migrator then publishes the store, cuts the coordinator's store fence,
  records the compatibility descriptor, publishes the replica and installs the
  marker.

The supervisor waits 15 s for the migrator. The migrator abandons a migration
that it has not sealed 9 s after the supervisor started it. The other 6 s are
for the steps after the seal, which always finish once they start. They took
about 3 s on a test vault with about 3,900 items, and they grow with the store.

#### The operator credential file

The migrator needs the coordinator's operator credential to cut the store
fence. The supervisor reads it from one file, and only for the migrator and for
the check that asks the new release whether the vault can move. It gives the
credential to the environment of these two processes alone, never to the
serving worker, the standby or the backup tool, and never on a command line.

1. Find the directory that holds the unit's `service.env`, usually
   `~/.config/evermatter` (`~/.config/exomem` on an install that has not moved).
2. Create the file `operator.env` in that directory.
3. Write one line in it: `EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN=<operator token>`.
4. Run `chmod 600 operator.env`.
5. Make sure that the service user owns the file and that the file is not a symlink.

Do not add `operator.env` to the unit as an `EnvironmentFile=`, and do not put
the operator credential in `service.env`. Either way, every worker would get it.

The supervisor reads the file at each handoff, so a new or changed file needs no
restart. A missing file, an unreadable file, a file that is not a regular file,
or a file that another user can read or write means no migration. The release
still completes, in file mode.

#### What the handoff record shows

`handoff.migration.collections` reports the step. It is absent when the target
declares no collections migration.

- `{"state": "skipped", "reason": "nothing staged"}`: the standby prepared
  nothing, for example because every collection is already in the store.
- `{"state": "skipped", "reason": "operator credential file missing"}`: the
  file is absent. The other reasons are `unreadable`, `is not a regular file`,
  `is not private to its owner` and `holds no operator credential`.
- `{"state": "skipped", "reason": "target migration probe failed"}`: the
  target release could not report whether it has the migration. Check that
  release before you upgrade to it again.
- `{"state": "ran", "outcome": "migrated"}`: the vault now routes every
  migrated collection to the store.
- `{"state": "ran", "outcome": "abandoned"}`: the migrator published nothing.
- `{"state": "ran", "outcome": "blocked"}`: a collection failed its proof, and
  the migrator published nothing.
- `{"state": "ran", "outcome": "pending"}`: the migrator published the store
  but did not finish, and the supervisor's rerun did not finish it either. The
  service runs, and no write is lost. See below.
- `{"state": "ran", "outcome": "unsafe"}`: the migrator stopped while the live
  store was set aside, or left a store or marker that cannot be read. The
  upgrade fails. See below.
- `{"state": "ran", "outcome": "timed_out"}`: the supervisor stopped the
  migrator at the end of its 15 s in a handoff that also migrated state, which
  the stop may have cut. The upgrade fails. See below.

An outcome can carry a `code`, which names the refusal or error that the
migrator ran into. `"code": "timed_out"` means that the supervisor stopped the
migrator at the end of its 15 s, and the outcome is what the stopped migrator
left: `abandoned`, `pending`, `migrated` or `unsafe`. After a rerun, `first_attempt` holds the outcome and code of
the attempt before it. The migrator's full report goes to the service journal. For
an abandoned migration, `abandoned_because` is `deadline`, `live_store_changed`
or `refused`. For a blocked one, the report names the collection and the failed
check.

#### An abandoned migration

An abandoned migration publishes nothing. The new release serves the vault in
file mode, and the next handoff tries the migration again. A vault whose store
changes during every handoff, or whose collections take longer than the
budget, migrates offline instead:

1. Stop the Evermatter service.
2. Run `(set -a; . ~/.config/evermatter/operator.env; evermatter collections migrate --vault <vault> --apply)`.
3. Start the Evermatter service.

Step 2 reads the operator credential from the protected file in a subshell, so
the credential never enters your shell history or your login shell. Use the
directory that holds your `operator.env` if it is not the install default
(`~/.config/evermatter`, or `~/.config/exomem` on an install that has not moved).
The apply reports `marker_admitted` when the migration is finished. For a blocked collection,
fix its files as the report says, then repeat the steps.

#### A pending migration

When the migrator publishes the store and then fails before it installs the
marker, the supervisor runs it once more before it starts the new release. The
migrator that failed keeps its lease for the lease time-to-live,
`EVERMATTER_WRITER_LEASE_TTL`, 30 s by default, so the supervisor waits that long
first. The rerun adds the time-to-live and up to 15 s to the handoff. When it
finishes the migration, the outcome is `migrated` and the new release serves
the store. The supervisor tries only once, because each attempt costs a
time-to-live of downtime, and a fault that persists does not clear on a second
try.

A `pending` outcome means that the rerun did not finish the migration either.
The supervisor starts the new release anyway, and the service answers reads.
On a first migration, what happens to writes depends on how far the migrator
got:

- When the migrator had cut the coordinator's store fence, the fence refuses
  every write until the migration finishes.
- When it failed before the cut, the fence is not enrolled. The vault stays in
  file mode, and writes go to the files, which are still canonical.

In both cases no write is lost. On a vault whose store was already live, the
next migration restores or supersedes the published store as the offline apply
does.

The next handoff finishes the migration. To finish it sooner, fix the cause
that `code` names, then do the offline steps under "An abandoned migration"
above. Either way, the migrator first compares every collection with the files
that it imported. When a file changed meanwhile, for example through a sync
client, it imports the collections again before it installs the marker. A
migration that runs within the time-to-live after a failed one is refused with
`COLLECTION_STORE_SERVICE_ACTIVE` and stays `pending`.

#### A migrator that timed out or left the store unsafe

For the outcomes `timed_out` and `unsafe`, the supervisor reports
`recovery-required`. A stopped migrator that left a published store gets the
same rerun and the same `pending` as one that failed.

1. For `timed_out`, wait for the lease time-to-live, 30 s by default.
2. For `unsafe` with no `collections.sqlite` in the vault's state directory,
   rename the most recently modified `collections.sqlite.superseded-<suffix>`
   there back to `collections.sqlite`.
3. Run the private `--resume` command above.

The resume runs the migrator again. The result is `migrated`, or `pending` as
described above.

### Moving the vault into the store at a handoff

A target release can declare that store mode is the default. After the new worker
is ready, the supervisor asks the target whether this vault can move. The target
runs the checks of the move itself and changes nothing. Only when every check
passes does the supervisor stop the worker once more, take a backup and move the vault.

Nobody is served during these checks. The ingress holds each request, and refuses a
request that it held for 45 seconds. After 60 seconds the supervisor stops the check
and waits for the backup tool it started to exit. Running out of time moves nothing
and is recorded as `unknown`.

A refusal costs no second stop. The release serves the vault from its files, and
`handoff.vault_store` holds `"state": "refused"` with the reason. The next managed
upgrade tries again. The move needs:

- A platform that `evermatter store-mode migrate` admits, and a loopback writer-lease
  coordinator that answers.
- The operator credential in `operator.env`, as "The operator credential file" describes.
  The coordinator checks it before the second stop.
- A configured backup target that answers (`docs/personal-vault-backup.md`). A vault
  with no configured backup stays in files.
- A last backup that is complete and no older than two of the backup's own intervals,
  48 hours by default. The backup in the stop then copies only what changed since. Run
  `evermatter backup run` when the reason says `backup_not_recent`.
- A vault that passes `evermatter store-mode migrate --dry-run`.
- An expected time of at most 3600 s, which is a vault of up to 59,500 pages. To move a larger
  vault, run `evermatter backup run`, then follow "Store mode for vault pages" in
  `docs/deployment.md`.
- No source erasure. Store mode cannot erase a captured Source yet, so
  `VAULT_STORE_SOURCE_ERASURE_IN_USE` refuses while `EVERMATTER_SOURCE_ERASURE_POLICY`
  enables a system or cannot be read, or while an admitted erasure is unfinished.
- No earlier `evermatter store-mode rollback`. A vault that went back to files refuses with
  `VAULT_STORE_ROLLED_BACK` until its owner stops the service, runs `evermatter backup run` and then runs
  `evermatter store-mode migrate --apply --why 'the owner moves this vault'`.
  The record is in the vault's state directory, so a vault that starts with a new state
  directory has none.

To keep a vault in files for one upgrade, run
`bash scripts/upgrade.sh --decline-store-migration`. The record then says
`"state": "declined"`. The next upgrade moves the vault, also an unattended one, unless you
pass the option again. To keep the vault in files for good, add
`EVERMATTER_KEEP_VAULT_IN_FILES=1` to `service.env`. The reason is then
`VAULT_STORE_KEPT_IN_FILES`. Every value keeps the vault in files except an empty one,
`0`, `false`, `no` and `off`. `evermatter init` reads the setting from its own
environment, and then leaves a new vault in files. Your own `store-mode migrate --apply`
does not read it.

The stop takes only the backup and the move. Retention, the repository check and
the sampled restore wait for the backup's own schedule. The expected time is 30 s plus
0.06 s a page, which is a planning rate. The supervisor ends the backup and the move
after 3600 s together. When another process has locked the backup repository, the move
tries three times, 30 s apart, then refuses.

`scripts/upgrade.sh` prints a line that starts with `Vault:`. It says whether the vault
moved, stayed in files and why, was declined, or is unknown, and what is in the store.
The report of an unattended run holds the same text in `vault_store`.
The service journal omits page titles and paths from refusals. Run the owner's dry run in a
private terminal, with the service's environment, to see which files stopped the preflight.

After a failure or a timeout, the supervisor reads the vault's records again.
`handoff.vault_store.in_store` then says whether the pages are in the store and how
many collections are. The state is `migrated` when the pages are in the store,
whatever the migrator reported, and `unknown` when the records could not be read.

After three moves that did not finish, later upgrades leave the pages in files. A timeout
counts, and so does a killed migrator or supervisor. A refusal or error that the migrator
reports, a failed verification included, does not count. The count survives a supervisor restart and a resumed upgrade. To try again, stop the service, run
`evermatter backup run`, then run `evermatter store-mode migrate --apply --why 'the owner moves this vault'`.

When the move fails after its store is in place, its process waits for at most one
lease time-to-live and tries the collections step once more. When that fails too,
or the time limit stops that step, `in_store.collections_unfinished` is true.
Upgrade again, or do the steps under "A pending migration" above.

The swap of an existing collection store keeps the old store under a second name first,
so a stop leaves the old store or the new one live. On a filesystem without hard links,
and after an older release, a stop can leave no `collections.sqlite` beside a
superseded one. `in_store.collections_set_aside` is then true. Stop the service, do step 2 of
"A migrator that timed out or left the store unsafe" above, start the service, and upgrade again.

A supervisor from before these checks shows less: it records a refusal without its
reason, and it looks for the operator credential only after the second stop.
`bash scripts/upgrade.sh --refresh-launcher` replaces it.

To undo the move of the pages, use `evermatter store-mode rollback`. Collections stay in the
store; `evermatter collections export` returns them to files. To return to the backup
instead, follow "Restore the backup from before the move" in `docs/deployment.md`.

#### When no worker starts after the move

The move can finish and the worker can then fail to become ready, or the supervisor
can die during the move. The supervisor then reports `recovery-required`, and nothing
serves the vault until you act.

1. Fix the cause that the journal names, and run `bash scripts/upgrade.sh --resume`. It
   starts the worker on what the records show: the store when the move finished, the
   files when it did not. It does not try the move again; the next upgrade does, until three moves did not finish.
2. If the worker still does not start on the store, wait for the lease time-to-live,
   30 s by default. Then go back to files, from a directory outside the vault. Use the
   interpreter of the staged release, which `--status` shows as `pending.target.python`.
   The command needs the service's own settings: they name the state directory that holds
   the store, and the coordinator. `systemd-run` reads both files as the service does:

   ```bash
   systemd-run --user --pipe --wait --collect --same-dir \
     -p EnvironmentFile="$HOME/.config/evermatter/service.env" \
     -p EnvironmentFile="$HOME/.config/evermatter/operator.env" \
     <python> -m evermatter store-mode rollback \
     --vault <vault> --apply --export-to "$PWD/store-mode-export" --why 'The store did not start'
   ```

   On an install that has not moved, both files are in `~/.config/exomem`.
   `VAULT_STORE_NOT_ACTIVE` means that the state directory in those settings holds no store
   with the pages. When `service.env` is the file that the unit uses, go on with step 3.
3. Run `bash scripts/upgrade.sh --resume`. After a rollback, the release serves the vault
   from its files, and no upgrade moves it again until you do.

### The service environment file

A worker child is spawned with every `EnvironmentFile=` the unit declares,
re-read at spawn time and overlaid in order on the inherited environment. systemd reads that file once,
when the supervisor starts, so without this an edited service environment would
reach a worker only after a full supervisor restart — which is exactly what a
seamless upgrade avoids. The supervisor's own environment is never changed.
This is how `EVERMATTER_PRELOAD_MODELS=1` and `EVERMATTER_STANDBY_WARM_SECONDS` reach
the next worker: edit `service.env`, then run the ordinary
`scripts/upgrade.sh`. A file that cannot be read is reported in the handoff
record as `environment: ["unreadable: <name>"]`, not just logged.

### Streams through promotion

A long-lived client `GET` stream detached for cutover is reattached with
backoff inside the reattachment budget while the standby is being promoted,
instead of being closed on the first non-success. A replacement that refuses the
original credential (401 or 403) is a definitive answer and still closes the
stream.

## When the service starts

The supervisor opens the public listener, the local listener and the control
socket before it starts the first worker. Until that worker reports ready, the
phase is `starting`, and every call gets an immediate HTTP 503 with the body
`Request not dispatched`. No call executes and none waits in the queue, because
a cold warm, such as a full catalogue rebuild, can outlast any queue budget.
When the first worker reports ready, ingress serves calls and the phase becomes
`ready`. A first worker that fails to start still stops the supervisor with a
failed exit status.

## When the worker crashes

A worker that exits outside a transition no longer stops the supervisor. The
public listener, the local listener and the control socket stay open, and the
supervisor replaces the worker in place:

1. The supervisor sets the phase to `restarting` and pauses ingress. New calls
   queue under the admission budgets below.
2. The supervisor proves that the exited worker and every descendant it left
   have exited. A child that called `setsid()` is included.
3. The supervisor starts the active release under the cold-start window.
4. When the replacement reports ready, ingress resumes and the phase returns to
   `ready`.

A call that the dead worker was answering gets the retryable error described
in the managed-service spec. A call that arrives during the restart is held for
up to the 45-second queue budget. If the replacement reports ready inside that
budget, the replacement serves the call. Otherwise the call is answered as not
dispatched and can be retried. A production worker takes about 40 to 80 seconds
to warm, so a call that arrives early in the restart usually gets the
not-dispatched answer.

The supervisor makes one attempt for each exit, and restarts a serving worker
in place at most 3 times in any 10 minutes. The supervisor stops with a failed
exit status in these cases:

- A fourth exit falls inside the window.
- A descendant of the exited worker is still alive after 10 seconds.
- The replacement exits before it reports ready, or does not report ready
  inside the cold-start window.
- The restart fails with an unexpected error.
- The unit's environment now gives a different vault or state directory. The
  unit's next start records the new placement.

systemd then cleans the unit's cgroup and applies `Restart=`, as it did for
every crash before in-place restarts. `--status` reports the restarts inside
the window, the limit, the window and the last exit status under
`worker_restarts`. The journal records each restart with the worker's exit
status. A negative status is the signal that killed the worker.

The supervisor runs from the launcher venv, so a worker handoff does not
change this behaviour. It takes effect after the offline maintenance that
changes the stable supervisor, described above, which restarts the unit once.

## Admission budgets

Admission during handoff allows at most 64 queued requests, 64 MiB total and
32 MiB per request. A queued request has 45 seconds from reservation, including
body intake. The cutover has a 40-second deadline, with up to 30 seconds for
active finite requests to drain. If draining expires, the old worker keeps
serving and answers the queued requests, and the supervisor retries the drain
as described under Budgets. Requests refused before dispatch report that they were not executed;
requests already dispatched are never replayed.

A queued request's 45 seconds is deliberately shorter than the replacement
readiness budget, so no client waits on a handoff without an answer: a request
that outlasts it is told explicitly that it was not dispatched and can be
retried. Clients and intermediaries need timeouts longer than the queue budget
to wait through an ordinary handoff; none of them should wait out a slow
replacement's whole warm.

## Independent read-only recall monitoring

The installed `evermatter.recall_canary` module runs public MCP cases without a source checkout.
Its `--check availability` mode checks one response per case by default.
Each configured tool needs a successful positive case with its declared references and material.
An expected abstention checks only its declared negative case.
The report retains latency results, even when the availability check passes with insufficient latency samples.

An `expected` object uses either the existing indexed fields or `outcome` plus `response_schema`, never both.
The schema format uses JSON Schema Draft 2020-12 against the complete parsed response.
Use one `contains` witness to require source identity and nonblank material from the same result or parent.
Use `prefixItems` with `minItems` when the source contract requires rank.
Local schema references work; the observer never retrieves external schema resources.
An invalid schema prevents connection. A response mismatch fails the case with `unexpected-response`.
An evaluation error reports `invalid-expectation`, fails the check and leaves availability incomplete; it does not establish a service outage.

An independent author derives each key from source truth and checks wrong identity, missing identity, blank material and material under another parent.
Schema syntax validation cannot prove those obligations.
Keep frozen keys and earlier failures unchanged; replacement keys start a new declared series without exposing unused cases.

The default `--check acceptance` mode retains the complete warm programme contract.
It requires its sample count, warm proof, known contention and verified deployment identity.
The observer package identity describes the caller, while the deployment identity comes from the operator.
Neither identity proves the other.

The `evermatter.canary_systemd` adapter installs only `exomem-recall-canary.service` and `exomem-recall-canary.timer`.
When only `evermatter-recall-canary.service` and its timer are installed, every command uses them and keeps their names.
The oneshot has a finite timeout, and systemd prevents concurrent executions of that service.
It has no runtime dependency, restart policy or repair action.
The observer never shares the worker's interpreter.

After an upgrade installs a release and the service passes its health check, `scripts/upgrade.sh` moves an installed observer to that release.
A host with no installed observer skips this step.
The host has one observer, and it watches the default service.
An upgrade of another unit, named with `--unit-file`, leaves the observer alone.
The step runs the new release's `evermatter.canary_systemd upgrade` command, which does five things:

1. It builds a new virtual environment named for the release, beside the installed observer's environment.
2. It installs the released package into that environment without editing it, with the checkout's pinned uv or else the uv on `PATH`.
3. It runs that environment's own `refresh` command.
4. `refresh` reads the installed unit and writes it again with the new interpreter, and every other setting stays as it was.
5. After `refresh` moves the unit to the new observer, it removes older observer environments, as described below.

`refresh` checks the new interpreter before it changes the unit.
The interpreter must report a noneditable observer package, and systemd must load the credential for it when the timer is enabled.
If either check fails, the unit and the timer stay as they were.
Otherwise `refresh` writes the unit and reloads systemd, and it never disables, stops or enables the timer.
The command rebuilds only an observer whose interpreter is `bin/python` of a virtual environment.
Any other layout needs the explicit install below.

A failure in this step never fails or rolls back the upgrade.
The script prints one warning with the command to retry, and the installed observer keeps its previous interpreter.
The command's result names the refusal under `refusal`: the adapter's own fixed text, the failed program with its exit status, or the error's operating-system reason or class.
It never carries a path, an argument or program output.
Doctor's `recall.canary` check shows the same `refusal` when the observer reads as `unconfigured`.
The command removes the environment it built for the failed move, also a partial one from a failed install, unless the unit runs from it.
It keeps a directory with that release name that existed before the command ran.

While the observer runs another release than the service, `status` reports `not-measuring`, with `observer_release` and `serving_release`.
It reports `not-measuring` too when the last report came from an earlier observer than the installed one.
In that state doctor's `recall.canary` check warns "not measuring the serving release" and names the command that moves the observer.
A failed report from the observer of the serving release still fails the check.
The upgrade of another unit, named with `--unit-file`, runs its preflight doctor with `--canary-observes-another-service`.
With that option, a failed observer gives a warning, not a failure, because the observer watches the default service.
The upgrade of the default unit never passes the option, and doctor without it fails on a failed observer.
If a pinned target release has no such option, the preflight runs doctor without it.
`serving_release` comes from the managed-install manifest; without one, `status` compares no releases.

Retention keeps the environment the unit now uses and the one it used before.
It removes every other release-named environment in the same directory that it can prove is an observer environment.
Such an environment is an owned directory, never a symlink, with a `pyvenv.cfg` and an installed, noneditable package that reports the directory's own release.
It keeps any other release-named directory and names it, with its reason, under `retention` in the result.
It never touches a name that is not a release, such as the case files.
Before a removal it renames the environment to `.removing-<release>`; the next refresh removes such a leftover without a new proof.
It starts no further removal after a time limit and names the rest under `later`; the next refresh goes on with them.
It removes nothing when the unit already used the target environment, because no earlier one is named then.
A removal failure appears under `retention` too and never fails the refresh.
It skips retention when the unit's two environments do not share one directory that only its owner can write.

An explicit install still works for a first install, a changed configuration or another layout.

1. Choose an independent interpreter with a noneditable observer wheel, so its version stays pinned until the next refresh.
2. Prepare owner-only environment and case files, so credentials and source truth stay outside repositories.
3. Run the adapter's `install` command with its configuration options; the timer stays disabled.
4. Run the adapter's `enable` command; systemd loads the named credential before it enables the timer.
5. Read the adapter's `status` command or doctor's `recall.canary` check; the latest evidence appears with its state.

The install options are `--observer-python`, `--environment-file`, `--mcp-url`, `--cases`, `--token-env` and `--report-file`.
Paths must be absolute; the report directory must be owner-only.
The adapter uses systemd's native loader for the existing environment file and never copies the credential.
A missing credential leaves the timer unconfigured.
An unavailable target or authentication failure becomes a failed observation while the timer stays scheduled.

`status` reads the unit, execution properties and latest atomic report without probing the target.
It distinguishes absent, disabled, unconfigured, failed, stale and healthy availability evidence.
An old successful report cannot hide a later failed execution.
Changing the endpoint or case truth invalidates the old report.
The adapter's `uninstall` command removes only these units and retains the private configuration and report.

Failures reach the failed unit, local journal and doctor.
They do not send a push notification; delivery beyond those local surfaces remains open.
