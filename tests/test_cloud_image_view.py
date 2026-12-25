"""A Cloud cell that selects `images` shows stored images decoded in the bounded child.

Each test names the failure it catches: the serving process decoding the image itself,
a decode child whose answer escapes its bounds, hostile input reaching the wrong code,
credentials leaking into a codec process, and a surface offering an action it cannot serve.
"""

from __future__ import annotations

import io
import os
import select
import signal
import struct
import subprocess
import sys
import time
import traceback
import warnings
from pathlib import Path

import pytest

from evermatter import commands, image_view, server

pytestmark = [pytest.mark.frame_codecs, pytest.mark.usefixtures("lineage_read_time"), pytest.mark.skipif(
    __import__("os").name != "posix", reason="the decode child's limits are POSIX")]
pytest.importorskip("PIL")


@pytest.fixture
def cloud_images(monkeypatch):
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", "image-test")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", "x" * 40)
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "images")
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **kw: None)


def _store_photo(vault, name: str = "pic.jpg", *, width: int = 900, height: int = 600) -> str:
    from PIL import Image

    from evermatter import preserve

    image = Image.new("RGB", (width, height), (200, 30, 30))
    image.paste((10, 10, 10), (0, 0, width // 2, height))
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=90)
    buf.seek(0)
    return preserve.preserve(
        vault, scope="Test", category="photo", filename=name, content_stream=buf, text="A photo."
    ).path


def _read(vault, **kwargs):
    from evermatter.governance.principal import owner_principal, request_scope

    with request_scope(owner_principal(surface="mcp")):
        return commands.op_read_media(vault, media="image", **kwargs)


def test_cloud_read_decodes_only_in_the_child(vault, cloud_images, monkeypatch):
    """Failure caught: the serving process decoding the image — the defect this change fixes."""
    from evermatter import image_codecs

    def no_parent_decode(*args, **kwargs):
        pytest.fail("the serving process decoded an image on Cloud")

    path = _store_photo(vault)
    monkeypatch.setattr(image_codecs, "open_image", no_parent_decode)

    result = _read(vault, path=path, max_side=256)

    [shown] = result.structured_content["images"]
    assert shown["shown_pixels"] == [256, 171]
    assert shown["original_pixels"] == [900, 600]


def test_cloud_box_recipe_has_no_bearer_link_with_signing_configured(vault, cloud_images, monkeypatch):
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://archive.example")
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "cloud-image-test-signing-authority")
    path = _store_photo(vault)

    [view] = _read(vault, path=path, region=[0.1, 0.1, 0.4, 0.4]).structured_content["images"]

    assert view["derivative"]["path"] == path
    assert "box_link" not in view


def test_cloud_crop_save_keeps_lineage_for_the_verified_login(vault, cloud_images, source_schema, tmp_path, monkeypatch):
    import base64
    import json

    from test_image_view import _flat_png, _save_panel

    from evermatter import cloud_cell, cloud_origin, preserve, source_imports, transcript_links
    from evermatter import vault as pages
    from evermatter.governance.principal import RequestPrincipal, request_scope

    original = _flat_png(80, 40)
    parent = preserve.preserve(
        vault, scope="Test", category="photo", filename="panels.png", content_stream=io.BytesIO(original),
        text="Two panels.",
    )
    login = cloud_origin.RequestOrigin(cloud_origin.Origin(
        tenant_id="tenant-1", cell_id="image-test", client_id="gateway-client", grant_id="grant-1",
        family_id="family-1", resource="https://cloud.example.test",
    ), None)
    with cloud_origin.bound(login):
        who = cloud_origin.with_origin(RequestPrincipal(
            audience_id="owner", surface="mcp", issuer_family=cloud_cell.issuer_family(login.origin.cell_id),
        ))
        with request_scope(who):
            result = commands.op_read_media(
                vault, media="image", path=parent.path, max_side="original", region=[0, 0, 0.5, 1],
            )
            [view] = result.structured_content["images"]
            png = base64.b64decode(result.content[1].data)
            saved = _save_panel(vault, source_schema, tmp_path, monkeypatch, png, view["derivative"])

    [receipt_path] = source_imports.receipt_root(vault).glob("*.json")
    receipt = json.loads(receipt_path.read_bytes())
    fields = pages.parse_frontmatter((vault / saved["page"]).read_text())[0]
    assert fields["sources"] == [transcript_links.link_to(parent.sidecar_path)]
    assert receipt["derivative"]["verdict"] == "verified"
    assert (vault / parent.path).read_bytes() == original


