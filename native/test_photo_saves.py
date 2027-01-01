"""One uploaded photo in a real service: its preview job after a worker that dies, and a preview setting that changes.

The rows, the bytes and the answers are compared in `test_source_file_saves.py` and `test_evidence_file_saves.py`.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_photo_saves.py``.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from read_door_service import Service, result_of
from test_read_door_service import store_mode_service
from test_read_engine import built_engine  # noqa: F401
from test_save_route import ON, _made, open_every_command
from write_conformance import served
from write_conformance.cases_source_files import _PNG

from evermatter import state_migration
from evermatter.auth_sessions import SessionTokenCodec

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]

#: With ``cut`` in the file ``photo`` the worker dies after the engine's commit. With ``flip`` the owner switches the
#: previews off after the state was read and before the engine asks whether it still stands. In a service with the setting ``EVERMATTER_TEST_PHOTO``
#: no sweep runs, so that whatever queues a job is the save's own step.
CHANGES = """
import os
from pathlib import Path
from evermatter import client_artifacts, media_previews, media_processing, save_protocol

save = save_protocol.SaveClient.save
at = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("photo")

if os.environ.get("EVERMATTER_TEST_PHOTO"):
    media_processing._runtime_unavailable = lambda _root: None
    media_processing.reconcile_all_media = lambda *_args, **_kwargs: 0
    media_previews.enqueue = lambda *_args, **_kwargs: True
    schedule = client_artifacts._schedule_media

    def watched(*args, **kwargs):
        at.with_name("photo-scheduled").touch()
        return schedule(*args, **kwargs)

    client_artifacts._schedule_media = watched

def saving(self, *arguments, **options):
    asked = at.read_text() if at.exists() else ""
    if asked == "flip":
        confirm = options["confirm"]

        def flip(fencing_token):
            at.unlink(missing_ok=True)
            os.environ["EVERMATTER_MEDIA_ENGINES"] = ""  # and so it stays, for the save that Python then makes
            at.with_name("photo-flipped").touch()
            return confirm(fencing_token)

        options = {**options, "confirm": flip}
    reply = save(self, *arguments, **options)
    if asked == "cut" and reply.status == save_protocol.SAVED:
        at.unlink()
        os._exit(47)
    return reply

save_protocol.SaveClient.save = saving
"""

HOLD = """
import io, json, os
from pathlib import Path
from evermatter import held_uploads
with held_uploads.job_binding(SESSION):
    print(json.dumps(held_uploads.hold(Path(os.environ["EVERMATTER_VAULT_PATH"]), io.BytesIO(CONTENT), lane=LANE,
        filename="winch.png", content_type="image/png", max_bytes=1 << 20)["file"]))
"""

#: What the store and the queue say of the one photo with this digest.
LEDGER = """
import json, os
from contextlib import closing
from pathlib import Path
from evermatter import media_jobs, media_previews, vault
from evermatter.collection_store import connection

root = Path(os.environ["EVERMATTER_VAULT_PATH"])
with closing(connection.open_reader(connection.store_path(root), governed=False)) as conn:
    [path] = [path for path, in conn.execute("SELECT path FROM store_binaries WHERE sha256 = ?", (DIGEST,))]
    raw, = conn.execute("SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", (path + ".md",)).fetchone()
job = (media_jobs.MediaJobStore(root, create=False).get_by_binary(root / path, media_type=media_jobs.PREVIEW_MEDIA_TYPE)
       if media_jobs.job_store_path(root).exists() else None)
print(json.dumps({"stamp": media_previews.requested_digest(vault.parse_frontmatter(raw)[0], path),
                  "is_kept": (root / path).read_bytes() == CONTENT, "job": job.preview_sha256 if job else None}))
