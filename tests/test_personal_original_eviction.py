import hashlib
import io
import json
import os
import shutil
import threading
import time
from contextlib import closing, contextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_media_store import _configure, _offload, _volume
from test_media_store import _stored as _cached
from test_media_store import selected_store as selected_store
from test_original_fixity import _stored
from test_upload_sessions import _client

from evermatter import (
    artifact_lifecycle,
    disk_report,
    held_fs,
    media_bindings,
    media_capacity,
    media_jobs,
    media_replicas,
    media_store,
    original_pool,
    originals,
    personal_eviction,
    preserve,
    state_paths,
    upload_sessions,
    upload_stage,
)
from evermatter import (
    vault as vault_files,
)
from evermatter.__main__ import _media_replicas_main
from evermatter.cli_ops import OpError
from evermatter.governance.principal import library_scope


@pytest.fixture
def local_store(vault, selected_store, monkeypatch):
    values, configured = selected_store
    local = state_paths.ensure_vault_state_dir(vault) / "media-store.json"
    local.write_bytes(configured.read_bytes())
    monkeypatch.delenv(originals.CONFIG_ENV)
    root = Path(values["root"])
    identity = media_store.read_store_id(root)
    assert identity is not None
    media_replicas.record_store_id(vault, values["store"], identity)
    return values["store"], local


@pytest.fixture
def worker_here(vault):
    """A supervisor in this process takes the eviction requests that a refusal makes, as the service's does."""
    from evermatter import media_worker

    media_worker._EVICTION_REQUESTS.clear()
    with media_worker._supervising(vault):
        yield media_worker
    media_worker._EVICTION_REQUESTS.clear()


def test_personal_store_configuration_uses_state_and_honors_the_environment(vault, tmp_path, monkeypatch):
    monkeypatch.delenv(originals.CONFIG_ENV, raising=False)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL", raising=False)
    assert originals.configuration(vault) is None

    local = state_paths.ensure_vault_state_dir(vault) / "media-store.json"
    local.write_text(json.dumps({"vaults": {str(vault): {"store": "local"}}}), encoding="utf-8")
    assert originals.configuration(vault) == {"store": "local"}

    explicit = tmp_path / "explicit.json"
    explicit.write_text(json.dumps({"vaults": {str(vault): {"store": "explicit"}}}), encoding="utf-8")
    monkeypatch.setenv(originals.CONFIG_ENV, str(explicit))
    assert originals.configuration(vault) == {"store": "explicit"}


def test_cloud_without_explicit_store_does_not_read_personal_configuration(vault, monkeypatch):
    monkeypatch.delenv(originals.CONFIG_ENV, raising=False)
    local = state_paths.ensure_vault_state_dir(vault) / "media-store.json"
    local.write_text(json.dumps({"vaults": {str(vault): {"store": "local"}}}), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")

    assert originals.configuration(vault) is None


def test_offload_carries_the_admitted_filesystem_route_through_publication(vault, selected_store, tmp_path, monkeypatch):
    values, config_path = selected_store
    admitted = Path(values["root"])
    replacement = tmp_path / "another-store"
    replacement.mkdir()
    marker = media_store.STORE_MARKER
    (replacement / marker).write_bytes((admitted / marker).read_bytes())
    original_config = config_path.read_bytes()
    open_store = media_store.store_for

    def route_during_a_second_read(root, name=None):
        _configure(selected_store, vault, root=str(replacement))
        try:
            return open_store(root, name)
        finally:
            config_path.write_bytes(original_config)

    original = _stored(vault, "one configuration snapshot")
    with monkeypatch.context() as changed_route:
        changed_route.setattr(media_store, "store_for", route_during_a_second_read)
        reference = _offload(vault, original)
    assert reference is not None
    head = open_store(vault).head(reference.object, reference.version)
    assert head is not None and head.sha256 == reference.ciphertext_sha256
    assert list(replacement.iterdir()) == [replacement / marker]


@pytest.mark.skipif(os.name != "posix", reason="inject a POSIX directory flush failure")
def test_original_stays_local_until_the_store_root_can_make_the_path_durable(vault, selected_store, monkeypatch):
    from evermatter._held_fs_posix import PosixHeldFilesystem

    values, _ = selected_store
    folder = Path(values["root"]).stat()
    flush = PosixHeldFilesystem.flush_directory

    def reject_store_root(filesystem, directory):
        if (directory.identity.device, directory.identity.inode) == (folder.st_dev, folder.st_ino):
            return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "store root flush refused"))
        return flush(filesystem, directory)

    original = _stored(vault, "a recording with a durable store path")
    with monkeypatch.context() as pressure:
        pressure.setattr(PosixHeldFilesystem, "flush_directory", reject_store_root)
        with pytest.raises(media_store.MediaStoreError, match="MEDIA_STORE_UNAVAILABLE"):
            media_store.offload(vault, original)
    assert original.is_file() and originals.original_state(vault, original).reference is None

    assert media_store.offload(vault, original) is not None
    media_replicas.confirm_key_export(vault)
    with monkeypatch.context() as pressure:
        pressure.setattr(PosixHeldFilesystem, "flush_directory", reject_store_root)
        assert not media_store.evict(vault, original)
    assert original.is_file()
    assert media_store.evict(vault, original)


@pytest.mark.skipif(os.name != "posix", reason="inject a POSIX directory flush failure")
def test_declaration_flushes_an_existing_marker_before_adopting_it(vault, selected_store, tmp_path, monkeypatch):
    from evermatter._held_fs_posix import PosixHeldFilesystem

    values, _ = selected_store
    name = values["store"]
    folder = tmp_path / "second-volume"
    folder.mkdir()
    _configure(selected_store, vault, root=str(folder))
    marker = folder / media_store.STORE_MARKER
    marker_id = "a" * 32
    marker.write_bytes(media_store._store_marker(name, marker_id))
    monkeypatch.setattr(media_store, "_require_distinct_device", lambda *_: None)
    original_flush = PosixHeldFilesystem.flush_directory
    identity = folder.stat()

    def reject_marker_root(filesystem, directory):
        if (directory.identity.device, directory.identity.inode) == (identity.st_dev, identity.st_ino):
            return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "store root flush refused"))
        return original_flush(filesystem, directory)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(PosixHeldFilesystem, "flush_directory", reject_marker_root)
        with pytest.raises(media_store.MediaStoreError, match="MEDIA_STORE_UNAVAILABLE"):
            media_store.declare_store(vault, name)
    assert media_replicas.declared_store_id(vault, name) is None
    assert media_store.declare_store(vault, name) == folder
    assert media_replicas.declared_store_id(vault, name) == marker_id
    assert marker.read_bytes() == media_store._store_marker(name, marker_id)


