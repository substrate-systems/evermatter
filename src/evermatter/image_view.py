"""Show governed still images to the model as image content.

An agent that can only find an image's metadata cannot inspect the photo. This
module reads each requested original through the same custody and full-disclosure
release checks as an original download (`artifact_recovery.stage`), then returns
a JPEG the model can look at, at the size the caller asks for, up to the original
resolution, optionally cropped to a region. The stored original is never changed.

What a model can take changes with the model, so nothing here fixes how many images
a call shows or how large they are: the caller chooses, and the defaults are
settings. The bounds in code protect the serving process only.
"""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

# `artifact_recovery` and `reserved_paths` are imported inside the parent-only functions below: the decode child
# imports this module, and their import chain (the media store, governance) costs it hundreds of ms per decode.
from . import image_codecs, media_types, mode, request_budget

#: `max_side` value that keeps the original resolution.
ORIGINAL = "original"
# Settings: each is the `EVERMATTER_<NAME>` environment value, else the per-machine config key, else
# this default. The long side a call gets when it names none ("original" keeps the original size).
MAX_SIDE_SETTING = "image_view_max_side"
DEFAULT_MAX_SIDE = 1568
# The largest image one inline result may carry, as the base64 an image block sends. The default is
# the Claude API's per-image limit (5 MiB of base64); a larger view is shrunk until it fits and the
# reply links the original.
INLINE_BYTES_SETTING = "image_view_inline_max_bytes"
DEFAULT_INLINE_BYTES = 5 * 1024 * 1024
# The longest side one inline image may have. The default is the Claude API's per-image pixel limit;
# a larger view is shrunk to it and the reply links the original.
INLINE_SIDE_SETTING = "image_view_inline_max_side"
DEFAULT_INLINE_SIDE = 8000
# The base64 one call returns; images past it are listed, not shown. The default keeps a call well
# inside the Claude API's 32 MB request limit, which the rest of the conversation shares.
CALL_BYTES_SETTING = "image_view_max_call_bytes"
DEFAULT_CALL_BYTES = 20 * 1024 * 1024
# Request time kept for one more image before a call stops and lists the rest: a 12 MP phone photo
# decodes and encodes in under 2 s on a desktop, and the response still has to be sent.
_IMAGE_RESERVE_SECONDS = 5.0
_JPEG_QUALITY = 85
# Re-encodes at a smaller size before an oversized view is given up as too large to inline.
_SHRINK_ATTEMPTS = 4
# A larger original is read into memory to decode; past this, the person downloads it instead.
MAX_ORIGINAL_BYTES = 128 * 1024 * 1024
# What one view may hold in memory: the decode child's budget (`media_brakes.IMAGES_VMDATA_MIB`, which a test
# keeps equal to `_BUDGET_MIB`) less a fifth for the interpreter and the allocator.
_BUDGET_MIB = 1024
_BUDGET_BYTES = _BUDGET_MIB * 2**20 * 4 // 5
# Pillow keeps RGB and RGBA pixels at four bytes, and a view holds the decoded image, then three more copies of
# what it shows: the region cut (or the whole image), the turn, the conversion and the shrink each copy it in turn
# while the one before is still held.
_PIXEL_BYTES = 4
_COPIES = 3


def _view_bytes(decoded_pixels: int, shown_pixels: int) -> int:
    """The memory one view holds at its peak, from the pixels decoded and the pixels it cuts out of them."""
    return _PIXEL_BYTES * (decoded_pixels + _COPIES * shown_pixels)


