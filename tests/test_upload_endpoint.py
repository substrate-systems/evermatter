"""/upload endpoint — out-of-band binary upload straight into Evidence/.

Drives the real FastMCP ASGI app through HTTPX's in-process ASGI transport
(no pytest-asyncio dependency). `load_dotenv` is neutralized so the repo
`.env` can't clobber the per-test fixture vault.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from held_boundary import held_boundary
from test_agent_upload_handoff import upload_env  # noqa: F401 - a fixture

from evermatter import server


@pytest.fixture(autouse=True)
def _isolated_writer_state(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-state"))


class _ASGIClient:
    """Synchronous test facade without Starlette's Python 3.14 portal deadlock."""

    def __init__(self, app) -> None:
        self.app = app

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(send())

    def get(self, path: str, **kwargs) -> httpx.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs) -> httpx.Response:
        return self.request("POST", path, **kwargs)


def _client(vault, monkeypatch: pytest.MonkeyPatch, **env: str) -> _ASGIClient:
    from evermatter import server_transfer

    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)

    # Python 3.14 currently deadlocks both Starlette's TestClient portal and its
    # AnyIO worker-return path. ASGITransport plus an inline threadpool seam keeps
    # the route contract exact; concurrent tests still run requests in real threads.
    async def inline_threadpool(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(server_transfer, "run_in_threadpool", inline_threadpool)
    # Hermeticity: the /upload route is gated by these env vars, and a developer's
    # ambient shell may already have them set (the author's deployment box does).
    # Clear them first so a test that doesn't pass one sees the "disabled" default
    # instead of silently inheriting the ambient value (caught a false 401 vs 503).
    for leaky in ("EVERMATTER_UPLOAD_TOKEN", "EVERMATTER_UPLOAD_MAX_BYTES"):
        monkeypatch.delenv(leaky, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    mcp = server.build_server(require_auth=False)
    return _ASGIClient(mcp.http_app())


def test_upload_requires_auth(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import writer_lease

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    monkeypatch.setattr(
        writer_lease,
        "get_manager",
        lambda: pytest.fail("unauthorized upload reached mutation coordination"),
    )
    r = client.post(
        "/upload",
        files={"file": ("shot.png", b"\x89PNGdata", "image/png")},
        data={"scope": "Rental", "category": "01 - Check-in"},
    )
    assert r.status_code == 401


def test_upload_happy_path_lands_in_evidence(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    r = client.post(
        "/upload",
        files={"file": ("shot.png", b"\x89PNGrealbytes", "image/png")},
        data={"scope": "Rental", "category": "01 - Check-in"},
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert "Evidence/Rental/01 - Check-in/shot.png" in body["path"]
    assert body["stored_path"] == body["path"]
    assert body["size"] == len(b"\x89PNGrealbytes")
    assert body["hash"] == hashlib.sha256(b"\x89PNGrealbytes").hexdigest()
    assert body["hash_algorithm"] == "sha256"
    assert body["media_id"] == f"sha256:{body['hash']}"
    assert body["content_type"] == "image/png"
    written = vault / body["path"]
    assert written.read_bytes() == b"\x89PNGrealbytes"


@pytest.mark.parametrize(
    ("filename", "data", "query"),
    [
        ("readings.csv", b"instrument,reading\nprivate-row-value,7\n", "readings"),
        ("export.yaml", b"export-marker: literal content\n", "export-marker"),
    ],
)
def test_structured_upload_search_and_unchanged_download(vault, monkeypatch, filename, data, query):
    from evermatter import commands, upload_tokens

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    response = client.post(
        "/upload", files={"file": (filename, data, "application/octet-stream")},
        data={"scope": "Test", "category": "exports"},
        headers={"Authorization": "Bearer sekret"},
    )
    assert response.status_code == 201, response.text
    result = response.json()
    found = commands.op_find(vault, query=query, mode="keyword", graph=False)
    assert any(hit["path"] == result["sidecar_path"] for hit in found)
    if filename.endswith(".csv"):
        assert commands.op_query_dataset(
            vault, path=result["path"], aggregate="sum:reading"
        )["aggregate"]["sum"] == 7
        assert "private-row-value" not in (vault / result["sidecar_path"]).read_text()
    downloaded = client.get(
        "/download", params={"path": result["path"]},
        headers={"Authorization": f"Bearer {upload_tokens.mint_bound('sekret', audience='owner')}"},
    )
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == data


def test_upload_supported_media_routes_through_canonical_reconciliation(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import media_processing, server_runtime

    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION")
    calls: list[tuple[Path, Path, bool]] = []

    class Worker:
        def enqueue(self, **_kwargs) -> None:
            pytest.fail("upload bypassed canonical media reconciliation")

    monkeypatch.setattr(server_runtime, "_start_media_worker", lambda _vault, **_kw: Worker())
    monkeypatch.setattr(
        media_processing,
        "reconcile_media",
        lambda root, path, *, explicit=True, commit_guard=None: calls.append((root, path, explicit)),
    )
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")

    response = client.post(
        "/upload",
        files={"file": ("field-note.m4a", b"audio bytes", "audio/mp4")},
        data={"scope": "Interviews", "category": "Raw"},
        headers={"Authorization": "Bearer sekret"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    binary = vault / body["path"]
    assert calls == [(vault, binary, False)]
    assert body["stored_path"] == body["path"]
    assert body["sidecar_path"].endswith("field-note.m4a.md")
    assert body["size"] == len(b"audio bytes")
    assert body["hash"] == hashlib.sha256(b"audio bytes").hexdigest()
    assert body["media_id"] == f"sha256:{body['hash']}"
    assert body["content_type"] == "audio/mp4"


def test_a_fresh_media_upload_is_stored_pending_so_reconciliation_commits_nothing_more(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upload commits the original with its page once; reconciliation only queues the job."""
    from evermatter import media_jobs, preserve
    from evermatter.vault import parse_frontmatter

    sidecar_commits: list[object] = []
    real = preserve.commit_media_sidecar_writes

    def counted(*args, **kwargs):
        sidecar_commits.append(args[1])
        return real(*args, **kwargs)

    monkeypatch.setattr(preserve, "commit_media_sidecar_writes", counted)
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")

    response = client.post(
        "/upload",
        files={"file": ("shot.png", b"\x89PNGfresh", "image/png")},
        data={"scope": "Rental", "category": "01 - Check-in"},
        headers={"Authorization": "Bearer sekret"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert sidecar_commits == []
    assert [job["path"] for job in media_jobs.status(vault)["jobs"]] == [body["path"]]
    frontmatter, _body, _raw = parse_frontmatter((vault / body["sidecar_path"]).read_text())
    assert frontmatter["processing_state"] == "pending"


@pytest.mark.parametrize(("choice", "expected"), [("false", False), ("true", True)])
def test_audio_upload_pins_its_speaker_label_choice(vault, monkeypatch, choice, expected) -> None:
    from evermatter.vault import parse_frontmatter

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="test-upload-token")
    response = client.post(
        "/upload",
        files={"file": ("recording.m4a", b"original audio bytes", "audio/mp4")},
        data={"scope": "Test", "category": "Audio", "diarize": choice},
        headers={"Authorization": "Bearer test-upload-token"},
    )

    assert response.status_code == 201, response.text
    receipt = response.json()
    fields = parse_frontmatter((vault / receipt["sidecar_path"]).read_text())[0]
    assert fields["diarize_requested"] is expected
    assert (vault / receipt["path"]).read_bytes() == b"original audio bytes"


@pytest.mark.parametrize("lane", ["evidence", "source"])
def test_audio_upload_refuses_labeling_a_supplied_transcript(vault, monkeypatch, lane) -> None:
    from evermatter import upload_tokens

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="test-upload-token")
    token = upload_tokens.mint_for_endpoint("test-upload-token", "https://example.invalid", lane=lane)["token"]
    response = client.post(
        "/upload", files={"file": ("recording.m4a", b"audio bytes", "audio/mp4")},
        data={"scope": "Test", "category": "Audio", "source_kind": "session", "diarize": "true", "text": "Caller transcript"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "DIARIZE_NOT_APPLICABLE"
    assert not list(vault.rglob("recording.m4a*"))


def test_upload_reconciles_when_media_worker_is_unavailable(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import media_processing, server_runtime

    monkeypatch.setenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", "1")
    monkeypatch.setattr(server_runtime, "_start_media_worker", lambda _vault, **_kw: None)
    calls: list[tuple[Path, Path, bool]] = []
    monkeypatch.setattr(
        media_processing,
        "reconcile_media",
        lambda root, path, *, explicit=True, commit_guard=None: calls.append((root, path, explicit)),
    )
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")

    response = client.post(
        "/upload",
        files={"file": ("offline.mp3", b"offline audio", "audio/mpeg")},
        data={"scope": "Interviews", "category": "Raw"},
        headers={"Authorization": "Bearer sekret"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert calls == [(vault, vault / body["path"], False)]
    assert body["sidecar_path"].endswith("offline.mp3.md")
    assert "extracted_by: pending" in (vault / body["sidecar_path"]).read_text(
        encoding="utf-8"
    )


# Deadlock valves for the concurrency tests below. The hold outlasts the
# observation so an ordering assertion cannot be satisfied by an expiry.
_HOLD_SECONDS = 45.0
_OBSERVE_SECONDS = 30.0


def test_upload_reconciliation_does_not_block_async_event_loop(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import media_processing, server_runtime, server_transfer

    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION")
    monkeypatch.setattr(server_runtime, "_start_media_worker", lambda _vault, **_kw: object())
    entered = threading.Event()
    release = threading.Event()
    reconcile_threads: list[int] = []

    def blocking_reconcile(root, path, *, explicit=True, commit_guard=None) -> None:
        assert root == vault
        assert path.name == "blocking.m4a"
        reconcile_threads.append(threading.get_ident())
        entered.set()
        release.wait(0.5)

    monkeypatch.setattr(media_processing, "reconcile_media", blocking_reconcile)
    app = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret").app

    async def real_threadpool(function, *args, **kwargs):
        return await asyncio.to_thread(function, *args, **kwargs)

    monkeypatch.setattr(server_transfer, "run_in_threadpool", real_threadpool)

    async def scenario() -> httpx.Response:
        loop_thread = threading.get_ident()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            request = asyncio.create_task(
                client.post(
                    "/upload",
                    files={"file": ("blocking.m4a", b"audio", "audio/mp4")},
                    data={"scope": "Interviews", "category": "Raw"},
                    headers={"Authorization": "Bearer sekret"},
                )
            )
            # A deadlock valve. The claim is that the reconcile runs off the
            # event loop, not that a threadpool worker starts within two
            # seconds of being asked -- which on a loaded Windows runner it
            # need not.
            deadline = asyncio.get_running_loop().time() + _OBSERVE_SECONDS
            while not entered.is_set() and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.01)
            assert entered.is_set(), "reconciliation never started"
            assert not request.done(), "blocking reconciliation stalled the event loop"
            assert reconcile_threads == [reconcile_threads[0]]
            assert reconcile_threads[0] != loop_thread
            release.set()
            return await request

    response = asyncio.run(scenario())
    assert response.status_code == 201, response.text


def test_upload_parses_before_guard_and_preserves_inside_it(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import preserve, writer_lease

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    events: list[str] = []
    real_manager = writer_lease.get_manager()

    class RecordingManager:
        depth = 0

        def __getattr__(self, name):  # noqa: ANN001, ANN204
            # The derived fan-out after the release reads the real manager's state root.
            return getattr(real_manager, name)

        def ensure_writer(self) -> None:
            events.append("legacy-ensure")

        @contextmanager
        def reserved_identity_guard(self, _vault, **_kwargs):
            yield

        @contextmanager
        def absorbing_mutation_guard(self, guarded_vault, *, operation):
            assert guarded_vault == vault
            events.append("guard-enter")
            self.depth += 1
            try:
                yield
            finally:
                self.depth -= 1
                events.append("guard-exit")

    manager = RecordingManager()
    original = preserve.preserve_stream

    def checked_preserve(*args, **kwargs):
        assert manager.depth == 1
        assert kwargs["scope"] == "S"
        assert kwargs["category"] == "C"
        events.append("preserve")
        return original(*args, **kwargs)

    monkeypatch.setattr(writer_lease, "get_manager", lambda: manager)
    monkeypatch.setattr(preserve, "preserve_stream", checked_preserve)

    response = client.post(
        "/upload",
        files={"file": ("guarded.bin", b"bytes", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"Authorization": "Bearer sekret"},
    )

    assert response.status_code == 201, response.text
    assert events == ["guard-enter", "preserve", "guard-exit"]


def test_upload_media_reconciliation_holds_the_boundary_only_for_its_commit(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import media_processing, writer_lease

    depth = 0
    seen: list[tuple[int, int]] = []

    class Manager:
        def __getattr__(self, name):  # noqa: ANN001, ANN204
            # The derived fan-out after the release reads the real manager's state root.
            return getattr(real_manager, name)

        @contextmanager
        def reserved_identity_guard(self, _vault, **_kwargs):
            yield

        @contextmanager
        def absorbing_mutation_guard(self, guarded_vault, *, operation):
            yield

        @contextmanager
        def mutation_guard(self, guarded_vault, *, operation, **_kwargs):
            nonlocal depth
            assert guarded_vault == vault
            assert operation == "upload_reconcile_commit"
            depth += 1
            try:
                yield
            finally:
                depth -= 1

    def reconcile(_root, _path, *, explicit=True, commit_guard=None):
        # The provenance hash of the binary runs before the boundary; only the sidecar write takes it.
        before = depth
        with commit_guard():
            seen.append((before, depth))

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    real_manager = writer_lease.get_manager()
    monkeypatch.setattr(writer_lease, "get_manager", lambda: Manager())
    monkeypatch.setattr(media_processing, "reconcile_media", reconcile)
    response = client.post(
        "/upload",
        files={"file": ("guarded.m4a", b"audio", "audio/mp4")},
        data={"scope": "S", "category": "C"},
        headers={"Authorization": "Bearer sekret"},
    )

    assert response.status_code == 201, response.text
    assert seen == [(0, 1)]
    assert depth == 0


@pytest.mark.parametrize(
    ("code", "status"),
    [("MUTATION_BUSY", 409), ("MUTATION_LOCK_UNAVAILABLE", 503)],
)
def test_upload_maps_mutation_lock_errors(
    vault, monkeypatch: pytest.MonkeyPatch, code: str, status: int
) -> None:
    from evermatter import writer_lease
    from evermatter.cli_ops import OpError

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")

    class RejectingManager:
        def ensure_writer(self) -> None:
            return None

        @contextmanager
        def reserved_identity_guard(self, _vault, **_kwargs):
            yield

        @contextmanager
        def absorbing_mutation_guard(self, _vault, *, operation):
            raise OpError(code, "lock rejected the upload")
            yield

    monkeypatch.setattr(writer_lease, "get_manager", lambda: RejectingManager())
    response = client.post(
        "/upload",
        files={"file": (f"{code}.bin", b"bytes", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"Authorization": "Bearer sekret"},
    )

    assert response.status_code == status, response.text
    assert response.json()["code"] == code


@pytest.mark.parametrize("lane", ["evidence", "source"])
def test_an_upload_waits_out_a_held_boundary_and_commits_once(
    vault, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    """Another writer holds the boundary past one acquire timeout; the client sees no 409."""
    from evermatter import upload_tokens

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    token = upload_tokens.mint("sekret", scope=upload_tokens.upload_scope(lane))
    data = b"bytes uploaded while another writer holds the boundary"

    with held_boundary(vault, monkeypatch):
        response = client.post(
            "/upload",
            files={"file": ("held.bin", data, "application/octet-stream")},
            data={"scope": "Held", "category": "Wait", "title": "Held upload"},
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 201, response.text
    stored = [
        p for p in vault.rglob("*")
        if p.is_file() and p.stat().st_size == len(data) and p.read_bytes() == data
    ]
    assert [p.relative_to(vault).as_posix() for p in stored] == [
        response.json().get("artifact_path") or response.json()["path"]
    ]


@pytest.mark.parametrize("door", ["upload-evidence", "upload-source", "session-evidence", "session-source"])
def test_every_upload_door_hands_its_commit_a_stage_filled_before_the_boundary(
    vault, monkeypatch: pytest.MonkeyPatch, door: str
) -> None:
    """A commit that copies the bytes itself holds the boundary for the whole copy, and no result shows it."""
    from evermatter import add, preserve, server_transfer, upload_sessions, upload_stage, upload_tokens

    data = b"bytes copied once, before the boundary"
    digest = hashlib.sha256(data).hexdigest()
    handed: list[tuple[object, object]] = []
    real_preserve, real_add = preserve.preserve_stream, add.add

    def preserve_stream(root, **kwargs):
        handed.append((kwargs.get("staged"), kwargs.get("stream")))
        return real_preserve(root, **kwargs)

    def add_source(root, source_schema, **kwargs):
        handed.append((kwargs["artifact"].staged, None))
        return real_add(root, source_schema, **kwargs)

    monkeypatch.setattr(preserve, "preserve_stream", preserve_stream)
    monkeypatch.setattr(add, "add", add_source)
    if door.startswith("upload"):
        lane = door.removeprefix("upload-")
        token = upload_tokens.mint("sekret", scope=upload_tokens.upload_scope(lane))
        response = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret").post(
            "/upload",
            files={"file": ("door.bin", data, "application/octet-stream")},
            data={"scope": "Door", "category": "Stage", "title": "Door"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 201, response.text
    else:
        target = {"filename": "door.bin", "scope": "Door", "category": "Stage", "description": None,
                  "raw_protection": False, "archive": None}
        if door == "session-source":
            target |= {"lane": "source", "title": "Door", "source_type": "session", "domain": None,
                       "url": None, "content_type": None}
            target["destination"] = server_transfer._source_session_destination(
                vault, target, size=len(data), sha256=digest)
        session, _secret = upload_sessions.create(
            vault, binding=door, length=len(data), sha256=digest, target=target,
            max_bytes=upload_sessions.DEFAULT_MAX_BYTES)
        patch = upload_sessions.Patch(session, 0, len(data))
        patch.write(data)
        patch.close()
        server_transfer.commit_session(vault, session.part, session.record)

    assert len(handed) == 1
    staged, stream = handed[0]
    assert isinstance(staged, upload_stage.StagedUpload)
    assert (staged.sha256, staged.size, stream) == (digest, len(data), None)
    # Whatever the commit did not take is gone once the door returns.
    assert list(upload_stage.stage_root(vault).glob("*")) == []


def test_a_busy_raised_by_the_commit_body_is_not_run_again(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit may have installed before it raised, so only the acquire is waited out."""
    from evermatter import preserve
    from evermatter.cli_ops import OpError

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    runs = 0

    def busy_after_reading(_vault, *, staged, **_kwargs):
        nonlocal runs
        runs += 1
        with staged.open() as handle:
            handle.read()
        raise OpError("MUTATION_BUSY", "nested boundary busy", details={"committed": False})

    monkeypatch.setattr(preserve, "preserve_stream", busy_after_reading)
    response = client.post(
        "/upload",
        files={"file": ("once.bin", b"bytes", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"Authorization": "Bearer sekret"},
    )

    assert response.status_code == 409, response.text
    assert runs == 1


def test_identical_concurrent_uploads_serialize_before_append_only_check(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import preserve

    first_client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    second_client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    original = preserve.preserve_stream
    state_lock = threading.Lock()
    first_entered = threading.Event()
    second_entered = threading.Event()
    release_first = threading.Event()
    calls = 0

    def overlapping_preserve(*args, **kwargs):
        nonlocal calls
        with state_lock:
            calls += 1
            call = calls
        if call == 1:
            first_entered.set()
            assert release_first.wait(_HOLD_SECONDS)
        else:
            second_entered.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(preserve, "preserve_stream", overlapping_preserve)
    request = {
        "files": {"file": ("same.bin", b"identical", "application/octet-stream")},
        "data": {"scope": "S", "category": "C"},
        "headers": {"Authorization": "Bearer sekret"},
    }

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(first_client.post, "/upload", **request)
        assert first_entered.wait(_OBSERVE_SECONDS)
        second = pool.submit(second_client.post, "/upload", **request)
        try:
            assert not second_entered.wait(0.15), "second upload entered commit concurrently"
        finally:
            release_first.set()
        responses = [first.result(timeout=5.0), second.result(timeout=5.0)]

    assert sorted(response.status_code for response in responses) == [201, 409]
    conflict = next(response for response in responses if response.status_code == 409)
    assert conflict.json()["code"] == "ARTIFACT_EXISTS"
    assert (vault / "Knowledge Base/Evidence/S/C/same.bin").read_bytes() == b"identical"


def test_spoofed_cf_access_header_is_not_trusted(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    # A client-supplied Cf-Access-* header is spoofable and must NEVER authorize.
    # Regression for the spoofable-field auth-bypass finding.
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    r = client.post(
        "/upload",
        files={"file": ("a.bin", b"bytes", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"cf-access-authenticated-user-email": "attacker@evil.com"},
    )
    assert r.status_code == 401, r.text


def test_upload_disabled_ignores_spoofed_header(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    # No token configured → off, and a spoofed CF header cannot re-enable it.
    client = _client(vault, monkeypatch)
    r = client.post(
        "/upload",
        files={"file": ("a.bin", b"bytes", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"cf-access-authenticated-user-email": "attacker@evil.com"},
    )
    assert r.status_code == 503


def test_upload_rejects_oversize(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(
        vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret", EVERMATTER_UPLOAD_MAX_BYTES="16"
    )
    r = client.post(
        "/upload",
        files={"file": ("big.bin", b"x" * 64, "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 413, r.text


def test_upload_duplicate_is_conflict(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    headers = {"Authorization": "Bearer sekret"}
    first = client.post(
        "/upload",
        files={"file": ("dupe.bin", b"first", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers=headers,
    )
    assert first.status_code == 201
    second = client.post(
        "/upload",
        files={"file": ("dupe.bin", b"second", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers=headers,
    )
    assert second.status_code == 409, second.text


def test_minted_short_lived_token_authorizes(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import upload_tokens

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    minted = upload_tokens.mint("sekret")  # valid ~15 min
    r = client.post(
        "/upload",
        files={"file": ("a.bin", b"viaminted", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"Authorization": f"Bearer {minted}"},
    )
    assert r.status_code == 201, r.text


def test_expired_minted_token_rejected(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import upload_tokens

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    expired = upload_tokens.mint("sekret", ttl=-10)  # already past exp
    r = client.post(
        "/upload",
        files={"file": ("a.bin", b"x", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert r.status_code == 401, r.text


def test_cf_access_valid_jwt_authorizes(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    # No bearer token configured; a *verified* CF Access JWT is the credential.
    monkeypatch.setattr("evermatter.cf_access.verify", lambda *a, **k: True)
    client = _client(
        vault,
        monkeypatch,
        EVERMATTER_CF_ACCESS_TEAM_DOMAIN="t.cloudflareaccess.com",
        EVERMATTER_CF_ACCESS_AUD="aud123",
    )
    r = client.post(
        "/upload",
        files={"file": ("a.bin", b"viacfaccess", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"cf-access-jwt-assertion": "fake.jwt.token"},
    )
    assert r.status_code == 201, r.text


OWN_PAGE = {"sec-fetch-site": "same-origin", "origin": "https://kb.example"}


@pytest.mark.parametrize(
    ("browser", "status"),
    [
        pytest.param({}, 201, id="command-line"),
        pytest.param(OWN_PAGE, 201, id="own-page"),
        pytest.param({"origin": "https://kb.example"}, 201, id="own-page-by-origin"),
        pytest.param({"origin": "https://kb.example:443"}, 201, id="own-page-by-origin-with-its-port"),
        pytest.param({"origin": "http://kb.example"}, 401, id="own-name-without-tls"),
        pytest.param({"origin": "https://kb.example:8443"}, 401, id="own-name-on-another-port"),
        pytest.param({"origin": "https://kb.example:port"}, 401, id="own-name-with-a-broken-port"),
        pytest.param({"sec-fetch-site": "cross-site", "origin": "https://other.example"}, 401, id="other-site"),
        pytest.param({"sec-fetch-site": "same-site", "origin": "https://pages.kb.example"}, 401, id="sibling-name"),
        pytest.param({"origin": "https://other.example"}, 401, id="other-site-by-origin"),
        pytest.param({"origin": "null"}, 401, id="page-without-an-address"),
    ],
)
@pytest.mark.parametrize("path", ["/upload", "/upload/sessions"])
def test_cf_access_uploads_come_from_the_services_own_page_or_no_page(
    vault, monkeypatch: pytest.MonkeyPatch, path: str, browser: dict[str, str], status: int
) -> None:
    monkeypatch.setattr("evermatter.cf_access.verify", lambda *a, **k: True)
    monkeypatch.setattr("evermatter.cf_access.verified_claims", lambda *a, **k: {"iss": "i", "sub": "s"})
    client = _client(
        vault,
        monkeypatch,
        EVERMATTER_BASE_URL="https://kb.example/",
        EVERMATTER_UPLOAD_TOKEN="sekret",
        EVERMATTER_CF_ACCESS_TEAM_DOMAIN="t.cloudflareaccess.com",
        EVERMATTER_CF_ACCESS_AUD="aud123",
    )

    def send(credential: dict[str, str]) -> int:
        if path == "/upload":
            return client.post(
                path,
                files={"file": ("a.bin", b"from a page", "application/octet-stream")},
                data={"scope": "S", "category": "C"},
                headers={**credential, **browser},
            ).status_code
        answer = client.post(path, headers={**credential, **browser, "tus-resumable": "1.0.0"})
        if answer.status_code == 401:
            return 401
        # Past the credential, a session asks for its length and destination, which this request leaves out.
        assert (answer.status_code, "INVALID_UPLOAD" in answer.text) == (400, True), answer.text
        return 201

    assert send({"cf-access-jwt-assertion": "fake.jwt.token"}) == status
    if status == 401:
        # The credential that a page sends itself is accepted from every page.
        assert send({"authorization": "Bearer sekret"}) == 201


def test_cf_access_invalid_jwt_rejected(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("evermatter.cf_access.verify", lambda *a, **k: False)
    client = _client(
        vault,
        monkeypatch,
        EVERMATTER_CF_ACCESS_TEAM_DOMAIN="t.cloudflareaccess.com",
        EVERMATTER_CF_ACCESS_AUD="aud123",
    )
    r = client.post(
        "/upload",
        files={"file": ("a.bin", b"x", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers={"cf-access-jwt-assertion": "bad"},
    )
    assert r.status_code == 401, r.text


def test_upload_text_field_writes_searchable_sidecar(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    # The OCR companion over HTTP: the `text` form field becomes the embedded,
    # keyword-findable sidecar body so the binary is searchable by its content.
    from evermatter import find as find_module

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    r = client.post(
        "/upload",
        files={"file": ("invoice.png", b"\x89PNGbytes", "image/png")},
        data={
            "scope": "Rental",
            "category": "01 - Check-in",
            "text": "Invoice total 4200 EUR, vendor Acme Plumbing, dated 2026-05-20.",
        },
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 201, r.text
    sidecar_rel = r.json()["sidecar_path"]
    assert sidecar_rel and sidecar_rel.endswith("invoice.png.md")
    sidecar = vault / sidecar_rel
    assert "Acme Plumbing" in sidecar.read_text(encoding="utf-8")
    find_module.clear_cache()
    hits = find_module.find(vault, query="Acme Plumbing", mode="keyword")
    assert any("invoice.png.md" in h.path for h in hits), [h.path for h in hits]


def test_upload_of_a_markdown_file_is_preserved_byte_for_byte(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A `.md` artifact is written as bytes; the graph epoch must accept UTF-8
    # bytes as the Markdown the graph scan will read, not fail the whole upload.
    payload = "# Packing list\n\n- tent\n- lantern \u2014 spare batteries\n".encode("utf-8")
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    r = client.post(
        "/upload",
        files={"file": ("packing-list.md", payload, "text/markdown")},
        data={"scope": "Rental", "category": "01 - Check-in"},
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["path"].endswith("packing-list.md")
    assert body["hash"] == hashlib.sha256(payload).hexdigest()
    assert (vault / body["path"]).read_bytes() == payload


def test_upload_get_serves_prefilled_form(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    r = client.get("/upload?scope=Rental&category=01%20-%20Check-in")
    assert r.status_code == 200
    assert "Add evidence" in r.text
    assert 'value="Rental"' in r.text
    assert "name=text" in r.text  # searchable-text field present


def test_cf_access_upload_beside_a_non_ascii_bearer_is_not_a_server_error(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The bearer fails, Cloudflare Access authorizes, and the lane lookup that
    # re-reads the bearer must not raise on its non-ASCII bytes.
    monkeypatch.setattr("evermatter.cf_access.verify", lambda *a, **k: True)
    client = _client(
        vault,
        monkeypatch,
        EVERMATTER_UPLOAD_TOKEN="sekret",
        EVERMATTER_CF_ACCESS_TEAM_DOMAIN="t.cloudflareaccess.com",
        EVERMATTER_CF_ACCESS_AUD="aud123",
    )
    r = client.post(
        "/upload",
        files={"file": ("a.bin", b"viacfaccess", "application/octet-stream")},
        data={"scope": "S", "category": "C"},
        headers=[(b"cf-access-jwt-assertion", b"fake.jwt.token"), (b"authorization", b"Bearer \xe9abc")],
    )
    assert r.status_code == 201, r.text


def _export_zip(days: dict[str, bytes]) -> bytes:
    """An invented device export: one nested-JSON member per day, plus an index."""
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("export/", b"")
        for name, data in days.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _day(index: int, revision: int = 0) -> bytes:
    import json

    return json.dumps(
        {
            "date": f"2026-03-{index:02d}",
            "revision": revision,
            "samples": [{"offset_s": n * 60, "heart_rate": 55 + (n * index) % 40} for n in range(200)],
        }
    ).encode()


def test_archive_members_upload_stores_each_distinct_member_once(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gzip
    import io
    import json
    import zipfile

    from evermatter.governance import raw_protection

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    days = {f"export/device_days/day-{i:02d}.json": _day(i) for i in range(1, 7)}
    days["export/profile.json"] = b'{"units": "metric"}'
    first = _export_zip(days)

    def post(data: bytes, name: str = "export.zip") -> httpx.Response:
        return client.post(
            "/upload",
            files={"file": (name, data, "application/zip")},
            data={"scope": "Device", "category": "Exports", "archive": "members"},
            headers={"Authorization": "Bearer sekret"},
        )

    family = vault / "Knowledge Base" / "Evidence" / "Device" / "Exports"

    def blobs() -> set[str]:
        return {p.relative_to(family).as_posix() for p in family.rglob("*.gz")}

    stored = post(first)
    assert stored.status_code == 201, stored.text
    receipt = stored.json()
    assert receipt["state"] == "stored"
    assert receipt["archive"]["sha256"] == hashlib.sha256(first).hexdigest()
    manifest = json.loads((vault / receipt["path"]).read_bytes())
    assert manifest["schema_version"] == 1
    assert manifest["archive"] == {
        "filename": "export.zip",
        "sha256": hashlib.sha256(first).hexdigest(),
        "bytes": len(first),
        "verified": "upload",
    }
    paths = [member["path"] for member in manifest["members"]]
    assert paths == sorted(days)
    declared = {info.filename: info.file_size for info in zipfile.ZipFile(io.BytesIO(first)).infolist()}
    assert sum(member["bytes"] for member in manifest["members"]) == sum(declared.values())
    for member in manifest["members"]:
        blob = family / member["blob"]
        unpacked = gzip.decompress(blob.read_bytes())
        assert hashlib.sha256(unpacked).hexdigest() == member["sha256"] == blob.name[: -len(".gz")]
        assert unpacked == days[member["path"]]
        assert member["stored_bytes"] == blob.stat().st_size
        assert raw_protection.marked(blob.relative_to(vault).as_posix())
    assert raw_protection.marked(receipt["path"]) and raw_protection.marked(receipt["sidecar_path"])
    assert raw_protection.binding(vault, receipt["path"]) is not None
    before = blobs()
    assert len(before) == len(days)

    # A re-export under the same name: two members changed, the rest unchanged.
    days["export/device_days/day-02.json"] = _day(2, revision=1)
    days["export/device_days/day-07.json"] = _day(7)
    second = post(_export_zip(days))
    assert second.status_code == 201, second.text
    assert len(blobs() - before) == 2 and before <= blobs()
    relisted = json.loads((vault / second.json()["path"]).read_bytes())
    assert [member["path"] for member in relisted["members"]] == sorted(days)

    # The same archive again is one fact: nothing in the family changes.
    tree = sorted(p.relative_to(family).as_posix() for p in family.rglob("*"))
    again = post(first, name="export-copy.zip")
    assert again.status_code == 200, again.text
    assert again.json()["state"] == "already_stored"
    assert again.json()["path"] == receipt["path"]
    assert sorted(p.relative_to(family).as_posix() for p in family.rglob("*")) == tree

    not_a_zip = post(b"plain bytes, not an archive", name="notes.zip")
    assert not_a_zip.status_code == 400 and not_a_zip.json()["code"] == "ARCHIVE_INVALID"


def test_a_read_only_upload_tells_only_a_verified_caller_which_vault_it_is(vault, monkeypatch):
    """Defect this prevents: a caller holding no credential learned the vault's label and its primary from a 503."""
    from evermatter import serving_vault

    http = _client(
        vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="transport-secret", EVERMATTER_VAULT_READ_ONLY="1",
        EVERMATTER_VAULT_LABEL="Archive", EVERMATTER_PRIMARY_VAULT_LABEL="Home notes",
        EVERMATTER_PRIMARY_VAULT_ADDRESS="https://memory.example.org/mcp",
        EVERMATTER_PRIMARY_VAULT_ID="0f8fad5b-d9cb-469f-a165-70867728950e",
        EVERMATTER_SERVICE_ENV="/nonexistent/service.env",
    )
    serving_vault.reset_for_tests()
    upload = {"files": {"file": ("sample.pdf", b"%PDF-1", "application/pdf")}, "data": {"scope": "Archive"}}

    guessed = http.post("/upload", headers={"authorization": "Bearer exomem-upload:zz"}, **upload)
    verified = http.post("/upload", headers={"authorization": "Bearer transport-secret"}, **upload)

    assert (guessed.status_code, guessed.json()["code"]) == (503, "VAULT_READ_ONLY")
    assert "Archive" not in guessed.text and "Home notes" not in guessed.text and "primary" not in guessed.json()
    assert verified.status_code == 503
    assert "Archive" in verified.json()["reason"] and verified.json()["primary"]["label"] == "Home notes"


def test_an_over_limit_content_length_is_refused_before_the_body_is_read_and_keeps_the_ticket(
    upload_env, source_schema, monkeypatch  # noqa: F811
):
    """Defect this prevents: a file over the ticket's limit that spent the ticket, so the retry needed a new save."""
    from test_one_step_upload import _lower_caps, _save_source, _stored

    cap = 4096
    _lower_caps(monkeypatch, one=cap, part=cap)
    ticket = _save_source(upload_env, source_schema, upload={"path": "/data/recording.bin"})["send"]["ticket"]
    pulled: list[int] = []

    async def body():
        # The server answers from the declared length, so it never asks for a chunk of this body.
        pulled.append(1)
        yield b"x" * 1024

    async def send(**kwargs) -> httpx.Response:
        transport = httpx.ASGITransport(app=upload_env[-1])
        async with httpx.AsyncClient(transport=transport, base_url="https://capture.example") as client:
            return await client.post("/upload", headers={"Authorization": "Bearer " + ticket, **kwargs.pop("headers", {})},
                                     **kwargs)

    refused = asyncio.run(send(
        content=body(),
        headers={"Content-Length": str(10 * 1024 * 1024), "Content-Type": "multipart/form-data; boundary=x"},
    ))

    assert refused.status_code == 413 and refused.json()["code"] == "TOO_LARGE", refused.text
    assert not pulled
    payload = b"exact recording bytes"
    saved = asyncio.run(send(files={"file": ("recording.bin", payload, "application/octet-stream")}))
    assert saved.status_code == 201, saved.text
    assert _stored(upload_env[0], payload)


def test_a_refused_source_upload_names_what_to_change(vault, monkeypatch) -> None:
    """A Source that `add` refuses stored nothing, and the door answered 500 without a reason."""
    from evermatter import upload_tokens

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    before = sorted(vault.rglob("*.bin"))
    refused = client.post(
        "/upload", files={"file": ("material.bin", b"Raw material.", "application/octet-stream")},
        data={"source_kind": "---", "title": "Material"},
        headers={"Authorization": "Bearer " + upload_tokens.mint("sekret", scope="upload:source")},
    )

    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == "INVALID_SOURCE" and refused.json()["missing"] == ["source_type"], refused.text
    assert sorted(vault.rglob("*.bin")) == before


def test_an_upload_without_a_destination_names_the_fields_it_lacks(vault, monkeypatch):
    """The refusal once carried the message of an internal error."""
    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="sekret")
    refused = client.post(
        "/upload", files={"file": ("memo.txt", b"A memo", "text/plain")}, headers={"Authorization": "Bearer sekret"},
    )
    assert refused.status_code == 400
    assert (refused.json()["code"], refused.json()["missing"]) == ("INVALID_PRESERVE", ["scope", "category"]), refused.text