@pytest.mark.skipif(os.name != "posix", reason="uses a POSIX directory exchange")
def test_eviction_keeps_the_original_if_the_store_moves_during_the_final_probe(vault, selected_store, monkeypatch):
    original = _stored(vault, "file retained after a late store move")
    assert _offload(vault, original) is not None
    media_replicas.confirm_key_export(vault)
    folder = Path(selected_store[0]["root"])
    moved = folder.with_name("moved-store")
    open_version = media_store.FilesystemStore._open_version

    @contextmanager
    def move_during_metadata(store, filesystem, name, version, *, durable=False):
        with open_version(store, filesystem, name, version, durable=durable) as file:
            if not durable:
                folder.rename(moved)
            yield file

    try:
        with monkeypatch.context() as detached:
            detached.setattr(media_store.FilesystemStore, "_open_version", move_during_metadata)
            assert not media_store.evict(vault, original) and original.is_file()
            assert moved.exists()
    finally:
        if moved.exists():
            moved.rename(folder)
    assert media_store.evict(vault, original)


def test_eviction_keeps_the_original_until_its_key_and_publication_are_ready(vault, selected_store):
    _configure(selected_store, vault, key_version="2", eviction_settle_seconds=600)
    original = _stored(vault, "recordings")
    reference = _offload(vault, original)
    assert reference.key_version == "2"
    media_replicas.confirm_key_export(vault, "1")

    assert not media_store.evict(vault, original)
    assert original.is_file()

    media_replicas.confirm_key_export(vault, "2")
    assert not media_store.evict(vault, original)
    assert original.is_file()

    with closing(media_jobs.MediaJobStore(vault)._connect()) as conn, conn:
        conn.execute("UPDATE media_replicas SET verified_at = ? WHERE binary_rel = ?",
                     (time.time() - 1_200, original.relative_to(vault).as_posix()))
    assert media_store.evict(vault, original)
    assert originals.original_state(vault, original).state == "evicted"


def test_a_reused_copy_can_use_the_exact_versions_time_on_another_filing(vault, selected_store):
    media_replicas.confirm_key_export(vault)
    first = _stored(vault, "first")
    second = _stored(vault, "second")
    reference = _offload(vault, first)
    assert _offload(vault, second) == reference
    ledger = media_jobs.MediaJobStore(vault)
    first_rel = first.relative_to(vault).as_posix()
    second_rel = second.relative_to(vault).as_posix()
    with closing(ledger._connect()) as conn, conn:
        assert conn.execute("SELECT verified_at FROM media_replicas WHERE binary_rel = ?", (second_rel,)).fetchone()[0] is None
        conn.execute("UPDATE media_replicas SET verified_at = NULL WHERE binary_rel = ?", (first_rel,))

    assert not media_store.evict(vault, second)
    assert second.is_file()

    with closing(ledger._connect()) as conn, conn:
        conn.execute("UPDATE media_replicas SET verified_at = ? WHERE binary_rel = ?", (time.time() - 60, first_rel))
    assert media_store.evict(vault, second)
    assert first.is_file()
    assert originals.original_state(vault, second).state == "evicted"


@pytest.mark.parametrize("pooled", [False, True])
def test_owner_can_disable_eviction_while_a_verified_removal_is_in_flight(vault, local_store, monkeypatch, capsys, pooled):
    store, _ = local_store
    if pooled:
        monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
        original_pool.enable(vault)
    assert _media_replicas_main([
        "enable-eviction", store, "--vault", str(vault), "--free-bytes", str(2**30),
        "--minimum-idle-seconds", "0", "--eviction-settle-seconds", "0",
    ]) == 0
    assert "with its exported decryption key" in capsys.readouterr().out

    with library_scope():
        filed = preserve.preserve_stream(vault, scope="field", category="samples", filename="recording.txt",
                                        stream=io.BytesIO(b"a recorded measurement"))
    original = vault / filed.path
    assert (originals.original_state(vault, original).local_path is not None) is pooled
    assert _offload(vault, original) is not None
    if pooled:
        assert media_bindings.rebuild(vault)
    head = media_store.FilesystemStore._head_held
    disabled = []

    def during_head(backend, *args, **kwargs):
        proof = head(backend, *args, **kwargs)
        disabled.append(_media_replicas_main(["disable-eviction", "--vault", str(vault)]))
        return proof

    monkeypatch.setattr(media_store.FilesystemStore, "_head_held", during_head)
    assert not media_store.evict(vault, original)
    assert disabled == [0]
    assert originals.original_state(vault, original).state == "cached"
    policy = originals.configuration(vault)
    assert policy["enabled"] is False and policy["eviction_enabled"] is False


@pytest.mark.parametrize("pooled", [False, True])
def test_replacing_the_named_volume_before_unlink_keeps_the_original(
    vault, local_store, monkeypatch, pooled,
):
    store, _ = local_store
    if pooled:
        monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
        original_pool.enable(vault)
    personal_eviction.enable(vault, store, free_bytes=2**30, minimum_idle_seconds=0, eviction_settle_seconds=0)
    with library_scope():
        filed = preserve.preserve_stream(vault, scope="field", category="samples", filename="recording.txt",
                                         stream=io.BytesIO(b"exact retained original"))
    original = vault / filed.path
    pointer = _offload(vault, original)
    assert pointer is not None
    if pooled:
        assert media_bindings.rebuild(vault)
    snapshot = originals.original_state(vault, original)
    head = media_store.FilesystemStore._head_held
    root = Path(originals.configuration(vault)["root"])
    displaced = root.with_name("displaced")

    def exchange_after_hash(backend, *args, **kwargs):
        proof = head(backend, *args, **kwargs)
        root.rename(displaced)
        root.mkdir()
        shutil.copy2(displaced / media_store.STORE_MARKER, root / media_store.STORE_MARKER)
        return proof

    monkeypatch.setattr(media_store.FilesystemStore, "_head_held", exchange_after_hash)
    assert not media_store.evict(vault, original)
    assert displaced.is_dir()
    assert (snapshot.local_path or original).read_bytes() == b"exact retained original"
    assert originals.original_state(vault, original).state == "cached"
    assert not media_replicas.has_quarantined(vault, [pointer])


def test_personal_drain_restores_an_original_that_fits_before_the_rest_can_fit(vault, local_store, monkeypatch):
    store, _ = local_store
    personal_eviction.enable(vault, store, free_bytes=2**30, minimum_idle_seconds=0, eviction_settle_seconds=0)
    small = _stored(vault, "small", b"small")
    large = _stored(vault, "large", b"longer" * 100)
    for original in (small, large):
        assert _offload(vault, original) is not None
        assert media_store.evict(vault, original)
    personal_eviction.disable(vault)

    volumes = shutil.disk_usage(vault)
    config = originals.configuration(vault)
    used = int(config["growth_threshold"] * volumes.total) - int(config["eviction_margin"] * volumes.total) - 10
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=volumes.total, used=used, free=volumes.total - used))

    assert media_store.drain_step(vault, claimable=lambda: None) == 1
    assert small.read_bytes() == b"small"
    assert originals.original_state(vault, large).state == "evicted"