# Decoded pixels, after JPEG's reduced-scale decode, for a view of a whole image: what the budget holds. It is
# 8192 x 6144 and a little more, so the sensors that cameras call 50 MP, and 48 MP phone HEIF photos, view whole.
# A larger JPEG asked for at a smaller size decodes at a reduced scale, and a 13,000 px PNG is refused.
MAX_DECODE_PIXELS = _BUDGET_BYTES // _view_bytes(1, 1)
# One decode at a time bounds the memory that concurrent image reads can take. On Cloud it
# serialises the decode children a cell runs.
_DECODE = threading.Lock()
#: The private store under the vault's state directory where a Cloud read spools one staged
#: original for the decode child. It must be disk-backed (the cell's PVC), never tmpfs or a
#: memory-backed emptyDir: a memory-backed spool charges the cell cgroup outside the child's
#: VmData limit, and the child reads and decodes that file.
_SPOOL_STORE = "image-view"
#: The decode child's answer is a length-prefixed JSON metadata frame, then the JPEG bytes
#: it describes. The metadata is a handful of small fields; a longer head is not ours.
#: Parent and child share this one bound: the parent refuses a longer frame, the child
#: cannot write one past it.
FRAME_META_MAX = 4096
#: Seconds the child's own alarm trails the parent's deadline. The parent owns the
#: deadline and the timeout answer; the child's alarm is only the backstop that reaps
#: the decode when the parent itself dies.
CHILD_ALARM_GRACE_SECONDS = 2.0
#: The environment names the decode child may inherit. This is hygiene, not a
#: credential boundary: the child runs as the same user and can read the parent's
#: environment through /proc regardless. Keeping the list small keeps codec
#: behavior predictable; no secret may ever depend on it.
_CHILD_ENV_KEYS = ("PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
# EXIF tags fixed by the EXIF specification, not by any vault vocabulary.
_EXIF_IFD = 0x8769
_DATE_TIME_ORIGINAL = 0x9003
_DATE_TIME = 0x0132
_ORIENTATION = 0x0112
# Orientation values 5 to 8 rotate the image a quarter turn, so width and height swap.
_QUARTER_TURNS = frozenset({5, 6, 7, 8})


class ImageViewError(ValueError):
    def __init__(self, code: str, reason: str):
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Region:
    """A crop of the upright image, as fractions of its width and height."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True, slots=True)
class ShownImage:
    path: str
    file_name: str
    original_pixels: tuple[int, int]
    shown_pixels: tuple[int, int]
    taken_at: str | None
    jpeg: bytes
    #: True when the view was shrunk below the requested size to fit the inline limit.
    shrunk_to_fit: bool = False


@dataclass(frozen=True, slots=True)
class Shown:
    images: list[ShownImage]
    #: Requested paths left out, in request order, because the call reached its byte limit
    #: (`not_shown_reason` "size") or its request time (`"time"`).
    not_shown: list[str]
    not_shown_reason: str | None = None


def wire_bytes(jpeg: bytes) -> int:
    """What an image block sends for these bytes: their base64 length."""
    return 4 * math.ceil(len(jpeg) / 3)


def _setting(name: str, default: int, *, original: bool = False) -> int | None:
    """A positive integer setting, or None for "original" where `original` allows it."""
    raw = os.environ.get(f"EVERMATTER_{name.upper()}") or mode.read_config().get(name)
    if original and str(raw).strip().lower() == ORIGINAL:
        return None
    return mode.int_setting(name, default)


def resolve_side(
    max_side: int | str | None, *, setting: str = MAX_SIDE_SETTING, default: int = DEFAULT_MAX_SIDE,
) -> int | None:
    """The long side in pixels, or None to keep the original resolution.

    A call that names no size gets `setting`, else `default`.
    """
    if max_side is None:
        return _setting(setting, default, original=True)
    if isinstance(max_side, str) and max_side.strip().lower() == ORIGINAL:
        return None
    if isinstance(max_side, bool) or not isinstance(max_side, int) or max_side < 1:
        raise ImageViewError(
            "IMAGE_MAX_SIDE_INVALID", 'give max_side as a positive number of pixels, or "original"'
        )
    # No decodable image has a side longer than its pixel ceiling: a larger request asks for the original.
    return None if max_side > MAX_DECODE_PIXELS else max_side


def resolve_region(region: Sequence[float] | None) -> Region | None:
    """`[x, y, width, height]` as fractions of the upright image, or None for the whole image."""
    if region is None:
        return None
    try:
        x, y, width, height = (float(value) for value in region)
    except (TypeError, ValueError):
        x = y = width = height = math.nan
    # The tolerance lets a client's float sum, such as 0.7 + 0.3, end at the edge.
    if not (
        0 <= x < 1 and 0 <= y < 1 and 0 < width <= 1 - x + 1e-9 and 0 < height <= 1 - y + 1e-9
    ):
        raise ImageViewError(
            "IMAGE_REGION_INVALID",
            "give region as [x, y, width, height], fractions of the upright image from its top-left "
            "corner, with x + width and y + height at most 1",
        )
    return Region(x, y, min(width, 1 - x), min(height, 1 - y))


def _taken_at(image) -> str | None:
    """The camera's capture time as EXIF records it (local time, no zone), or None."""
    from datetime import datetime

    try:
        exif = image.getexif()
        value = exif.get_ifd(_EXIF_IFD).get(_DATE_TIME_ORIGINAL) or exif.get(_DATE_TIME)
        # EXIF writes "YYYY:MM:DD HH:MM:SS"; its "unknown" value of blanks and colons fails to parse.
        return datetime.strptime(str(value).strip("\x00 "), "%Y:%m:%d %H:%M:%S").isoformat()
    except Exception:  # noqa: BLE001 -- a missing or malformed EXIF date only loses the optional date.
        return None


def _rgb(image):
    """Convert any decoded mode to RGB for JPEG, flattening transparency onto white."""
    from PIL import Image

    if image.mode == "P" and "transparency" in image.info:
        image = image.convert("RGBA")
    if "A" in image.getbands():
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, (0, 0), rgba.getchannel("A"))
        return background
    if image.mode.startswith("I"):
        # 16-bit and 32-bit integer greyscale: scale to 8 bits, or every pixel clips to white.
        return image.convert("I").point(lambda value: value / 256).convert("L").convert("RGB")
    return image if image.mode == "RGB" else image.convert("RGB")


