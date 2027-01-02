"""The saves of an uploaded file as a Source. The names of the files are out of alphabetical order on purpose.

The runner uploads nothing, so a step holds its bytes itself right before its call, in each twin under the same handle.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import io
import os
import struct
import zlib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .cases import _CAPTURED, _RECENT, READ, SAVED, Case, Edit, Row, Step, _letter, _read, _search

_KIND = "app-note"
_PLACE = "https://buoys.invalid/count?page=2"
_GULLS = "https://gulls.invalid/count"
#: Each upload that this process let go, by its title, and whether its file was kept.
_LET_GO: list[tuple[str, bool]] = []


def _png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\x12\x34\x56")) + chunk(b"IEND", b""))


_PNG = _png()
# One real pixel without camera data. With the extra `image-codecs`, both writers decode it and warn of that.
_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAP//////////////////////////////////////////////////////////////////////////"
    "////////////wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAAA//EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AN//Z")
_EXIF = b"Exif\0\0II*\0\x08\0\0\0\x01\0\x0f\x01\x02\0\x06\0\0\0\x1a\0\0\0\0\0\0\0Bench\0"
_JPEG_WITH_EXIF = _JPEG[:2] + b"\xff\xe1" + struct.pack(">H", len(_EXIF) + 2) + _EXIF + _JPEG[2:]
_HEIC = b"\0\0\0\x18ftypheic\0\0\0\0mif1heic"
_PHOTO_LIMIT = 8 << 20
_PHOTO_SETTINGS: dict[str, str | None] = {}


def _preview(on: bool) -> None:
    """Use a preview ledger without starting any reader or loading a decoder."""
    from .cases_evidence_files import _worker

    for name, value in {
        "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "", "EVERMATTER_MEDIA_WORKER_MODE": "process",
        "EVERMATTER_MEDIA_ENGINES": "previews" if on else "", "EVERMATTER_DISABLE_CLIP": "1",
    }.items():
        _PHOTO_SETTINGS.setdefault(name, os.environ.get(name))
        os.environ[name] = value
    _worker(True)


def _after_photos(page: str) -> Step:
    def arguments(_replies: list[Any]) -> dict[str, Any]:
        from .cases_evidence_files import _worker

        for name, value in _PHOTO_SETTINGS.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        _PHOTO_SETTINGS.clear()
        _worker(False)
        return {"page": page}

    return Step("read_page", arguments, READ)


@functools.cache
def _install() -> None:
    """Let a twin take the uploads of a step, and let what follows a stored file compare. Once in each process."""
    from evermatter import client_artifacts, held_uploads, media_processing
    from evermatter.vault_store import derivation

    held_uploads.caller_bindings = lambda _who: ("conformance",)
    release = client_artifacts._release_one

    def let_go(root: Path, artifact: Any, receipt: Any) -> None:
        _LET_GO.append((artifact.filename, receipt is not None))
        release(root, artifact, receipt)

    client_artifacts._release_one = let_go
    # A job notes the times of the file on its page. The kernel stamps them, and only Python's twin can set one.
    media_processing._hint_value = lambda hint: "null" if hint is None else 0
    # The core derives a save inside its commit, and the page of the save's job is derived after it. Python derives what
    # is owed at one time in one commit, and counts it once. Here it takes one save's pages at a time, so that both count two.
    batch = derivation._next_batch

    def one_save(*arguments: Any, **options: Any) -> Any:
        intents = batch(*arguments, **options)
        return intents and [intent for intent in intents if intent.revision == intents[0].revision]

    derivation._next_batch = one_save


def _held(
    name: str, content: bytes, mark: str, content_type: str | None, *, lane: str = "source", import_key: str | None = None,
) -> dict[str, Any]:
    """The handle of a held upload of these bytes, which this process then takes for its caller's. An upload that is held
    already is not sent again."""
    from evermatter import held_uploads

    _install()
    secret = base64.urlsafe_b64encode(hashlib.sha256(f"{mark}{name}".encode() + content).digest()).decode().rstrip("=")
    vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
    held = held_uploads.existing(vault, secret) or held_uploads.hold(
        vault, io.BytesIO(content), lane=lane, filename=name, content_type=content_type, max_bytes=64 << 20, secret=secret,
        import_key=import_key)
    return held["file"]


def _fail_once() -> None:
    """The next commit of a save by Python fails."""
    from evermatter.cli_ops import OpError
    from evermatter.vault_store import write

    commit = write.commit

    def failing(writer: Any, change: Any, *arguments: Any, **options: Any) -> Any:
        if change.reason == "another writer":  # `between`, whose commit comes first
            return commit(writer, change, *arguments, **options)
        write.commit = commit
        raise OpError("WRITE_FAILED", "an invented fault of the disk", "Send it again.")

    write.commit = failing


def _all_let_go(page: str, *expected: tuple[str, bool]) -> Step:
    """Read ``page``, once each upload so far was let go as often as ``expected`` says."""
    def arguments(_replies: list[Any]) -> dict[str, Any]:
        if tuple(_LET_GO) != expected:
            raise AssertionError(f"the uploads were let go as {_LET_GO}")
        return {"page": page}

    return Step("read_page", arguments, READ)


def _keep(
    title: str, name: str, content: bytes | Callable[[], bytes], expect: str = SAVED, *,
    content_type: str | None = "application/octet-stream",
    hashed: bool = False, file: dict[str, Any] | None = None, twice: bool = False, options: dict[str, Any] | None = None,
    external: bool = False, meanwhile: Sequence[Edit | Row] = (), fails: bool = False,
    prepare: Callable[[], None] | None = None, import_key: str | None = None, worker: bool = True, **more: Any,
) -> Step:
    """``file`` says more in the handle. ``twice`` sends a second file, ``hashed`` the hash of the bytes, and ``fails``
    breaks the commit. Without ``worker`` the vault has none that reads files."""
    def arguments(_replies: list[Any]) -> dict[str, Any]:
        from .cases_evidence_files import _worker

        _worker(worker)
        if prepare is not None:
            prepare()
        body = content() if callable(content) else content
        files = [{**_held(name, body, title, content_type, import_key=import_key), **(file or {})}]
        if fails:
            _fail_once()
        if twice:
            files.append(_held(f"second {name}", body + b"\n", title, content_type))
        said = {**({"expected_sha256": hashlib.sha256(body).hexdigest()} if hashed else {}), **(options or {})}
        return {"title": title, "source_kind": _KIND, "files": files, **({"options": said} if said else {}), **more}

    return Step("save_source", arguments, expect, external, meanwhile)


CASES = (
    Case("save_source_file/plain", (
        _keep("Wick order", "wick-order.csv", b"wicks,day\n40,2\n12,3\n", content_type="text/csv"), _read("Wick order"),
        _keep("Buoy list", "buoy-list.json", b'[{"buoy": "north", "tons": 3}, {"buoy": "east", "tons": 5}]\n'),
        _keep("Lamp plan", "lamp-plan.yaml", b"wick: long\nbell: old\n"),
        _keep("Anchor sheet", "Anchor Sheet.CSV", b"anchor,tons\nold,4\n", hashed=True), _read("Anchor sheet"),
        _keep("Tide feed", "tide-feed.xml", b"<tides><tide>high</tide></tides>"),
        _keep("Mast parts", "mast-parts.tsv", b"part\tcount\nring\t4\n"),
        _search("anchor sheet"),
    )),
    Case("save_source_file/text", (  # each of these gets a job, which reads its text later
        _keep("Fog report", "fog-report.txt", b"Fog for nine hours\r\n\r\nand no wind\n", content_type="text/plain"),
        _read("Fog report"),
        _keep("Bell record", "bell-record.log", b"02:10 rung twice\n", content_type=None),
        _keep("Rope letter", "rope-letter.md", b"---\ntitle: Not a header\n---\n# Dear keeper\n\nSee [[Wick order]].\n"),
        _keep("Dock letter", "Dock Letter.MD", b"# The dock\n"), _read("Rope letter"),
        _keep("Empty letter", "nothing at all.txt", b""),
        _keep("Lost letter", "no worker.txt", b"Nobody reads this\n", worker=False),  # Python writes its page twice
        _keep("Winch at dawn", "winch.png", _PNG, content_type="image/png", prepare=lambda: _preview(True)),
        _keep("Anchor at dusk", "anchor.jpg", _JPEG_WITH_EXIF, content_type="image/jpeg", prepare=lambda: _preview(False)),
        _keep("Sail from above", "sail.heic", _HEIC, content_type="image/heic", prepare=lambda: _preview(True)),
        _after_photos("Sail from above"),
    )),
    Case("save_source_file/odd_bytes", (
        _keep("Empty sheet", "nothing.csv", b""),
        _keep("Broken sheet", "broken.csv", b"\xff\xfe\x00buoy,\x81\n\xc3\x28,4\n"),
        _keep("Broken text", "broken.txt", b"\xff\x00\xfe tide \x81\n"),
        _keep("Buoy photo data", "Bojen - \N{LATIN SMALL LETTER O WITH DIAERESIS}stlich.dat", bytes(range(256)) * 40),
        _keep("Harbour codes", "\N{CJK UNIFIED IDEOGRAPH-6E2F} #4, [old] `tar`.json", b'{"tar": {"pitch": 1}}'),
        _read("Harbour codes"),
    )),
    Case("save_source_file/every_field", (
        _keep("Oil ledger", "oil.csv", b"oil,price\nwhale,9\n", content_type="text/csv", hashed=True, url=_PLACE,
              domain="business", projects=["harbor"], tags=["Oil Store", "2024"], why="The \"oil\" price: 4\n\nAsked twice",
              document_form="excerpt"), _read("Oil ledger"),
        # A second file from the same address is a Source of its own, and no answer says so.
        _keep("Oil ledger next", "oil-next.csv", b"oil,price\nwhale,8\n", url=_PLACE),
        _keep("Oil letter", "oil.txt", b"Oil is dear\n", domain="finance", detail="full"), _read("Oil letter"),
        _keep("Oil \N{EN DASH} the whole tale of every barrel that came over the harbor wall in one winter and then went away",
              "oil-tale.txt", b"Oil came and went\n"),
    )),
    Case("save_source_file/same_title", (
        _keep("Pitch count", "pitch.csv", b"pitch\n1\n"), _keep("Pitch count", "pitch.csv", b"pitch\n2\n"),
        _keep("Pitch, count!", "other.CSV", b"pitch\n3\n"), _keep("Pitch count", "pitch.txt", b"pitch four\n"),
        Step("save_source", {"title": "Pitch count", "source_kind": _KIND, "content": "Pitch was counted by hand."}, SAVED),
    )),
    # What the engine gives back. Python then saves from the same upload, or says what is wrong.
    Case("save_source_file/given_back", (
        _keep("Seal page", "seal.html", b"<p>Seals at noon</p>"), _keep("Seal talk", "seal.srt", b"1\n00:00:01,000 --> 00:00:02,000\nSeals\n"),
        _keep("Seal note", "seal", b"Seals at dawn\n"), _keep("Seal query", "seal?.csv", b"seal\n1\n"),
        _keep("Seal pair", "seals.csv", b"seal\n2\n", twice=True),
        _keep("Seal care", "seal-care.csv", b"seal\n3\n", options={"custody_only": True}),
        _keep("Seal count", "seal-count.csv", b"seal\n4\n", "SOURCE_HASH_MISMATCH", options={"expected_sha256": "ab" * 32}),
        _keep("Seal tons", "seal-tons.csv", b"seal\n5\n"),
        _keep("Seal tons again", "seal-tons-again.csv", b"seal\n5\n", READ),  # the vault holds these bytes
        _keep("Seal bulk", "seal-bulk.dat", b"seal " * ((8 << 20) // 5 + 1)),
        _keep("Seal kind", "seal-kind.csv", b"seal\n6\n", domain="sealing"),  # a new domain
        _keep("Seal voice", "seal-voice.csv", b"seal\n7\n", READ, file={"diarize": False}),
        _keep("Large view", "seal-large.png", lambda: _PNG.ljust(_PHOTO_LIMIT + 1, b"\0"), prepare=lambda: _preview(False)),
        _keep("Older view", "seal-import.png", _PNG + b"import", import_key=hashlib.sha256(b"invented photo import").hexdigest()),
        _keep("Seal PDF", "seal.pdf", b"%PDF-1.4\n%%EOF"),
        _keep("Seal audio", "seal.wav", b"RIFF\x04\0\0\0WAVE"),
        _keep("Seal video", "seal.mp4", b"\0\0\0\x10ftypmp42\0\0\0\0"),
        _after_photos("Older view"),
    )),
    Case("save_source_file/text_with_the_bytes", (  # a text is no original, so Python keeps the file beside it
        Step("save_source", {"title": "Kelp price", "source_kind": _KIND, "content": "Kelp costs two coins."}, SAVED),
        _keep("Kelp price file", "kelp.txt", b"Kelp costs two coins."),
        _keep("Kelp weight", "kelp.csv", b"kelp\n9\n"),
    )),
    # The page of a file whose header says one thing twice: Python reads no hash there, and keeps the bytes again.
    Case("save_source_file/doubled_key", (
        _keep("Net sizes", "nets.csv", b"net\n9\n"),
        _keep("Net sizes again", "nets.csv", b"net\n9\n", meanwhile=(
            Edit("%-net-sizes.csv", "tags: []", "tags: []\nsource_type: other"),)),
        _read("Net sizes again"),
    )),
    # Whoever saves, an upload is let go once: with its file kept, or put back so that a later call can name it again.
    Case("save_source_file/settled", (
        _keep("Rigging list", "rigging.csv", b"rope\n9\n"), _keep("Rigging page", "rigging.html", b"<p>Nine ropes</p>"),
        _keep("Rigging cost", "rigging-cost.csv", b"rope\n7\n", "WRITE_FAILED", fails=True,
              meanwhile=(_letter("Letter on the rope", 0x1F1), _RECENT, _CAPTURED)),
        _keep("Rigging cost", "rigging-cost.csv", b"rope\n7\n"),
        _keep("Rigging view", "rigging-view.png", lambda: _PNG.ljust(_PHOTO_LIMIT, b"\0"), prepare=lambda: _preview(True)),
        _keep("Rigging view again", "rigging-view-again.png", lambda: _PNG.ljust(_PHOTO_LIMIT, b"\0"), READ),
        _after_photos("Rigging view"),
        _all_let_go("Rigging cost", ("rigging.csv", True), ("rigging.html", True), ("rigging-cost.csv", False), ("rigging-cost.csv", True),
                    ("rigging-view.png", True), ("rigging-view-again.png", True)),
    )),
    # A page took the place of a Source and went away again. Nothing speaks for the old Source then, and no save writes into it.
    Case("save_source_file/replaced_and_removed", (
        _keep("Gull count", "gulls.csv", b"gull\n9\n", url=_GULLS), _read("Gull count"),
        Step("save_source", lambda replies: {
            "title": "Gull recount", "source_kind": _KIND, "content": "Ten gulls were counted.", "options": {"correction": {
                "supersedes": replies[1]["path"], "expected_hash": replies[1]["content_hash"], "reason": "One gull was missed"}},
        }, SAVED),
        _keep("Gull count kept", "gulls-kept.csv", b"gull\n9\n", meanwhile=(Edit("%-gull-recount", "Ten", None),)),
        _keep("Gull count later", "gulls-later.csv", b"gull\n11\n", url=_GULLS), _read("Gull count later"),
    )),
)
