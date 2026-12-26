"""The audio read's excerpt: a ranged download claim, its mint from the recorded identity, and its FLAC fetch (D6).

The signed claim is a credential, so each claim test names the forgery or confusion it stops. Tests marked
`frame_codecs` encode generated signals with PyAV (`--extra frame-codecs -m frame_codecs`) and go through the real
`/upload` and `/download` routes.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import numpy as np
import pytest
from test_audio_read import _second_of, _stepped, _write
from test_held_original_download import _Reads
from test_media_store import selected_store as selected_store

from evermatter import artifact_recovery, commands, download_links, upload_tokens
from evermatter.governance.principal import owner_principal, request_scope

codecs = pytest.mark.frame_codecs
SIGNING = "private-authority"
DEPLOYMENT = "d" * 64
DESCRIPTOR = {"path": "Archive/a.flac", "sha256": "a" * 64, "size": 10, "file_name": "a.flac",
              "mime_type": "audio/flac", "mime_type_source": "stored"}
CAP = 60.0


def _signed(payload: dict, *, delivery: str = upload_tokens.ARTIFACT_HTTPS, exp: int = 4_000_000_000) -> str:
    """A claim validly signed with the deployment's root, holding whatever `payload` an attacker or a bug puts in it."""
    claim = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode().hex()
    message = f"exomem.artifact-recovery/v4\0{delivery}\0{exp}\0{claim}"
    return f"v4.{exp}.{claim}.{hmac.new(SIGNING.encode(), message.encode(), hashlib.sha256).hexdigest()}"


def _payload(**extra) -> dict:
    from dataclasses import asdict

    return {"principal": asdict(owner_principal(surface="mcp")), "artifact": dict(DESCRIPTOR),
            "deployment": DEPLOYMENT, **extra}


@pytest.fixture
def whole_file_check(monkeypatch, tmp_path):
    """The check every whole-file route calls, signed and deployed as this file's grants are."""
    monkeypatch.setattr(artifact_recovery, "signing_root", lambda: SIGNING)
    monkeypatch.setattr(artifact_recovery, "deployment", lambda root: DEPLOYMENT)

    def check(token: str, delivery: str = upload_tokens.ARTIFACT_HTTPS):
        try:
            return artifact_recovery.claim(tmp_path, token, delivery=delivery)
        except artifact_recovery.RecoveryUnavailable:
            return None

    return check


def _ranged(token: str):
    return upload_tokens.artifact_range_claim(token, SIGNING, deployment=DEPLOYMENT,
                                              delivery=upload_tokens.ARTIFACT_HTTPS, range_cap=CAP)


# ---------------- the claim check ----------------


@pytest.mark.parametrize("delivery", [upload_tokens.ARTIFACT_HTTPS, upload_tokens.ARTIFACT_NATIVE])
def test_a_ranged_claim_is_refused_by_every_whole_file_check(delivery, whole_file_check) -> None:
    """Confusion stopped: an excerpt grant replayed on the whole-file download or the native resource read, which
    would hand over the whole original for a link that promised 30 seconds."""
    token, _ = upload_tokens.mint_artifact(SIGNING, owner_principal(surface="mcp"), dict(DESCRIPTOR),
                                           deployment=DEPLOYMENT, delivery=delivery, time_range=(600.0, 630.0))

    assert whole_file_check(token, delivery) is None
    if delivery == upload_tokens.ARTIFACT_HTTPS:
        descriptor, _, _, time_range = _ranged(token)
        assert descriptor == DESCRIPTOR and time_range == (600.0, 630.0)


def test_a_claim_without_a_range_still_names_the_whole_original(whole_file_check) -> None:
    """Regression stopped: the range key breaking every download link minted the way `download_files` mints it."""
    token, _ = upload_tokens.mint_artifact(SIGNING, owner_principal(surface="mcp"), dict(DESCRIPTOR),
                                           deployment=DEPLOYMENT, delivery=upload_tokens.ARTIFACT_HTTPS)

    assert whole_file_check(token)[0] == DESCRIPTOR
    assert _ranged(token)[3] is None