def _region_decode_ceiling() -> int:
    """The decoded pixels a region read accepts: Pillow's own bound on one decode, else what the budget holds."""
    from PIL import Image

    return Image.MAX_IMAGE_PIXELS or _BUDGET_BYTES // _PIXEL_BYTES


# What turns a stored image upright, by EXIF orientation: the table Pillow's `exif_transpose` uses.
_UPRIGHT = {
    2: "FLIP_LEFT_RIGHT", 3: "ROTATE_180", 4: "FLIP_TOP_BOTTOM", 5: "TRANSPOSE",
    6: "ROTATE_270", 7: "TRANSVERSE", 8: "ROTATE_90",
}


def _stored_box(region: Region, stored: tuple[int, int], orientation: int | None) -> tuple[int, int, int, int]:
    """The pixel box in the stored image that, turned upright, is the region of the upright image."""
    width, height = stored[::-1] if orientation in _QUARTER_TURNS else stored
    left = min(round(region.x * width), width - 1)
    top = min(round(region.y * height), height - 1)
    right = min(width, max(left + 1, round((region.x + region.width) * width)))
    bottom = min(height, max(top + 1, round((region.y + region.height) * height)))
    stored_width, stored_height = stored
    return {
        2: (stored_width - right, top, stored_width - left, bottom),
        3: (stored_width - right, stored_height - bottom, stored_width - left, stored_height - top),
        4: (left, stored_height - bottom, right, stored_height - top),
        5: (top, left, bottom, right),
        6: (top, stored_height - right, bottom, stored_height - left),
        7: (stored_width - bottom, stored_height - right, stored_width - top, stored_height - left),
        8: (stored_width - bottom, left, stored_width - top, right),
    }.get(orientation, (left, top, right, bottom))