def test_child_answer_bounds_refuse_malformed_and_oversized_frames(vault, cloud_images):
    """Failure caught: a garbage or oversized child frame reaching the model."""
    import json

    request = image_view.ViewRequest(side=256, inline_bytes=4096, inline_side=256, call_bytes=4096, tile_side=256)

    def frame(meta: dict, payload: bytes = b"") -> io.BytesIO:
        head = json.dumps(meta).encode()
        return io.BytesIO(struct.pack("!I", len(head)) + head + payload)

    for bad in (b"", b"xx", struct.pack("!I", image_view.FRAME_META_MAX + 1) + b"0" * 5000):
        with pytest.raises(image_view.ImageViewError, match="IMAGE_UNDECODABLE"):
            image_view._read_frame(io.BytesIO(bad), "p.jpg", request)

    jpeg = b"\xff\xd8" + b"\x00" * 16 + b"\xff\xd9"
    part = {"length": len(jpeg), "format": "jpeg", "pixels": [1, 1], "box": [0, 0, 1, 1], "scale": 1.0,
            "encoder": "e", "lossy": True, "lossy_reason": "r", "tile": None, "shrunk": False}
    meta = {"original": [1, 1], "taken_at": None, "decoder": "d", "grid_bound": 1,
            "grid": {"side": 1, "columns": 1, "rows": 1, "image": [1, 1]}, "parts": [part]}
    assert image_view._read_frame(frame(meta, jpeg), "p.jpg", request).parts[0].data == jpeg
    with pytest.raises(image_view.ImageViewError, match="IMAGE_UNDECODABLE"):
        image_view._read_frame(frame(meta, b"not a jpeg" + b"\x00" * 10), "p.jpg", request)
    # A part that names PNG must be one: a format the parent does not check would reach the model unlabelled.
    with pytest.raises(image_view.ImageViewError, match="IMAGE_UNDECODABLE"):
        image_view._read_frame(frame({**meta, "parts": [{**part, "format": "png"}]}, jpeg), "p.jpg", request)

    # A payload past the byte bound refuses whole; served truncated, it would render corrupt.
    big = b"\xff\xd8" + b"\x00" * 9000 + b"\xff\xd9"
    with pytest.raises(image_view.ImageViewError, match="IMAGE_UNDECODABLE"):
        image_view._read_frame(frame({**meta, "parts": [{**part, "length": len(big)}]}, big), "p.jpg", request)

    with pytest.raises(image_view.ImageViewError, match="IMAGE_TOO_LARGE.*smaller max_side"):
        image_view._read_frame(frame({"error": "IMAGE_TOO_LARGE", "smaller_helps": True}), "p.jpg", request)


def test_hostile_inputs_answer_the_personal_codes(vault, cloud_images):
    """Failure caught: a decompression bomb or truncated file escaping its code."""
    from PIL import Image

    from evermatter import preserve

    # A compressed PNG declaring 54 MP: past the decode ceiling, so it reads as too large.
    buf = io.BytesIO()
    Image.new("L", (9000, 6000)).save(buf, format="PNG")
    buf.seek(0)
    bomb = preserve.preserve(
        vault, scope="Test", category="photo", filename="huge.png", content_stream=buf, text="A scan."
    ).path
    with pytest.raises(ValueError, match="IMAGE_TOO_LARGE"):
        _read(vault, path=bomb)

    truncated = preserve.preserve(
        vault, scope="Test", category="photo", filename="cut.jpg",
        content_stream=io.BytesIO(b"\xff\xd8\xff\xe0" + b"\x00" * 64), text="A photo.",
    ).path
    with pytest.raises(ValueError, match="IMAGE_UNDECODABLE"):
        _read(vault, path=truncated)


