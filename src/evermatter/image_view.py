"""Show governed still images to the model as image content.

An agent that can only find an image's metadata cannot inspect the photo. This
module reads each requested original through the same custody and full-disclosure
release checks as an original download (`artifact_recovery.stage`), then returns
a view the model can look at: a JPEG at the size the caller asks for, or, at the
original scale, an exact PNG of the decoded pixels, whole or one tile at a time.
Every view names its original, its box, its scale, its codecs and whether it is
lossy. The stored original is never changed.

What a model can take changes with the model and the client, so nothing here fixes
how large a view is: the caller chooses, the client class's limits come from
`image_client_limits`, and settings override them. The bounds in code protect the
serving process only.
"""

from __future__ import annotations

import hashlib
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
from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from functools import partial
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
# The largest image one inline result may carry, as the base64 an image block sends; a larger scaled
# view is shrunk until it fits and the reply links the original. The longest side one inline image may
# have; a larger scaled view is shrunk to it. The base64 one call returns; images and tiles past it are
# listed, not shown. Each setting, where set, overrides the client class's row in `image_client_limits`.
INLINE_BYTES_SETTING = "image_view_inline_max_bytes"
INLINE_SIDE_SETTING = "image_view_inline_max_side"
CALL_BYTES_SETTING = "image_view_max_call_bytes"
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
#: The decode child's answer is a length-prefixed JSON metadata frame, then the image bytes
#: it describes. The metadata names each image of the call (at most `MAX_TILES_PER_CALL`);
#: a longer head is not ours. Parent and child share this one bound: the parent refuses a
#: longer frame, the child cannot write one past it.
FRAME_META_MAX = 256 * 1024
#: Tiles one call may ask for. It bounds the child's argument and its frame; the call's byte
#: limit stops a call of real tiles long before it.
MAX_TILES_PER_CALL = 256
#: Seconds the child's own alarm trails the parent's deadline. The parent owns the
#: deadline and the timeout answer; the child's alarm is only the backstop that reaps
#: the decode when the parent itself dies.
CHILD_ALARM_GRACE_SECONDS = 2.0
#: The environment names the decode child may inherit. This is hygiene, not a
#: credential boundary: the child runs as the same user and can read the parent's
#: environment through /proc regardless. Keeping the list small keeps codec
#: behavior predictable; no secret may ever depend on it.
_CHILD_ENV_KEYS = ("PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SYSTEMROOT")
# EXIF tags fixed by the EXIF specification, not by any vault vocabulary.
_EXIF_IFD = 0x8769
_DATE_TIME_ORIGINAL = 0x9003
_DATE_TIME = 0x0132
_ORIENTATION = 0x0112
# Orientation values 5 to 8 rotate the image a quarter turn, so width and height swap.
_QUARTER_TURNS = frozenset({5, 6, 7, 8})
# Pillow's TIFF reader reports the upright size before it loads, then turns the pixels as it loads them and
# drops the orientation (TiffImagePlugin `_setup` and `load_end`); every other reader reports the stored size.
_UPRIGHT_ON_LOAD = frozenset({"TIFF"})


#: Clockwise turns a caller may ask for, in degrees, and the Pillow transpose that makes each (Pillow's
#: ROTATE_ names turn anticlockwise).
_ROTATIONS = {90: "ROTATE_270", 180: "ROTATE_180", 270: "ROTATE_90"}
#: The turns `rotate` and a grant's `rotation` accept.
ROTATIONS = tuple(_ROTATIONS)
#: What a turned view counts its tiles in; read_instructions and every reply with `rotate` say it.
ROTATION_FRAME = (
    "rotate turns only the images shown: tile_grid, tile and source_box count in the upright original before "
    "the turn, so the same tiles serve any rotate."
)
# The decoded modes a PNG view stores unchanged, with their bits per pixel: the modes Pillow's PNG writer takes
# whole, a closed set that Pillow and the PNG specification fix.
_PNG_BITS = {"1": 1, "L": 8, "P": 8, "LA": 16, "RGB": 24, "RGBA": 32, "I;16": 16, "I;16B": 16}
# Bits per sample that a decoded mode holds, where it is not 8.
_SAMPLE_BITS = {"1": 1, "I;16": 16, "I;16B": 16, "I;16L": 16, "I": 32, "F": 32}
# Pillow's premultiplied and palette alpha modes, and the PNG mode each converts to whole.
_ALPHA_MODES = {"PA": "RGBA", "RGBa": "RGBA", "La": "LA"}
# Pillow formats whose files hold at most 8 bits per sample: a decode to 8 bits keeps them whole.
_AT_MOST_EIGHT_BITS = frozenset({"JPEG", "MPO", "GIF", "BMP", "WEBP"})
# Pillow writes one IDAT chunk per encoder buffer of 64 KiB or more; a smaller floor keeps the bound safe.
_IDAT_MIN = 4096
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"
# Covering tile calls a refusal spells out; it names where the rest continue.
_LISTED_CALLS = 8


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
class Limits:
    """One call's image limits: the client class's row, each value overridden by its setting where set."""

    inline_bytes: int
    inline_side: int
    call_bytes: int
    #: The client class's side that its models take without resampling, never above `inline_side`.
    tile_side: int
    client_class: str
    #: True when a measurement showed this client hands an image within these limits to its model as sent.
    #: A setting above the measured row's values voids it: the measurement says nothing about larger images.
    passes_unchanged: bool = False


@dataclass(frozen=True, slots=True)
class ViewRequest:
    """What one image read asks for, after validation. The decode child receives it as JSON."""

    #: The long side of a scaled JPEG view; None keeps the original scale.
    side: int | None
    region: Region | None = None
    rotate: int = 0
    #: A tile call's `[column, row]` pairs, in the order asked; empty for any other view.
    tiles: tuple[tuple[int, int], ...] = ()
    inline_bytes: int = 0
    inline_side: int = 0
    call_bytes: int = 0
    tile_side: int = 0
    #: The side of the tile_grid a tile call's `[column, row]` pairs count in, as a reply named it; 0 for
    #: this connection's own grid. Without it a limit change would move every pair to another box.
    grid_side: int = 0
    #: The monotonic time past which a tile call encodes no further tile; None never stops early.
    stop_at: float | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> ViewRequest:
        data = json.loads(text)
        region = data.pop("region")
        return cls(
            **{**data, "tiles": tuple((col, row) for col, row in data["tiles"])},
            region=None if region is None else Region(**region),
        )


@dataclass(frozen=True, slots=True)
class Grid:
    """The tiles of an upright original: `columns` by `rows` squares of `side` px, edge tiles smaller."""

    side: int
    columns: int
    rows: int
    image: tuple[int, int]

    def box(self, col: int, row: int) -> tuple[int, int, int, int]:
        """The tile's left, top, right and bottom in upright original pixels."""
        left, top = col * self.side, row * self.side
        return left, top, min(left + self.side, self.image[0]), min(top + self.side, self.image[1])

    def as_dict(self) -> dict:
        return {"side": self.side, "columns": self.columns, "rows": self.rows, "image": list(self.image)}


@dataclass(frozen=True, slots=True)
class Part:
    """One image a view returns, and what it is of."""

    data: bytes
    #: "png" for an exact view at the original scale, "jpeg" for a scaled view.
    format: str
    #: The shown width and height, after `rotate`.
    pixels: tuple[int, int]
    #: Left, top, width and height of what it shows, in upright original pixels.
    box: tuple[int, int, int, int]
    #: Shown pixels per original pixel, at most 1.
    scale: float
    encoder: str
    lossy: bool
    lossy_reason: str | None
    tile: tuple[int, int] | None = None
    #: True when the client's per-image limit shrank a scaled view below the size asked for.
    shrunk: bool = False


@dataclass(frozen=True, slots=True)
class SkippedTile:
    """A tile a call did not show: `wire_bytes` is measured when it was encoded, else a worst-case bound."""

    tile: tuple[int, int]
    box: tuple[int, int, int, int]
    wire_bytes: int
    measured: bool


@dataclass(frozen=True, slots=True)
class Rendered:
    """What one decode returns: the original's facts, its tile grid, and the images it encoded."""

    original: tuple[int, int]
    taken_at: str | None
    decoder: str
    grid: Grid
    #: The worst-case base64 bytes of every tile of the grid.
    grid_bound: int
    parts: tuple[Part, ...]
    skipped: tuple[SkippedTile, ...] = ()
    #: "size" or "time" when a tile call stopped before every tile asked for.
    skipped_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ShownImage:
    path: str
    file_name: str
    #: The stored original's SHA-256, as custody recorded and verified it.
    original_sha256: str
    original_pixels: tuple[int, int]
    taken_at: str | None
    decoder: str
    grid: Grid
    part: Part
    rotation: int = 0

    @property
    def data(self) -> bytes:
        return self.part.data


