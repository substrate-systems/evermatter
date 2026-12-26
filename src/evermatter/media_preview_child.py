"""One disposable codec invocation. Its only input is a held original on stdin or a spool file."""

from __future__ import annotations

import json
import math
import os
import signal
import struct
import sys
import time
from contextlib import closing
from enum import IntEnum
from typing import BinaryIO

MAX_SIDE = 512
# DCI 4K fits. Limit codec pixels before any decoded frame reaches Pillow.
_MAX_VIDEO_PIXELS = 16_000_000


class PdfFailure(IntEnum):  # nosemgrep: ep-word-set -- fixed exit codes of the PDF preview child
    NO_RENDERER = 2
    ENCRYPTED = 3
    NO_PAGES = 4
    DAMAGED = 5
    TOO_LARGE = 6


def _pdf_poster(source: BinaryIO, inline_bytes: int) -> bytes | PdfFailure:
    try:
        import pypdfium2 as pdfium
    except (ImportError, OSError):
        return PdfFailure.NO_RENDERER

    from .image_view import _jpeg, _TooLarge, fit_jpeg

    try:
        with pdfium.PdfDocument(source) as document:
            if pdfium.raw.FPDF_GetSecurityHandlerRevision(document) >= 0:
                return PdfFailure.ENCRYPTED
            if not pdfium.raw.FPDF_DocumentHasValidCrossReferenceTable(document):
                return PdfFailure.DAMAGED
            if not len(document):
                return PdfFailure.NO_PAGES
            with closing(document[0]) as page:
                width, height = page.get_size()
                if not all(math.isfinite(side) and side > 0 for side in (width, height)):
                    return PdfFailure.DAMAGED
                # PDFium rounds the raster up to whole pixels.
                scale = min(1.0, math.nextafter(MAX_SIDE / max(width, height), 0.0))
                with closing(page.render(scale=scale)) as bitmap, closing(bitmap.to_pil()) as image:
                    return fit_jpeg(image, inline_bytes, _jpeg)[0]
    except pdfium.PdfiumError as error:
        if error.err_code in (pdfium.raw.FPDF_ERR_PASSWORD, pdfium.raw.FPDF_ERR_SECURITY):
            return PdfFailure.ENCRYPTED
        return PdfFailure.DAMAGED
    except (MemoryError, _TooLarge):
        return PdfFailure.TOO_LARGE


def _video_poster(source: BinaryIO, inline_bytes: int) -> bytes:
    import av

    from .video_frames import _encode_jpeg

    def refuse_secondary_open(*_args):
        raise OSError("preview decoding permits only the original")

    codec_options = {"max_pixels": str(_MAX_VIDEO_PIXELS), "threads": "1"}
    with av.open(
        source,
        options={
            **codec_options,
            "protocol_whitelist": "none",
            "probesize": str(1024 * 1024),
            "analyzeduration": "1000000",
            "max_probe_packets": "64",
        },
        io_open=refuse_secondary_open,
    ) as container:
        if not container.streams.video:
            raise ValueError("no video stream")
        video = container.streams.video[0]
        codec = video.codec_context
        if codec.width * codec.height > _MAX_VIDEO_PIXELS:
            raise ValueError("video exceeds preview pixel limit")
        codec.thread_count = 1
        codec.options = {**codec.options, **codec_options}
        frame = next(container.decode(video))
        if frame.width * frame.height > _MAX_VIDEO_PIXELS:
            raise ValueError("video exceeds preview pixel limit")
        scale = min(1, MAX_SIDE / max(frame.width, frame.height))
        small = frame.reformat(
            width=max(1, int(frame.width * scale)),
            height=max(1, int(frame.height * scale)),
            format="rgb24",
        )
        return _encode_jpeg(small.to_image(), MAX_SIDE, inline_bytes=inline_bytes)