@pytest.mark.parametrize("door", ["stage", "preserve", "resumable"])
def test_upload_space_floor_refuses_before_leaving_an_original(vault, selected_store, monkeypatch, door):
    _configure(selected_store, vault, upload_floor_bytes=1_000)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=4_000, used=2_995, free=1_005))
    data = b"a ten byte"  # the configured floor leaves room for five bytes
    with pytest.raises((OpError, upload_sessions.SessionError), match="byte floor") as refused:
        if door == "stage":
            with upload_stage.stage(vault, io.BytesIO(data), limit=100, too_large=ValueError):
                pytest.fail("the staged upload exceeded the vault's room")
        elif door == "preserve":
            with library_scope():
                preserve.preserve_stream(vault, scope="field", category="samples", filename="recording.txt",
                                         stream=io.BytesIO(data))
        else:
            upload_sessions.create(vault, binding="owner", length=len(data), sha256="a" * 64, target={}, max_bytes=100)

    assert refused.value.code == "MEDIA_SPACE_BUSY"
    assert "1,005 bytes free" in str(refused.value)
    assert "1,000-byte floor" in str(refused.value)
    assert not list(upload_stage.stage_root(vault).glob("*.part"))
    assert not list(vault.rglob("recording.txt"))
    assert not list(state_paths.vault_state_dir(vault).rglob("*.part"))


def _short_of_room(vault, selected_store, monkeypatch, *, cached_bytes):
    """A vault 2,096 bytes short of room for a ten-byte upload, with one idle cached original of ``cached_bytes``."""
    _configure(selected_store, vault, upload_floor_bytes=10_000, minimum_idle_seconds=0, eviction_settle_seconds=0)
    cached = _cached(vault, "cached", cached_bytes)
    # 12,000 bytes free before the cached copy leaves; the upload's one allocation unit and the floor need more.
    monkeypatch.setattr(shutil, "disk_usage", _volume(100_000, 88_000 - cached_bytes, cached))
    return cached


def test_an_upload_short_of_room_evicts_idle_cached_copies_before_it_is_refused(vault, selected_store, monkeypatch):
    """Catches a refusal for room that a cached copy could have covered: the request evicts, then checks again.

    A served cell verifies each copy with a HEAD check, which a request can afford; a personal install cannot.
    """
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    cached = _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)

    media_capacity.require_room(vault, 10)

    assert originals.original_state(vault, cached).state == "evicted"


def test_an_upload_that_eviction_cannot_make_room_for_is_refused_with_what_was_evicted(
    vault, selected_store, monkeypatch,
):
    """Catches a refusal that hides the eviction it tried, or one that drops because the copy was too small."""
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    cached = _short_of_room(vault, selected_store, monkeypatch, cached_bytes=600)

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)

    assert refused.value.code == "MEDIA_SPACE_BUSY"
    assert originals.original_state(vault, cached).state == "evicted"
    assert "evicted 600 bytes" in refused.value.message and "still short" in refused.value.message
    assert refused.value.details["evicted_bytes"] == 600 and refused.value.details["waiting_can_help"] is False


def test_a_personal_install_refuses_at_once_and_leaves_the_eviction_to_the_worker(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a request that waits out the two-second budget for a verification that hashes the whole stored copy.

    The personal store checks a copy by reading all of its ciphertext, so the request frees nothing in its budget,
    and its thread would keep the eviction lock after the answer. The refusal must come at once, take no lock, and
    still tell the caller that the worker's eviction can cover the shortfall.
    """
    cached = _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)
    verified = []
    hashed = threading.Event()

    def slow_hold(store, reference):
        verified.append(reference)
        hashed.wait(timeout=10)
        raise AssertionError("a request must not wait for a full verification")

    monkeypatch.setattr(media_store.FilesystemStore, "hold_verified", slow_hold)
    woken = []
    monkeypatch.setattr("evermatter.media_worker.request_eviction",
                        lambda woken_vault, free_target: woken.append((woken_vault, free_target)))

    started = time.monotonic()
    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)
    elapsed = time.monotonic() - started
    hashed.set()
    # A caller that reads only the code or the exception text meets the explained refusal and its wake, as one that reads details.
    assert refused.value.code == "MEDIA_SPACE_BUSY" and "retry shortly" in refused.value.args[0]
    assert len(woken) == 1
    details = refused.value.details

    assert elapsed < media_store.REQUEST_EVICTION_SECONDS / 2
    assert not verified and originals.original_state(vault, cached).state == "cached"
    assert not media_store._REQUEST_EVICTION.locked()
    assert not [thread for thread in threading.enumerate() if thread.name == "media-request-eviction"]
    assert [(Path(woken_vault).resolve(), target > 0) for woken_vault, target in woken] == [(vault.resolve(), True)]
    assert woken[0][1] == details["free_bytes"] + details["shortfall_bytes"]
    assert details["waiting_can_help"] is True and "retry shortly" in refused.value.message


def test_a_refusal_for_a_caller_who_is_not_the_owner_keeps_the_outcome_and_drops_the_disks_figures(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches free bytes, recorded originals and evictable bytes in a refusal that an uploader other than the owner reads."""
    from evermatter.governance import principal

    _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)
    guest = principal.RequestPrincipal(audience_id="guest", surface="mcp")

    with principal.request_scope(guest), pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)
    with pytest.raises(OpError) as owned:
        media_capacity.require_room(vault, 10)

    shown = str(refused.value) + refused.value.message + repr(refused.value.details)
    assert refused.value.code == "MEDIA_SPACE_BUSY" and "retry shortly" in refused.value.message
    assert refused.value.details == {"size_bytes": 10, "waiting_can_help": True}
    assert disk_report.retry_headers(refused.value) == {"Retry-After": "30"}
    assert not any(figure in shown for figure in ("12,000", "10,000", "6,000", "4,096", "2,096"))
    assert "12,000 bytes free" in owned.value.message and owned.value.details["evictable_bytes"] == 6_000
    assert worker_here._eviction_pending(vault) is True  # The guest's refusal still wakes the worker for the room.