def _render(
    source: BinaryIO, suffix: str, max_side: int | None, region: Region | None, inline_bytes: int, inline_side: int,
    *, pixels_only: bool = False,
) -> tuple[tuple[int, int], tuple[int, int], str | None, bytes, bool]:
    from PIL import Image, ImageOps

    with image_codecs.open_image(source, suffix=suffix, max_pixels=MAX_DECODE_PIXELS) as opened:
        # The stored size, before a reduced-scale decode changes what `size` reports.
        stored = opened.size
        if max_side is not None:
            # JPEG decodes directly at a reduced scale; other formats ignore the draft request.
            if region is None:
                opened.draft("RGB", (max_side, max_side))
            else:
                # The crop's long side must keep max_side pixels. It spans at least the larger region
                # fraction of the stored short side, so that bounds the reduction from below.
                scale = max_side / (max(region.width, region.height) * min(stored))
                if scale < 1:
                    opened.draft("RGB", (math.ceil(stored[0] * scale), math.ceil(stored[1] * scale)))
        # The header names the decode size. Check it before anything that loads pixels:
        # Pillow decodes a whole PNG to read EXIF that follows the image data.
        decoded = opened.size[0] * opened.size[1]
        smaller_helps = opened.format == "JPEG"  # Only JPEG decodes at a reduced scale.
        if region is None:
            over = decoded > MAX_DECODE_PIXELS
        else:
            # A region is cut out of the decoded pixels before anything else copies them, so the decode may be
            # larger than a whole view could hold, up to Pillow's own bound on one decode (no warning below it).
            # The cut is counted from the region's fractions, which turning leaves alone.
            ceiling = _region_decode_ceiling()
            cut = math.ceil(region.width * opened.size[0] + 1) * math.ceil(region.height * opened.size[1] + 1)
            over = decoded > ceiling or _view_bytes(decoded, cut) > _BUDGET_BYTES
            smaller_helps = smaller_helps or decoded <= ceiling  # a smaller region fits what whole could not
        if over:
            raise _TooLarge(smaller_helps=smaller_helps)
        exif = opened.getexif()
        orientation = exif.get(_ORIENTATION)
        original = stored if orientation not in _QUARTER_TURNS else stored[::-1]
        taken_at = _taken_at(opened)
        if region is None:
            image = ImageOps.exif_transpose(opened)
        else:
            # Cut the region out in the stored orientation, then turn only the cut: turning first would copy
            # the whole decoded image.
            # Some decoders (TIFF) turn the image upright as they load it and drop its orientation, so read the
            # orientation after the load, or the cut is turned twice.
            opened.load()
            orientation = opened.getexif().get(_ORIENTATION)
            image = opened.crop(_stored_box(region, opened.size, orientation))
            transpose = _UPRIGHT.get(orientation)
            if transpose is not None:
                image = image.transpose(Image.Transpose[transpose])
        # Pillow shrinks bilevel and palette images by nearest neighbour, which drops thin
        # strokes in scans; give them a mode that LANCZOS resamples.
        if image.mode == "1":
            image = image.convert("L")
        elif image.mode == "P":
            image = image.convert("RGBA" if "transparency" in image.info else "RGB")
        # Shrink before the remaining conversions, so they copy the small image.
        if max_side is not None:
            image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        shrunk = max(image.size) > inline_side
        image.thumbnail((inline_side, inline_side), Image.Resampling.LANCZOS)
        image = _rgb(image)
        if pixels_only:
            image.info.clear()  # Pillow otherwise takes the JPEG comment from the decoded image.
        jpeg, shrank_to_fit = fit_jpeg(image, inline_bytes, _jpeg)
        return original, image.size, taken_at, jpeg, shrunk or shrank_to_fit


def fit_jpeg(image, inline_bytes: int, encode: Callable[..., bytes]) -> tuple[bytes, bool]:
    """Encode within the base64 budget, shrinking the supplied image if needed."""
    from PIL import Image

    jpeg = encode(image)
    shrunk = False
    for _ in range(_SHRINK_ATTEMPTS):
        if wire_bytes(jpeg) <= inline_bytes:
            break
        # JPEG size grows about with the pixel count; aim a little under the limit.
        scale = math.sqrt(inline_bytes / wire_bytes(jpeg)) * 0.9
        image.thumbnail(
            (max(1, int(image.size[0] * scale)), max(1, int(image.size[1] * scale))),
            Image.Resampling.LANCZOS,
        )
        jpeg, shrunk = encode(image), True
    if wire_bytes(jpeg) > inline_bytes:
        raise _TooLarge(smaller_helps=True)
    return jpeg, shrunk


