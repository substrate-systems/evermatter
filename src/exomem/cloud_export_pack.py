"""Run the protected export pack helper and verify its versioned readback."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import BinaryIO

from . import cloud_export_steps as steps
from .cloud_export import EXPORT_FAILED, VERIFY_BLOCK_BYTES, ExportRefused, verify_planned_export

# The fixed pack helper limits each JSON frame before decoding a range body.
_FRAME_BYTES = 4096


@dataclass(frozen=True)
class PackSeal:
    bytes: int
    sha256: str
    parts: int


@dataclass(frozen=True)
class ReadbackVersion:
    version: str
    bytes: int
    sha256: str


@dataclass(frozen=True)
class CiphertextRange:
    version: str
    offset: int
    total: int
    data: bytes


class _PackControl:
    def __init__(self, channel: socket.socket, stream: BinaryIO, binding: ReadbackVersion,
                 fetch: Callable[[str, int, int], CiphertextRange], check_active: Callable[[], None]) -> None:
        self.channel, self.stream, self.binding, self.fetch = channel, stream, binding, fetch
        self.check_active = check_active

    def send(self, kind: str, **fields: int | str) -> None:
        frame = json.dumps({"kind": kind, **fields}, separators=(",", ":")).encode() + b"\n"
        if len(frame) > _FRAME_BYTES:
            raise ExportRefused(EXPORT_FAILED)
        self.channel.sendall(frame)

    def receive(self) -> dict:
        while (frame := _read_frame(self.stream))["kind"] == "range":
            self.check_active()
            offset, length = frame.get("offset", 0), frame.get("length")
            if (type(offset) is not int or type(length) is not int or not 1 <= length <= VERIFY_BLOCK_BYTES
                    or not 0 <= offset <= self.binding.bytes - length):
                raise ExportRefused(EXPORT_FAILED)
            received = self.fetch(self.binding.version, offset, length)
            if (received.version != self.binding.version or received.offset != offset
                    or received.total != self.binding.bytes or len(received.data) != length):
                raise ExportRefused(EXPORT_FAILED)
            self.send("ciphertext", version=received.version, offset=offset, length=length, bytes=received.total)
            self.channel.sendall(received.data)
        return frame


def _read_frame(stream: BinaryIO) -> dict:
    line = stream.readline(_FRAME_BYTES)
    if not line.endswith(b"\n"):
        raise ExportRefused(EXPORT_FAILED)
    try:
        frame = json.loads(line)
    except (ValueError, RecursionError):
        raise ExportRefused(EXPORT_FAILED) from None
    if not isinstance(frame, dict) or not isinstance(frame.get("kind"), str):
        raise ExportRefused(EXPORT_FAILED)
    return frame


class _PlaintextRanges(io.RawIOBase):
    def __init__(self, control: _PackControl, size: int) -> None:
        self.control, self.size, self.position = control, size, 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_CUR:
            offset += self.position
        elif whence == os.SEEK_END:
            offset += self.size
        elif whence != os.SEEK_SET:
            raise ValueError("unsupported seek origin")
        if offset < 0:
            raise OSError("seek before the archive")
        self.position = offset
        return offset

    def readinto(self, buffer) -> int:
        length = min(len(buffer), self.size - self.position, VERIFY_BLOCK_BYTES)
        if length <= 0:
            return 0
        self.control.send("plaintext", offset=self.position, length=length)
        frame = self.control.receive()
        if (frame["kind"] != "plaintext-bytes" or frame.get("offset", 0) != self.position
                or frame.get("length") != length):
            raise ExportRefused(EXPORT_FAILED)
        view = memoryview(buffer)[:length]
        if self.control.stream.readinto(view) != length:
            raise ExportRefused(EXPORT_FAILED)
        self.position += length
        return length


def _verify_readback(channel: socket.socket, stream: BinaryIO, binding: ReadbackVersion, *, cell_id: str,
                     export_id: str, max_bytes: int, fetch: Callable[[str, int, int], CiphertextRange],
                     check_active: Callable[[], None]) -> None:
    control = _PackControl(channel, stream, binding, fetch, check_active)
    control.send("readback", version=binding.version, bytes=binding.bytes, sha256=binding.sha256)
    frame = control.receive()
    size = frame.get("bytes")
    if frame["kind"] != "canonical" or type(size) is not int or not 0 < size < binding.bytes:
        raise ExportRefused(EXPORT_FAILED)
    with io.BufferedReader(_PlaintextRanges(control, size)) as archive:
        verify_planned_export(archive, size, cell_id=cell_id, export_id=export_id, max_bytes=max_bytes)
    control.send("canonical-verified")
    frame = control.receive()
    if frame["kind"] != "verified" or frame.get("version") != binding.version:
        raise ExportRefused(EXPORT_FAILED)


def run_protected_pack(vault: Path, staging: Path, *, export_id: str, cell_id: str, recipient: str,
                       part_bytes: int, max_parts: int, max_bytes: int, deadline: float,
                       cancelled: Callable[[], bool], report_seal: Callable[[PackSeal], ReadbackVersion],
                       fetch: Callable[[str, int, int], CiphertextRange],
                       helper: str = "evermatter-export-pack") -> ReadbackVersion:
    """Use a verified recipient and protected executor session for one pack attempt.

    The deadline uses the monotonic clock. The executor callbacks must bound
    their own network calls by that deadline and authenticate their responses.
    """
    export_dir = staging / steps.EXPORT_DIR
    spool = export_dir / steps.SPOOL_NAME
    ended = Event()
    stop = Event()

    def check_active() -> None:
        if stop.is_set() or time.monotonic() >= deadline or cancelled() or (spool / steps.UPLOAD_FAILED_NAME).exists():
            raise ExportRefused(EXPORT_FAILED)

    def wait(seconds: float) -> None:
        stop.wait(min(seconds, max(0, deadline - time.monotonic())))
        check_active()

    check_active()
    sink = steps.SpoolSink(spool, part_bytes, max_parts, sleep=wait)
    parent, child = socket.socketpair()
    try:
        with parent, child, ThreadPoolExecutor(max_workers=2) as threads, subprocess.Popen(
            (helper, str(child.fileno()), recipient), pass_fds=(child.fileno(),),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        ) as process:
            child.close()
            assert process.stdin is not None and process.stdout is not None
            plaintext, ciphertext = process.stdin, process.stdout

            def write_archive() -> None:
                with plaintext:
                    steps.stream_staged_export(vault, export_dir, plaintext, export_id=export_id, cell_id=cell_id,
                                               max_bytes=max_bytes, sleep=wait)

            def watch_attempt() -> None:
                try:
                    while not ended.wait(steps.SPOOL_POLL_SECONDS):
                        check_active()
                finally:
                    if not ended.is_set():
                        stop.set()
                        process.kill()
                        with suppress(OSError):
                            parent.shutdown(socket.SHUT_RDWR)

            threads.submit(watch_attempt)
            wrote = threads.submit(write_archive)
            try:
                with parent.makefile("rb") as control:
                    while chunk := ciphertext.read(VERIFY_BLOCK_BYTES):
                        check_active()
                        sink.write(chunk)
                    wrote.result(timeout=max(0, deadline - time.monotonic()))
                    check_active()
                    frame = _read_frame(control)
                    if (frame["kind"] != "seal" or frame.get("bytes") != sink.offset
                            or frame.get("sha256") != sink.digest.hexdigest()):
                        raise ExportRefused(EXPORT_FAILED)
                    receipt = PackSeal(**sink.finish())
                    binding = report_seal(receipt)
                    check_active()
                    if not binding.version or binding.bytes != receipt.bytes or binding.sha256 != receipt.sha256:
                        raise ExportRefused(EXPORT_FAILED)
                    _verify_readback(parent, control, binding, cell_id=cell_id, export_id=export_id,
                                     max_bytes=max_bytes, fetch=fetch, check_active=check_active)
                if process.wait(timeout=max(0, deadline - time.monotonic())) != 0:
                    raise ExportRefused(EXPORT_FAILED)
                check_active()
                return binding
            finally:
                ended.set()
                stop.set()
                process.kill()
    except BaseException as error:
        code = error.code if isinstance(error, ExportRefused) else EXPORT_FAILED
        steps._write_json(spool / steps.FAILED_NAME, {"error": code})
        raise
    finally:
        sink.close()