def test_the_woken_pass_frees_a_refused_uploads_shortfall_on_an_install_that_is_below_its_target(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a refusal that promises a wait the worker never serves: its target is met, so the pass freed nothing.

    The install uses 65% of its volume, between the low and high water marks, so its own target asks for no
    eviction. The upload floor still refuses a ten-byte upload. The pass that the refusal wakes must free the
    refusal's shortfall and stop there, not at the target and not after draining every idle copy.
    """
    media_worker = worker_here
    _configure(selected_store, vault, upload_floor_bytes=45_000, minimum_idle_seconds=0, eviction_settle_seconds=0)
    large = _cached(vault, "large", 20_000)
    small = _cached(vault, "small", 6_000)
    volume = _volume(100_000, 39_000, large, small)
    monkeypatch.setattr(shutil, "disk_usage", volume)
    assert media_store.evict_to_target(vault) == 0  # The target alone asks for nothing.

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)
    shortfall = refused.value.details["shortfall_bytes"]
    free_before = volume(vault).free
    assert refused.value.details["waiting_can_help"] is True and 0 < shortfall <= 20_000

    media_worker._evict(vault)

    assert originals.original_state(vault, large).state == "evicted"
    assert originals.original_state(vault, small).state == "cached"
    assert volume(vault).free - free_before >= shortfall
    # The request is spent: its target is reached, and the next timer pass is back to the target alone.
    assert media_worker._eviction_request(vault) is None
    assert media_store.evict_to_target(vault) == 0


def test_a_served_cells_woken_pass_frees_the_requested_shortfall_below_its_target(vault, selected_store, monkeypatch):
    """Catches the same missed wake on a served cell, whose pass answers to its target and import demands only."""
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    _configure(selected_store, vault, minimum_idle_seconds=0, eviction_settle_seconds=0)
    large = _cached(vault, "large", 20_000)
    small = _cached(vault, "small", 6_000)
    volume = _volume(100_000, 39_000, large, small)
    monkeypatch.setattr(shutil, "disk_usage", volume)

    assert media_store.evict_to_target(vault) == 0
    assert media_store.evict_to_target(vault, free_target=volume(vault).free + 14_000) == 1

    assert originals.original_state(vault, large).state == "evicted"
    assert originals.original_state(vault, small).state == "cached"


def test_a_refusal_does_not_count_copies_that_an_unmounted_store_could_not_verify(vault, selected_store, monkeypatch):
    """Catches a refusal that says "retry shortly" for room that only a store that is not there could free."""
    cached = _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)
    root = Path(selected_store[0]["root"])
    marker = root / media_store.STORE_MARKER
    held = marker.read_bytes()

    assert media_store.evictable_room(vault) == media_store.Evictable(6_000)
    marker.unlink()
    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)
    details, message, headers = refused.value.details, refused.value.message, disk_report.retry_headers(refused.value)
    marker.write_bytes(held)

    assert media_store.evictable_room(vault) == media_store.Evictable(6_000)
    assert originals.original_state(vault, cached).state == "cached"
    assert details["waiting_can_help"] is False and details["evictable_bytes"] == 0
    assert details["eviction_blocked"] == "store_unavailable"
    assert "cannot be reached" in message and "mounted" in message
    assert "retry shortly" not in message and headers == {}


def test_a_store_that_an_earlier_read_still_holds_is_busy_not_unmounted(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a refusal that tells the owner to mount a drive that is mounted: its probe met a busy store, not a missing one."""
    cached = _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)
    # An earlier read of the same store holds its slot, as a slow replica operation does.
    monkeypatch.setattr(media_store, "_pending_reads", {(vault.resolve(), selected_store[0]["store"])})

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)

    details, message = refused.value.details, refused.value.message
    assert details["waiting_can_help"] is True and details["eviction_blocked"] is None
    assert details["eviction_store_busy"] is True and details["evictable_bytes"] == 6_000
    assert "is busy" in message and "Retry shortly" in message
    assert "mounted" not in message and "cannot be reached" not in message
    assert disk_report.retry_headers(refused.value) == {"Retry-After": str(disk_report.SPACE_RETRY_AFTER_SECONDS)}
    assert originals.original_state(vault, cached).state == "cached"


def test_a_store_that_misses_the_probe_is_slow_not_unmounted_and_the_worker_asks_it_again(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches "reconnect it" for a drive that is mounted but slow, and a worker that forgets the room it was asked for."""
    media_worker = worker_here
    cached = _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)
    monkeypatch.setattr(media_store, "wait_store_read",
                        lambda *args, **kwargs: (_ for _ in ()).throw(media_store.StoreReadTimedOut()))
    now = [1_000.0]
    monkeypatch.setattr(media_worker, "_clock", lambda: now[0])

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)

    details, message = refused.value.details, refused.value.message
    assert details["waiting_can_help"] is None and details["eviction_blocked"] is None
    assert details["eviction_store_slow"] is True and details["evictable_bytes"] == 6_000
    assert "slow to answer" in message and "will evict" in message
    assert "reconnect" not in message and "mounted" not in message and "Retry shortly" not in message
    assert disk_report.retry_headers(refused.value) == {}
    assert media_worker._eviction_pending(vault) is True
    asked = media_worker._EVICTION_REQUESTS[str(vault.resolve())].asked_at

    media_worker._evict(vault)  # The probe is silent again: nothing leaves, and the room stays asked for.

    assert originals.original_state(vault, cached).state == "cached"
    assert media_worker._eviction_pending(vault) is False
    now[0] += media_worker._EVICTION_HELD_RETRY_SECONDS
    assert media_worker._eviction_pending(vault) is True
    assert media_worker._EVICTION_REQUESTS[str(vault.resolve())].asked_at == asked


def test_a_refusal_for_room_that_no_eviction_can_cover_wakes_nothing_and_evicts_nothing(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a refusal that makes the next pass evict every idle copy, below the owner's target, for room it cannot make."""
    media_worker = worker_here
    _configure(selected_store, vault, upload_floor_bytes=90_000, minimum_idle_seconds=0, eviction_settle_seconds=0)
    large, small = _cached(vault, "large", 20_000), _cached(vault, "small", 6_000)
    monkeypatch.setattr(shutil, "disk_usage", _volume(100_000, 39_000, large, small))

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)
    assert refused.value.details["waiting_can_help"] is False
    assert refused.value.details["shortfall_bytes"] > 26_000
    media_worker._evict(vault)

    assert media_worker._eviction_pending(vault) is False
    assert [originals.original_state(vault, path).state for path in (large, small)] == ["cached", "cached"]