@pytest.mark.parametrize("value", [
    pytest.param(["NaN", 1.0], id="a string"),
    pytest.param([float("nan"), 10.0], id="NaN, which JSON parses"),
    pytest.param([0.0, float("inf")], id="Infinity, which JSON parses"),
    pytest.param([True, 10.0], id="a boolean, which Python counts as an int"),
    pytest.param([-1.0, 10.0], id="a start below 0"),
    pytest.param([10.0, 10.0], id="an end at its start"),
    pytest.param([10.0, 5.0], id="an end before its start"),
    pytest.param([0.0, CAP + 0.001], id="longer than the cap"),
    pytest.param([0.0, 10.0, 20.0], id="three numbers"),
    pytest.param({"start": 0.0, "end": 10.0}, id="an object"),
])
def test_a_signed_range_that_no_excerpt_could_have_is_refused(value) -> None:
    """Forgery stopped: a claim signed by a key holder or a buggy mint that asks the fetch to decode without bound,
    from a negative time, or a range that cannot exist."""
    assert _ranged(_signed(_payload(range=value))) is None


@pytest.mark.parametrize("extra", [{"scope": "all"}, {"range": [0.0, 10.0], "scope": "all"}],
                         ids=["unexpected key", "unexpected key beside a range"])
def test_a_claim_with_any_other_unexpected_key_is_still_refused(extra, whole_file_check) -> None:
    """Forgery stopped: a key that a later reader might honour slipping past the check because `range` is allowed."""
    token = _signed(_payload(**extra))

    assert whole_file_check(token) is None
    assert _ranged(token) is None


def test_the_artifact_descriptor_keeps_its_key_set() -> None:
    """Confusion stopped: the range written into the descriptor, which the transfer route compares key for key."""
    token = _signed({**_payload(), "artifact": {**DESCRIPTOR, "range": [0.0, 10.0]}})

    assert _ranged(token) is None


# ---------------- the mint and the fetch ----------------


def _served(vault, monkeypatch, **env):
    from test_upload_endpoint import _client

    settings = {"EVERMATTER_UPLOAD_TOKEN": "transport-secret", "EVERMATTER_JWT_SIGNING_KEY": SIGNING,
                "EVERMATTER_BASE_URL": "https://archive.example", **env}
    return _client(vault, monkeypatch, **{key: value for key, value in settings.items() if value is not None})


def _upload(client, tmp_path: Path, name: str = "steps.flac", seconds: int = 12, rate: int = 8000) -> str:
    """File a stepped tone through `/upload`; returns its vault path."""
    (tmp_path / "Knowledge Base/Sources").mkdir(parents=True, exist_ok=True)
    encoded = tmp_path / _write(tmp_path, name, _stepped(seconds, rate), rate)
    stored = client.post("/upload", files={"file": (name, encoded.read_bytes(), "audio/flac")},
                         data={"scope": "Archive", "category": "Recordings"},
                         headers={"authorization": "Bearer transport-secret"})
    assert stored.status_code == 201, stored.text
    return stored.json()["path"]


def _read(vault, path: str, **arguments) -> dict:
    with request_scope(owner_principal(surface="mcp")):
        return commands.op_read_media(vault, media="audio", path=path, **arguments).structured_content


def _files(vault) -> set[str]:
    return {item.relative_to(vault).as_posix() for item in Path(vault).rglob("*") if item.is_file()}


def _flac(body: bytes):
    import av

    with av.open(io.BytesIO(body)) as container:
        stream = container.streams.audio[0]
        assert stream.codec_context.name == "flac"
        frames = [frame.to_ndarray() for frame in container.decode(stream)]
        return np.concatenate(frames, axis=1).astype(np.float64) / 2**31, stream.codec_context.sample_rate