@dataclass(frozen=True, slots=True)
class Shown:
    images: list[ShownImage]
    #: Requested paths left out, in request order, because the call reached its byte limit
    #: (`not_shown_reason` "size"), its request time ("time") or both after adding readings ("size_and_time").
    not_shown: list[str]
    not_shown_reason: str | None = None
    #: A tile call's tiles left out, in request order, for the same two reasons.
    tiles_not_shown: tuple[SkippedTile, ...] = ()
    #: A tile call's whole grid at its worst case, and the call's byte limit it is compared with.
    grid_bound: int | None = None
    call_bytes: int | None = None
    #: A tile call's grid, which names its side even when no tile was shown.
    grid: Grid | None = None


def _wire(size: int) -> int:
    return 4 * math.ceil(size / 3)


def wire_bytes(data: bytes) -> int:
    """What an image block sends for these bytes: their base64 length."""
    return _wire(len(data))


def _setting(name: str, default: int, *, original: bool = False) -> int | None:
    """A positive integer setting, or None for "original" where `original` allows it."""
    raw = os.environ.get(f"EVERMATTER_{name.upper()}") or mode.read_config().get(name)
    if original and str(raw).strip().lower() == ORIGINAL:
        return None
    return mode.int_setting(name, default)


def limits() -> Limits:
    """This call's image limits: the client class's row, each value overridden by its setting where set."""
    from . import image_client_limits

    row = image_client_limits.current()
    inline_bytes = mode.int_setting(INLINE_BYTES_SETTING, row.inline_bytes)
    inline_side = mode.int_setting(INLINE_SIDE_SETTING, row.inline_side)
    return Limits(
        inline_bytes=inline_bytes,
        inline_side=inline_side,
        call_bytes=mode.int_setting(CALL_BYTES_SETTING, row.call_bytes),
        tile_side=min(row.tile_side, inline_side),
        client_class=row.name,
        passes_unchanged=row.passes_unchanged and inline_bytes <= row.inline_bytes and inline_side <= row.inline_side,
    )


#: The door operation that reads images: a closed API name.
OPERATION = "media.image"


def features() -> dict:
    """What `media.image` does for this connection: its views, the client class's limits with their source,
    and where the whole original comes from. `read_instructions` returns it for the operation."""
    from . import image_client_limits

    row = image_client_limits.current()
    bounds = limits()
    values = {
        "tile_side": bounds.tile_side, "inline_bytes": bounds.inline_bytes,
        "inline_side": bounds.inline_side, "call_bytes": bounds.call_bytes,
    }
    from_row = {"tile_side": row.tile_side, "inline_bytes": row.inline_bytes,
                "inline_side": row.inline_side, "call_bytes": row.call_bytes}
    # The row's documentation sources only the values a setting left alone.
    overridden = [name for name, value in values.items() if value != from_row[name]]
    client_class: dict = {"name": bounds.client_class, **values, "passes_unchanged": bounds.passes_unchanged}
    if len(overridden) < len(values):
        client_class["source"] = {"url": row.source_url, "read": row.source_read}
        if row.source_measured:
            client_class["source"]["measured"] = row.source_measured
        if overridden:
            client_class["source"]["covers"] = [name for name in values if name not in overridden]
    if overridden:
        client_class["set_by_setting"] = overridden
    client_class["hint"] = "The class is read from the client's name; it sizes images and grants nothing. Settings override it."
    return {
        "served": True,
        "views": {
            "max_side": "a JPEG whose long side is at most this many pixels, never above the original's scale; lossy",
            "original": 'max_side "original": the decoded pixels as an exact PNG when they fit one tile, otherwise a '
            "refusal that lists the tile calls; never shrunk",
            "tile": "[[column, row], ...] of the tile_grid that every reply names, with tile_side its side, which the "
            "grid sets per image and never above client_class.tile_side: exact, "
            "lossless PNG tiles at scale 1. One call decodes once, stops at call_bytes and lists the tiles it did not show",
            "region": "[x, y, width, height] as fractions of the upright image",
            "rotate": list(ROTATIONS),
            "rotation_frame": ROTATION_FRAME,
            "every_view_names": "original_sha256, source_box, rotation, scale, encoder, decoder, lossy and lossy_reason",
        },
        "client_class": client_class,
        "deliveries": f"The whole original downloads with {_download_call('<path>')}. Only when the original's tiles "
        "could, at worst, overflow one call does a tile reply say so in whole_original, with original_link when a "
        "link can be made. An original-scale refusal then carries the same link in its text. "
        "Where available, open a region or tile's box_link for an exact PNG of its source_box at scale 1, "
        "turned by its rotation.",
    }


def delivery_note(bounds: Limits, path: str) -> str:
    """What an image reply says about the fidelity of what it sends and where the file itself comes from.

    Whether the client passes images unchanged is the client row's measured fact, never assumed: a client
    without one may re-encode a large image after this server sends it, which no `lossy` flag here can see.
    """
    if bounds.passes_unchanged:
        delivered = ", and a client of this name is measured, over stdio, to pass an image within these limits to the model unchanged"
    else:
        delivered = (
            " as this server sends it, but this client is not measured, and a client may re-encode or shrink a "
            "large image before the model sees it"
        )
    return (
        "For exact detail, show tiles of tile_grid: each is an exact, lossless PNG of the original's pixels at full "
        f"scale{delivered}. The stored original is unchanged; for the file itself, use {_download_call(path)}."
    )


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


def resolve_rotate(rotate: object) -> int:
    """The clockwise turn in degrees, 0 for none."""
    if rotate is None:
        return 0
    if type(rotate) is int and rotate in _ROTATIONS:
        return rotate
    raise ImageViewError("IMAGE_ROTATE_INVALID", "give rotate as 90, 180 or 270 degrees clockwise, or omit it")


def resolve_tiles(tile: object) -> tuple[tuple[int, int], ...]:
    """A tile call's distinct `[column, row]` pairs in the order asked, or () for any other view."""
    if tile is None:
        return ()
    pairs = tile if isinstance(tile, (list, tuple)) else None
    if not pairs or not all(
        isinstance(pair, (list, tuple)) and len(pair) == 2 and all(type(value) is int and value >= 0 for value in pair)
        for pair in pairs
    ):
        raise ImageViewError(
            "IMAGE_TILE_INVALID",
            "give tile as a list of [column, row] pairs of whole numbers from 0, such as [[0, 0], [1, 0]]; "
            "every image reply names its tile_grid",
        )
    distinct = tuple(dict.fromkeys((pair[0], pair[1]) for pair in pairs))
    if len(distinct) > MAX_TILES_PER_CALL:
        raise ImageViewError(
            "IMAGE_TILE_INVALID", f"give at most {MAX_TILES_PER_CALL} tiles in one call; ask for the rest in another call"
        )
    return distinct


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


def _cut_over(decode: tuple[int, int], region: Region | None, most: int | None) -> bool:
    """Whether cutting `region` (None for the whole image) out of a decode of this size outgrows the budget.

    A region or a tile is cut out of the decoded pixels before anything else copies them, so the decode may be
    larger than a whole view could hold, up to Pillow's own bound on one decode (no warning below it). The cut is
    counted from the region's fractions, which turning leaves alone; `most` caps it where the caller knows a
    smaller cut, such as one tile.
    """
    width, height = decode
    decoded = width * height
    fractions = (1.0, 1.0) if region is None else (region.width, region.height)
    # Whether the decode turns or not, the region spans these fractions of one side each: count the larger.
    cut = max(math.ceil(fractions[0] * a + 1) * math.ceil(fractions[1] * b + 1)
              for a, b in ((width, height), (height, width)))
    if most is not None:
        cut = min(cut, decoded, most)
    return decoded > _region_decode_ceiling() or _view_bytes(decoded, cut) > _BUDGET_BYTES


# What turns a stored image upright, by EXIF orientation: the table Pillow's `exif_transpose` uses.
_UPRIGHT = {
    2: "FLIP_LEFT_RIGHT", 3: "ROTATE_180", 4: "FLIP_TOP_BOTTOM", 5: "TRANSPOSE",
    6: "ROTATE_270", 7: "TRANSVERSE", 8: "ROTATE_90",
}