def test_the_worker_drops_a_request_that_the_copies_cannot_cover_and_evicts_nothing_for_it(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a pass that evicts below the target for a request whose copies left or fell in use since the refusal."""
    media_worker = worker_here
    _configure(selected_store, vault, upload_floor_bytes=45_000, minimum_idle_seconds=0, eviction_settle_seconds=0)
    large, small = _cached(vault, "large", 20_000), _cached(vault, "small", 6_000)
    volume = _volume(100_000, 39_000, large, small)
    monkeypatch.setattr(shutil, "disk_usage", volume)

    assert media_store.room_covers(vault, volume(vault).free + 26_000) is True
    assert media_store.room_covers(vault, volume(vault).free + 27_000) is False
    media_worker.request_eviction(vault, volume(vault).free + 27_000)
    media_worker._evict(vault)

    assert media_worker._eviction_request(vault) is None
    assert [originals.original_state(vault, path).state for path in (large, small)] == ["cached", "cached"]


def test_a_shortfall_that_needs_more_than_one_page_is_freed_by_the_worker_without_a_second_refusal(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a pass that frees one page of copies, drops the rest of the request, and leaves the agent to retry."""
    media_worker = worker_here
    _configure(selected_store, vault, upload_floor_bytes=45_000, minimum_idle_seconds=0, eviction_settle_seconds=0)
    copies = [_cached(vault, name, 10_000) for name in ("a", "b", "c")]
    volume = _volume(100_000, 39_000, *copies)
    monkeypatch.setattr(shutil, "disk_usage", volume)
    monkeypatch.setattr(media_store, "_EVICTION_BATCH", 1)
    checked = []
    covers = media_store.room_covers
    monkeypatch.setattr(media_store, "room_covers", lambda *args: checked.append(args) or covers(*args))

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)
    shortfall = refused.value.details["shortfall_bytes"]
    assert refused.value.details["waiting_can_help"] is True and 10_000 < shortfall <= 20_000
    free_before = volume(vault).free
    asked = media_worker._EVICTION_REQUESTS[str(vault.resolve())].asked_at

    media_worker._evict(vault)
    assert volume(vault).free - free_before < shortfall
    assert media_worker._eviction_pending(vault) is True  # The room still asked for is not dropped, nor waited on.
    assert media_worker._EVICTION_REQUESTS[str(vault.resolve())].asked_at == asked  # And it keeps its one expiry.
    media_worker._evict(vault)

    assert volume(vault).free - free_before >= shortfall
    assert media_worker._eviction_request(vault) is None
    assert sorted(originals.original_state(vault, path).state for path in copies) == ["cached", "evicted", "evicted"]
    assert len(checked) == 1  # The copies were checked once for the request, not on each of its passes.


def test_a_window_with_no_evictable_copy_does_not_say_that_none_can_be_evicted(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches "no stored original can be evicted" for a vault whose first copies are in use and whose others were not read."""
    _configure(selected_store, vault, upload_floor_bytes=10_000, minimum_idle_seconds=0, eviction_settle_seconds=0)
    played, idle = _cached(vault, "played", 600), _cached(vault, "idle", 300)
    _configure(selected_store, vault, upload_floor_bytes=10_000, minimum_idle_seconds=3600, eviction_settle_seconds=0)
    with media_store.open_original(vault, played, read=True):
        pass
    monkeypatch.setattr(shutil, "disk_usage", _volume(100_000, 88_000 - 900, played, idle))
    monkeypatch.setattr(media_store, "_REQUEST_WINDOW", 1)

    assert media_store.evictable_room(vault) == media_store.Evictable(0, at_least=True)
    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)

    details, message = refused.value.details, refused.value.message
    assert details["waiting_can_help"] is None and details["evictable_is_lower_bound"] is True
    assert "first cached copies checked cannot be evicted now" in message and "others were not checked" in message
    assert "No stored original can be evicted" not in message and "Retry shortly" not in message
    assert disk_report.retry_headers(refused.value) == {}
    assert worker_here._eviction_pending(vault) is True  # The copies beyond the window are the worker's to check.


def test_a_refusal_does_not_count_copies_that_the_protection_policy_has_not_let_eviction_remove(
    vault, selected_store, monkeypatch,
):
    """Catches a refusal that waits for an eviction that the owner's protection policy forbids."""
    _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)
    protection = {"replica_stores": ["test-store"], "minimum_verified_copies": 1, "minimum_failure_domains": 1,
                  "copy_bytes_per_month": 0}
    _configure(selected_store, vault, upload_floor_bytes=10_000, minimum_idle_seconds=0, eviction_settle_seconds=0,
               protection=protection)

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)

    assert refused.value.details["eviction_blocked"] == "not_authorised"
    assert refused.value.details["waiting_can_help"] is False
    assert "protection policy does not authorise eviction" in refused.value.message
    _configure(selected_store, vault, upload_floor_bytes=10_000, minimum_idle_seconds=0, eviction_settle_seconds=0,
               protection={**protection, "eviction_authorized": True})
    assert media_store.evictable_room(vault) == media_store.Evictable(6_000)


def test_a_refusal_reads_a_bounded_window_of_cached_copies_and_says_when_it_is_a_lower_bound(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a refusal whose cost grows with the number of cached copies, or one that presents a window as a total."""
    _configure(selected_store, vault, upload_floor_bytes=10_000, minimum_idle_seconds=0, eviction_settle_seconds=0)
    first, second = _cached(vault, "first", 600), _cached(vault, "second", 300)
    monkeypatch.setattr(shutil, "disk_usage", _volume(100_000, 88_000 - 900, first, second))
    monkeypatch.setattr(media_store, "_REQUEST_WINDOW", 2)

    assert media_store.evictable_room(vault) == media_store.Evictable(900)

    monkeypatch.setattr(media_store, "_REQUEST_WINDOW", 1)

    assert media_store.evictable_room(vault) == media_store.Evictable(600, at_least=True)

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)
    assert refused.value.details["evictable_is_lower_bound"] is True
    assert "at least 600" in refused.value.message


def test_a_window_that_found_some_room_wakes_the_worker_and_the_worker_checks_the_rest(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a refusal that says "no" and wakes nothing for copies beyond its window that could cover the room."""
    _configure(selected_store, vault, upload_floor_bytes=52_000, minimum_idle_seconds=0, eviction_settle_seconds=0)
    copies = [_cached(vault, name, 2_000) for name in ("a", "b", "c", "d")]
    volume = _volume(100_000, 39_000, *copies)  # 53,000 free and below the install's own target: 3,096 short
    monkeypatch.setattr(shutil, "disk_usage", volume)
    monkeypatch.setattr(media_store, "_REQUEST_WINDOW", 1)

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)

    details = refused.value.details
    assert details["evictable_bytes"] == 2_000 < details["shortfall_bytes"] and details["evictable_is_lower_bound"] is True
    assert details["waiting_can_help"] is None and disk_report.retry_headers(refused.value) == {}
    assert worker_here._eviction_pending(vault) is True
    worker_here._evict(vault)

    assert volume(vault).free >= 53_000 + details["shortfall_bytes"]
    assert sorted(originals.original_state(vault, path).state for path in copies) == [
        "cached", "cached", "evicted", "evicted"]


def test_a_refusal_that_cannot_count_the_evictable_copies_does_not_say_no_and_wakes_the_worker(
    vault, selected_store, monkeypatch, worker_here,
):
    """Catches a refusal that reports an unreadable count as "waiting cannot help" and wakes nothing."""
    cached = _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)
    monkeypatch.setattr(media_store, "evictable_room", lambda _vault: None)

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)

    details = refused.value.details
    assert details["evictable_bytes"] is None and details["waiting_can_help"] is None
    assert disk_report.retry_headers(refused.value) == {}
    assert worker_here._eviction_pending(vault) is True
    worker_here._evict(vault)

    assert originals.original_state(vault, cached).state == "evicted"