def test_a_failed_fork_answers_unavailable_with_a_remedy(vault, cloud_images, monkeypatch):
    """Failure caught: a fork or temp-file error reaching the agent as a bare IO_REFUSED."""
    def no_fork(*args, **kwargs):
        raise OSError(11, "resource temporarily unavailable")

    path = _store_photo(vault)
    monkeypatch.setattr(subprocess, "Popen", no_fork)

    with pytest.raises(ValueError, match=r"ORIGINAL_UNAVAILABLE: .*retry"):
        _read(vault, path=path, max_side=256)


def test_decode_child_environment_holds_no_credential(vault, cloud_images, monkeypatch):
    """Failure caught: a cell credential reaching the codec process's environment."""
    envs = []
    popen = subprocess.Popen

    class Capture(popen):
        def __init__(self, args, **kwargs):
            envs.append(kwargs.get("env") or {})
            super().__init__(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Capture)
    path = _store_photo(vault)
    _read(vault, path=path, max_side=256)

    assert envs, "the decode child never ran"
    for env in envs:
        leaked = [name for name in env if "TOKEN" in name or "SECRET" in name
                  or "KEY" in name or "DSN" in name or name.startswith("EVERMATTER_")]
        assert not leaked, f"credentials leaked to the decode child: {leaked}"


def test_a_withheld_heic_photo_starts_no_decode_child(vault, cloud_images, monkeypatch):
    """Failure caught: the child, whose environment does not name the Cloud, decodes the photo after all."""
    import sys
    import types

    from evermatter import preserve

    module = types.ModuleType("pi_heif")
    module.libheif_version = lambda: "1.23.0"
    monkeypatch.setitem(sys.modules, "pi_heif", module)
    sample = Path(__file__).parent / "fixtures" / "media-samples" / "ocr-eng.heic"
    path = preserve.preserve(
        vault, scope="Test", category="photo", filename="pic.heic", content_stream=io.BytesIO(sample.read_bytes()),
        text="A photo.",
    ).path
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: pytest.fail("the decode child started"))
    with pytest.raises(ValueError, match=r"IMAGE_DEPS_MISSING: .*does not open HEIC photos; download the original"):
        _read(vault, path=path, max_side=256)


def test_a_decode_timeout_keeps_the_images_already_shown(vault, cloud_images, monkeypatch):
    """Failure caught: a timed-out decode dropping the images the call already showed.
    The timeout itself is stubbed; the real-child kill has its own test below."""
    first = _store_photo(vault, "a.jpg")
    second = _store_photo(vault, "b.jpg")
    real = image_view._decode_in_child
    calls = []

    def stalled(*args, **kwargs):
        calls.append(1)
        if len(calls) > 1:
            raise image_view.ImageViewError("IMAGE_TIMEOUT", "the child missed the request deadline")
        return real(*args, **kwargs)

    monkeypatch.setattr(image_view, "_decode_in_child", stalled)
    result = _read(vault, paths=[first, second], max_side=256)

    meta = result.structured_content
    assert [item["file_name"] for item in meta["images"]] == ["a.jpg"]
    assert meta["not_shown"] == [second]
    assert "ran out of request time" in meta["outcome"]