def _limit(kind: int, maximum: int) -> None:
    import resource

    soft, hard = resource.getrlimit(kind)
    limit = min(value for value in (soft, hard, maximum) if value != resource.RLIM_INFINITY)
    resource.setrlimit(kind, (limit, limit))


def _answer(meta: dict, payload: bytes = b"") -> int:
    """One whole frame on stdout: the length-prefixed metadata, then the image bytes it describes."""
    head = json.dumps(meta, separators=(",", ":")).encode()
    out = memoryview(struct.pack("!I", len(head)) + head + payload)
    while out:
        out = out[os.write(1, out):]
    return 0


def _view(*, box_download: bool = False) -> int:
    """Decode one image as seekable stdin, answering with a bounded frame.

    argv: ``view <suffix> <request> <memory_limit> <deadline>``, where ``request`` is the
    `image_view.ViewRequest` as JSON. The original arrives on stdin exactly as the preview
    codecs take it: the parent's unlinked file, so no path exists to leak or clean up.
    Error codes travel in the frame: the parent composes the refusal text, which needs
    the serving surface's call spelling it cannot see here.
    """
    from . import image_view

    try:
        import PIL.Image  # noqa: F401  # imported before the limits below: a codec load must not count against them
    except ImportError as error:
        return _answer(image_view.render_failure(error))
    suffix, request_json, memory_limit, deadline = sys.argv[2:]
    request = image_view.ViewRequest.from_json(request_json)
    remaining = float(deadline) - time.monotonic()
    if remaining <= 0:
        return 1
    if os.name == "posix":
        import resource

        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        _limit(resource.RLIMIT_DATA, int(memory_limit))
        _limit(resource.RLIMIT_AS, int(memory_limit))
        # The first image may reach the inline bound and the rest stop at the call's.
        _limit(resource.RLIMIT_FSIZE, 4 + image_view.FRAME_META_MAX + request.inline_bytes + request.call_bytes)
    else:
        import msvcrt

        # A Personal link encodes one bounded image, and its parent owns the Windows deadline.
        msvcrt.setmode(0, os.O_BINARY)
        msvcrt.setmode(1, os.O_BINARY)
    source = sys.stdin.buffer
    if not source.seekable():
        return 1
    source.seek(0)

    try:
        rendered = image_view.render_view(source, suffix, request, box_download=box_download)
    except Exception as error:
        frame = image_view.render_failure(error)
        if frame is None:
            raise
        return _answer(frame)
    return _answer(*image_view.frame_of(rendered))


def main() -> int:
    if sys.argv[1] == "box":
        return _view(box_download=True)
    # Cloud requires both a bounded allocation and a real-time kill inside the child.
    if os.name != "posix":
        return 1
    import resource

    if sys.argv[1] == "view":
        return _view()
    kind, suffix, wire_limit, memory_limit, deadline = sys.argv[1:]
    remaining = float(deadline) - time.monotonic()
    if remaining <= 0:
        return 1
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL, remaining)
    inline_bytes = int(wire_limit)
    max_bytes = (inline_bytes // 4) * 3
    _limit(resource.RLIMIT_DATA, int(memory_limit))
    _limit(resource.RLIMIT_AS, int(memory_limit))
    _limit(resource.RLIMIT_FSIZE, max_bytes)
    source = sys.stdin.buffer
    if not source.seekable():
        return 1
    source.seek(0)
    if kind == "image":
        from .image_view import render_preview

        jpeg = render_preview(source, suffix, max_side=MAX_SIDE, inline_bytes=inline_bytes)
    elif kind == "pdf":
        # A PDFium allocation abort must not write the original into a core dump.
        _limit(resource.RLIMIT_CORE, 0)
        jpeg = _pdf_poster(source, inline_bytes)
        if isinstance(jpeg, PdfFailure):
            return int(jpeg)
    else:
        jpeg = _video_poster(source, inline_bytes)
    if not jpeg or len(jpeg) > max_bytes:
        return 1
    sys.stdout.buffer.write(jpeg)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
