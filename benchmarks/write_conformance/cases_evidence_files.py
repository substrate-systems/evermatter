"""The saves of an uploaded file as an original, with its page beside it. The names are out of alphabetical order on purpose.

A step holds its bytes itself right before its call, as in `cases_source_files`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .cases import (
    _CAPTURED,
    _RECENT,
    READ,
    SAVED,
    Case,
    Edit,
    Row,
    Step,
    _episode,
    _letter,
    _search,
)
from .cases_source_files import (
    _HEIC,
    _JPEG,
    _JPEG_WITH_EXIF,
    _PHOTO_LIMIT,
    _PNG,
    _after_photos,
    _all_let_go,
    _fail_once,
    _held,
    _preview,
)

_SCOPE, _CATEGORY = "Harbor watch", "Lamp logs"
_CAPTION = "The tide sheet hung by the door. It was read each morning."
_CSV = "text/csv"


def _worker(is_there: bool, _away: dict[str, Any] = {}) -> None:  # noqa: B006 - what it took away, to put back
    """Whether this vault has a worker that reads files. This harness runs none, and a page is written again to say so."""
    from evermatter import media_processing

    root = str(Path(os.environ["EVERMATTER_VAULT_PATH"]).resolve())
    if is_there and root in media_processing._RUNTIME_UNAVAILABLE:
        _away[root] = media_processing._RUNTIME_UNAVAILABLE.pop(root)
    elif not is_there and root in _away:
        media_processing._RUNTIME_UNAVAILABLE[root] = _away.pop(root)


def _keep(
    name: str, content: bytes | Callable[[], bytes], expect: str = SAVED, *, content_type: str | None = "application/octet-stream",
    scope: str = _SCOPE, category: str = _CATEGORY, file: dict[str, Any] | None = None, twice: bool = False,
    mark: str = "", lane: str = "evidence", meanwhile: Sequence[Edit | Row] = (), fails: bool = False,
    worker: bool = False, prepare: Callable[[], None] | None = None, **more: Any,
) -> Step:
    """``file`` says more in the handle. ``twice`` sends a second file, ``mark`` tells one upload of the same bytes and
    name from another, ``fails`` breaks the commit of Python's save, and with ``worker`` the vault has one that reads files."""
    def arguments(_replies: list[Any]) -> dict[str, Any]:
        body = content() if callable(content) else content
        files = [{**_held(name, body, mark, content_type, lane=lane), **(file or {})}]
        _worker(worker)
        if prepare is not None:
            prepare()
        if fails:
            _fail_once()
        if twice:
            files.append(_held(f"second {name}", body + b"\n", mark, content_type, lane=lane))
        return {"scope": scope, "category": category, "files": files, **more}

    return Step("save_evidence", arguments, expect, False, meanwhile)


def _page(name: str) -> Step:
    return Step("read_page", {"page": f"Evidence/{_SCOPE}/{_CATEGORY}/{name}.md"}, READ)