def test_a_real_child_killed_at_the_deadline_answers_image_timeout(vault, cloud_images, monkeypatch):
    """Failure caught: a child that finishes or dies as the deadline passes reading as a
    decode failure — or even a success — rather than the timeout it is. No stub of the
    decode: a real child decodes. The deadline cannot pass before it with a short fixed
    budget (the old test's defect: the deadline was past before the child started), so the
    parent's clock jumps past the deadline at the one moment that exercises the race the
    parent owns: the child has just exited, before the parent's next deadline check. The
    exit is observed on the real child handle, so no wall-clock guess decides anything.
    """
    import time as time_module

    from evermatter import request_budget

    path = _store_photo(vault)
    real_monotonic = time_module.monotonic
    real_popen = subprocess.Popen
    children = []
    fired = []

    def capture_child(*args, **kwargs):
        handle = real_popen(*args, **kwargs)
        children.append(handle)
        return handle

    def compressed_monotonic():
        # Once the child has exited, the deadline is past. Before that the clock is honest,
        # so the parent's own deadline kill can never fire first: the answer comes only from
        # the ownership the parent exercises over a child that ended at the deadline.
        if not fired and children and children[0].poll() is not None:
            fired.append(True)
        return real_monotonic() + 3600 if fired else real_monotonic()

    real_decode = image_view._decode_in_child

    def raced_decode(*args, **kwargs):
        return real_decode(*args, **kwargs, clock=compressed_monotonic, start_process=capture_child)

    monkeypatch.setattr(image_view, "_decode_in_child", raced_decode)
    budget = request_budget.RequestBudget(seconds=30)
    token = request_budget._BUDGET.set(budget)
    try:
        with pytest.raises(ValueError, match="IMAGE_TIMEOUT"):
            _read(vault, path=path, max_side=256)
    finally:
        request_budget._BUDGET.reset(token)
    assert fired, "the child never exited inside the read: the test exercises nothing"


def test_a_killed_serving_process_leaves_no_spool_file(vault, cloud_images, monkeypatch):
    """Failure caught: a named spool file surviving a serving process killed mid-decode.
    The decode child is controlled so it reports only after it has read the spool, then stays
    inside the decode; no wall-clock guess decides when the serving process is mid-decode."""
    from evermatter import private_state

    path = _store_photo(vault)
    ready_read, ready_write = os.pipe()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        server_pid = os.fork()
    if server_pid == 0:
        # The fork must never return into pytest: a failed read here would run the rest of the
        # session as a second runner. Whatever happens, this process ends through os._exit.
        code = 1
        try:
            os.close(ready_read)
            real_popen = subprocess.Popen
            real_decode = image_view._decode_in_child

            def paused_decode(_args, **kwargs):
                script = (
                    "import os,sys,time; "
                    "fd=int(sys.argv[1]); "
                    "os.read(0,1); "
                    "os.write(fd,str(os.getpid()).encode()+b'\\n'); "
                    "time.sleep(30)"
                )
                kwargs["pass_fds"] = tuple(kwargs.get("pass_fds", ())) + (ready_write,)
                return real_popen([sys.executable, "-c", script, str(ready_write)], **kwargs)

            def decode_with_paused_child(*args, **kwargs):
                return real_decode(*args, **kwargs, start_process=paused_decode)

            monkeypatch.setattr(image_view, "_decode_in_child", decode_with_paused_child)
            _read(vault, path=path, max_side=256)
            code = 0
        except BaseException:  # noqa: BLE001 - the fork must end through os._exit whatever it raised
            # The parent sees only the exit status, so a failed read must say why before the fork ends.
            traceback.print_exc()
        finally:
            os._exit(code)

    os.close(ready_write)
    decode_pid = None
    server_reaped = False
    try:
        ready = b""
        deadline = time.monotonic() + 10
        while not ready.endswith(b"\n"):
            if time.monotonic() >= deadline:
                pytest.fail("the decode child never reported reading the spool")
            ended, _status = os.waitpid(server_pid, os.WNOHANG)
            if ended:
                server_reaped = True
                pytest.fail("the forked read ended before its decode child started")
            if select.select([ready_read], [], [], 0.1)[0]:
                chunk = os.read(ready_read, 64)
                if not chunk:
                    pytest.fail("the readiness pipe closed before the decode child reported")
                ready += chunk
        decode_pid = int(ready.strip())
        os.kill(server_pid, signal.SIGKILL)
    finally:
        if not server_reaped:
            try:
                os.kill(server_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(server_pid, 0)
        if decode_pid is not None:
            try:
                os.kill(decode_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        os.close(ready_read)

    store = private_state.store(vault, image_view._SPOOL_STORE)
    left = [entry for entry in store.iterdir() if entry.is_file()]
    assert not left, f"spool files left behind by the killed serving process: {left}"


def test_cloud_surface_exposes_image_action_only_when_selected(vault, cloud_images, monkeypatch):
    """Failure caught: the surface offering `image` on a cell that refuses to serve it —
    or still withholding it once the cell can."""
    selected = {
        variant.action
        for command in commands.product_commands_for("mcp", cloud=True)
        if command.name == "read_media"
        for rendering in command.renderings
        for variant in rendering.variants
    }
    assert "image" in selected
    assert not any(
        exclusion.command == "read_media" for exclusion in commands.cloud_surface_exclusions()
    )

    # An images-only cell offers only what it serves: neither the video action nor the preview.
    assert "video" not in selected
    assert "preview" not in selected

    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "")
    withheld = {
        variant.action
        for command in commands.product_commands_for("mcp", cloud=True)
        if command.name == "read_media"
        for rendering in command.renderings
        for variant in rendering.variants
    }
    assert "image" not in withheld
    assert any(
        exclusion.command == "read_media" for exclusion in commands.cloud_surface_exclusions()
    )


def test_each_media_action_follows_only_its_own_engine(cloud_images, monkeypatch):
    """Failure caught: one engine's selection exposing another engine's action."""
    def actions():
        return {
            variant.action
            for command in commands.product_commands_for("mcp", cloud=True)
            if command.name == "read_media"
            for rendering in command.renderings
            for variant in rendering.variants
        }

    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "frames")
    assert actions() == {"video"}

    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    assert actions() == {"preview"}

    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "images,frames")
    assert actions() == {"image", "video"}