"""

PREVIEWS = {**ON, "EVERMATTER_MEDIA_ENGINES": "previews", "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "", "EVERMATTER_MEDIA_WORKER_MODE": "process"}
#: The engine gives a save back while it starts or is busy, and Python makes it. Then another photo is tried.
TRIALS = 6


@pytest.fixture(scope="module")
def service(tmp_path_factory: pytest.TempPathFactory, built_engine: Path) -> Iterator[Service]:  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("photo"), built_engine) as found:
        open_every_command(found)
        # A new vault keeps its originals in a shared pool, which the engine leaves to Python. This one is an older vault.
        state_migration.clear_shared_originals_intent(found.root / "vault", authority_check=lambda: True)
        packages = next((found.root / "release").glob("lib/python*/site-packages"))
        (packages / "photo_changes.py").write_text(CHANGES)
        (packages / "zz_photo_changes.pth").write_text(
            "import os, sys; 'EVERMATTER_LOG_DIR' in os.environ and __import__('photo_changes')\n")
        found.owner = found.token()
        yield found


def _sender(service: Service, command: str, title: str, content: bytes) -> Callable[[], Any]:
    """What sends one held photo, each time under the same key."""
    session = SessionTokenCodec.parse(service.owner).session_id
    file = service.run(HOLD.replace("SESSION", repr(f"mcp-local:{session}")).replace("CONTENT", repr(content))
                       .replace("LANE", repr(command.removeprefix("save_"))))
    fields = {"title": title, "source_kind": "app-note"} if command == "save_source" else {"scope": title, "category": "Lamp logs"}
    return lambda: result_of(service.post_mcp(command, {**fields, "files": [file]}, service.owner, key=title))


def _outcomes(answer: dict[str, Any]) -> list[str]:
    return [row["outcome"] for row in answer["structuredContent"]["files"]]


def _ledger(service: Service, content: bytes) -> dict[str, Any]:
    digest = hashlib.sha256(content).hexdigest()
    return service.run(LEDGER.replace("DIGEST", repr(digest)).replace("CONTENT", repr(content)))


@pytest.mark.parametrize("command", ["save_source", "save_evidence"])
def test_the_sweep_queues_a_photo_whose_worker_died_after_the_commit(service: Service, command: str) -> None:
    """Catches a photo that never gets its preview: the page keeps what was asked for, whoever queues it."""
    service.running(**PREVIEWS, EVERMATTER_TEST_PHOTO="on")
    asked, scheduled = service.root / "photo", service.root / "photo-scheduled"
    for trial in range(TRIALS):
        content = _PNG + command.encode() + bytes([trial])
        send = _sender(service, command, f"Cut {command} {trial}", content)
        worker = service.pid("worker")
        scheduled.unlink(missing_ok=True)
        asked.write_text("cut")
        try:
            with ThreadPoolExecutor(1) as callers:
                callers.submit(send)  # nobody hears its answer
            if not asked.exists():
                break
        finally:
            asked.unlink(missing_ok=True)
    else:
        pytest.fail(f"the engine never committed the photo: {_made(service, command)}")
    service.until(lambda: service.pid("worker") not in (None, worker) and service.get("/health/ready").status_code == 200, 120)
    digest = hashlib.sha256(content).hexdigest()
    left = {"stamp": digest, "is_kept": True, "job": None}
    assert _ledger(service, content) == left
    assert _outcomes(send()) == ["stored"], "the same call is answered by the save that was made"
    assert (_ledger(service, content), scheduled.exists()) == (left, False)

    service.running(**PREVIEWS)
    service.until(lambda: _ledger(service, content)["job"] == digest, 120)
    assert _ledger(service, content) == {**left, "job": digest}


@pytest.mark.parametrize("command", ["save_source", "save_evidence"])
def test_a_photo_that_the_engine_saved_is_handed_to_its_worker_by_the_save_itself(service: Service, command: str) -> None:
    """Catches a save that leaves each photo to the sweep, so that its preview and its text come minutes late."""
    service.running(**PREVIEWS, EVERMATTER_TEST_PHOTO="on")
    scheduled = service.root / "photo-scheduled"
    for trial in range(TRIALS):
        content = _PNG + b"plain" + command.encode() + bytes([trial])
        send, before = _sender(service, command, f"Plain {command} {trial}", content), _made(service, command)
        scheduled.unlink(missing_ok=True)
        assert _outcomes(send()) == ["stored"]
        if _made(service, command) - before == {"core": 1}:
            break
    else:
        pytest.fail(f"the engine never committed the photo: {_made(service, command)}")
    assert scheduled.exists()
    assert _ledger(service, content)["stamp"] == hashlib.sha256(content).hexdigest()


def test_python_saves_a_photo_whose_preview_setting_changed_before_it_was_placed(service: Service) -> None:
    """Catches a page that asks for a preview under a setting that no longer stands."""
    command = "save_evidence"
    service.running(**PREVIEWS, EVERMATTER_TEST_PHOTO="on")
    asked, flipped = service.root / "photo", service.root / "photo-flipped"
    flipped.unlink(missing_ok=True)
    for trial in range(TRIALS):
        content = _PNG + b"flip" + bytes([trial])
        send = _sender(service, command, f"Flip {trial}", content)
        before = _made(service, command)
        asked.write_text("flip")
        try:
            assert _outcomes(send()) == ["stored"]
        finally:
            asked.unlink(missing_ok=True)
        if flipped.exists():
            break
    else:
        pytest.fail(f"the engine never asked about the photo: {_made(service, command)}")
    assert _made(service, command) - before == {"conflict": 1}
    assert _ledger(service, content) == {"stamp": None, "is_kept": True, "job": None}
    service.stop()  # the worker keeps the changed setting, and the next test needs a new one