def render_preview(source: BinaryIO, suffix: str, *, max_side: int, inline_bytes: int) -> bytes:
    """Render the upright pixels of a held source within the preview's smaller budget."""
    with _DECODE:
        return _render(source, suffix, max_side, None, inline_bytes, max_side, pixels_only=True)[3]


def render_view(
    source: BinaryIO, suffix: str, max_side: int | None, region: Region | None,
    inline_bytes: int, inline_side: int,
) -> tuple[tuple[int, int], tuple[int, int], str | None, bytes, bool]:
    """The metadata-returning render the Cloud decode child runs. The parent's `_DECODE`
    serialises children, so the child takes no lock of its own."""
    return _render(source, suffix, max_side, region, inline_bytes, inline_side)


def _jpeg(image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
    return out.getvalue()


class _TooLarge(Exception):
    def __init__(self, *, smaller_helps: bool):
        super().__init__()
        self.smaller_helps = smaller_helps


def _call_text(command: str, arguments: dict[str, object]) -> str:
    """A call written the way the serving surface spells it, so the refusal names a tool the caller has."""
    from . import capabilities

    return capabilities.active_call_text(command, arguments)


def _download_call(path: str) -> str:
    return _call_text("transfer_artifact", {"operation": "download", "artifact": path})


def _download_instead(path: str, *, smaller_helps: bool = False) -> str:
    """The refusal text, naming a smaller request only where one can be shown."""
    if smaller_helps:
        return (
            f"{path} is too large to show at this size; ask for a smaller max_side or a region, "
            f"or download the original with {_download_call(path)}"
        )
    return f"{path} is too large to show; download the original with {_download_call(path)}"


def _check_image_kind(copied, descriptor: dict, path: str) -> tuple[str, str, str]:
    """The stored path, file name and suffix, with the refusals an image read can make."""
    original_path = descriptor["path"]
    suffix = Path(original_path).suffix.lower()
    kind = media_types.media_type_for(original_path)
    if kind == "video":
        raise ImageViewError(
            "NOT_AN_IMAGE", f"{path} is a video; read it with {_call_text('read_media', {'media': 'video', 'path': path})}"
        )
    if kind != "image":
        raise ImageViewError(
            "IMAGE_FORMAT_UNSUPPORTED",
            f"{path} ({suffix or 'no extension'}) cannot be shown as an image; "
            f"download the original with {_download_call(path)}",
        )
    if copied.size > MAX_ORIGINAL_BYTES:
        raise ImageViewError("IMAGE_TOO_LARGE", _download_instead(path))
    return original_path, descriptor["file_name"], suffix


def _read_original(vault_root: Path, path: str, who) -> tuple[str, str, str, bytes]:
    """The stored path, file name, suffix and verified bytes of one requested image."""
    from . import artifact_recovery, reserved_paths

    # The recovery slot covers the verified read only; downloads share the two slots.
    with artifact_recovery.stage(vault_root, path, who) as (copied, descriptor):
        original_path, file_name, suffix = _check_image_kind(copied, descriptor, path)
        # `stage` hands over a held handle; read_held refuses bytes read across a change.
        return original_path, file_name, suffix, reserved_paths.read_held(copied, 0, copied.size)


def _spool_original(vault_root: Path, path: str, who):
    """Stage the original and copy its verified bytes into an unlinked private file for the decode child.

    The recovery slot is released when the stage exits — before the child decodes — exactly
    as the personal path releases it before its in-process decode. The file is unlinked
    from the start, so a killed process leaves nothing behind in the store; it is still
    created under the disk-backed state root, because a memory-backed copy would charge
    the cell cgroup outside the child's VmData limit.
    """
    from . import artifact_recovery, private_state, reserved_paths

    with artifact_recovery.stage(vault_root, path, who) as (copied, descriptor):
        original_path, file_name, suffix = _check_image_kind(copied, descriptor, path)
        store = private_state.store(vault_root, _SPOOL_STORE)
        spool = tempfile.TemporaryFile(dir=store)
        try:
            source = copied.held
            if source is None:
                raise reserved_paths.ReservedPathLeafError("IO_REFUSED")
            source.stream.seek(0)
            try:
                shutil.copyfileobj(source.stream, spool, 1024 * 1024)
            except OSError as error:
                # A full spool filesystem is the same refusal the personal path's read makes.
                raise reserved_paths.ReservedPathLeafError("IO_REFUSED") from error
            if source.current_version() != copied.source_version:
                raise reserved_paths.ReservedPathLeafError("IDENTITY_CHANGED")
        except BaseException:
            spool.close()
            raise
        spool.seek(0)
        return original_path, file_name, suffix, spool, store


def _child_environment(spool_dir: Path) -> dict[str, str]:
    # The child gets an allow-listed environment; `_CHILD_ENV_KEYS` names the constraint.
    env = {name: os.environ[name] for name in _CHILD_ENV_KEYS if os.environ.get(name)}
    # A codec's scratch lands beside the spool: private, and disk-backed for the same reason.
    env["TMPDIR"] = str(spool_dir)
    env["OPENBLAS_NUM_THREADS"] = env["OMP_NUM_THREADS"] = env["MKL_NUM_THREADS"] = "1"
    return env


def _request_cancelled() -> bool:
    """The serving request's cancel event — the one `server` arms through `async_owner`."""
    from . import video_frames_worker

    return video_frames_worker.request_cancelled()


def _stop_child(child: subprocess.Popen) -> None:
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        child.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _is_jpeg(data: bytes) -> bool:
    return len(data) > 4 and data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"


def _undecodable(path: str) -> ImageViewError:
    return ImageViewError("IMAGE_UNDECODABLE", f"{path} could not be decoded as an image")


def render_failure(error: Exception) -> dict | None:
    """The refusal frame a failed `render_view` maps to, or None for an error that is not a decode failure.

    The in-process read and the decode child both map through this one function; `_refusal` turns its
    frame, or the child's, into the text the caller sees.
    """
    if isinstance(error, ImportError):
        return {"error": "IMAGE_DEPS_MISSING", "reason": str(error)}
    from PIL import Image

    if isinstance(error, _TooLarge):
        return {"error": "IMAGE_TOO_LARGE", "smaller_helps": error.smaller_helps}
    if isinstance(error, (Image.DecompressionBombError, MemoryError)):
        # A decoder out of memory names the same remedy as a declared size over the ceiling.
        return {"error": "IMAGE_TOO_LARGE", "smaller_helps": False}
    if isinstance(error, (OSError, ValueError)):
        return {"error": "IMAGE_UNDECODABLE"}
    return None


def _refusal(path: str, frame: dict) -> ImageViewError:
    """The refusal for a failure frame; an unknown code is an undecodable image."""
    code = frame.get("error")
    if code == "IMAGE_TOO_LARGE":
        return ImageViewError("IMAGE_TOO_LARGE", _download_instead(path, smaller_helps=bool(frame.get("smaller_helps"))))
    if code == "IMAGE_DEPS_MISSING":
        return ImageViewError("IMAGE_DEPS_MISSING", str(frame.get("reason") or "the image codec is not installed"))
    return _undecodable(path)


def _read_frame(output, path: str, inline_bytes: int) -> tuple[tuple[int, int], tuple[int, int], str | None, bytes, bool]:
    """The child's bounded, validated answer; a malformed or oversized frame refuses."""
    raw = output.read(4)
    if len(raw) != 4:
        raise _undecodable(path)
    (meta_len,) = struct.unpack("!I", raw)
    if meta_len > FRAME_META_MAX:
        raise _undecodable(path)
    try:
        meta = json.loads(output.read(meta_len))
    except ValueError:
        raise _undecodable(path) from None
    if not isinstance(meta, dict):
        raise _undecodable(path)
    if meta.get("error") is not None:
        raise _refusal(path, meta)
    jpeg = output.read(inline_bytes + 1)
    if len(jpeg) > inline_bytes:
        # A frame past the byte bound is not the child's answer: refuse it whole rather
        # than serve a truncated image. The bound reads base64-wire bytes in `fit_jpeg`,
        # so a valid payload always ends short of it.
        raise _undecodable(path)
    try:
        original = (int(meta["original"][0]), int(meta["original"][1]))
        size = (int(meta["size"][0]), int(meta["size"][1]))
    except (KeyError, TypeError, IndexError, ValueError):
        raise _undecodable(path) from None
    if not _is_jpeg(jpeg):
        raise _undecodable(path)
    taken_at = meta["taken_at"] if isinstance(meta.get("taken_at"), str) else None
    return original, size, taken_at, jpeg, bool(meta.get("shrunk"))


def _decode_in_child(
    spool, store: Path, suffix: str, side: int | None, crop: Region | None,
    inline_bytes: int, inline_side: int, path: str,
    # Test seams: no product caller passes them; tests inject the clock and the process starter.
    *, clock: Callable[[], float] | None = None,
    start_process: Callable[..., subprocess.Popen] | None = None,
) -> tuple[tuple[int, int], tuple[int, int], str | None, bytes, bool]:
    """Decode one spooled image in the bounded child, within the request's remaining budget.

    The parent owns the deadline: a child that dies at or past it answers IMAGE_TIMEOUT
    whatever its own signal, and the child's own alarm is only the later backstop.
    """
    from . import artifact_recovery, media_brakes, media_engines

    clock = time.monotonic if clock is None else clock
    start_process = subprocess.Popen if start_process is None else start_process
    config = media_brakes.settings()
    # The images budget is the child's whole cap — its margin is inside the budget. This VmData
    # limit enforces it; the scheduler sees the pod's request raised by the budget over the
    # admission fraction, not this number.
    memory_limit = config.budget_for(media_engines.IMAGES).vmdata_bytes
    budget = request_budget.current()
    deadline = (budget.deadline if budget is not None else clock() + request_budget.budget_seconds())
    deadline -= request_budget.DELIVERY_RESERVE_SECONDS
    # The request's own deadline bounds how long a second caller may wait for the decode slot.
    if not _DECODE.acquire(timeout=max(0.0, deadline - clock())):
        raise ImageViewError(
            "IMAGE_TIMEOUT",
            f"another image was still decoding when the request ran out of time; retry {path} on its own",
        )
    child = None
    try:
        region = "-" if crop is None else f"{crop.x},{crop.y},{crop.width},{crop.height}"
        spool.seek(0)
        try:
            output = tempfile.TemporaryFile(dir=store)
        except OSError as error:
            # A spool filesystem that cannot hold the decode's frame is the refusal the
            # personal path's failed read answers: the original cannot be shown now.
            raise artifact_recovery.RecoveryUnavailable from error
        with output:
            try:
                # The child reads the original as its seekable stdin: there is no path to leak,
                # and the unlinked file dies with the last open descriptor.
                child = start_process(
                    [
                        sys.executable, "-m", "evermatter.media_preview_child", "view",
                        suffix, str(side or 0), region,
                        str(inline_bytes), str(inline_side), str(memory_limit),
                        str(deadline + CHILD_ALARM_GRACE_SECONDS),
                    ],
                    stdin=spool, stdout=output, stderr=subprocess.DEVNULL,
                    env=_child_environment(store), start_new_session=True,
                )
            except OSError as error:
                # A fork the cell cannot make is the same answer again: the original
                # cannot be shown now, and a retry shortly may find the headroom.
                raise artifact_recovery.RecoveryUnavailable from error
            while True:
                if _request_cancelled():
                    _stop_child(child)
                    raise ImageViewError("IMAGE_CANCELLED", f"the request showing {path} was cancelled")
                if clock() >= deadline:
                    _stop_child(child)
                    raise ImageViewError(
                        "IMAGE_TIMEOUT",
                        f"{path} could not be decoded before the request deadline; "
                        f"download the original with {_download_call(path)}",
                    )
                try:
                    child.wait(timeout=min(0.05, max(0.0, deadline - clock())))
                    break
                except subprocess.TimeoutExpired:
                    continue
            if clock() >= deadline:
                # The parent's deadline owns the answer: a child that ends at or past it —
                # by its own alarm, a signal, or a late finish — is the timeout, not a decode failure.
                raise ImageViewError(
                    "IMAGE_TIMEOUT",
                    f"{path} could not be decoded before the request deadline; "
                    f"download the original with {_download_call(path)}",
                )
            if child.returncode != 0:
                raise _undecodable(path)
            output.seek(0)
            return _read_frame(output, path, inline_bytes)
    finally:
        # A still-running child is killed before the decode slot releases, or the next
        # decode could run beside it and double the memory the slot exists to bound.
        if child is not None and child.poll() is None:
            _stop_child(child)
        _DECODE.release()


def _show_one_cloud(
    vault_root: Path, path: str, who, side: int | None, crop: Region | None,
    inline_bytes: int, inline_side: int,
) -> ShownImage:
    """The Cloud path: stage and spool in the parent, decode in the bounded child."""
    original_path, file_name, suffix, spool, store = _spool_original(vault_root, path, who)
    try:
        original, size, taken_at, jpeg, shrunk = _decode_in_child(
            spool, store, suffix, side, crop, inline_bytes, inline_side, path
        )
    finally:
        spool.close()
    return ShownImage(original_path, file_name, original, size, taken_at, jpeg, shrunk)


def _show_one(
    vault_root: Path, path: str, who, side: int | None, crop: Region | None,
    inline_bytes: int, inline_side: int,
) -> ShownImage:
    """The personal path: the serving process itself decodes the staged original."""
    original_path, file_name, suffix, data = _read_original(vault_root, path, who)

    try:
        with _DECODE:
            original, size, taken_at, jpeg, shrunk = _render(io.BytesIO(data), suffix, side, crop, inline_bytes, inline_side)
    except Exception as error:
        frame = render_failure(error)
        if frame is None:
            raise
        raise _refusal(path, frame) from error
    finally:
        del data
    return ShownImage(original_path, file_name, original, size, taken_at, jpeg, shrunk)


def show(
    vault_root: Path,
    selected: list[str],
    *,
    max_side: int | str | None = None,
    region: Sequence[float] | None = None,
) -> Shown:
    """Return each selected image, in order, or raise for the first one that cannot be shown.

    Images past the call's byte limit are returned in `not_shown`, never dropped silently.
    """
    if not selected:
        raise ImageViewError("MEDIA_PATH_REQUIRED", "give the path of the image to show")
    side = resolve_side(max_side)
    crop = resolve_region(region)
    inline_bytes = _setting(INLINE_BYTES_SETTING, DEFAULT_INLINE_BYTES)
    inline_side = _setting(INLINE_SIDE_SETTING, DEFAULT_INLINE_SIDE)
    call_bytes = _setting(CALL_BYTES_SETTING, DEFAULT_CALL_BYTES)
    from . import artifact_recovery, cloud_cell

    who = artifact_recovery.delegated_principal()

    cloud = cloud_cell.cloud_mode_enabled()
    shown: list[ShownImage] = []
    held = 0
    for index, path in enumerate(selected):
        if shown and held >= call_bytes:
            return Shown(shown, list(selected[index:]), "size")
        # A call that would outrun the request returns what it has and lists the rest.
        if shown and not request_budget.can_afford(_IMAGE_RESERVE_SECONDS):
            return Shown(shown, list(selected[index:]), "time")
        try:
            item = (
                _show_one_cloud(vault_root, path, who, side, crop, inline_bytes, inline_side)
                if cloud
                else _show_one(vault_root, path, who, side, crop, inline_bytes, inline_side)
            )
        except artifact_recovery.RecoveryUnavailable:
            # The request's deadline also ends a staged read; past it, return what was shown.
            budget = request_budget.current()
            if shown and budget is not None and budget.remaining() <= 0:
                return Shown(shown, list(selected[index:]), "time")
            raise
        except ImageViewError as error:
            # A timed-out decode child is the same exhaustion the budget check answers.
            if error.code == "IMAGE_TIMEOUT" and shown:
                return Shown(shown, list(selected[index:]), "time")
            raise
        if shown and held + wire_bytes(item.jpeg) > call_bytes:
            return Shown(shown, list(selected[index:]), "size")
        held += wire_bytes(item.jpeg)
        shown.append(item)
    return Shown(shown, [])