CASES = (
    Case("save_evidence_file/rows", (  # a file of rows gets a card, which says how many it has
        _keep("wick-order.csv", b"wicks,day\n40,2\n12,3\n", content_type=_CSV), _page("wick-order.csv"),
        _keep("buoy-list.json", b'[{"buoy": "north", "tons [old]": 3}, {"buoy": "east", "tons [old]": 5}]\n'),
        _keep("Anchor Sheet.CSV", b"anchor,tons\nold,4\n", description=_CAPTION, title="Order of anchors", domain="equipment"),
        _keep("mast-parts.tsv", b"part\tcount\nring\t4\n", content_type=None),
        _keep("lamp-tree.json", b'{"lamp": {"wicks": [{"n": 1}, {"n": 2}], "oils": [{"n": 1}, {"n": 2}, {"n": 3}]}}'),
        _search("anchor sheet"),
    )),
    Case("save_evidence_file/shown", (  # a file that the page shows a part of
        _keep("lamp-plan.yaml", b"wick: long\nbell: `old`\n"), _page("lamp-plan.yaml"),
        _keep("rope-plan.yml", b"rope: ```new```\n", description="Worn rope", content_type="application/yaml"),
        _keep("tide-feed.xml", b"<tides><tide>high</tide></tides>", title="  Tide   feed "),
        _keep("bell-lines.jsonl", b'{"bell": 1}\n{"bell": 2}\n'),
        # Python cuts the shown text at 64 KiB before the engine sees it. A page of that size holds the store for as long as
        # the engine may in a build that is not optimised, so this file ends before the cut.
        _keep("long-plan.yaml", b"wick: \xe2\x80\x9clong\xe2\x80\x9d\n" * 1000),
        _keep("harbor.toml", b"[harbor]\nlamps = 9\n", domain="equipment"),
    )),
    Case("save_evidence_file/text", (  # each of these gets a job, which reads its text later
        _keep("fog-report.txt", b"Fog for nine hours\r\n\r\nand no wind\n", content_type="text/plain", worker=True), _page("fog-report.txt"),
        _keep("bell-record.log", b"02:10 rung twice\n", content_type=None, description=_CAPTION, worker=True),
        _keep("Dock \N{EM DASH} \N{CJK UNIFIED IDEOGRAPH-6E2F}.TXT", b"The dock\n", title="Hours: of \"fog\" # counted", domain="equipment",
              worker=True),
        _keep("bell #2.txt", b"The second bell\n", worker=True),  # its name ends a link, and YAML reads a comment there
        # Python finds no job for a name in this spelling, and says so before it says that the name cannot be cited.
        _keep("cafe\N{COMBINING ACUTE ACCENT} #3.txt", b"The third bell\n", worker=True),
        _keep("linked.txt", b"See [[Wick order]] and [[Nothing at all]].\n", description=" \n", detail="full", worker=True),
        _keep("no worker.txt", b"Nobody reads this\n"),  # Python writes its page twice, and the core gives it back
        _page("bell #2.txt"),
        _keep("anchor.jpg", _JPEG, content_type="image/jpeg", description="An anchor beside the pier.", prepare=lambda: _preview(True)),
        _keep("anchor-detail.jpg", _JPEG_WITH_EXIF, content_type="image/jpeg", worker=True),
        _keep("winch.png", _PNG, content_type="image/png", prepare=lambda: _preview(False)),
        _keep("sail.heic", _HEIC, content_type="image/heic", prepare=lambda: _preview(True)),
        _after_photos(f"Evidence/{_SCOPE}/{_CATEGORY}/sail.heic.md"),
    )),
    Case("save_evidence_file/odd_bytes", (
        _keep("nothing.csv", b""), _keep("broken.csv", b"\xff\xfe\x00buoy,\x81\n\xc3\x28,4\n"),
        _keep("broken.txt", b"\xff\x00\xfe tide \x81\n", worker=True), _keep("broken.yaml", b"wick: \xff\n"), _keep("odd.json", b'{"a": '),
        _keep("Bojen - \N{LATIN SMALL LETTER O WITH DIAERESIS}stlich [old].dat", bytes(range(256)) * 40),
        _keep("wide.csv", b"a," * 60_000 + b"b\n1\n"), _keep("long.csv", b"buoy,tons\n" + b"north,3\n" * 140_000),
    )),
    Case("save_evidence_file/names", (  # full-width letters, and names that another spelling has already
        _keep("keeper\N{FULLWIDTH APOSTROPHE}s rope.csv", b"rope\n1\n"),
        _keep("\N{FULLWIDTH AMPERSAND}\N{FULLWIDTH LATIN SMALL LETTER A}\N{FULLWIDTH LATIN SMALL LETTER M}"
              "\N{FULLWIDTH LATIN SMALL LETTER P}\N{FULLWIDTH SEMICOLON}.csv", b"rope\n2\n", description="Worn rope"),
        _keep("caf\N{LATIN SMALL LETTER E WITH ACUTE}.csv", b"rope\n3\n"),
        _keep("cafe\N{COMBINING ACUTE ACCENT}.csv", b"rope\n4\n", READ),
        _keep("oars.csv", b"rope\n5\n", scope="harbor watch"),
    )),
    Case("save_evidence_file/after_a_source", (
        _episode("Mooring talk", "The moorings were counted twice.", worked_on=["Counted the moorings"]),
        _keep("mooring-count.csv", b"moorings\n19\n", category="Mooring counts"),
        _keep("mooring-rope.log", b"rope: 12\n", category="Mooring counts", worker=True, description="Rope for the moorings, 3 coils."),
        Step("save_evidence", {"scope": _SCOPE, "category": "Mooring counts", "name": "mooring-note.txt", "text": "Nineteen\n"}, SAVED),
    )),
    # What the engine gives back, each for one reason. Python then saves from the same upload, or says what is wrong.
    Case("save_evidence_file/given_back", (
        _keep("seal-first.csv", b"seal\n1\n"),
        _keep("seal-first.csv", b"seal\n2\n", READ),  # the name is taken
        _keep("Seal-First.csv", b"seal\n3\n", READ),  # taken but for the case
        _keep("seal-again.csv", b"seal\n1\n", READ, title="Seals again", description="Counted again"),  # the vault holds these bytes
        _keep("seal-first.csv", b"seal\n1\n", READ, scope="Pier office", mark="b"),  # and here the page gains a family
        _keep("seals.csv", b"seal\n5\n", twice=True),
        _keep("seal-kind.csv", b"seal\n6\n", domain="unheard harbor craft"),
        _keep("seal-trust.csv", b"seal\n7\n", sensitivity=["health"]),
        _keep("seal-voice.csv", b"seal\n8\n", READ, file={"diarize": False}),
        _keep("seal-pair.png", _PNG, twice=True, prepare=lambda: _preview(False)),
        _keep("seal-large.png", lambda: _PNG.ljust(_PHOTO_LIMIT + 1, b"\0")),
        _keep("seal.pdf", b"%PDF-1.4\n%%EOF", worker=True),
        _keep("seal.wav", b"RIFF\x04\0\0\0WAVE", worker=True),
        _keep("seal.mp4", b"\0\0\0\x10ftypmp42\0\0\0\0", worker=True),
        _after_photos(f"Evidence/{_SCOPE}/{_CATEGORY}/seal.pdf.md"),
    )),
    Case("save_evidence_file/given_back_for_its_kind", (
        # First, while the two stores are one file: with an original that is a page Python notes how long that file is, and
        # after a commit of the core its free pages, and so its length, are not those of Python's.
        _keep("seal-letter.md", b"# Dear keeper\n\nThe seals are back.\n"),
        _keep("seal-first.csv", b"seal\n1\n"),
        _keep("seal-page.html", b"<p>Seals at noon</p>"),
        _keep("seal-talk.srt", b"1\n00:00:01,000 --> 00:00:02,000\nSeals\n"),
        _keep("seal-note", b"Seals at dawn\n"), _keep("seal?.csv", b"seal\n4\n"),
        _keep("seal-bulk.dat", b"seal " * ((8 << 20) // 5 + 1)),
    )),
    Case("save_evidence_file/given_back_for_its_words", (
        _keep("gull-first.csv", b"gull\n1\n"),
        _keep("gull-crlf.yaml", b"gull: 1\r\ntern: 2\r\n"),  # its page would part lines in two ways
        _keep("gull-sheets.toml", b"[[gull]]\nn = 1\n"), _keep("gull-key.yaml", b"password: hunter2hunter2hunter2\n"),
        _keep("gull-line.yaml", "gull: a\N{LINE SEPARATOR}b\n".encode()),
        _keep("gull-said.csv", b"gull\n2\n", description="Counted\N{LINE SEPARATOR}twice\N{PARAGRAPH SEPARATOR}by hand"),
        _keep("gull-next.csv", b"gull\n3\n", title="Gulls\N{NEXT LINE}and terns"),
        _keep("gull-key.csv", b"gull\n4\n", description="password: hunter2hunter2hunter2"),
        _keep("gull-cut.csv", b"gull\n7\n", description="pier-" * 20 + "AKIA" + "Z7Q2" * 4 + "WINCH"),  # its title holds a key
        _keep("gull-link.csv", b"gull\n5\n", description="Counted for [[Tide log]] at dawn"),
        _keep("gull-lane.csv", b"gull\n6\n", READ, lane="source"),  # held for another command
    )),
    # Whoever saves, an upload is let go once: with its file kept, or put back so that a later call can name it again.
    Case("save_evidence_file/settled", (
        _keep("rigging.csv", b"rope\n9\n"), _keep("rigging.html", b"<p>Nine ropes</p>"),
        _keep("rigging-cost.csv", b"rope\n7\n", "WRITE_FAILED", fails=True,
              meanwhile=(_letter("Letter on the rope", 0x4F1), _RECENT, _CAPTURED)),
        _keep("rigging-cost.csv", b"rope\n7\n"),
        _keep("rigging-view.png", lambda: _PNG.ljust(_PHOTO_LIMIT, b"\0"), prepare=lambda: _preview(True)),
        _keep("rigging-view-again.png", lambda: _PNG.ljust(_PHOTO_LIMIT, b"\0"), READ, worker=True),
        _after_photos(f"Evidence/{_SCOPE}/{_CATEGORY}/rigging-view.png.md"),
        _all_let_go(f"Evidence/{_SCOPE}/{_CATEGORY}/rigging-cost.csv.md", ("rigging.csv", True), ("rigging.html", True),
                    ("rigging-cost.csv", False), ("rigging-cost.csv", True), ("rigging-view.png", True),
                    ("rigging-view-again.png", True)),
    )),
    # The page of a file whose header says one thing twice: Python reads no hash there, and may keep the bytes again.
    Case("save_evidence_file/doubled_key", (
        _keep("nets.txt", b"Nine nets\n", worker=True),
        _keep("nets-again.txt", b"Nine nets\n", READ, worker=True, meanwhile=(
            Edit(f"Evidence/{_SCOPE}/{_CATEGORY}/nets.txt", "ingested_into: []", "ingested_into: []\nsource_type: other"),)),
        _keep("nets.txt", b"Ten nets\n", READ, worker=True), _keep("nets-more.csv", b"nets\n11\n"),
    )),
)