@codecs
def test_an_excerpt_link_fetches_flac_of_the_effective_range_and_files_nothing(vault, monkeypatch, tmp_path) -> None:
    """Defect: the link serves the whole original, the wrong seconds, a lossy re-encode, inline bytes, or a file
    that appears in the vault."""
    client = _served(vault, monkeypatch)
    monkeypatch.setattr(download_links, "_serving", True)  # as `serve()` marks the process that serves /download
    path = _upload(client, tmp_path)

    meta = _read(vault, path, start_sec=3.0, end_sec=6.0)
    excerpt = meta["excerpt"]
    assert excerpt["status"] == "available" and excerpt["mime_type"] == "audio/flac"
    url = urlsplit(excerpt["url"])
    assert url.scheme == "https" and url.path == "/download"
    # The serving process names the ranged claim by a short id, exactly as it names a whole-file grant.
    assert download_links.ID_PATTERN.fullmatch(parse_qs(url.query)["grant"][0])
    before = _files(vault)

    fetched = client.get(excerpt["url"])

    assert fetched.status_code == 200, fetched.text
    assert fetched.headers["content-type"] == "audio/flac"
    assert unquote(fetched.headers["content-disposition"].split("''", 1)[1]) == "steps 3.000-6.000s.flac"
    assert fetched.headers["cross-origin-resource-policy"] == "cross-origin"
    assert fetched.headers["cache-control"] == "no-store"
    samples, rate = _flac(fetched.content)
    assert abs(samples.shape[1] / rate - 3.0) < 0.01
    # Each second of the excerpt sounds like the second of the recording it claims to be.
    assert [_second_of(samples[0, at * rate + rate // 5:(at + 1) * rate], rate) for at in range(3)] == [3, 4, 5]
    assert _files(vault) == before


@codecs
def test_the_mint_names_the_recorded_identity_and_reads_no_byte_of_the_original(vault, monkeypatch, tmp_path) -> None:
    """Defect: a mint that re-hashes or stages a long recording on every audio read, or names other bytes than the
    ones the companion records."""
    from evermatter import vault as vault_module

    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    original = vault / path
    companion, metadata = artifact_recovery._companion(vault, path)
    reads = _Reads(monkeypatch, original)

    with request_scope(owner_principal(surface="mcp")):
        link = artifact_recovery.prepare_excerpt(vault, path, (0.0, 5.0))

    assert reads.total == 0
    grant = download_links.expand(parse_qs(urlsplit(link["url"]).query)["grant"][0])
    descriptor, _, _, time_range = artifact_recovery.excerpt_claim(vault, grant)
    assert (descriptor["sha256"], descriptor["size"]) == (metadata["binary_sha256"], metadata["binary_size"])
    assert time_range == (0.0, 5.0)
    assert vault_module.parse_frontmatter((vault / companion).read_text())[0]["binary_sha256"] == descriptor["sha256"]


@codecs
def test_a_fetch_whose_original_no_longer_matches_its_identity_refuses_before_decoding(
        vault, monkeypatch, tmp_path) -> None:
    """Defect: an excerpt of bytes that were swapped after the link was given, decoded and sent as the recording."""
    from evermatter import audio_read

    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    url = _read(vault, path, start_sec=0.0, end_sec=4.0)["excerpt"]["url"]
    original = vault / path
    swapped = bytearray(original.read_bytes())
    swapped[-1] ^= 0xFF
    original.write_bytes(bytes(swapped))
    decodes = []
    real = audio_read.decode_range
    monkeypatch.setattr(audio_read, "decode_range", lambda *args, **kwargs: decodes.append(args) or real(*args, **kwargs))

    fetched = client.get(url)

    assert fetched.status_code == 404 and fetched.json()["code"] == "ORIGINAL_UNAVAILABLE"
    assert decodes == []


@codecs
@pytest.mark.parametrize(("env", "reason"), [
    ({"EVERMATTER_JWT_SIGNING_KEY": None, "EVERMATTER_UPLOAD_TOKEN": None}, artifact_recovery.NO_SIGNING_REASON),
    ({"EVERMATTER_BASE_URL": "http://archive.example"}, artifact_recovery.NO_HTTPS_REASON),
], ids=["no signing root", "no https"])
def test_a_deployment_that_cannot_mint_keeps_the_measurement_and_says_why(vault, monkeypatch, tmp_path, env,
                                                                         reason) -> None:
    """Defect: the whole audio read failing for want of a link, or a missing link with no reason the agent can
    repeat."""
    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    for key, value in env.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    meta = _read(vault, path, start_sec=0.0, end_sec=4.0)

    assert meta["excerpt"] == {"status": "unavailable", "reason": reason}
    assert meta["bands"] and meta["levels"]["rms_dbfs"]
    assert "No excerpt link" in meta["outcome"]


@codecs
def test_a_link_whose_issuer_lost_access_is_refused(vault, monkeypatch, tmp_path) -> None:
    """Defect: a link that keeps working after the access of the caller who asked for it no longer covers the
    recording; the fetch decides under the issuer's live authority."""
    from test_governance_egress import _external, _reset_governance_caches, write_rule, write_scope

    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    write_scope(vault, paths=path.removeprefix("Knowledge Base/"))
    write_rule(vault, ceiling=6)
    _reset_governance_caches()
    with request_scope(_external()):
        url = commands.op_read_media(vault, media="audio", path=path).structured_content["excerpt"]["url"]
    write_rule(vault, ceiling=5)
    _reset_governance_caches()

    fetched = client.get(url)

    assert fetched.status_code == 404 and fetched.json()["code"] == "ORIGINAL_UNAVAILABLE"


@codecs
def test_access_withdrawn_during_the_last_session_check_sends_no_audio(vault, monkeypatch, tmp_path) -> None:
    """Defect: the fetch checking release, then awaiting the session check, then sending, so a release withdrawn
    during that await still gets the audio."""
    from test_governance_egress import _external, _reset_governance_caches, write_rule, write_scope

    from evermatter import auth_sessions

    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    write_scope(vault, paths=path.removeprefix("Knowledge Base/"))
    write_rule(vault, ceiling=6)
    _reset_governance_caches()
    with request_scope(_external()):
        url = commands.op_read_media(vault, media="audio", path=path).structured_content["excerpt"]["url"]
    checks = []
    actual = auth_sessions.origin_session_active

    async def withdrawn_on_the_last_check(who):
        checks.append(who)
        if len(checks) == 2:  # the check after the range decoded
            write_rule(vault, ceiling=5)
            _reset_governance_caches()
        return await actual(who)

    monkeypatch.setattr(auth_sessions, "origin_session_active", withdrawn_on_the_last_check)

    fetched = client.get(url)

    assert len(checks) >= 2
    assert fetched.status_code == 404 and fetched.json()["code"] == "ORIGINAL_UNAVAILABLE"


@codecs
def test_a_link_whose_issuer_lost_access_starts_no_restore_of_an_evicted_recording(vault, selected_store, monkeypatch,
                                                                                  tmp_path) -> None:
    """Defect: a link whose holder lost access still setting a restore of the evicted original going."""
    import threading

    from test_governance_egress import _external, _reset_governance_caches, write_rule, write_scope
    from test_media_store import _offload

    from evermatter import media_store

    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    write_scope(vault, paths=path.removeprefix("Knowledge Base/"))
    write_rule(vault, ceiling=6)
    _reset_governance_caches()
    with request_scope(_external()):
        url = commands.op_read_media(vault, media="audio", path=path).structured_content["excerpt"]["url"]
    with request_scope(owner_principal(surface="mcp")):
        _offload(vault, vault / path)
        assert media_store.evict(vault, vault / path)
    write_rule(vault, ceiling=5)
    _reset_governance_caches()

    fetched = client.get(url)

    assert fetched.status_code == 404 and fetched.json()["code"] == "ORIGINAL_UNAVAILABLE"
    assert not [thread for thread in threading.enumerate() if thread.name == "media-background-restore"]


@codecs
def test_a_fetch_while_the_download_slots_are_taken_answers_excerpt_busy_at_once(vault, monkeypatch, tmp_path) -> None:
    """Defect: a second fetch waiting on a slot until its request dies, or answering that the original is gone."""
    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    other = _upload(client, tmp_path, name="other.flac", seconds=3)
    url = _read(vault, path, start_sec=0.0, end_sec=2.0)["excerpt"]["url"]
    who = owner_principal(surface="mcp")

    with artifact_recovery.stage(vault, other, who), artifact_recovery.stage(vault, other, who):
        fetched = client.get(url)

    assert fetched.status_code == 503 and fetched.json()["code"] == "EXCERPT_BUSY"
    assert int(fetched.headers["retry-after"]) > 0
    assert client.get(url).status_code == 200


@codecs
def test_a_fetch_of_an_evicted_original_answers_restoring_and_restores_it(vault, selected_store, monkeypatch,
                                                                         tmp_path) -> None:
    """Defect: a link opened after its recording was evicted restoring the whole file inside the request, or
    answering that the original is gone."""
    import threading
    import time

    from test_media_store import _offload

    from evermatter import media_restore, media_store

    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    url = _read(vault, path, start_sec=0.0, end_sec=2.0)["excerpt"]["url"]
    _offload(vault, vault / path)
    assert media_store.evict(vault, vault / path)

    started = time.monotonic()
    fetched = client.get(url)

    assert time.monotonic() - started <= 2.0
    assert fetched.status_code == 503, fetched.text
    assert fetched.json()["code"] == media_restore.RESTORING_CODE
    assert int(fetched.headers["retry-after"]) > 0
    for thread in [item for item in threading.enumerate() if item.name == "media-background-restore"]:
        thread.join(30)
    restored = client.get(url)
    assert restored.status_code == 200 and restored.headers["content-type"] == "audio/flac"


@codecs
def test_a_fetch_with_no_room_to_restore_answers_space_busy_not_a_server_error(vault, selected_store, monkeypatch,
                                                                              tmp_path) -> None:
    """Defect: a link opened while the disk has no room to restore its evicted recording failing with an internal
    server error, so the person cannot tell that waiting helps."""
    import shutil

    from test_media_store import _configure, _offload, _volume

    from evermatter import media_store

    client = _served(vault, monkeypatch)
    path = _upload(client, tmp_path)
    url = _read(vault, path, start_sec=0.0, end_sec=2.0)["excerpt"]["url"]
    _offload(vault, vault / path)
    assert media_store.evict(vault, vault / path)
    gib = 1 << 30
    _configure(selected_store, vault, upload_floor_bytes=8 * gib, small_save_floor_bytes=2 * gib, small_save_bytes=0)
    monkeypatch.setattr(shutil, "disk_usage", _volume(1 << 42, (1 << 42) - 4 * gib))

    fetched = client.get(url)

    assert fetched.status_code == 503, fetched.text
    assert fetched.json()["code"] == "MEDIA_SPACE_BUSY"
    # Nothing here can be evicted, so waiting cannot help and the answer asks for no retry.
    assert "retry-after" not in fetched.headers


@pytest.fixture
def deferred_recording(
        vault, source_schema, selected_store, monkeypatch, tmp_path):
    from test_governance_egress import _external
    from test_media_store import _offload

    from evermatter import add, media_store, writer_lease

    client = _served(vault, monkeypatch)
    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", '{"enabled_systems":["archive"]}')
    (tmp_path / "Knowledge Base/Sources").mkdir(parents=True, exist_ok=True)
    recording = tmp_path / _write(tmp_path, "steps.flac", _stepped(3, 8000), 8000)
    with request_scope(owner_principal(surface="mcp")), writer_lease.active_manager().mutation_guard(vault):
        saved = add.add(vault, source_schema, title="Field recording", content="", source_type="session",
            artifact=add.SourceArtifact(io.BytesIO(recording.read_bytes()), "steps.flac", "audio/flac"),
            source_identity={"system": "archive", "record_id": "recording", "revision": "one"})
    path = saved.artifact_path

    with request_scope(_external()):
        excerpt = commands.op_read_media(vault, media="audio", path=path).structured_content["excerpt"]["url"]
        whole = commands.op_transfer_artifact(vault, operation="download", artifact=path)["deliveries"]["https"]["url"]
    with request_scope(owner_principal(surface="mcp")):
        _offload(vault, vault / path)
        assert media_store.evict(vault, vault / path)

    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    return client, path, whole, excerpt


@codecs
def test_issued_links_only_report_read_only_restore_while_the_caller_can_download(vault, deferred_recording, monkeypatch):
    from test_governance_egress import _reset_governance_caches, write_rule, write_scope

    client, path, whole, excerpt = deferred_recording
    for url in (whole, excerpt):
        response = client.get(url)
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "MEDIA_RESTORE_READ_ONLY" and "retry-after" not in response.headers

    from types import SimpleNamespace

    from evermatter import auth_sessions, source_original_custody

    original = source_original_custody.require_restorable
    for url in (whole, excerpt):
        for loss in ("session", "link"):
            with monkeypatch.context() as during:
                async def revoked(who):
                    return False

                def revoke(*args, loss=loss, **kwargs):
                    if loss == "session":
                        during.setattr(auth_sessions, "origin_session_active", revoked)
                    else:
                        during.setattr(upload_tokens, "time", SimpleNamespace(time=lambda: 10**12))
                    return original(*args, **kwargs)

                during.setattr(source_original_custody, "require_restorable", revoke)
                response = client.get(url)
                assert response.status_code == 404 and response.json()["code"] == "ORIGINAL_UNAVAILABLE"

    write_scope(vault, paths=path.removeprefix("Knowledge Base/"))
    write_rule(vault, ceiling=5)
    _reset_governance_caches()
    for url in (whole, excerpt):
        response = client.get(url)
        assert response.status_code == 404 and response.json()["code"] == "ORIGINAL_UNAVAILABLE"
    assert not (vault / path).exists()


@codecs
def test_direct_restore_notice_rechecks_an_expiring_download_credential(deferred_recording, monkeypatch):
    from types import SimpleNamespace

    from evermatter import auth_sessions

    client, path, _, _ = deferred_recording
    token = upload_tokens.mint_bound("transport-secret", audience="owner")
    direct = {"params": {"path": path}, "headers": {"Authorization": f"Bearer {token}"}}
    assert client.get("/download", **direct).status_code == 409

    async def expire(who):
        monkeypatch.setattr(upload_tokens, "time", SimpleNamespace(time=lambda: 10**12))
        return True

    monkeypatch.setattr(auth_sessions, "origin_session_active", expire)
    assert client.get("/download", **direct).status_code == 401


@codecs
def test_a_legacy_companion_page_of_a_deferred_original_answers_read_only_not_missing(deferred_recording):
    # The page exists; its download pins the evicted original, so "path does not exist" would be false.
    client, path, _, _ = deferred_recording
    token = upload_tokens.mint_bound("transport-secret", audience="owner")
    response = client.get("/download", params={"path": f"{path}.md"}, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 409 and response.json()["code"] == "MEDIA_RESTORE_READ_ONLY"


@codecs
def test_a_direct_download_sends_no_bytes_once_its_credential_expires_mid_request(vault, deferred_recording,
                                                                                 monkeypatch):
    from types import SimpleNamespace

    from evermatter import auth_sessions

    client, path, _, _ = deferred_recording
    page = next(item for item in (vault / path).parent.iterdir() if item.name != f"{Path(path).name}.md")
    token = upload_tokens.mint_bound("transport-secret", audience="owner")
    direct = {"params": {"path": page.relative_to(vault).as_posix()}, "headers": {"Authorization": f"Bearer {token}"}}
    assert client.get("/download", **direct).status_code == 200

    calls = []

    async def expire_on_the_second_check(who):
        calls.append(who)
        if len(calls) == 2:
            monkeypatch.setattr(upload_tokens, "time", SimpleNamespace(time=lambda: 10**12))
        return True

    monkeypatch.setattr(auth_sessions, "origin_session_active", expire_on_the_second_check)
    assert client.get("/download", **direct).status_code == 401


@codecs
def test_restore_notice_holds_when_the_vault_path_runs_through_a_symlink(vault, deferred_recording, tmp_path):
    # The service takes its vault path as configured, unresolved, so a symlinked parent reaches the notice as given.
    from evermatter import artifact_recovery, media_store

    _, path, _, _ = deferred_recording
    linked = tmp_path / "linked-parent"
    linked.symlink_to(vault.parent, target_is_directory=True)
    owner = owner_principal(surface="mcp")
    for root in (vault, linked / vault.name):
        notice = artifact_recovery.restore_notice(root, path, owner)
        assert isinstance(notice, media_store.RestoreReadOnly), root


@codecs
@pytest.mark.parametrize("loss", ["policy", "exclusion"])
@pytest.mark.parametrize("ranged", [False, True])
def test_restore_notice_rechecks_release_after_the_session_wait(vault, deferred_recording, monkeypatch, loss, ranged):
    from test_governance_egress import _reset_governance_caches, write_rule, write_scope

    from evermatter import auth_sessions

    client, path, whole, excerpt = deferred_recording
    checks = []

    async def withdraw(who):
        checks.append(who)
        if len(checks) == 2:
            if loss == "policy":
                write_scope(vault, paths=path.removeprefix("Knowledge Base/"))
                write_rule(vault, ceiling=5)
                _reset_governance_caches()
            else:
                (vault / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Sources\n")
        return True

    monkeypatch.setattr(auth_sessions, "origin_session_active", withdraw)
    response = client.get(excerpt if ranged else whole)
    assert len(checks) == 2
    assert response.status_code == 404 and response.json()["code"] == "ORIGINAL_UNAVAILABLE"