def test_a_refusal_with_no_worker_in_this_process_does_not_say_that_eviction_is_under_way(
    vault, selected_store, monkeypatch,
):
    """Catches "freeing space now" from a process whose request no worker takes: a media child or a runtime that is off."""
    from evermatter import media_worker

    cached = _short_of_room(vault, selected_store, monkeypatch, cached_bytes=6_000)
    media_worker._EVICTION_REQUESTS.clear()

    with pytest.raises(OpError) as refused:
        media_capacity.require_room(vault, 10)

    details, message = refused.value.details, refused.value.message
    assert details["evictable_bytes"] == 6_000 and details["waiting_can_help"] is None
    assert "freeing space now" not in message and "etry shortly" not in message
    assert f"about every {media_worker.EVICTION_INTERVAL_SECONDS:.0f} seconds" in message
    assert disk_report.retry_headers(refused.value) == {}
    assert media_worker._eviction_pending(vault) is False
    assert originals.original_state(vault, cached).state == "cached"


def test_single_request_upload_reports_vault_pressure(vault, selected_store, monkeypatch):
    _configure(selected_store, vault, upload_floor_bytes=1_000)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=4_000, used=2_995, free=1_005))
    client = _client(vault, monkeypatch)
    response = client.request("POST", "/upload", headers={"Authorization": "Bearer sekret"},
                              data={"scope": "field", "category": "samples"},
                              files={"file": ("recording.txt", b"a ten byte")})

    assert response.status_code == 503
    assert response.json()["code"] == "MEDIA_SPACE_BUSY"
    assert "byte floor" in response.json()["reason"]
    assert not list(vault.rglob("recording.txt"))


def test_a_resumable_floor_refusal_keeps_the_earlier_accepted_bytes(vault, selected_store, monkeypatch):
    from evermatter import media_capacity

    _configure(selected_store, vault, upload_floor_bytes=1_000)
    block = media_capacity._allocation_unit(vault)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=10 * block, free=5 * block))
    session, secret = upload_sessions.create(
        vault, binding="owner", length=10, sha256="a" * 64,
        target={"lane": "evidence", "filename": "recording.bin"}, max_bytes=100,
    )
    first = upload_sessions.Patch(session, 0, 5)
    first.write(b"first")
    assert first.close() == (5, False)

    # The append fits the allocated block. The stage that filing needs does not.
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=10 * block, free=1_003))
    reopened = upload_sessions.open_session(vault, session.id, secret)
    next_part = upload_sessions.Patch(reopened, 5, 5)
    try:
        with pytest.raises(upload_sessions.SessionError) as refused:
            next_part.write(b"again")
        assert refused.value.code == "MEDIA_SPACE_BUSY" and refused.value.status == 503
    finally:
        assert next_part.close() == (5, False)
    assert reopened.part.read_bytes() == b"first"


def test_resumable_commit_retries_space_pressure_without_another_upload_request(vault, selected_store, monkeypatch):
    from evermatter import media_capacity, server_transfer

    _configure(selected_store, vault, upload_floor_bytes=1_000)
    unit = media_capacity._allocation_unit(vault)
    free = [8 * unit]
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=16 * unit, free=free[0]))
    data = b"A complete original that must stay held until commit can allocate."
    target = {"lane": "evidence", "scope": "field", "category": "samples", "filename": "recording.bin"}
    session, secret = upload_sessions.create(
        vault, binding="owner", length=len(data), sha256=hashlib.sha256(data).hexdigest(), target=target, max_bytes=1024,
    )
    part = upload_sessions.Patch(session, 0, len(data))
    part.write(data)
    assert part.close() == (len(data), True)
    free[0] = 1_000
    upload_sessions.start_commit(session, partial(server_transfer.commit_session, vault))

    limit = time.monotonic() + 15
    while (observed := upload_sessions.open_session(vault, session.id, secret).view())["state"] != upload_sessions.RETRYABLE:
        assert time.monotonic() < limit, observed
        time.sleep(0.02)
    assert observed["code"] == "MEDIA_SPACE_BUSY"
    assert session.part.read_bytes() == data
    free[0] = 8 * unit

    while (observed := upload_sessions.open_session(vault, session.id, secret).view())["state"] != upload_sessions.COMMITTED:
        assert time.monotonic() < limit, observed
        time.sleep(0.02)
    assert (vault / observed["receipt"]["path"]).read_bytes() == data


@pytest.mark.parametrize("code", ["MEDIA_SPACE_BUSY", "SOURCE_DESTINATION_CHANGED"])
def test_an_expired_parked_commit_releases_space_without_another_upload(vault, selected_store, monkeypatch, code):
    from evermatter import media_capacity

    _configure(selected_store, vault, upload_floor_bytes=1_000)
    unit = media_capacity._allocation_unit(vault)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=64 * 1024**3, free=1_000 + 8 * unit))
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.02)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_MAX_SECONDS", 0.12)
    data = b"An acknowledged original parks until its session expires."
    target = {"lane": "evidence", "scope": "field", "category": "samples", "filename": "recording.bin"}
    session, _secret = upload_sessions.create(
        vault, binding="owner", length=len(data), sha256=hashlib.sha256(data).hexdigest(), target=target, max_bytes=1024,
    )
    part = upload_sessions.Patch(session, 0, len(data))
    part.write(data)
    monkeypatch.setattr(upload_sessions, "TTL_SECONDS", 1.5)
    assert part.close() == (len(data), True)
    with media_capacity.upload_room(vault) as room:
        assert room.reserved >= unit

    def busy(_part, _record):
        raise upload_sessions.CommitFailed(code, "the original remains held", retryable=True)

    upload_sessions.start_commit(session, busy)
    record = session.store / f"{session.id}.json"
    deadline = time.monotonic() + 8
    while record.exists():
        assert time.monotonic() < deadline
        time.sleep(0.025)
    assert not session.part.exists()
    with media_capacity.upload_room(vault) as room:
        assert room.reserved == 0