def test_a_cloud_cells_media_view_move_follows_the_image_selection(cloud_images, monkeypatch):
    """Failure caught: a search hit offering the `media_view` move on a cell that refuses
    to serve it, or never offering it once the cell selects `images`."""
    from evermatter import capabilities, read_next_action
    from evermatter.public_surface import public_surface

    photo = {"path": "Photos/a.jpg.md", "media_type": "image", "media_file": "Photos/a.jpg"}

    def move_on_cell():
        served = commands.product_commands_for("mcp", cloud=True)
        cell = capabilities.ActiveSurfaceDescriptor(
            surface="mcp", profile="product-cloud", tier2_enabled=True, tool_shape="public",
            product_commands=public_surface().listed_names(served), contributing_commands=served,
        )
        with capabilities.active_surface(cell):
            return read_next_action.move({"hits": [photo]}, search=True)

    move = move_on_cell()
    assert move is not None and move["state"] == "media_view"
    assert move["args"] == {"operation": "media.image", "arguments": {"path": "Photos/a.jpg"}}

    # A frames-only cell keeps withholding the move, exactly as it refuses the action.
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "frames")
    assert move_on_cell() is None


def test_an_images_only_cell_offers_no_video_media_view_move(cloud_images):
    """Failure caught: the search media_view move spelling a video read the cell refuses."""
    from evermatter import capabilities, read_next_action
    from evermatter.public_surface import public_surface

    video = {"path": "Videos/a.mp4.md", "media_type": "video", "media_file": "Videos/a.mp4"}
    served = commands.product_commands_for("mcp", cloud=True)
    cell = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product-cloud", tier2_enabled=True, tool_shape="public",
        product_commands=public_surface().listed_names(served), contributing_commands=served,
    )
    with capabilities.active_surface(cell):
        # The image fixture selects `images` only: no video hit may spell a move.
        assert read_next_action.move({"hits": [video]}, search=True) is None


def test_image_view_engine_status_reports_a_codec_check(cloud_images, monkeypatch):
    """Failure caught: `images` reporting `unavailable` like a missing extraction engine,
    or `enabled` on a platform that cannot bound a child."""
    import importlib.util
    from importlib.machinery import ModuleSpec

    from evermatter import media_engines

    assert media_engines.status()["images"] == media_engines.ENABLED
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == "PIL" else ModuleSpec(name, None))
    assert media_engines.status()["images"] == media_engines.UNAVAILABLE