def _upright_box(region: Region | None, upright: tuple[int, int]) -> tuple[int, int, int, int]:
    """The region's left, top, right and bottom in pixels of an upright image of this size."""
    width, height = upright
    if region is None:
        return 0, 0, width, height
    left = min(round(region.x * width), width - 1)
    top = min(round(region.y * height), height - 1)
    right = min(width, max(left + 1, round((region.x + region.width) * width)))
    bottom = min(height, max(top + 1, round((region.y + region.height) * height)))
    return left, top, right, bottom


def _to_stored(box: tuple[int, int, int, int], stored: tuple[int, int], orientation: int | None) -> tuple[int, int, int, int]:
    """The pixel box in the stored image that, turned upright, is this box of the upright image."""
    left, top, right, bottom = box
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


def _stored_box(region: Region, stored: tuple[int, int], orientation: int | None) -> tuple[int, int, int, int]:
    """The pixel box in the stored image that, turned upright, is the region of the upright image."""
    upright = stored[::-1] if orientation in _QUARTER_TURNS else stored
    return _to_stored(_upright_box(region, upright), stored, orientation)


@dataclass(frozen=True, slots=True)
class _Source:
    """What the open file's header says about its pixels and colour, read before any pixel decodes."""

    format: str | None
    mode: str
    rawmode: str | None
    tiff_bits: tuple[int, ...] | None
    heif_bits: int | None
    icc: bytes | None
    #: PNG gamma, chromaticity and sRGB intent, as Pillow reads them.
    png_colour: dict
    nclx: bool
    transparency: object
    #: The images the file holds: pages of a TIFF, frames of a GIF, or a JPEG's gain map beside its picture.
    frames: int = 1


def _frames(opened) -> int:
    """How many images the file holds; Pillow counts them from headers, without decoding any pixels."""
    try:
        count = getattr(opened, "n_frames", 1)
    except Exception:  # noqa: BLE001 -- a file whose later frames are damaged still shows its first.
        return 1
    return count if type(count) is int and count > 1 else 1


def _source(opened) -> _Source:
    info = opened.info
    rawmode = None
    tiles = getattr(opened, "tile", None) or []
    if opened.format == "PNG" and tiles:
        args = tiles[0].args
        rawmode = args if isinstance(args, str) else (args[0] if args and isinstance(args[0], str) else None)
    tiff_bits = None
    if opened.format == "TIFF":
        bits = opened.tag_v2.get(258)
        tiff_bits = tuple(bits) if isinstance(bits, tuple) else ((bits,) if isinstance(bits, int) else None)
    heif_bits = info.get("bit_depth") if opened.format == "HEIF" else None
    return _Source(
        format=opened.format,
        mode=opened.mode,
        rawmode=rawmode,
        tiff_bits=tiff_bits,
        heif_bits=heif_bits if isinstance(heif_bits, int) else None,
        icc=info.get("icc_profile") or None,
        png_colour={key: info[key] for key in ("gamma", "chromaticity", "srgb") if key in info},  # nosemgrep: ep-word-search -- the info keys Pillow sets for the PNG gAMA, cHRM and sRGB chunks: a closed set.
        nclx=bool(info.get("nclx_profile")),
        transparency=info.get("transparency"),
        frames=_frames(opened),
    )


def _frames_reason(source: _Source) -> str | None:
    """Why a view of a file that holds several images is not the whole file, or None for one image."""
    return f"the file holds {source.frames} images; only the first is shown" if source.frames > 1 else None


def _png_mode(mode_name: str) -> tuple[str, int]:
    """The mode a PNG view stores a decoded mode in, and its bits per pixel."""
    if mode_name in _PNG_BITS:
        return mode_name, _PNG_BITS[mode_name]
    if mode_name == "I":
        return "I;16", 16
    target = _ALPHA_MODES.get(mode_name, "RGB")
    return target, _PNG_BITS[target]


def _depth_reason(source: _Source, decoded_mode: str) -> str | None:
    """Why the decode holds fewer bits per sample than the file, or None when it keeps them all."""
    decoded = _SAMPLE_BITS.get(decoded_mode, 8)
    if source.format is None:
        # `image_codecs` returns a format-less image only for a demosaiced camera raw.
        return "a camera raw, rendered to 8-bit RGB"
    if source.format == "PNG":
        stored = 16 if source.rawmode and ";16" in source.rawmode else 0
    elif source.format == "TIFF":
        stored = max(source.tiff_bits or (0,))
    elif source.format == "HEIF" and source.heif_bits is not None:
        stored = source.heif_bits
    elif source.format in _AT_MOST_EIGHT_BITS:
        stored = 0
    else:
        return f"the {source.format} decoder does not report the file's bit depth"
    return f"{stored}-bit samples decoded to {decoded} bits" if stored > decoded else None


def _png_ready(image, target: str):
    """The image in its PNG mode, and why the conversion lost anything (None when it kept every value)."""
    if image.mode == target:
        return image, None
    if image.mode == "I" and target == "I;16":
        low, high = image.getextrema()
        converted = image.convert("I;16")
        return converted, (None if 0 <= low and high <= 65535 else "32-bit samples outside 0 to 65535 clipped to 16 bits")
    return image.convert(target), f"the decoded {image.mode} pixels converted to {target}"


def _carried(source: _Source, *, same_mode: bool, same_values: bool) -> tuple[dict, str | None]:
    """The PNG save options that carry the file's colour description, and what they cannot carry.

    A profile describes the decoded pixels only in their decoded mode: after a conversion such as CMYK to RGB
    it would describe other colours, so the view drops it and says so. A transparent colour names one exact
    value, so it travels only while every value is the file's own.
    """
    from PIL import PngImagePlugin

    options: dict = {}
    if source.icc and same_mode:
        options["icc_profile"] = source.icc
    colour = source.png_colour
    if colour:
        chunks = PngImagePlugin.PngInfo()
        if "gamma" in colour:
            chunks.add(b"gAMA", struct.pack(">I", round(colour["gamma"] * 100000)))
        if "chromaticity" in colour:
            chunks.add(b"cHRM", struct.pack(">8I", *(round(value * 100000) for value in colour["chromaticity"])))
        if "srgb" in colour:
            chunks.add(b"sRGB", bytes([colour["srgb"]]))
        options["pnginfo"] = chunks
    if same_values and source.transparency is not None:
        options["transparency"] = source.transparency
    if source.icc and not same_mode:
        return options, "the file's ICC profile is not carried past the conversion"
    lost = None if source.icc or not source.nclx else "the file's nclx colour description is not carried into PNG"
    return options, lost


def _deflate_bound(size: int) -> int:
    """The most bytes a zlib stream of `size` input bytes takes: zlib-ng's bound, which covers zlib's own."""
    return size + (size + 7) // 8 + 64


def _extra_bytes(source: _Source) -> int:
    """The worst-case bytes of a view's other chunks: palette, transparency and colour description."""
    icc = 12 + 13 + _deflate_bound(len(source.icc)) if source.icc else 0
    return icc + (12 + 768) + (12 + 256) + 16 + 44 + 13