def test_a_reattempt_that_meets_expiry_between_its_clock_reads_still_releases_the_park(vault, selected_store, monkeypatch):
    from evermatter import media_capacity

    _configure(selected_store, vault, upload_floor_bytes=1_000)
    unit = media_capacity._allocation_unit(vault)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=64 * 1024**3, free=1_000 + 8 * unit))
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.02)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_MAX_SECONDS", 0.12)
    data = b"A reattempt reads the clock twice."
    target = {"lane": "evidence", "scope": "field", "category": "samples", "filename": "recording.bin"}
    session, _secret = upload_sessions.create(
        vault, binding="owner", length=len(data), sha256=hashlib.sha256(data).hexdigest(), target=target, max_bytes=1024,
    )
    part = upload_sessions.Patch(session, 0, len(data))
    part.write(data)
    monkeypatch.setattr(upload_sessions, "TTL_SECONDS", 1.5)
    assert part.close() == (len(data), True)
    expires = float(upload_sessions._read_record(session.store, session.id)["expires"])
    real_now, straddled = upload_sessions._now, []

    def expiry_lands_between_the_reads():
        # The timer's read still sees the park live; the commit's own read is the first to see it expired.
        now = real_now()
        if threading.current_thread().name.startswith("upload-session-reattempt") and now >= expires and not straddled:
            straddled.append(True)
            return expires - 0.001
        return now

    monkeypatch.setattr(upload_sessions, "_now", expiry_lands_between_the_reads)

    def busy(_part, _record):
        raise upload_sessions.CommitFailed("MEDIA_SPACE_BUSY", "the original remains held", retryable=True)

    upload_sessions.start_commit(session, busy)
    record = session.store / f"{session.id}.json"
    deadline = time.monotonic() + 8
    while record.exists():
        assert time.monotonic() < deadline
        time.sleep(0.025)
    assert straddled and not session.part.exists()
    with media_capacity.upload_room(vault) as room:
        assert room.reserved == 0


def test_a_commit_that_becomes_retryable_does_not_wait_for_its_expiry(vault, monkeypatch):
    monkeypatch.setattr(upload_sessions, "TTL_SECONDS", 5)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 0.03)
    data = b"A complete original survives a change in the reason its commit waits."
    digest = hashlib.sha256(data).hexdigest()
    target = {"lane": "evidence", "scope": "field", "category": "samples", "filename": "recording.bin"}
    session, secret = upload_sessions.create(
        vault, binding="owner", length=len(data), sha256=digest, target=target, max_bytes=1024,
    )
    part = upload_sessions.Patch(session, 0, len(data))
    part.write(data)
    assert part.close() == (len(data), True)
    failures = iter(("SOURCE_DESTINATION_CHANGED", "MEDIA_SPACE_BUSY"))

    def commit(held, _record):
        if code := next(failures, None):
            raise upload_sessions.CommitFailed(code, "the original remains held", retryable=True)
        return {"hash": hashlib.sha256(held.read_bytes()).hexdigest()}

    upload_sessions.start_commit(session, commit)
    deadline = time.monotonic() + 3
    while upload_sessions._running(session.id).reattempt is None:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    parked = upload_sessions.open_session(vault, session.id, secret)
    assert parked.record["code"] == "SOURCE_DESTINATION_CHANGED"
    upload_sessions.start_commit(parked, commit)
    while (observed := upload_sessions.open_session(vault, session.id, secret).view())["state"] != upload_sessions.COMMITTED:
        assert time.monotonic() < deadline, observed
        time.sleep(0.01)
    assert observed["receipt"] == {"hash": digest}


def test_a_new_owner_floor_applies_to_the_next_chunk_of_an_open_stage(vault, local_store, monkeypatch):
    from evermatter import media_capacity

    _store, path = local_store
    floor = 1024**2
    unit = media_capacity._allocation_unit(vault)

    def set_hard_floor(value):
        document = json.loads(path.read_text(encoding="utf-8"))
        document["vaults"][str(vault)]["small_save_floor_bytes"] = value
        path.write_text(json.dumps(document), encoding="utf-8")

    set_hard_floor(1)  # a floor that stops nothing on this invented volume: the owner has not set a real one yet
    assert media_capacity.upload_floor(vault) is None
    free = [floor * 3]
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=8 * floor, free=free[0]))

    class PartInterruptedByPolicy(io.BytesIO):
        def read(self, _length):
            if self.tell() == unit:
                set_hard_floor(floor)
                free[0] = floor
            return super().read(unit)

    stream = PartInterruptedByPolicy(b"a" * unit + b"b" * unit)
    with pytest.raises(OpError, match="floor") as refused:
        with upload_stage.stage(vault, stream, limit=2 * unit, too_large=ValueError):
            pytest.fail("the open stage consumed space protected by the newly set floor")
    assert refused.value.code == "MEDIA_SPACE_BUSY"
    assert not list(upload_stage.stage_root(vault).glob("*.part"))


def test_an_old_policy_inventory_failure_keeps_the_current_measurement(vault, local_store, monkeypatch):
    _store, path = local_store
    inventory = media_store._physical_drain_census

    def obsolete_attempt(root, _conn, **_census):
        document = json.loads(path.read_bytes())
        document["vaults"][str(vault)]["upload_floor_bytes"] = 0
        path.write_text(json.dumps(document), encoding="utf-8")
        with monkeypatch.context() as current_policy:
            current_policy.setattr(media_store, "_physical_drain_census", inventory)
            assert media_store.drain_census(root, inventory_only=True) == (0, 0)
        raise ValueError("the earlier policy's inventory lost its binding frontier")

    monkeypatch.setattr(media_store, "_physical_drain_census", obsolete_attempt)
    with pytest.raises(media_store.MediaStoreError, match="MEDIA_CENSUS_UNKNOWN"):
        media_store.drain_census(vault, inventory_only=True)
    config = originals.configuration(vault)
    with closing(media_jobs.MediaJobStore(vault)._connect(readonly=True)) as conn:
        status = media_store.personal_eviction_status(conn, config)
    assert status["inventory_state"] == "complete" and status["local"] == {"count": 0, "bytes": 0}


@pytest.mark.parametrize("pooled", [False, True])
def test_a_complete_upload_keeps_its_commit_room_when_an_original_hydrates(vault, selected_store, monkeypatch, pooled):
    from evermatter import media_capacity, server_transfer

    if pooled:
        monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
        original_pool.enable(vault)
    with library_scope():
        filed = preserve.preserve_stream(vault, scope="field", category="samples", filename="stored.bin",
                                         stream=io.BytesIO(b"encrypted and recoverable"))
    original = vault / filed.path
    assert _offload(vault, original) is not None
    if pooled:
        assert media_bindings.rebuild(vault)
    media_replicas.confirm_key_export(vault)
    assert media_store.evict(vault, original)

    _configure(selected_store, vault, upload_floor_bytes=1_000)
    unit = media_capacity._allocation_unit(vault)
    free = [8 * unit]
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=16 * unit, free=free[0]))
    data = b"The pending upload owns space for its stages."
    target = {"lane": "evidence", "scope": "field", "category": "samples", "filename": "pending.bin"}
    session, secret = upload_sessions.create(
        vault, binding="owner", length=len(data), sha256=hashlib.sha256(data).hexdigest(), target=target, max_bytes=1024,
    )
    part = upload_sessions.Patch(session, 0, len(data))
    part.write(data)
    assert part.close() == (len(data), True)
    free[0] = 1_000 + unit * upload_sessions.commit_copy_count(vault, target)
    with pytest.raises(media_store.MediaStoreError, match="MEDIA_STORE_BUSY"):
        with media_store.open_original(vault, original):
            pytest.fail("hydration spent the upload's commit credit")

    assert originals.original_state(vault, original).state == "evicted"
    upload_sessions.start_commit(session, partial(server_transfer.commit_session, vault))
    limit = time.monotonic() + 15
    while (session.part.exists()
           or upload_sessions.open_session(vault, session.id, secret).view()["state"] != upload_sessions.COMMITTED):
        assert time.monotonic() < limit
        time.sleep(0.02)
    with media_store.open_original(vault, original, physical=True) as reopened:
        assert reopened.stream.read() == b"encrypted and recoverable"


