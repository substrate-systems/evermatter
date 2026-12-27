"""The one way to open a stored or received audio or video file to read."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, BinaryIO


def _refuse_another_file(*_args: Any) -> None:
    raise OSError("a media file is read by itself; it opens no other file")


@contextmanager
def open_media(source: Path | str | BinaryIO, *, options: Mapping[str, str] | None = None) -> Iterator[Any]:
    """The PyAV container of `source`, a path or an open file, which stays the only thing that is read.

    Some formats are text that names other files or addresses. PyAV gets an open file for a path too, so it needs no
    protocol of its own: with none allowed, and with its own opener refusing, such a file raises and opens nothing.
    """
    import av

    # An open file belongs to the caller, so it stays open.
    held = nullcontext(source) if hasattr(source, "read") else open(source, "rb")
    with held as stream, av.open(
        stream, options={**(options or {}), "protocol_whitelist": "none"}, io_open=_refuse_another_file,
    ) as container:
        yield container
