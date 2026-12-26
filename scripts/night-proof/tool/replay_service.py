"""Prepare and replay the installed wheel in isolated user, mount, PID and network namespaces."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from uuid import uuid4

TOOL = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOL))

from diagnostics import say, snapshot, tail
from evidence import COMMANDS, DISTINCT, JUDGE, PRIMARY, REST, TARGET, digest, entries, label, read, recover, selected, totals, write

HERE = Path("/srv")
ROOT = HERE / "service"
BOUND = ("collections-derived.sqlite", ".embeddings.*.sqlite", ".lexical.sqlite", ".graph.sqlite")
SHADOW = ".read-door-shadow.sqlite"
OPERATOR = "replay-only-coordinator-operator"
STARTUP = 600
CLEAN = 30
RETRY_NAMESPACE = 75
STOPPED = False


class ReplayError(Exception):
    pass


def require_go():
    note = os.environ.get("NIGHT_GO")
    if not note or not Path(note).is_file() or not any(line.startswith("GO") for line in Path(note).read_text().splitlines()):
        raise ReplayError("WaitingForCoordinatorGO")


def mount(step, *args):
    done = subprocess.run(["mount", *map(str, args)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if done.returncode:
        raise ReplayError(f"MountFailed {step} exit {done.returncode}")


def bind(work, state, vault):
    from evermatter import state_paths

    copy = work / "copy"
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for folder in ("tmp", "home", "service"):
        (copy / folder).mkdir(mode=0o700, parents=True, exist_ok=True)
    mount("bind_work", "--bind", work, work)
    mount("read_only_root", "-o", "remount,bind,ro=recursive", "/")
    mount("write_private_work", "-o", "remount,bind,rw", work)
    mount("bind_service", "--bind", copy, HERE)
    private = state_paths.vault_state_dir(ROOT / "vault")
    for label, lower, dest in (("state", state, private), ("vault", vault, ROOT / "vault")):
        upper, scratch = copy / f"{label}.upper", copy / f"{label}.work"
        for folder in (upper, scratch, dest):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        mount(f"overlay_{label}", "-t", "overlay", "overlay", "-o",
              f"lowerdir={lower},upperdir={upper},workdir={scratch},userxattr", dest)
    for pattern in BOUND:
        for file in state.glob(pattern):
            mount("read_only_index", "--bind", "-o", "ro", file, private / file.name)
    return private


def source_stamp(state, vault):
    """The lower layers are the operator's settled scratch snapshots. Pin the lower paths and main store inode."""
    def stamp(path):
        st = path.stat()
        return [str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]

    wal = state / "collections.sqlite-wal"
    return [stamp(state), stamp(vault), stamp(state / "collections.sqlite"), stamp(wal) if wal.exists() else None]


def parser_rows(store, version):
    """Use the inherited parser-number approximation on both sides, in one plain-file transaction."""
    tables = ("pages", "semantic_units")
    store.execute("BEGIN IMMEDIATE")
    triggers = store.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name IN (?, ?)", tables).fetchall()
    for name, _ in triggers:
        quoted = name.replace('"', '""')
        store.execute(f'DROP TRIGGER "{quoted}"')
    units = store.execute("UPDATE semantic_units SET parser_version = ? WHERE parser_version < ?", (version, version)).rowcount
    pages = store.execute(
        "UPDATE pages SET structure_json = json_set(structure_json, '$.parser_version', ?)"
        " WHERE json_extract(structure_json, '$.parser_version') < ?", (version, version),
    ).rowcount
    for _, sql in triggers:
        store.execute(sql)
    return pages, units