@pytest.mark.parametrize("has_replica", [False, True])
def test_enabling_a_different_store_respects_the_canonical_replica_role(vault, local_store, tmp_path, has_replica):
    primary, path = local_store
    other = tmp_path / "secondary"
    other.mkdir()
    marker = media_store.write_store_marker(other, "secondary")
    media_replicas.record_store_id(vault, "secondary", marker)
    document = json.loads(path.read_bytes())
    config = document["vaults"][str(vault)]
    descriptor = {"failure_domain": "disk", "retrieval_class": originals.IMMEDIATE, "head_recomputes": True}
    config["stores"] = [{"name": primary, **descriptor}, {
        "name": "secondary", "adapter": "filesystem", "root": str(other), **descriptor,
    }]
    config["max_object_bytes"] = 1_000
    path.write_text(json.dumps(document), encoding="utf-8")
    before = path.read_bytes()
    if has_replica:
        original = _stored(vault, "recordings")
        media_store.replicate(vault, original, "secondary")
        with closing(media_jobs.MediaJobStore(vault)._connect()) as conn, conn:
            conn.execute("DELETE FROM media_replicas WHERE store = 'secondary'")
        with pytest.raises(media_store.MediaStoreError, match="already holds a replica"):
            personal_eviction.enable(vault, "secondary", free_bytes=2**30)
        assert path.read_bytes() == before
    else:
        personal_eviction.enable(vault, "secondary", free_bytes=2**30)
        updated = originals.configuration(vault)
        assert updated["store"] == "secondary" and updated["root"] == str(other)
        assert "max_object_bytes" not in updated
        assert originals.store_entry(updated, primary).connection["max_object_bytes"] == 1_000


def test_owner_status_counts_bound_objects_and_reports_the_actual_wait(vault, local_store, monkeypatch):
    store, path = local_store
    document = json.loads(path.read_bytes())
    document["vaults"][str(vault)].update(key_version="2", enabled=False)
    path.write_text(json.dumps(document), encoding="utf-8")
    resident = _stored(vault, "resident", b"resident bytes")
    personal_eviction.enable(vault, store, free_bytes=2**30, minimum_idle_seconds=0, eviction_settle_seconds=0)
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(vault)
    content = b"one physical copy, two filings"
    with library_scope():
        first = preserve.preserve_stream(vault, scope="field", category="samples", filename="first.txt",
                                         stream=io.BytesIO(content))
        second = preserve.preserve_stream(vault, scope="field", category="samples", filename="second.txt",
                                          stream=io.BytesIO(content))
    for filed in (first, second):
        assert media_store.offload(vault, vault / filed.path) is not None
    assert media_bindings.rebuild(vault)
    media_replicas.rebuild(vault)
    volume = shutil.disk_usage(vault)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=volume.total, used=volume.total - 1, free=1))

    assert media_store.evict_to_target(vault) == 0
    media_store.drain_tick(vault, claimable=lambda: None)

    def no_vault_walk(*_args, **_kwargs):
        pytest.fail("owner status opened the vault inventory")

    monkeypatch.setattr(media_store, "bound_originals", no_vault_walk)
    status = media_replicas.status(vault)["eviction"]
    assert status["unit"] == "physical_objects"
    assert status["local"] == {"count": 2, "bytes": len(content) + resident.stat().st_size}
    assert status["evicted"] == {"count": 0, "bytes": 0}
    assert status["observed_at"] is not None
    assert status["waiting"] == "key_not_exported"


def test_inventory_keeps_its_last_complete_count_when_a_shared_filing_cannot_be_read(
    vault, local_store, monkeypatch,
):
    store, _ = local_store
    personal_eviction.enable(vault, store, free_bytes=2**30, eviction_settle_seconds=0)
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(vault)
    content = b"two bindings to one recoverable physical original"
    with library_scope():
        first = preserve.preserve_stream(vault, scope="field", category="samples", filename="first.txt",
                                         stream=io.BytesIO(content))
        second = preserve.preserve_stream(vault, scope="field", category="samples", filename="second.txt",
                                          stream=io.BytesIO(content))
    for filed in (first, second):
        assert media_store.offload(vault, vault / filed.path) is not None
    assert media_bindings.rebuild(vault)
    media_replicas.confirm_key_export(vault, "1")
    assert media_store.evict(vault, vault / first.path)
    media_replicas.rebuild(vault)
    assert media_store.drain_census(vault, inventory_only=True) == (1, len(content))
    complete = media_replicas.status(vault)["eviction"]

    companion = vault / second.sidecar_path
    fields, body, _ = vault_files.parse_frontmatter(companion.read_text(encoding="utf-8"), custody=True)
    fields["stored_object"] = "not a stored object"  # the walk can no longer read this filing's custody
    companion.write_text(
        vault_files.render_frontmatter_document(vault_files.serialize_frontmatter(fields), body), encoding="utf-8",
    )
    with pytest.raises(media_store.MediaStoreError, match="MEDIA_CENSUS_UNKNOWN"):
        media_store.drain_census(vault, inventory_only=True)

    failed = media_replicas.status(vault)["eviction"]
    assert failed["inventory_state"] == "failed"
    assert failed["inventory_attempted_at"] > complete["inventory_attempted_at"]
    assert failed["observed_at"] == complete["observed_at"]
    assert failed["local"] == complete["local"] == {"count": 0, "bytes": 0}
    assert failed["evicted"] == complete["evicted"] == {"count": 1, "bytes": len(content)}


def test_first_declaration_cannot_claim_a_replacement_directory(vault, selected_store, monkeypatch):
    values, config = selected_store
    root = Path(values["root"])
    initial = root.with_name("detached-store")
    (root / media_store.STORE_MARKER).unlink()
    # Both test names are on the test device. The subsequent directory exchange is real.
    monkeypatch.setattr(media_store, "_require_distinct_device", lambda *_: None)

    def disconnect(_vault, _store):
        root.rename(initial)
        root.mkdir()
        return False

    monkeypatch.setattr(media_bindings, "store_is_bound", disconnect)
    assert config.is_file()
    with pytest.raises(media_store.MediaStoreError, match="MEDIA_STORE_UNAVAILABLE"):
        media_store.declare_store(vault, values["store"])

    assert initial.is_dir()
    assert not (root / media_store.STORE_MARKER).exists()
    assert media_replicas.declared_store_id(vault, values["store"]) is None