def _png_bound(width: int, height: int, bits: int, extra: int) -> int:
    """The most bytes a PNG of this size takes: signature, header, image data in chunks, end, `extra`."""
    deflate = _deflate_bound(height * (1 + math.ceil(width * bits / 8)))
    return 8 + 25 + deflate + 12 * (deflate // _IDAT_MIN + 1) + 12 + extra


def _tile_side(bits: int, extra: int, inline_bytes: int, cap: int) -> int:
    """The largest square side, up to `cap`, whose worst-case PNG fits one inline image."""
    low, high = 1, max(1, cap)
    while low < high:
        middle = (low + high + 1) // 2
        if _wire(_png_bound(middle, middle, bits, extra)) <= inline_bytes:
            low = middle
        else:
            high = middle - 1
    return low


def _sided(original: tuple[int, int], side: int) -> Grid:
    return Grid(side, math.ceil(original[0] / side), math.ceil(original[1] / side), original)


def _grid(original: tuple[int, int], bits: int, extra: int, request: ViewRequest) -> Grid:
    side = _tile_side(bits, extra, request.inline_bytes, request.tile_side or max(original))
    if request.grid_side > side:
        # A tile of the asked grid could outgrow one image now; a smaller side always fits.
        raise _GridChanged(_sided(original, side), request.grid_side)
    return _sided(original, request.grid_side or side)


def _tile_bound(grid: Grid, tile: tuple[int, int], bits: int, extra: int) -> int:
    left, top, right, bottom = grid.box(*tile)
    return _wire(_png_bound(right - left, bottom - top, bits, extra))


def _box_bound(grid: Grid, box: tuple[int, int, int, int], bits: int, extra: int) -> int:
    """The bound of every tile covering an upright box, summed by the four tile sizes, without walking them.

    Only the grid's last column and row can be narrower, so every covering tile but the last column's and
    the last row's is a full tile.
    """
    left, top, right, bottom = box
    first_col, last_col = left // grid.side, (right - 1) // grid.side
    first_row, last_row = top // grid.side, (bottom - 1) // grid.side
    inner_cols, inner_rows = last_col - first_col, last_row - first_row
    return (
        inner_cols * inner_rows * _tile_bound(grid, (first_col, first_row), bits, extra)
        + inner_rows * _tile_bound(grid, (last_col, first_row), bits, extra)
        + inner_cols * _tile_bound(grid, (first_col, last_row), bits, extra)
        + _tile_bound(grid, (last_col, last_row), bits, extra)
    )


def _grid_bound(grid: Grid, bits: int, extra: int) -> int:
    """Every tile's bound."""
    return _box_bound(grid, (0, 0, *grid.image), bits, extra)


def _covering(grid: Grid, box: tuple[int, int, int, int]):
    """The tiles that cover an upright box, row by row."""
    left, top, right, bottom = box
    for row in range(top // grid.side, (bottom - 1) // grid.side + 1):
        for col in range(left // grid.side, (right - 1) // grid.side + 1):
            yield col, row


def _decoder(opened) -> str:
    """The decoder that produced the pixels, with the versions a different build could decode differently."""
    import PIL

    if opened.format is None:
        import rawpy

        return f"rawpy {rawpy.__version__} (LibRaw {'.'.join(str(part) for part in rawpy.libraw_version)})"
    if opened.format == "HEIF":
        import pillow_heif

        return f"pillow-heif {pillow_heif.__version__} (libheif {pillow_heif.libheif_version()})"
    named = f"Pillow {PIL.__version__} {opened.format}"
    if opened.format in ("JPEG", "MPO"):
        # IDCT output differs between JPEG library builds; the lossless formats decode the same everywhere.
        from PIL import features

        named += f" (libjpeg-turbo {features.version('libjpeg_turbo')})"
    return named


def _png(image, options: dict) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG", **options)
    return out.getvalue()


def _png_encoder() -> str:
    import PIL

    return f"Pillow {PIL.__version__} PNG"


def _jpeg_encoder() -> str:
    import PIL

    return f"Pillow {PIL.__version__} JPEG quality {_JPEG_QUALITY}"


def _scale(pixels: tuple[int, int], box: tuple[int, int, int, int]) -> float:
    """Shown pixels per original pixel; a reduced-scale decode's rounding never reads as an enlargement."""
    return min(1.0, round(max(pixels) / max(box[2], box[3]), 6))


def _exact_part(
    opened, orientation: int | None, box: tuple[int, int, int, int], source: _Source, target: str,
    depth: str | None, rotate: int, inline_bytes: int, tile: tuple[int, int] | None,
) -> Part:
    """The upright box at scale 1 as PNG in its decoded mode, turned by `rotate`."""
    from PIL import Image

    # Cut in the stored orientation, then turn only the cut: turning first would copy the whole decode.
    image = opened.crop(_to_stored(box, opened.size, orientation))
    transpose = _UPRIGHT.get(orientation)
    if transpose is not None:
        image = image.transpose(Image.Transpose[transpose])
    image, converted = _png_ready(image, target)
    if rotate:
        image = image.transpose(Image.Transpose[_ROTATIONS[rotate]])
    options, colour = _carried(source, same_mode=converted is None, same_values=converted is None and depth is None)
    # Only the colour description travels; EXIF, comments and resolution stay with the original.
    image.info.clear()
    data = _png(image, options)
    if _wire(len(data)) > inline_bytes:
        raise _TooLarge(smaller_helps=False)
    reasons = [reason for reason in (depth, converted, colour, _frames_reason(source)) if reason]
    left, top, right, bottom = box
    return Part(
        data, "png", image.size, (left, top, right - left, bottom - top), 1.0, _png_encoder(),
        bool(reasons), "; ".join(reasons) or None, tile,
    )


def _render(
    source: BinaryIO, suffix: str, request: ViewRequest, *, pixels_only: bool = False,
    should_stop: Callable[[], bool] | None = None, box_download: bool = False,
) -> Rendered:
    region, side = request.region, request.side
    scaled = side is not None and not request.tiles
    # A signed rectangle uses the full decode and PNG budgets. The square grid limits inline images and tiles.
    rectangular_download = box_download and region is not None
    with image_codecs.open_image(source, suffix=suffix, max_pixels=MAX_DECODE_PIXELS) as opened:
        # The stored size and the header's facts, before a reduced-scale decode changes what they report.
        stored = opened.size
        facts = _source(opened)
        target, bits = _png_mode(facts.mode)
        extra = _extra_bytes(facts)
        if scaled:
            # JPEG decodes directly at a reduced scale; other formats ignore the draft request.
            if region is None:
                opened.draft("RGB", (side, side))
            else:
                # The crop's long side must keep max_side pixels. It spans at least the larger region
                # fraction of the stored short side, so that bounds the reduction from below.
                scale = side / (max(region.width, region.height) * min(stored))
                if scale < 1:
                    opened.draft("RGB", (math.ceil(stored[0] * scale), math.ceil(stored[1] * scale)))
        # The header names the decode size. Check it before anything that loads pixels:
        # Pillow decodes a whole PNG to read EXIF that follows the image data.
        decoded = opened.size[0] * opened.size[1]
        smaller_helps = opened.format == "JPEG"  # Only JPEG decodes at a reduced scale.
        if scaled and region is None:
            over = decoded > MAX_DECODE_PIXELS
        else:
            most = None if scaled or rectangular_download else request.tile_side ** 2
            over = _cut_over(opened.size, region, most)
            smaller_helps = smaller_helps or decoded <= _region_decode_ceiling()  # a smaller region fits
        if over:
            raise _TooLarge(smaller_helps=smaller_helps)
        orientation = opened.getexif().get(_ORIENTATION)
        turned = orientation in _QUARTER_TURNS and opened.format not in _UPRIGHT_ON_LOAD
        original = stored[::-1] if turned else stored
        taken_at = _taken_at(opened)
        grid = _grid(original, bits, extra, request)
        facts_of = dict(
            original=original, taken_at=taken_at, decoder=_decoder(opened), grid=grid,
            grid_bound=_grid_bound(grid, bits, extra),
        )
        left, top, right, bottom = box = _upright_box(region, original)
        if scaled:
            return Rendered(**facts_of, parts=(_scaled_part(opened, request, facts, box, pixels_only),))
        if not request.tiles and not rectangular_download and (right - left > grid.side or bottom - top > grid.side):
            raise _NeedsTiles(grid, box, bits, extra)
        for tile in request.tiles:
            if tile[0] >= grid.columns or tile[1] >= grid.rows:
                raise _TileOutside(grid, tile)
        # Some decoders (TIFF) turn the image upright as they load it and drop its orientation, so read the
        # orientation after the load, or every cut is turned twice.
        opened.load()
        orientation = opened.getexif().get(_ORIENTATION)
        depth = _depth_reason(facts, opened.mode)
        if not request.tiles:
            part = _exact_part(opened, orientation, box, facts, target, depth, request.rotate, request.inline_bytes, None)
            return Rendered(**facts_of, parts=(part,))
        # One decode serves every tile of the call; each is encoded in turn until the call's bytes or time run out.
        parts: list[Part] = []
        skipped: list[SkippedTile] = []
        held, reason = 0, None
        for index, tile in enumerate(request.tiles):
            if parts and should_stop is not None and should_stop():
                reason = "time"
                rest = request.tiles[index:]
            else:
                part = _exact_part(
                    opened, orientation, grid.box(*tile), facts, target, depth, request.rotate, request.inline_bytes, tile,
                )
                size = _wire(len(part.data))
                if not parts or held + size <= request.call_bytes:
                    parts.append(part)
                    held += size
                    continue
                reason = "size"
                skipped.append(SkippedTile(tile, part.box, size, True))
                rest = request.tiles[index + 1:]
            for left_out in rest:
                tile_left, tile_top, tile_right, tile_bottom = grid.box(*left_out)
                skipped.append(SkippedTile(
                    left_out, (tile_left, tile_top, tile_right - tile_left, tile_bottom - tile_top),
                    _tile_bound(grid, left_out, bits, extra), False,
                ))
            break
        return Rendered(**facts_of, parts=tuple(parts), skipped=tuple(skipped), skipped_reason=reason)


def _scaled_part(opened, request: ViewRequest, facts: _Source, box: tuple[int, int, int, int], pixels_only: bool) -> Part:
    """The box as a JPEG of at most `request.side`, shrunk further to fit one inline image."""
    from PIL import Image, ImageOps

    region = request.region
    if region is None:
        image = ImageOps.exif_transpose(opened)
    else:
        # Cut the region out in the stored orientation, then turn only the cut: turning first would copy
        # the whole decoded image. Read the orientation after the load, as `_render` explains.
        opened.load()
        orientation = opened.getexif().get(_ORIENTATION)
        image = opened.crop(_stored_box(region, opened.size, orientation))
        transpose = _UPRIGHT.get(orientation)
        if transpose is not None:
            image = image.transpose(Image.Transpose[transpose])
    depth = _depth_reason(facts, opened.mode)
    # Pillow shrinks bilevel and palette images by nearest neighbour, which drops thin
    # strokes in scans; give them a mode that LANCZOS resamples.
    if image.mode == "1":
        image = image.convert("L")
    elif image.mode == "P":
        image = image.convert("RGBA" if "transparency" in image.info else "RGB")
    elif image.mode.startswith("I;16"):
        image = image.convert("I")  # Pillow cannot shrink 16-bit grey by a large factor.
    # Shrink before the remaining conversions, so they copy the small image.
    image.thumbnail((request.side, request.side), Image.Resampling.LANCZOS)
    shrunk = max(image.size) > request.inline_side
    image.thumbnail((request.inline_side, request.inline_side), Image.Resampling.LANCZOS)
    if request.rotate:
        image = image.transpose(Image.Transpose[_ROTATIONS[request.rotate]])
    image = _rgb(image)
    if pixels_only:
        image.info.clear()  # Pillow otherwise takes the JPEG comment from the decoded image.
    jpeg, shrank_to_fit = fit_jpeg(image, request.inline_bytes, _jpeg)
    left, top, right, bottom = box
    source_box = (left, top, right - left, bottom - top)
    scale = _scale(image.size, source_box)
    reasons = [reason for reason in (depth, f"JPEG at quality {_JPEG_QUALITY}") if reason]
    if scale < 1:
        reasons.append("scaled down")
    frames = _frames_reason(facts)
    if frames:
        reasons.append(frames)
    return Part(
        jpeg, "jpeg", image.size, source_box, scale, _jpeg_encoder(), True, "; ".join(reasons),
        shrunk=shrunk or shrank_to_fit,
    )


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
    request = ViewRequest(
        side=max_side, inline_bytes=inline_bytes, inline_side=max_side, call_bytes=inline_bytes, tile_side=max_side,
    )
    with _DECODE:
        return _render(source, suffix, request, pixels_only=True).parts[0].data


def render_view(source: BinaryIO, suffix: str, request: ViewRequest, *, box_download: bool = False) -> Rendered:
    """Render in the decode child. The parent's `_DECODE` serialises children, so the child
    takes no lock of its own; a tile call stops encoding at `request.stop_at`."""
    stop_at = request.stop_at
    return _render(
        source, suffix, request, box_download=box_download,
        should_stop=None if stop_at is None else (lambda: time.monotonic() >= stop_at),
    )


def _jpeg(image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
    return out.getvalue()


class _TooLarge(Exception):
    def __init__(self, *, smaller_helps: bool):
        super().__init__()
        self.smaller_helps = smaller_helps


class _NeedsTiles(Exception):
    """An original-scale view larger than one tile: it is refused, never shrunk."""

    def __init__(self, grid: Grid, box: tuple[int, int, int, int], bits: int, extra: int):
        super().__init__()
        self.grid, self.box, self.bits, self.extra = grid, box, bits, extra


class _TileOutside(Exception):
    def __init__(self, grid: Grid, tile: tuple[int, int]):
        super().__init__()
        self.grid, self.tile = grid, tile


class _GridChanged(Exception):
    """A tile call counted in a grid whose tiles no longer fit one image: `grid` is this connection's now."""

    def __init__(self, grid: Grid, asked: int):
        super().__init__()
        self.grid, self.asked = grid, asked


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


def tile_call(path: str, tiles: Sequence[tuple[int, int]], side: int, rotate: int = 0) -> str:
    """The `read_media` call that shows these tiles of the grid of this side, spelled for the serving surface."""
    arguments: dict[str, object] = {
        "media": "image", "path": path, "tile": [list(tile) for tile in tiles], "tile_side": side,
    }
    if rotate:
        arguments["rotate"] = rotate
    return _call_text("read_media", arguments)


def original_link(vault_root: Path, path: str) -> dict | None:
    """Keep the original_link URL and its remaining lifetime together, including on a shrunk view.

    The lifetime is seconds left, as every download delivery states it: an agent misreads a bare epoch.
    """
    from . import artifact_recovery

    try:
        https = artifact_recovery.prepare(vault_root, path).get("deliveries", {}).get("https")
    except ValueError:  # Includes RecoveryUnavailable: a refused or unsigned original gets no link.
        https = None
    if not https:
        return None
    return {"original_link": https["url"], "original_link_valid_for_seconds": https["valid_for_seconds"]}


def whole_original_warning(path: str, subject: str, bound: int, call_bytes: int, *, link: str | None) -> str:
    """What a tile reply or refusal says when every tile of `subject` may not fit in one call.

    It states the worst case only: tiles that compress well can all come back in one call. `link` is where
    the person's link is: a reply's `original_link` field, or the URL itself in a refusal, which has no fields.
    """
    where = f"give the person {link}, or download the file" if link else "download the file"
    return (
        f"Every tile of {subject} together could take up to {bound} bytes of images at worst, more than one "
        f"call's {call_bytes}. For the whole image, {where} with {_download_call(path)}."
    )


def _tiles_instead(
    path: str, grid: Grid, box: tuple[int, int, int, int], bits: int, extra: int, request: ViewRequest,
    vault_root: Path | None,
) -> ImageViewError:
    """The refusal of an original-scale view larger than one tile, with the tile calls that cover it."""
    calls: list[list[tuple[int, int]]] = [[]]
    held, last = 0, None
    for tile in _covering(grid, box):
        bound = _tile_bound(grid, tile, bits, extra)
        if calls[-1] and held + bound > request.call_bytes:
            if len(calls) == _LISTED_CALLS:
                last = tile
                break
            calls.append([])
            held = 0
        calls[-1].append(tile)
        held += bound
    listed = "; ".join(tile_call(path, tiles, grid.side, request.rotate) for tiles in calls)
    left, top, right, bottom = box
    more = ""
    if last is not None:
        # Enumerating the rest could walk a huge grid; the last covering tile ends the series.
        end = (((right - 1) // grid.side), ((bottom - 1) // grid.side))
        more = f"; continue row by row from tile {list(last)} through tile {list(end)}"
    bound = _box_bound(grid, box, bits, extra)
    if bound > request.call_bytes:
        # The same warning, and the same link, a tile reply carries: tiling all of it spends several calls of the
        # conversation. The link is minted only here, as the tile reply mints it only past one call.
        subject = path if box == (0, 0, *grid.image) else "this view"
        delivery = None if vault_root is None else original_link(vault_root, path)
        link = None if delivery is None else (
            f"{delivery['original_link']} (valid for {delivery['original_link_valid_for_seconds']} seconds)"
        )
        rest = f" {whole_original_warning(path, subject, bound, request.call_bytes, link=link)} Or ask for a max_side in pixels"
    else:
        rest = f" Or ask for a max_side in pixels, or download the original with {_download_call(path)}"
    return ImageViewError(
        "IMAGE_NEEDS_TILES",
        f"{path} at original scale is {right - left} x {bottom - top} px, larger than one tile of {grid.side} px, "
        f"and an original-scale view is never shrunk. Show it by tiles, each exact at full scale: {listed}{more}.{rest}",
    )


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


def _read_original(vault_root: Path, path: str, who) -> tuple[str, str, str, str, bytes]:
    """The stored path, file name, suffix, SHA-256 and verified bytes of one requested image."""
    from . import artifact_recovery, reserved_paths

    # The recovery slot covers the verified read only; downloads share the two slots.
    with artifact_recovery.stage(
        vault_root, path, who, additional_release=partial(artifact_recovery.permits_pixels, vault_root, who),
        strict_exit=True,
    ) as (copied, descriptor):
        original_path, file_name, suffix = _check_image_kind(copied, descriptor, path)
        # `stage` hands over a held handle; read_held refuses bytes read across a change.
        return original_path, file_name, suffix, descriptor["sha256"], reserved_paths.read_held(copied, 0, copied.size)


def _spool_original(vault_root: Path, path: str, who):
    """Stage the original and copy its verified bytes into an unlinked private file for the decode child.

    The recovery slot is released when the stage exits — before the child decodes — exactly
    as the personal path releases it before its in-process decode. The file is unlinked
    from the start, so a killed process leaves nothing behind in the store; it is still
    created under the disk-backed state root, because a memory-backed copy would charge
    the cell cgroup outside the child's VmData limit.
    """
    from . import artifact_recovery, private_state, reserved_paths

    with artifact_recovery.stage(
        vault_root, path, who, additional_release=partial(artifact_recovery.permits_pixels, vault_root, who),
        strict_exit=True,
    ) as (copied, descriptor):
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
        return original_path, file_name, suffix, descriptor["sha256"], spool, store


def child_environment(scratch: Path) -> dict[str, str]:
    """The allow-listed environment of a decode child; `_CHILD_ENV_KEYS` names the constraint."""
    env = {name: os.environ[name] for name in _CHILD_ENV_KEYS if os.environ.get(name)}
    # A codec's scratch lands beside the spool: private, and disk-backed for the same reason.
    env["TMPDIR"] = str(scratch)
    env["OPENBLAS_NUM_THREADS"] = env["OMP_NUM_THREADS"] = env["MKL_NUM_THREADS"] = "1"
    return env


def _request_cancelled() -> bool:
    """The serving request's cancel event — the one `server` arms through `async_owner`."""
    from . import video_frames_worker

    return video_frames_worker.request_cancelled()


def _release_decode_child(child: subprocess.Popen | None) -> None:
    if child is None or child.poll() is not None:
        _DECODE.release()
        return
    try:
        if os.name == "posix":
            os.killpg(child.pid, signal.SIGKILL)
        else:
            child.kill()
    except ProcessLookupError:
        pass
    except PermissionError:
        try:
            child.kill()
        except OSError:
            pass
    try:
        child.wait(timeout=0.25)
    except subprocess.TimeoutExpired:
        # A slow exit must not hold the HTTP reply open or let a second decoder take its memory.
        def reap() -> None:
            try:
                child.wait()
            finally:
                _DECODE.release()

        threading.Thread(target=reap, name="image-decode-reap", daemon=True).start()
    else:
        _DECODE.release()


def _is_jpeg(data: bytes) -> bool:
    return len(data) > 4 and data[:2] == b"\xff\xd8" and data[-2:] == b"\xff\xd9"


def _is_png(data: bytes) -> bool:
    return len(data) > len(_PNG_SIGNATURE) + len(_PNG_END) and data.startswith(_PNG_SIGNATURE) and data.endswith(_PNG_END)


def _undecodable(path: str) -> ImageViewError:
    return ImageViewError("IMAGE_UNDECODABLE", f"{path} could not be decoded as an image")


def render_failure(error: Exception) -> dict | None:
    """The refusal frame a failed `render_view` maps to, or None for an error that is not a decode failure.

    The in-process read and the decode child both map through this one function; `_refusal` turns its
    frame, or the child's, into the text the caller sees.
    """
    if isinstance(error, image_codecs.DecoderWithheld):
        return {"error": "IMAGE_TYPE_NOT_SHOWN_YET", "reason": str(error)}
    if isinstance(error, ImportError):
        return {"error": "IMAGE_DEPS_MISSING", "reason": str(error)}
    if isinstance(error, _NeedsTiles):
        return {
            "error": "IMAGE_NEEDS_TILES", "grid": error.grid.as_dict(), "box": list(error.box),
            "bits": error.bits, "extra": error.extra,
        }
    if isinstance(error, _TileOutside):
        return {"error": "IMAGE_TILE_INVALID", "grid": error.grid.as_dict(), "tile": list(error.tile)}
    if isinstance(error, _GridChanged):
        return {"error": "IMAGE_TILE_INVALID", "grid": error.grid.as_dict(), "asked_side": error.asked}
    from PIL import Image

    if isinstance(error, _TooLarge):
        return {"error": "IMAGE_TOO_LARGE", "smaller_helps": error.smaller_helps}
    if isinstance(error, (Image.DecompressionBombError, MemoryError)):
        # A decoder out of memory names the same remedy as a declared size over the ceiling.
        return {"error": "IMAGE_TOO_LARGE", "smaller_helps": False}
    if isinstance(error, (OSError, ValueError)):
        return {"error": "IMAGE_UNDECODABLE"}
    return None


def _ints(value: object, count: int) -> tuple[int, ...]:
    """`count` non-negative whole numbers from a frame, or ValueError."""
    if not isinstance(value, list) or len(value) != count or any(type(item) is not int or item < 0 for item in value):
        raise ValueError("not a list of whole numbers")
    return tuple(value)


def _grid_of(value: object) -> Grid:
    if not isinstance(value, dict):
        raise ValueError("not a grid")
    side, columns, rows = _ints([value.get("side"), value.get("columns"), value.get("rows")], 3)
    image = _ints(value.get("image"), 2)
    if side < 1 or columns != math.ceil(image[0] / side) or rows != math.ceil(image[1] / side):
        raise ValueError("an inconsistent grid")
    return Grid(side, columns, rows, image)


def _refusal(path: str, frame: dict, request: ViewRequest, vault_root: Path | None = None) -> ImageViewError:
    """The refusal for a failure frame; an unknown or malformed code is an undecodable image.

    `vault_root` lets a refusal that sends the person to the whole original carry its link.
    """
    code = frame.get("error")
    if code == "IMAGE_TOO_LARGE":
        return ImageViewError("IMAGE_TOO_LARGE", _download_instead(path, smaller_helps=bool(frame.get("smaller_helps"))))
    if code == "IMAGE_TYPE_NOT_SHOWN_YET":
        return ImageViewError(
            "IMAGE_TYPE_NOT_SHOWN_YET",
            "the photo is saved, but this version of Evermatter cannot show photos of this type yet. "
            f"An update will show it; until then, download the original with {_download_call(path)}. "
            f"Diagnostics: {path}: {frame.get('reason')}",
        )
    if code == "IMAGE_DEPS_MISSING":
        # The codec names what is missing; the tool that downloads the original is this surface's to spell.
        missing = str(frame.get("reason") or "the image codec is not installed")
        return ImageViewError("IMAGE_DEPS_MISSING", f"{missing}; download the original with {_download_call(path)}")
    try:
        if code == "IMAGE_NEEDS_TILES":
            left, top, width, height = _ints(frame.get("box"), 4)
            bits, extra = _ints([frame.get("bits"), frame.get("extra")], 2)
            return _tiles_instead(
                path, _grid_of(frame.get("grid")), (left, top, left + width, top + height), bits, extra, request,
                vault_root,
            )
        if code == "IMAGE_TILE_INVALID" and "asked_side" in frame:
            grid, (asked,) = _grid_of(frame.get("grid")), _ints([frame.get("asked_side")], 1)
            return ImageViewError(
                "IMAGE_TILE_INVALID",
                f"tiles of {asked} px do not fit one image of {path} for this connection; its tile_grid is "
                f"{grid.columns} columns by {grid.rows} rows of {grid.side} px; ask again with "
                f"tile_side {grid.side} and tiles of that grid",
            )
        if code == "IMAGE_TILE_INVALID":
            grid, tile = _grid_of(frame.get("grid")), _ints(frame.get("tile"), 2)
            return ImageViewError(
                "IMAGE_TILE_INVALID",
                f"tile {list(tile)} is outside the tile_grid of {path}, {grid.columns} columns by {grid.rows} rows "
                f"of {grid.side} px; give columns 0 to {grid.columns - 1} and rows 0 to {grid.rows - 1}",
            )
    except ValueError:
        pass
    return _undecodable(path)


def frame_of(rendered: Rendered) -> tuple[dict, bytes]:
    """The child's answer for a decode: the metadata the parent validates, then every image's bytes in order."""
    meta = {
        "original": list(rendered.original), "taken_at": rendered.taken_at, "decoder": rendered.decoder,
        "grid": rendered.grid.as_dict(), "grid_bound": rendered.grid_bound,
        "parts": [
            {
                "length": len(part.data), "format": part.format, "pixels": list(part.pixels), "box": list(part.box),
                "scale": part.scale, "encoder": part.encoder, "lossy": part.lossy, "lossy_reason": part.lossy_reason,
                "tile": None if part.tile is None else list(part.tile), "shrunk": part.shrunk,
            }
            for part in rendered.parts
        ],
        "skipped": [
            {"tile": list(item.tile), "box": list(item.box), "wire_bytes": item.wire_bytes, "measured": item.measured}
            for item in rendered.skipped
        ],
        "skipped_reason": rendered.skipped_reason,
    }
    return meta, b"".join(part.data for part in rendered.parts)


#: The longest text field a frame may carry: a codec name or a lossy reason.
_FRAME_TEXT_MAX = 300


def _text(value: object, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or len(value) > _FRAME_TEXT_MAX:
        raise ValueError("not a short text")
    return value


def _part_of(item: object, data: bytes, request: ViewRequest, *, spooled_length: int | None = None) -> Part:
    if not isinstance(item, dict):
        raise ValueError("not a part")
    image_format = item.get("format")
    if spooled_length is None:
        valid_format = _is_png(data) if image_format == "png" else _is_jpeg(data) if image_format == "jpeg" else False
        length = len(data)
    else:
        valid_format = image_format == "png"  # The spool reader checked the PNG markers.
        length = spooled_length
    scale = item.get("scale")
    if not valid_format or _wire(length) > request.inline_bytes or type(scale) is not float or not 0 < scale <= 1:
        raise ValueError("not an image within its bounds")
    if not isinstance(item.get("lossy"), bool) or not isinstance(item.get("shrunk"), bool):
        raise ValueError("not a flag")
    tile = None if item.get("tile") is None else _ints(item.get("tile"), 2)
    return Part(
        data, image_format, _ints(item.get("pixels"), 2), _ints(item.get("box"), 4), scale, _text(item.get("encoder")),
        item["lossy"], _text(item.get("lossy_reason"), optional=True), tile, item["shrunk"],
    )


def _skipped_of(item: object) -> SkippedTile:
    if not isinstance(item, dict) or not isinstance(item.get("measured"), bool):
        raise ValueError("not a skipped tile")
    (size,) = _ints([item.get("wire_bytes")], 1)
    return SkippedTile(_ints(item.get("tile"), 2), _ints(item.get("box"), 4), size, item["measured"])


class _FrameRefused(Exception):
    """The child's failure frame, handed up so that the caller builds the refusal after it frees the decode slot."""

    def __init__(self, frame: dict) -> None:
        super().__init__(frame.get("error"))
        self.frame = frame


def _read_frame(
    output, path: str, request: ViewRequest, vault_root: Path | None = None, *,
    refuse_later: bool = False, keep_png_spooled: bool = False,
) -> Rendered:
    """The child's bounded, validated answer; a malformed or oversized frame refuses.

    `refuse_later` raises the child's failure frame as `_FrameRefused` instead of its refusal: a refusal can mint
    a link, which must not happen while the caller holds the decode slot.
    """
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
        if refuse_later:
            raise _FrameRefused(meta)
        raise _refusal(path, meta, request, vault_root)
    try:
        items = meta["parts"]
        if not isinstance(items, list) or not items:
            raise ValueError("no image")
        lengths = [length for (length,) in (_ints([item.get("length")], 1) for item in items)]
        # A payload past the call's bound is not the child's answer: refuse it whole rather than serve a
        # truncated image. The child stops before the call's bytes; only its first image may pass them.
        bound = request.inline_bytes + request.call_bytes
        size = sum(lengths)
        if size > bound:
            raise ValueError("a payload that exceeds its frame bound")
        if keep_png_spooled:
            if len(items) != 1:
                raise ValueError("a download must name one box")
            _require_spooled_png(output, size)
            parts = [_part_of(items[0], b"", request, spooled_length=size)]
        else:
            payload = output.read(size + 1)
            if len(payload) != size:
                raise ValueError("a payload that does not match its frame")
            parts, offset = [], 0
            for item, length in zip(items, lengths, strict=True):
                parts.append(_part_of(item, payload[offset:offset + length], request))
                offset += length
        skipped = meta.get("skipped") or []
        reason = meta.get("skipped_reason")
        if not isinstance(skipped, list) or reason not in (None, "size", "time"):
            raise ValueError("not a skipped list")
        (grid_bound,) = _ints([meta.get("grid_bound")], 1)
        taken_at = meta.get("taken_at")
        return Rendered(
            _ints(meta.get("original"), 2), taken_at if isinstance(taken_at, str) else None,
            _text(meta.get("decoder")), _grid_of(meta.get("grid")), grid_bound, tuple(parts),
            tuple(_skipped_of(item) for item in skipped), reason,
        )
    except (KeyError, TypeError, AttributeError, ValueError):
        raise _undecodable(path) from None


def _require_spooled_png(output: BinaryIO, size: int) -> None:
    """Check the child's complete PNG without reading its payload into the server heap."""
    start = output.tell()
    if size <= len(_PNG_SIGNATURE) + len(_PNG_END) or output.read(len(_PNG_SIGNATURE)) != _PNG_SIGNATURE:
        raise ValueError("not a PNG")
    output.seek(start + size - len(_PNG_END))
    if output.read(len(_PNG_END) + 1) != _PNG_END:
        raise ValueError("a PNG that does not match its frame")
    output.seek(start)


def _decode_deadline(clock: Callable[[], float]) -> float:
    """When a decode must end: the request's deadline, else the request budget from now, less the delivery's time."""
    budget = request_budget.current()
    deadline = budget.deadline if budget is not None else clock() + request_budget.budget_seconds()
    return deadline - request_budget.DELIVERY_RESERVE_SECONDS


def _decode_in_child(
    spool, store: Path, suffix: str, request: ViewRequest, path: str,
    *, vault_root: Path | None = None, download_deadline: float | None = None,
    download_output: BinaryIO | None = None,
    # Test seams: no product caller passes them; tests inject the clock and the process starter.
    clock: Callable[[], float] | None = None,
    start_process: Callable[..., subprocess.Popen] | None = None,
) -> Rendered:
    """Decode one spooled image in the bounded child, within the request's remaining budget.

    The parent owns the deadline: a child that dies at or past it answers IMAGE_TIMEOUT
    whatever its own signal, and the child's own alarm is only the later backstop.
    """
    from . import artifact_recovery, media_brakes, media_engines

    # The child would answer the same; asked here, it is not started for that.
    if image_codecs.withheld_decoder(spool, suffix):
        raise _refusal(path, render_failure(image_codecs.DecoderWithheld()), request, vault_root)
    clock = time.monotonic if clock is None else clock
    start_process = subprocess.Popen if start_process is None else start_process
    config = media_brakes.settings()
    # The images budget is the child's whole cap — its margin is inside the budget. This VmData
    # limit enforces it; the scheduler sees the pod's request raised by the budget over the
    # admission fraction, not this number.
    memory_limit = config.budget_for(media_engines.IMAGES).vmdata_bytes
    deadline = _decode_deadline(clock) if download_deadline is None else download_deadline
    # A tile call stops encoding while one more tile and the answer still fit before the deadline.
    request = replace(request, stop_at=deadline - _IMAGE_RESERVE_SECONDS)
    # The request's own deadline bounds how long a second caller may wait for the decode slot.
    remaining = deadline - clock()
    if remaining <= 0 or not _DECODE.acquire(timeout=remaining):
        raise ImageViewError(
            "IMAGE_TIMEOUT",
            f"another image was still decoding when the request ran out of time; retry {path} on its own",
        )
    child = None
    try:
        spool.seek(0)
        try:
            output_file = (tempfile.TemporaryFile(dir=store) if download_output is None
                           else nullcontext(download_output))
        except OSError as error:
            # A spool filesystem that cannot hold the decode's frame is the refusal the
            # personal path's failed read answers: the original cannot be shown now.
            raise artifact_recovery.RecoveryUnavailable from error
        with output_file as output:
            if clock() >= deadline:
                raise ImageViewError("IMAGE_TIMEOUT", "the image decode deadline has passed")
            try:
                # The child reads the original as its seekable stdin: there is no path to leak,
                # and the unlinked file dies with the last open descriptor.
                child = start_process(
                    [
                        sys.executable, "-P", "-m", "evermatter.media_preview_child",
                        "view" if download_deadline is None else "box",
                        suffix, request.to_json(), str(memory_limit),
                        str(deadline + CHILD_ALARM_GRACE_SECONDS),
                    ],
                    stdin=spool, stdout=output, stderr=subprocess.DEVNULL,
                    env=child_environment(store), start_new_session=os.name == "posix",
                )
            except OSError as error:
                # A fork the cell cannot make is the same answer again: the original
                # cannot be shown now, and a retry shortly may find the headroom.
                raise artifact_recovery.RecoveryUnavailable from error
            while True:
                if _request_cancelled():
                    raise ImageViewError("IMAGE_CANCELLED", f"the request showing {path} was cancelled")
                if clock() >= deadline:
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
            return _read_frame(output, path, request, refuse_later=True, keep_png_spooled=download_output is not None)
    except _FrameRefused as refused:
        frame = refused.frame
    finally:
        _release_decode_child(child)
    # The refusal can mint a download link; the decode slot is free by now, as on the personal path.
    raise _refusal(path, frame, request, vault_root) from None


def _show_one_cloud(vault_root: Path, path: str, who, request: ViewRequest) -> tuple[str, str, str, Rendered]:
    """The Cloud path: stage and spool in the parent, decode in the bounded child."""
    original_path, file_name, suffix, sha256, spool, store = _spool_original(vault_root, path, who)
    try:
        rendered = _decode_in_child(spool, store, suffix, request, path, vault_root=vault_root)
    finally:
        spool.close()
    return original_path, file_name, sha256, rendered


def _show_one(vault_root: Path, path: str, who, request: ViewRequest) -> tuple[str, str, str, Rendered]:
    """The personal path: the serving process itself decodes the staged original."""
    original_path, file_name, suffix, sha256, data = _read_original(vault_root, path, who)

    try:
        with _DECODE:
            rendered = _render(
                io.BytesIO(data), suffix, request,
                should_stop=lambda: not request_budget.can_afford(_IMAGE_RESERVE_SECONDS),
            )
    except Exception as error:
        frame = render_failure(error)
        if frame is None:
            raise
        raise _refusal(path, frame, request, vault_root) from error
    finally:
        del data
    return original_path, file_name, sha256, rendered


def show(
    vault_root: Path,
    selected: list[str],
    *,
    max_side: int | str | None = None,
    region: Sequence[float] | None = None,
    rotate: int | None = None,
    tile: Sequence[Sequence[int]] | None = None,
    tile_side: int | None = None,
) -> Shown:
    """Return each selected image, in order, or raise for the first one that cannot be shown.

    Images past the call's byte limit are returned in `not_shown`, and a tile call's tiles past it in
    `tiles_not_shown`, never dropped silently.
    """
    if not selected:
        raise ImageViewError("MEDIA_PATH_REQUIRED", "give the path of the image to show")
    side = resolve_side(max_side)
    crop = resolve_region(region)
    turn = resolve_rotate(rotate)
    tiles = resolve_tiles(tile)
    if tile_side is not None:
        if not tiles:
            raise ImageViewError("IMAGE_TILE_CONFLICT", "tile_side names the grid of a tile call; give tile, or omit tile_side")
        if type(tile_side) is not int or tile_side < 1:
            raise ImageViewError("IMAGE_TILE_INVALID", "give tile_side as the side in pixels that the reply's tile_grid names")
    if tiles:
        if len(selected) != 1:
            raise ImageViewError("IMAGE_TILE_CONFLICT", "a tile call shows tiles of one image; give one path")
        if crop is not None:
            raise ImageViewError("IMAGE_TILE_CONFLICT", "a tile is a whole cell of the tile_grid; omit region, or omit tile")
        if max_side is not None and side is not None:
            raise ImageViewError("IMAGE_TILE_CONFLICT", 'tiles are always at the original scale; omit max_side, or give "original"')
        side = None
    bounds = limits()
    request = ViewRequest(
        side=side, region=crop, rotate=turn, tiles=tiles, inline_bytes=bounds.inline_bytes,
        inline_side=bounds.inline_side, call_bytes=bounds.call_bytes, tile_side=bounds.tile_side,
        grid_side=tile_side or 0,
    )
    from . import artifact_recovery, cloud_cell

    who = artifact_recovery.delegated_principal()

    cloud = cloud_cell.cloud_mode_enabled()
    shown: list[ShownImage] = []
    held = 0
    for index, path in enumerate(selected):
        if shown and held >= request.call_bytes:
            return Shown(shown, list(selected[index:]), "size")
        # A call that would outrun the request returns what it has and lists the rest.
        if shown and not request_budget.can_afford(_IMAGE_RESERVE_SECONDS):
            return Shown(shown, list(selected[index:]), "time")
        try:
            original_path, file_name, sha256, rendered = (
                _show_one_cloud if cloud else _show_one
            )(vault_root, path, who, request)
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
        items = [
            ShownImage(
                original_path, file_name, sha256, rendered.original, rendered.taken_at, rendered.decoder,
                rendered.grid, part, turn,
            )
            for part in rendered.parts
        ]
        size = sum(wire_bytes(item.data) for item in items)
        if shown and held + size > request.call_bytes:
            return Shown(shown, list(selected[index:]), "size")
        held += size
        shown.extend(items)
        if tiles:
            return Shown(
                shown, [], rendered.skipped_reason, rendered.skipped, rendered.grid_bound, request.call_bytes,
                rendered.grid,
            )
    return Shown(shown, [])


def box_derivative(image: ShownImage, region: Region | None) -> dict | None:
    """The recipe for a region or tile, independent of whether the exact PNG fits the download budget."""
    part = image.part
    if part.tile is not None:
        derivative: dict = {"tile": {"side": image.grid.side, "col": part.tile[0], "row": part.tile[1]}}
    elif region is not None:
        derivative = {"region": [region.x, region.y, region.width, region.height]}
    else:
        return None
    if image.rotation:
        derivative["rotation"] = image.rotation
    return derivative


def box_fits(image: ShownImage, region: Region | None) -> bool:
    """A scaled view can fit even when the exact PNG would overrun the decode budget."""
    most = image.grid.side ** 2 if image.part.tile is not None else None
    return not _cut_over(image.original_pixels, region, most)


def derivative_request(derivative: dict) -> ViewRequest:
    """The view that a derivative grant's checked keys name: one region or one tile, at the original scale.

    A browser gets one image within the renderer's memory and PNG size limits.
    """
    rotate = derivative.get("rotation") or 0
    tile, region = derivative.get("tile"), derivative.get("region")
    browser_bytes = _wire(_BUDGET_BYTES)
    if tile is not None:
        return ViewRequest(
            side=None, rotate=rotate, tiles=((tile["col"], tile["row"]),), tile_side=tile["side"],
            grid_side=tile["side"], inline_bytes=browser_bytes,
        )
    if region is not None:
        return ViewRequest(side=None, region=Region(*region), rotate=rotate, inline_bytes=browser_bytes)
    raise ImageViewError("DERIVATIVE_NO_BOX", "a derivative link names a region or a tile of the original")


def derivative_spool(root: Path) -> BinaryIO:
    """Open an unlinked file in the same disk-backed store as the decoder's output."""
    from . import artifact_recovery, private_state

    try:
        return tempfile.TemporaryFile(dir=private_state.store(root, _SPOOL_STORE))
    except OSError as error:
        raise artifact_recovery.RecoveryUnavailable from error


def render_derivative(
    root: Path, held, descriptor: dict, request: ViewRequest, deadline: float,
    output: BinaryIO,
) -> tuple[Part, str, str, int]:
    """Cut one box into a caller-owned spool positioned at the start of the PNG."""
    from . import artifact_recovery, private_state

    path = descriptor["path"]
    _, _, suffix = _check_image_kind(held, descriptor, path)
    if held.held is None:
        raise artifact_recovery.RecoveryUnavailable
    store = private_state.store(root, _SPOOL_STORE)
    # Do not pass vault_root into the child refusal handler. A box refusal cannot mint an original's link.
    rendered = _decode_in_child(
        held.held.stream, store, suffix, request, path, download_deadline=deadline, download_output=output,
    )
    start = output.tell()
    length = os.fstat(output.fileno()).st_size - start
    digest = hashlib.file_digest(output, "sha256").hexdigest()
    output.seek(start)
    return rendered.parts[0], rendered.decoder, digest, length