def prepare_store(source, target):
    """Preserve a settled snapshot and rewrite parser stamps before SQLite sees OverlayFS."""
    from evermatter.semantic_index import PARSER_VERSION
    from evermatter.vault_store import rederive

    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = target.with_name("collections.preparing")
    for suffix in ("", "-journal", "-wal", "-shm"):
        stage.with_name(stage.name + suffix).unlink(missing_ok=True)
    wal = source.with_name(source.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        # Keep SQLite from touching even the shared-memory file of the source.
        local = target.with_name("collections.source")
        try:
            subprocess.run(["cp", "--reflink=auto", "--sparse=always", source, local], check=True)
            shutil.copyfile(wal, local.with_name(local.name + "-wal"))
            with contextlib.closing(sqlite3.connect(local)) as old:
                old.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            subprocess.run([sys.executable, "-IB", str(TOOL / "thin.py"), str(local), str(stage)], check=True)
        finally:
            for suffix in ("", "-wal", "-shm"):
                local.with_name(local.name + suffix).unlink(missing_ok=True)
    else:
        subprocess.run([sys.executable, "-IB", str(TOOL / "thin.py"), str(source), str(stage)], check=True)
    with contextlib.closing(sqlite3.connect(stage)) as rows:
        rows.execute("PRAGMA journal_mode=DELETE")
        pages, units = parser_rows(rows, PARSER_VERSION)
        ((revision,),) = rows.execute("SELECT revision FROM store_mode WHERE id = 1")
        rederive.record_derived_from_files(rows, revision)
        rows.commit()
    say(f"ParserPrepared {pages} pages, {units} units")
    stage.replace(target)


def identity(options):
    return digest([options.version, options.install_key, JUDGE, hashlib.sha256(options.requests.read_bytes()).hexdigest()])


def prepare(options, state, vault):
    from evermatter import state_paths

    work = options.work
    stamp = source_stamp(state, vault)
    release = identity(options)
    manifest = work / "prepared.json"
    old = read(manifest)
    if old and (work / "copy" / "state.upper" / "collections.sqlite").is_file():
        if old["release"] != release or old["source"] != stamp:
            raise ReplayError("PreparedCopyBelongsToAnotherReleaseOrSource")
        say(f"PREPARED {options.version}, reusable")
        return
    draft = work / "preparing.json"
    baseline = {"release": release, "source": stamp}
    before = read(draft)
    if before and before != baseline:
        raise ReplayError("IncompletePreparationBelongsToAnotherReleaseOrSource")
    if not before:
        prepare_store(state / "collections.sqlite", work / "copy" / "state.upper" / "collections.sqlite")
    private = bind(work, state, vault)
    if not before:
        for name in (SHADOW, f"{SHADOW}-wal", f"{SHADOW}-shm", "collections.sqlite-wal", "collections.sqlite-shm"):
            # White out stale logs from the lower snapshot before the new store starts using its own.
            (private / name).unlink(missing_ok=True)
        migration = private / ".state-migration.json"
        data = read(migration)
        if not isinstance(data, dict):
            raise ReplayError("SnapshotMigrationReceiptMissing")
        write(migration, {**data, "vault_identity": state_paths.vault_state_key(ROOT / "vault")})
        own_replica()
        write(draft, baseline)
    preadmit(work)
    if source_stamp(state, vault) != stamp:
        raise ReplayError("SourceMovedDuringPreparation")
    cohort = {"key": uuid4().hex, "release": release, "version": options.version}
    write(work / "cohort.json", cohort)
    write(manifest, {**cohort, "source": stamp})
    draft.unlink(missing_ok=True)
    say(f"PREPARED {options.version}, judge {JUDGE}")


def own_replica():
    """OverlayFS copies a file of the snapshot at its first open for writing, and its change time moves. The publisher
    opens the installed replica so between two looks, and then takes it for changed. Have it copied before."""
    from evermatter.collection_store.replica import replica_path

    replica = replica_path(ROOT / "vault")
    if replica.is_file():
        with replica.open("r+b"):
            say(f"ReplicaPrivate {replica.stat().st_size >> 20} MiB")


def preadmit(work):
    """Publish the new coordinator's first head before any service or replay is started."""
    from evermatter import writer_lease
    from evermatter.collection_store import admission, owner
    from evermatter.governance import principal
    import replay_copy

    assert replay_copy.INSTALLED
    if not 30 <= admission.PUBLICATION_SECONDS <= 180:
        raise ReplayError("ReplicaPublicationContractChanged")
    admission.PUBLICATION_SECONDS = 1800.0
    diagnostics = work / "diagnostics"
    diagnostics.mkdir(mode=0o700, exist_ok=True)
    with coordinator(ROOT) as url:
        env = environment(url, (), diagnostics, work, Path(os.environ["HOME"]))
        os.environ.update(env)
        fence(env)
        began = time.monotonic()
        say("ReplicaPublicationStarted")

        def admitted(session, manager, fence_client):
            """The release tries an unfinished publication again later, so an offline one gets three tries."""
            for left in (2, 1, 0):
                opened = admission.open_store(session, manager, fence_client=fence_client)
                if opened.get("code") != "COLLECTION_STORE_FLUSH_PENDING" or not left:
                    return opened
                why = str(opened.get("reason", ""))
                say(f"ReplicaPublicationAgain, {why if re.fullmatch('[a-z :]{1,120}', why) else 'reason withheld'}")
                time.sleep(2)

        def admit(session, manager, fence_client):
            manager.start_renewer()
            preview = owner.adopt_local_preview(session.root, recorded=manager.client.status().collection_store_head)
            opened = {}
            if preview["preview"]["state"] == "in_sync":
                opened = admitted(session, manager, fence_client)
                if opened.get("code") == "COLLECTION_STORE_DIVERGED":
                    # Publication can discover a missing predecessor after the preview checked foreign bytes.
                    preview = owner.adopt_local_preview(session.root, recorded=manager.client.status().collection_store_head)
            state = preview["preview"]["state"]
            if state in ("diverged", "foreign"):
                say(f"ReplicaAdoption {state}")
                adopted = admission.adopt_local(
                    session, manager, fence_client=fence_client,
                    why="Prepare an independent read-only replay of this local snapshot.",
                    preview_id=preview["preview_id"],
                )
                if adopted["status"] != "adopted":
                    reason = str(adopted.get("reason", ""))
                    fault = "PublicationDeadlineElapsed" if "deadline" in reason else label(adopted["status"])
                    raise ReplayError(f"ReplicaAdoption {fault}")
                opened = admitted(session, manager, fence_client)
            if opened.get("status") != "admitted":
                code = label(opened.get("code") or opened.get("status") or state)
                why = str(opened.get("reason", ""))
                suffix = " PublicationDeadlineElapsed" if "deadline" in why else ""
                raise ReplayError(f"StoreAdmission {code}{suffix}")
            return opened

        with principal.library_scope():
            admission._offline_owner(ROOT / "vault", "read-replay-prepare", admit, drain_views=False)
        client = writer_lease.LeaseCoordinatorClient(writer_lease.LeaseConfig.from_env(env))
        if client.status().collection_store_head is None:
            raise ReplayError("PreparedReplicaHeadUnrecorded")
        say(f"ReplicaPublished {round(time.monotonic() - began)} s")


@contextlib.contextmanager
def coordinator(root):
    import threading

    import uvicorn
    from evermatter.lease_coordinator import create_app

    database = root / "coordinator.sqlite"
    if database.exists():
        with contextlib.closing(sqlite3.connect(database)) as rows, rows:
            rows.execute("UPDATE leases SET holder = NULL, expires_at = NULL")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(
            create_app(database=database, bearer_token="replay-only-lease", operator_token=OPERATOR),
            log_level="error", ws="none", lifespan="off", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 15
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise ReplayError("CoordinatorDidNotStart")
            time.sleep(0.1)
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(2)


def environment(url, active, diagnostics, work, home):
    env = {
        **os.environ,
        "EVERMATTER_VAULT_PATH": str(ROOT / "vault"),
        "EVERMATTER_WRITER_LEASE_URL": url, "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        "EVERMATTER_WRITER_LEASE_VAULT_ID": "store-default", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
        "EVERMATTER_WRITER_LEASE_TOKEN": "replay-only-lease", "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN": OPERATOR,
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(ROOT / "lease-service"),
        "EVERMATTER_WRITER_LEASE_PREFERRED": "1", "EVERMATTER_WRITER_LEASE_TTL": "600",
        "EVERMATTER_WRITER_LEASE_TIMEOUT": "60",
        "EVERMATTER_DISABLE_FILE_WATCHER": "1", "EVERMATTER_DISABLE_ORIGINAL_FIXITY": "1",
        "EVERMATTER_DISABLE_ASR_PREWARM": "1", "EVERMATTER_DISABLE_UPGRADE_HOOK_REFRESH": "1",
        "EVERMATTER_MCP_REQUEST_BUDGET_SECONDS": "180", "EVERMATTER_CPU_THREADS": "2",
        "EVERMATTER_READ_ENGINE": "on", "EVERMATTER_READ_ENGINE_MEMORY_MB": "3072",
        "EVERMATTER_READ_DOOR_MEMORY_MB": "2048",
        "NIGHT27_DIAGNOSTICS": str(diagnostics), "NIGHT27_LINKS": str(work / "links"),
        "NIGHT27_MODEL": "1" if any(name not in PRIMARY for name in active) else "0",
        **{f"EVERMATTER_READ_DOOR_{name.upper()}": "shadow" if name in active else "off" for name in COMMANDS},
    }
    if env["NIGHT27_MODEL"] == "1":
        from bring_up import MODELS

        env.update(MODELS, HF_HUB_CACHE=str(home / ".cache/huggingface/hub"))
    return env


def fence(env):
    from evermatter import writer_lease
    from evermatter.collection_store import admission, authority

    client = writer_lease.configured_schema_fence_operator_client(env)
    previous = client.collection_store_fence()
    if not previous.enrolled:
        marker = authority.parse_marker(ROOT / "vault", authority.read_marker(ROOT / "vault"))
        admission._store_fence(client, previous, marker, initial=marker["collection_store_fence"]["generation"] == 1)


def make_release(directory, release, version):
    import venv

    python = directory / "bin" / "python"
    if python.exists():
        return python
    venv.create(directory, with_pip=False, symlinks=True)
    packages = next(directory.glob("lib/python*/site-packages"))
    installed = next(release.glob("lib/python*/site-packages"))
    (packages / "a_release.pth").write_text(f"{installed}\n{TOOL}\n")
    (packages / "z_replay_copy.pth").write_text("import replay_boot\n")
    engine = directory / f"read-engine-{version}" / "bin" / "evermatter-read"
    engine.parent.mkdir(parents=True, exist_ok=True)
    engine.symlink_to(release / f"read-engine-{version}" / "bin" / "evermatter-read")
    return python


def advertised_at(service, active, stop, diagnostics, started):
    import httpx

    told = -60.0
    while not stop() and time.time() - started < STARTUP:
        if service.process.poll() is not None:
            raise ReplayError("ManagerExitedBeforeReady")
        try:
            status = service.status()
        except (OSError, ValueError):
            status = {}
        door = status.get("read_door") or {}
        advertised = ((door.get("ingress") or {}).get("shadow") or {}).get("advertised") or {}
        tools, paths = advertised.get("tools", {}), advertised.get("paths", {})
        if set(active) <= set(tools.values()) | set(paths.values()):
            try:
                ready = service.ask("GET", f"http://127.0.0.1:{service.port}/health/ready", seconds=2).status_code == 200
            except (httpx.HTTPError, OSError, ValueError):
                ready = False
            if ready:
                say(f"DOOR_READY {time.time() - started:.2f} s, {' '.join(active)}")
                return advertised
        elapsed = time.time() - started
        if elapsed - told >= 60:
            snapshot(service, diagnostics, "FiveMinuteStartTargetMissed" if elapsed >= 300 and told < 300 else "Starting")
            told = elapsed
        time.sleep(1)
    raise ReplayError("StoppedBeforeReady" if stop() else "DoorStartupDeadline600s")


def drive(options, manifest, private, home):
    from asking import Caller, lane, requests
    from bring_up import OFF
    from read_door_service import Service

    work = options.work
    key, version = manifest["key"], options.version
    # Keep sequence membership visible to watch/count. All persisted measurements carry the copy key.
    pool = dict(requests(options.requests))
    active = tuple(COMMANDS[2:] if options.secondary else PRIMARY)
    if options.rehearsal:
        pool = {command: rows[:5] for command, rows in pool.items()}
    active = tuple(command for command in active if pool[command])
    wanted = 5 if options.rehearsal else TARGET
    distinct = 3 if options.rehearsal else DISTINCT
    shadow = private / SHADOW
    if options.secondary and not options.rehearsal:
        history = selected(entries(work, key).values())
        if any(total < 1000 or different < DISTINCT for total, different in (totals(history, name) for name in PRIMARY)):
            raise ReplayError("PrimaryTargetsPending")
    diagnostics = work / "diagnostics"
    links = work / "links"
    links.mkdir(mode=0o700, exist_ok=True)
    stop_file = work / "stop"

    def seconds():
        return options.until - time.time() - CLEAN

    lost_door = False

    def stopping():
        return STOPPED or stop_file.exists() or seconds() <= 0

    def stop():
        return stopping() or lost_door or (ready and service.process.poll() is not None)

    if not active:
        raise ReplayError("NoAdvertisableRequests")
    python = make_release(ROOT / "release", options.release, version)
    shutil.rmtree(diagnostics, ignore_errors=True)
    diagnostics.mkdir(mode=0o700)
    with coordinator(ROOT) as url:
        env = environment(url, active, diagnostics, work, home)
        fence(env)
        service = Service(ROOT, python, env, diagnostics)
        if env["NIGHT27_MODEL"] == "1":
            for switch in OFF:
                service.environment.pop(switch, None)
        service.start()
        ready = False
        try:
            startup_at = read(work / "phase.json")["at"]
            advertised = advertised_at(service, active, stop, diagnostics, startup_at)
            ready = True
            write(work / "phase.json", {"phase": "replaying", "at": time.time()})
            paths = [path for path, command in advertised["paths"].items() if command == REST]
            rest_path = next((path for path in paths if path.endswith("/recall_context")), next(iter(paths), None))
            with ThreadPoolExecutor(max_workers=2) as threads:
                futures = []
                for command in active:
                    tool_name = next((name for name, kind in advertised["tools"].items() if kind == command), None)
                    if command != REST:
                        for request in pool[command]:
                            request.tool = tool_name
                    caller = Caller(service, work, shadow, rest_path, key, version, stop, seconds)
                    futures.append(threads.submit(lane, caller, command, pool[command], wanted, distinct))
                missing_since = None
                while wait(futures, timeout=15).not_done and not stop():
                    try:
                        data = service.status()
                        current = data["read_door"]["ingress"]["shadow"]["advertised"] or {}
                        live = set(current.get("tools", {}).values()) | set(current.get("paths", {}).values())
                    except (OSError, ValueError, TypeError, KeyError):
                        live = set()
                    now = time.monotonic()
                    missing_since = None if set(active) <= live else missing_since or now
                    if missing_since is not None and now - missing_since >= STARTUP:
                        lost_door = True
                        snapshot(service, diagnostics, "DoorLostFor600s")
                for job in futures:
                    job.result()
                if lost_door:
                    return RETRY_NAMESPACE
            if service.process.poll() is not None:
                raise ReplayError("ManagerExitedDuringReplay")
            return 0
        except ReplayError as error:
            say(str(error))
            return 2 if stopping() else RETRY_NAMESPACE
        finally:
            snapshot(service, diagnostics, "BeforeServiceStop")
            service.stop()
            if not ready or lost_door:
                keep_logs(service, work)


def keep_logs(service, work):
    """The raw end of each log of a service that never served, for the operator alone: `expire` removes it."""
    kept = work / "failed-start"
    shutil.rmtree(kept, ignore_errors=True)
    kept.mkdir(mode=0o700)
    for log in [service.log, *sorted((service.root / "logs").glob("*.log"))]:
        if log.is_file():
            (kept / log.name).write_text("\n".join(tail(log, 262144)) + "\n")
    say(f"FailedStartLogs {kept.name} in the work folder, private")


def outer(options):
    work = options.work
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (work / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ReplayError("ReplayAlreadyActive") from None
        if options.command == "drop":
            try:
                capture(work)
            except sqlite3.Error as error:
                say(f"RECOVERY_FAILED {type(error).__name__} {getattr(error, 'sqlite_errorname', '')}")
            copy = work / "copy"
            if copy.exists():
                for holder in copy.glob("*.work/work"):
                    holder.chmod(0o700)
                shutil.rmtree(copy)
            for name in ("diagnostics", "links"):
                shutil.rmtree(work / name, ignore_errors=True)
            (work / "prepared.json").unlink(missing_ok=True)
            (work / "preparing.json").unlink(missing_ok=True)
            say("COPY_REMOVED")
            return 0
        require_go()
        scratch = work / "copy" / "tmp"
        scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
        argv = ["unshare", "--user", "--map-root-user", "--mount", "--net", "--pid", "--fork",
                "--kill-child", "--mount-proc", sys.executable, "-IB", __file__, *sys.argv[1:], "--inside"]
        env = {
            "PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "HOME": os.environ["HOME"],
            "PYTHONDONTWRITEBYTECODE": "1", "SQLITE_TMPDIR": str(scratch), "TMPDIR": str(scratch),
            "NIGHT_GO": os.environ["NIGHT_GO"], "NIGHT_SNAPSHOT_ROOT": os.environ["NIGHT_SNAPSHOT_ROOT"],
        }
        try:
            for attempt in range(1, 3 if options.command == "run" else 2):
                if options.command == "run":
                    write(work / "phase.json", {"phase": "starting", "attempt": attempt, "at": time.time()})
                result = namespace(argv, env, options)
                if options.command == "run":
                    capture(work)
                if result != RETRY_NAMESPACE or attempt != 1 or STOPPED or (work / "stop").exists() or options.until - time.time() < 90:
                    return 2 if result == RETRY_NAMESPACE else result
                say("RESTART replacing the failed private namespace once")
        finally:
            if options.command == "run":
                write(work / "phase.json", {"phase": "ended", "at": time.time()})
                shutil.rmtree(work / "diagnostics", ignore_errors=True)


def namespace(argv, env, options):
    process = subprocess.Popen(argv, env=env, stdout=sys.stdout, stderr=subprocess.STDOUT)
    deadline = options.until + CLEAN
    watchdog, disk_stop = False, False
    while process.poll() is None and time.time() < deadline:
        if options.command == "run":
            if not disk_stop and shutil.disk_usage(options.work).free // (1 << 20) < options.low:
                disk_stop = True
                (options.work / "stop").touch()
                say("DiskFloorReached")
            phase = read(options.work / "phase.json", {})
            if phase.get("phase") == "starting" and time.time() - phase["at"] > STARTUP + 24:
                snapshot(None, options.work / "diagnostics", "HostWatchdogDoorStartupDeadline")
                watchdog = True
                break
        if STOPPED and options.command == "prepare":
            break
        if STOPPED:
            (options.work / "stop").touch()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            continue
    if process.poll() is None:
        say("NAMESPACE_STOP deadline or signal")
        process.terminate()
        process.wait(timeout=10)
    if disk_stop:
        return 2
    return RETRY_NAMESPACE if watchdog else process.returncode


def capture(work):
    manifest = read(work / "prepared.json")
    if manifest:
        found = recover(work, work / "copy" / "state.upper" / SHADOW, manifest["key"], manifest["version"])
        if found:
            say(f"RECOVERED {found} committed comparisons or verdicts")


def check(options):
    from evermatter import __version__, read_door, read_door_control, read_door_ingress, read_door_shadow
    from evermatter.collection_store import admission
    from importlib.metadata import version

    if __version__ != options.version or read_door_shadow.JUDGE != JUDGE or tuple(read_door.COMMANDS) != COMMANDS:
        raise ReplayError("ReleaseJudgeOrRoutesChanged")
    if version("snowballstemmer") != "3.1.0" or version("onnxruntime") != "1.27.0":
        raise ReplayError("ReleaseDependencyPinsChanged")
    original = {
        "copy_ms": read_door.COPY_MS, "settle_seconds": read_door.SETTLE_SECONDS,
        "first_replica_publication_seconds": admission.PUBLICATION_SECONDS,
        "handshake_seconds": read_door_control.REPLY_SECONDS, "renewal_seconds": read_door_control.RENEWAL_SECONDS,
        "caller_ms": {name: read_door.budget_ms(name) for name in COMMANDS},
    }
    for name in ("_start", "copy"):
        if not hasattr(read_door_ingress.DoorUpstream, name):
            raise ReplayError("IngressCorrelationContractChanged")
    import replay_copy

    if not replay_copy.INSTALLED or read_door.budget_ms(PRIMARY[0], copy=True) != 90000:
        raise ReplayError("ReplayPatchMissing")
    say(f"CHECKED {options.version} judge {JUDGE} {json.dumps(original, sort_keys=True)}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "prepare", "run", "drop"))
    parser.add_argument("--version")
    parser.add_argument("--release", type=Path)
    parser.add_argument("--install-key")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--vault", type=Path)
    parser.add_argument("--requests", type=Path)
    parser.add_argument("--work", type=Path)
    parser.add_argument("--until", type=float)
    parser.add_argument("--low", type=int, default=66000)
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--secondary", action="store_true")
    parser.add_argument("--rehearsal", action="store_true")
    options = parser.parse_args()
    if options.command == "check":
        return check(options)
    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)
    options.work = options.work.resolve()
    if TOOL.parent not in options.work.parents:
        raise ReplayError("WorkOutsideNightFolder")
    if not options.inside:
        return outer(options)
    require_go()
    state, vault, home = options.state.resolve(), options.vault.resolve(), Path(os.environ["HOME"])
    snapshot_root = Path(os.environ["NIGHT_SNAPSHOT_ROOT"]).resolve()
    if not all(snapshot_root in path.parents for path in (state, vault)):
        raise ReplayError("SourceOutsideScratch")
    os.environ.update(HOME=str(HERE / "home"), TMPDIR=str(HERE / "tmp"), EVERMATTER_STATE_ROOT=str(ROOT / "state"))
    if options.command == "prepare":
        prepare(options, state, vault)
    else:
        manifest = read(options.work / "prepared.json")
        if not manifest or manifest["release"] != identity(options) or manifest["source"] != source_stamp(state, vault):
            raise ReplayError("PrepareThisReleaseAndCopyFirst")
        private = bind(options.work, state, vault)
        return drive(options, manifest, private, home)
    return 0


def _signal(*_):
    global STOPPED
    STOPPED = True


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except ReplayError as error:
        say(str(error))
        sys.exit(2)
    except Exception as error:
        say(f"REPLAY_FAILED {type(error).__name__} {getattr(error, 'sqlite_errorname', '')}")
        sys.exit(2)
