"""Hunt for a wrong answer of the read engine to `inspect_source_url`: which Sources hold one web address or one file.

Python is the oracle. For the same store and the same call the engine gives Python's reply byte for byte, or it refuses
by a name and Python answers. Each other test here holds one difference that a hunt found and that is repaired. The last
one asks both sides about random stores. A longer hunt:

    EVERMATTER_HUNT_SEED=7 EVERMATTER_HUNT_ROUNDS=60 pytest -p conftest native/test_hunt_Q6.py -k random
"""

from __future__ import annotations

import collections
import json
import os
import random
import time
import unicodedata
import uuid
from types import SimpleNamespace

import pytest
from test_address_parity import PIER, TIDE, Shelf, page, sha, shelf  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401

from evermatter import duplicates, kbdir, vault
from evermatter.vault_store import derivation
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(400)

SLOW_MS = 1000
#: A time that no retry reaches.
FAR = "2100-01-01T00:00:00Z"


def told(reply: dict | None) -> str:
    return json.dumps(reply, ensure_ascii=False)


def receipt(shelf: Shelf, identity: str) -> None:  # noqa: F811
    """What a correction leaves behind for the Source that it replaced. Its file name alone silences that Source."""
    folder = shelf.root / kbdir.managed_join("_Sources/corrections")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{identity}.json").write_text("{}", encoding="utf-8")


def put_all(shelf: Shelf, pages: dict[str, str]) -> None:  # noqa: F811
    """Save many pages with one commit."""
    writes = [vault.PlannedWrite(path=shelf.root / path, content=text) for path, text in pages.items()]
    store_media.on_store_thread(shelf.root, lambda: vault.batch_atomic_write(writes, vault_root=shelf.root))


def agreed(shelf: Shelf, url: str, sha256: str | None = None) -> dict:  # noqa: F811
    """Python's reply, once the engine gave the same one or left the question to Python by a name."""
    oracle, served = shelf.ask(url, sha256)
    assert oracle is not None and served.status in ("served", "not_served"), (url, served.reason)
    assert not served.served or told(served.reply) == told(oracle), url
    return oracle


# --- the differences ---------------------------------------------------------------------------------------------------


def test_an_address_with_a_space_before_its_fragment_finds_the_saved_source(shelf):  # noqa: F811
    """A person pastes an address with a note after a space, as in `https://harbour.example/tide #low`. That page is saved.
    Python finds it. The engine says "Not saved", so the same page is fetched and saved again.

    `sources_by_url.lookup` takes the canonical form, and `duplicates.sources_by_url` takes it again. The second time
    drops the space that stood before the fragment or an empty query. `address::arguments` takes it once.
    """
    saved = shelf.put("harbour tide", page(PIER))
    shelf.settle()
    asked = [shelf.ask(f"{PIER}{tail}") for tail in (" #low", " ?", "? #low")]
    assert [oracle["sources"][0]["path"] for oracle, _ in asked] == [saved] * 3
    assert [told(served.reply) for oracle, served in asked if served.served and told(served.reply) != told(oracle)] == []


def test_a_source_that_states_a_space_before_its_fragment_is_told_as_python_tells_it(shelf):  # noqa: F811
    """The page itself states `https://harbour.example/tide #low`. Its row keeps the space, and no call of Python can ask
    for an address that ends with one: it says "Not saved". The engine says "Already saved". The cause is the same."""
    address = f"{PIER} #low"
    shelf.put("harbour tide", page(json.dumps(address)))
    shelf.settle()
    assert agreed(shelf, address)["state"] == "none"


def test_a_source_in_a_folder_named_like_a_corrected_one_is_still_saved(shelf):  # noqa: F811
    """A person corrects the Source `harbour plan`. Beside it lies their own folder `harbour plan.parts` with another
    Source. Asked for that one's address, the engine says "Not saved", and the same page is fetched and saved again.

    `Silence::of` silences `<page>.parts` with and without a dot before it. Python names the folder without the dot only
    for a page that raw protection marks (`extraction_parts.folder_for`).
    """
    old = shelf.written(title="Harbour notes, first", content="The tide is low.", url=TIDE)
    beside = shelf.put("sheet one", page(PIER), folder=f"{old.removesuffix('.md')}.parts")
    shelf.settle()
    assert agreed(shelf, PIER)["sources"][0]["path"] == beside
    shelf.corrected(old, TIDE)
    shelf.settle()
    assert agreed(shelf, PIER)["state"] == "found"


def test_the_frames_of_a_replaced_page_with_a_capital_extension_stay_silent(shelf):  # noqa: F811
    """A person takes back the Source `scan day.MD`, which another tool named so. The engine still names a frame of it,
    `scan day.frames/shot one.md`, as "Already saved", and hides the Sources of a folder `scan day.MD.frames`.

    `Silence::of` drops only `.md` from the name. Python drops any extension (`source_corrections._folders_of`).
    """
    identity, other = str(uuid.uuid4()), "https://harbour.example/other"
    put_all(shelf, {
        f"{shelf.sources}/scan day.MD": page(TIDE, identity=identity),
        f"{shelf.sources}/scan day.frames/shot one.md": page(PIER),
        f"{shelf.sources}/scan day.MD.frames/shot two.md": page(other),
    })
    shelf.settle()
    assert [agreed(shelf, url)["state"] for url in (TIDE, PIER, other)] == ["found"] * 3
    receipt(shelf, identity)
    asked = {url: shelf.ask(url) for url in (TIDE, PIER, other)}
    assert [oracle["state"] for oracle, _ in asked.values()] == ["none", "none", "found"]
    wrong = {url: served.reply["state"] for url, (oracle, served) in asked.items()
             if served.served and told(served.reply) != told(oracle)}
    assert not wrong


def kept_as(shelf: Shelf, name: str) -> dict:  # noqa: F811
    """What Python says of the bytes of a Source whose original has this file name."""
    path, data = f"{shelf.sources}/{name}", b"harbour plan"
    (shelf.root / path).parent.mkdir(parents=True, exist_ok=True)
    (shelf.root / path).write_bytes(data)
    shelf.put("harbour plan", page(TIDE, evidence_file=json.dumps(path), binary_sha256=sha(data)))
    shelf.settle()
    return agreed(shelf, TIDE, sha(data))["same_bytes"]


def test_a_file_with_a_reserved_name_is_not_offered_as_the_saved_one(shelf):  # noqa: F811
    """A Source names an original with the name of the store's own relations files. Python opens no such file for a
    person and says that no Source keeps these bytes. The engine says "found" and names the Source.

    `Lookup::recorded` asks `plain_path`, which knows none of the reserved names (`reserved_paths.classify_logical`).
    """
    assert kept_as(shelf, "tide table.md.evermatter-relations.jsonl") == {"state": "none"}


@pytest.mark.parametrize("space", ["\u1680", "\u2028"], ids=["ogham", "line-separator"])
def test_a_file_whose_name_ends_with_an_odd_space_is_not_offered_as_the_saved_one(shelf, space):  # noqa: F811
    """The name of an original ends with a space character of another script, which cannot be seen. Python refuses that
    spelling and says that no Source keeps these bytes. The engine says "found" and names the Source.

    `plain_path` looks for the ASCII space alone at the end of a name. Python strips each kind (`_classify_spelling`).
    """
    assert kept_as(shelf, f"tide table.bin{space}") == {"state": "none"}


# --- the generator -----------------------------------------------------------------------------------------------------

#: Addresses in several spellings each. The first one is what a page of it states most often.
ADDRESSES = [
    ("https://harbour.example/tide?b=2&a=1", "HTTPS://Harbour.Example:443/tide?b=2&a=1#low", " https://harbour.example/tide?b=2&a=1 "),
    ("http://harbour.example/", "http://harbour.example:80/", "http://harbour.example/#"),
    ("https://harbour.example", "https://harbour.example?", "https://harbour.example:0443#a?b"),
    ("https://Reader:Key@harbour.example:8443/a;b=1//c", "https://Reader:Key@HARBOUR.example:08443/a;b=1//c"),
    ("https://harbour.example/jõgi/ä õ", "https://harbour.example/jõgi/ä õ#潮汐"),
    ("https://harbour.example/jo\u0303gi", "https://harbour.example:/jo\u0303gi"),
    ("ftp://harbour.example/%C3%A4%2f", "FTP://harbour.example/%C3%A4%2f?"),
    ("https://harbour%5B.example/A??", "https://HARBOUR%5B.example/A??"),
]
#: The parts of a random address, one list for each place in it.
PARTS = [
    ["https://"] * 6 + ["http://", "HTTPS://", "ftp://", "x-y+1.a://", "https:/", "//", "1a://", " https://", "\u3000https://"],
    [""] * 6 + ["reader@", "R:k@", "@", "a@b@", "[", "ä@"],
    ["harbour.example"] * 5 + ["Harbour.EXAMPLE", "h", "h.", "h%41Z", "10.0.0.1", "h_a b", "", "sadam.näide", "[::1]", "h\uff0fa", "h\\a"],
    [""] * 6 + [":", ":80", ":443", ":0443", ":0", ":65535", ":65536", ":99999999999", ":" + "0" * 12 + "80", ":x", ":-1", ":+80", ":8_0", ":٨"],
    ["", "/", "/tide", "/A//b", "/%c3%a4;p=1", "/ä \u00f5", "/a\u0303", "/潮", "/a\\b", "/a:b@c", "/\u200b", "/[a]", "/a\tb", "/a\nb", "/a\x7f", "/a\x1fb", "//"],
    [""] * 4 + ["?", "??", "?b=1&a=2", "?a?b", "?ä", "?a b", "?/"],
    [""] * 4 + ["#", "#low", "#a?b", "##", "#ä ", "\u2003", " ", " #low", "? #low", " ?"],
]
#: Values of a header line as YAML text: each type of YAML 1.1, the edges of days, years and numbers, other scripts.
VALUES = [
    "Harbour notes", "'Tide: table'", '"Tide \\u00e4"',
    '"low\\ttide"', '"a\\"b"', '"\\x41b"', "'it''s low'", "yes", "No", "on", "OFF", "true", "True", "y", "n",
    "~", "", "null", "Null", "nULL", "0", "-0", "+0", "00", "0_", "1", "007", "08", "0o17", "0x1F", "-0x1f", "0b101", "1_000", "1:30", "-1:30:00",
    "1:60", "190:20:30", "9223372036854775807", "-9223372036854775808", "9223372036854775808", "12345678901234567890123", "1.5", "0.0", "1e3",
    "1.5e+3", ".inf", "-.INF", ".nan", "1.", ".5", "1:30.5", "'1984'", '"0"', "''", '""', "' '", "[]", "{}", "[ ]", "[low, high]", "{a: 1}",
    "2026-01-02", "0001-01-01", "9999-12-31", "2024-02-29", "2025-02-29", "0000-01-01", "2026-1-2", "2026-12-31T23:59:59Z", "2026-12-31 23:59:59.999999",
    "2026-12-31t23:59:59.9999999 +05:30", "2026-01-01 00:00:00 -00:00", "2026-01-01 0:00:00", "2026-1-1 1:00:00", "2026-01-01T00:00:00+14",
    "2026-01-01T00:00:00-23:59", "2026-01-01T00:00:00+24:00", "2026-01-01T00:00:00+05:75", "2026-01-01T00:00:00.", "2026-01-01T00:00:00.5",
    "2026-01-01T00:00:00.000Z", "2026-01-01T24:00:00", "2026-01-01T23:59:60", "2026-01-01T00:00:00 Z", "2026-01-01T00:00:00z", "2026-01-01T00:00",
    "Τα νερά της ΟΔΟΣ", "潮汐表", "нотатки", "מפת הנמל", "e\u0301cluse", "\u00e9cluse", "\U0001f30a wave", "a\u00a0b\u00a0", "\u3000wide\u3000", "a\u200bb",
    "tide # low", "tide#low", "- low", "-low", "?low", ":low", "a:b", "a: b", "a:", "@low", "%low", "`low`", "&low", "*low", "!low", "!!str 5", "<<", "=",
    "|\n  first\n  second", ">-\n  first\n  second", "|-\n  first\n\n  second", ">\n  one", "low\n  tide\n\n  high", "'low\n  tide'", '"low\\\n  tide"',
    "\n  low tide", "\n  - low\n  - high", "\n- low", "\n  a: 1", "# nothing", "long " * 900, "x" * 1100, "low   ", "low\ttide", "{a: [1, {b: 2}]}", "[a: 1]",
    "[low, high,]", "[a\n  , b]", '"\\0"', '"\\L"', '"a\\/b"', '"\\ud83c"', "/low/", "\\low", "\"low\" # tide", "'low' tide", "NaN", "Infinity", "١٩٨٤",
]
#: What a random scalar is made of: each mark that YAML reads, the characters of its numbers and times, and odd spaces.
PIECES = [*" -:#'\"[]{},&*!|>%@`\\?=~<.+_/", ": ", " #", "- ", "''", "\\n", "\\x41", "\\u00e4", "\n  ", "\n\n  ", "\n", "\n    ", "\t", "\r", "\u2028", "\ufeff",
          "\x7f", "\u0085", "\u00a0", "\u0301", "ä", "潮", "\U0001f30a", *"0123456789", "10", "2026-01-02", "T", "t", "Z", "12:30:05", "+05:30", "0x", "0b", "0o",
          "e+3", ".inf", "low", "tide", "yes", "null"]
STATUSES = ["active", "superseded", "Superseded", "' superseded'", "SUPERSEDED", "archived", "[superseded]", "draft", "~", "1", "ſuperseded"]
FORMS = ["full-text", "' Full-Text '", "FULL-TEXT", "citation-record", "abstract", "1", "[full-text]", "ﬀ", "~", "'\u00a0full-text\u2003'", "Ꭰ"]
BODIES = [
    "## Capture\n\nThe tide is low.", "## Capture\n\nThe tide is low.\n\n## Capture\n\nIt is high.", "The tide is low.", "## Capture ", "## Capture",
    "### Capture\n\nlow", "text\n## Capture\ntext", "## Capture\n\n```\nlow\r\ntide\n```", "## Capture\n\n````\na ``` b\n````", "## Capture\n\n````\na b\n````",
    "## Capture\n\n```\n\n```", "## Capture\n\n```\nlow\n```\n\nmore", "## Capture\n\n```\n## Capture\n\n````\nx\n````", "---\n\n## Capture\n\nlow\n\n---\n\nhigh",
    "## Capture\r\n\r\nlow", "## capture\n\nlow", "## Capture\n\n" + "tide " * 3000,
]
NAMES = [
    "willow tide", "Pier Notes", "jõgi sadam", "jo\u0303gi kai", "潮汐 表", "ﬁne pier", "Harbour (old) [low]", "a & b", "tide 50% off", "tide %41 mark",
    "tide..low", "v1.2 plan", "tide'low", "ΟΔΟΣ harbour", "Straße plan", "tide #1", "tide\u00a0plan", "tide – plan", "x" * 100, "wave \U0001f30a day",
]


class Store:
    """Random pages in one vault, kept from round to round, and what a call can ask about them."""

    def __init__(self, shelf: Shelf, seed: int) -> None:  # noqa: F811
        self.shelf, self.random = shelf, random.Random(seed)
        self.number, self.paths, self.identities, self.fresh = 0, [], [], {}
        self.new_harbour()
        self.counts: collections.Counter = collections.Counter()
        self.differences: list[str] = []
        self.slowest = 0.0

    def new_harbour(self) -> None:
        """Other shared addresses and files, because one page that the engine cannot read refuses its address for good."""
        name = f"bay{self.number}"
        self.shared = [
            tuple(url.replace("harbour", name).replace("Harbour", name.title()).replace("HARBOUR", name.upper()) for url in urls)
            for urls in ADDRESSES
        ]
        self.addresses, self.plans, self.digests = list(self.shared), name, [sha(b"no page")]

    def one(self, *options):
        return self.random.choice(options)

    def rare(self, share: float) -> bool:
        return self.random.random() < share

    def value(self) -> str:
        """The YAML text of a value, from the list or put together at random."""
        if self.rare(0.6):
            return self.random.choice(VALUES)
        text = "".join(self.random.choices(PIECES, k=self.random.randint(1, 7)))
        return self.one("{}", "{}", "{}", "'{}'", '"{}"', "[{}]", "{{a: {}}}", "|\n  {}", ">-\n  {}").format(text)

    def address(self) -> str:
        """A random address, one in some whose canonical form has another canonical form too."""
        return "".join(map(self.random.choice, PARTS))

    def folder(self) -> str:
        if self.paths and self.rare(0.04):
            above, _, name = self.random.choice(self.paths).removesuffix(".md").rpartition("/")
            return f"{above}/{self.one('', '', '.')}{name}{self.one('.frames', '.parts')}"
        below = self.random.choices(
            ["Sources/Harbour Session", "Sources", "Sources/Harbour Session/Old Works", "Evidence/harbour/works", "Notes/Insights",
             "Sources/_archive", "Sources/plans.asice.documents"], [60, 8, 12, 6, 6, 4, 1])[0]
        return kbdir.managed_join(below)

    def page(self) -> tuple[str, str]:
        """One page. Most are plain in most ways, so that both sides mostly answer and differ in one odd thing."""
        self.number += 1
        folder, own = self.folder(), self.rare(0.4)
        odd = self.rare(0.9 if own else 0.3)
        name = f"{self.random.choice(NAMES)} {self.number}"
        if self.rare(0.06):
            name = f"{self.one('__exomem_raw_v1__', '__EXOMEM_RAW_V1__', '__exomem_raw_v1')}{name}"
        if own:
            self.addresses.append((f"https://harbour.example/own/{uuid.UUID(int=self.random.getrandbits(128))}",))
            if self.rare(0.2):
                self.addresses[-1] = (self.address(),)
            address = self.addresses[-1][0]
        else:
            address = self.random.choice(self.random.choice(self.shared))
        identity = str(uuid.UUID(int=self.random.getrandbits(128), version=4))
        if self.identities and self.rare(0.03):
            identity = self.random.choice(self.identities)
        self.identities.append(identity)
        quoted = json.dumps(address, ensure_ascii=False)
        header = [("type", "source"), (self.one("evermatter_id", "evermatter_id", "exomem_id"), identity),
                  ("title", self.value() if odd else f"Harbour notes {self.number}"),
                  ("captured", self.value() if odd and self.rare(0.4) else "2026-01-02"), ("url", quoted)]
        body = "## Capture\n\nThe tide is low."
        if odd:
            body = self.random.choice(BODIES) if self.rare(0.3) else body
            for key, share, values in (
                ("document_form", 0.3, FORMS), ("status", 0.2, STATUSES), ("episode", 0.03, VALUES), ("tags", 0.1, VALUES),
                ("original_sha256", 0.12, ["0" * 64, "~"]), ("container_member", 0.01, VALUES), ("part_of", 0.03, VALUES), ("sensitivity", 0.05, VALUES),
                ("exomem_id", 0.03, [identity, identity.upper(), "~", "not an id", str(uuid.uuid4())]),
                ("evidence_file", 0.02, VALUES), ("binary_sha256", 0.02, VALUES), ("raw_protection", 0.02, VALUES), ("url", 0.02, [quoted, "harbour"]),
            ):
                if self.rare(share):
                    header.append((key, self.random.choice(values)))
        if self.rare(0.3):
            header += self.original(folder, name)
            name = f"{name}{self.one('.bin', '.bin', '.bin', '')}"
        if self.rare(0.2):
            self.random.shuffle(header)
        lines = "".join(f"{key}: {value}\n" if not value.startswith("\n") else f"{key}:{value}\n" for key, value in header)
        text = f"---\n{lines}{'# a comment' + chr(10) if self.rare(0.05) else ''}---\n{self.one(chr(10), chr(10), '', chr(10) * 2)}# Harbour notes\n\n{body}\n"
        if self.rare(0.02):
            text = self.one(text.replace("\r\n", "\n").replace("\n", "\r\n"), "\ufeff" + text, text.rstrip("\n"), text.replace("---\n", "--- \n"))
        if self.rare(0.1):
            name = unicodedata.normalize(self.one("NFC", "NFD"), name)
        path = f"{folder}/{name}.md"
        if address == self.addresses[-1][0]:
            self.fresh[path] = address
        return path, text

    def original(self, folder: str, name: str) -> list[tuple[str, str]]:
        """The header lines of a page that keeps a file, and that file or what became of it."""
        data = f"{self.plans} plan {self.random.randrange(12)}".encode()
        digest = sha(data)
        self.digests.append(digest)
        # Three in a hundred have a name that Python opens for nobody.
        ending = self.one(".md.evermatter-relations.jsonl", ".bin\u1680", ".bin\u2028") if self.rare(0.03) else ".bin"
        path = f"{folder}/{name}{ending}"
        stated = path
        place = self.shelf.root / path
        place.parent.mkdir(parents=True, exist_ok=True)
        fate = self.random.choices(["there", "lost", "linked", "twin", "elsewhere", "folder", "other text", "odd"], [60, 6, 4, 4, 6, 3, 4, 6])[0]
        if fate == "linked":
            place.with_name(f"target {self.number}").write_bytes(data)
            place.symlink_to(f"target {self.number}")
        elif fate == "folder":
            place.mkdir()
        elif fate != "lost":
            place.write_bytes(data)
        if fate == "twin":
            place.with_name(f"twin {self.number}").hardlink_to(place)
        elif fate == "elsewhere":
            stated = f"{kbdir.managed_join('Sources')}/{name}.bin"
        elif fate == "odd":
            stated = self.one(path.upper(), f"./{path}", path.replace("/", "//", 1), "", f"/{path}", path + " ", path.replace(".bin", ".md"))
        header = [("evidence_file", json.dumps(stated, ensure_ascii=False)), ("binary_sha256", digest if fate != "other text" else digest.upper())]
        if self.rare(0.7):
            header.append(("binary_size", self.one(str(len(data)), str(len(data)), "1", "-1", "true")))
        return header

    def settle(self) -> None:
        """`Shelf.settle`, but for the derivations that failed: they wait for good."""
        waiting = ("SELECT (SELECT count(*) FROM store_derivation_queue WHERE failed_code IS NULL), "
                   "(SELECT count(*) FROM store_projection_queue)")
        until = time.monotonic() + 120
        while (left := self.shelf.sql(waiting)[0]) != (0, 0):
            assert time.monotonic() < until, left
            time.sleep(0.02)

    def delete(self) -> None:
        path = self.random.choice(self.paths)
        clean = not self.shelf.sql("SELECT 1 FROM store_derivation_queue WHERE path = ?", path)
        if clean and path.startswith(f"{self.shelf.sources}/"):
            self.shelf.removed(path)
            self.paths.remove(path)
            self.settle()

    def grow(self, count: int) -> None:
        pages = dict(self.page() for _ in range(count))
        put_all(self.shelf, pages)
        self.paths += pages
        self.settle()
        self.disturb()

    def disturb(self) -> None:
        """What later saves, corrections and failures leave: receipts, rows of another text, equal times, failed rows."""
        for _ in range(3):
            if self.rare(0.6):
                receipt(self.shelf, self.random.choice(self.identities))
        for _ in range(4):
            path, address = self.random.choice(self.paths), duplicates.canonical_url(self.random.choice(self.shared)[0])
            change, value = self.one(("source_url", address), ("payload_hash", self.random.choice(self.digests)), ("mtime_ns", 1_700_000_000_000_000_000))
            self.shelf.sql(f"UPDATE pages SET {change} = ? WHERE path = ?", value, path)
        for path, address in self.fresh.items():
            # A page that Python cannot read has no address in its row. With one, both sides must read it again.
            if self.rare(0.7):
                self.shelf.sql("UPDATE pages SET source_url = ? WHERE path = ?", duplicates.canonical_url(address), path)
        self.fresh.clear()
        if self.rare(0.3):
            self.failed()
        if self.rare(0.2):
            self.delete()
        if self.rare(0.3):
            self.shelf.sql("UPDATE pages SET mtime_ns = 1700000000000000000 WHERE source_url = ?", duplicates.canonical_url(self.random.choice(self.shared)[0]))

    def failed(self) -> None:
        """Pages get another text, and their derivation fails: the rows still speak of the text before."""
        with self.shelf.monkeypatch.context() as parked:
            parked.setattr(derivation, "drain", lambda *_a, **_k: SimpleNamespace(left=0))
            fresh = [self.page()[1] for _ in range(3)]
            put_all(self.shelf, dict(zip(self.random.sample(self.paths, 3), fresh, strict=True)))
            self.shelf.sql("UPDATE store_derivation_queue SET failed_code = 'derivation_failed', attempts = 9, retry_at = ?", FAR)
            self.settle()

    def compare(self, url: str, sha256: str | None) -> None:
        oracle, served = self.shelf.ask(url, sha256)
        self.counts["compared"] += 1
        self.counts[f"{served.status} {served.reason or (oracle or {}).get('state')}"] += 1
        self.slowest = max(self.slowest, served.timings.get("wall_ms", 0) if served.timings else 0)
        if served.status not in ("served", "not_served") or (served.served and told(served.reply) != told(oracle)):
            self.differences.append(f"{url!r} {sha256}\n  Python {told(oracle)}\n  engine {served.status} {served.reason} {told(served.reply)}")
        elif served.served:
            shown = {source["path"] for source in oracle["sources"]}
            if not shown <= {record["path"] for record in served.records}:
                self.differences.append(f"{url!r}: the door does not learn of each page of the reply")

    def ask(self, count: int) -> None:
        for _ in range(count):
            spelled = self.random.choice(self.random.choice(self.addresses[-30:] if self.rare(0.6) else self.shared))
            if self.rare(0.1):
                spelled = self.address()
            self.compare(spelled, self.random.choice(self.digests) if self.rare(0.4) else None)


def hunt(shelf: Shelf, seed: int, rounds: int, seconds: float = 1e9) -> Store:  # noqa: F811
    store, until = Store(shelf, seed), time.monotonic() + seconds
    for at in range(rounds):
        if at and at % 3 == 0:
            store.new_harbour()
            # The next save derives the failed pages too. A replaced one that the engine cannot read stops each call.
            shelf.sql("UPDATE store_derivation_queue SET failed_code = NULL, retry_at = NULL, attempts = 0")
        store.grow(20)
        store.ask(60)
        if store.differences or time.monotonic() > until:
            break
    return store


def test_random_stores_get_the_same_answer_from_both(shelf, request):  # noqa: F811
    """Whatever the vault holds, a person gets the answer that Python gives, and in less than a second."""
    seed = int(os.environ.get("EVERMATTER_HUNT_SEED", "5")) + len(request.node.callspec.id)
    store = hunt(shelf, seed, rounds=int(os.environ.get("EVERMATTER_HUNT_ROUNDS", "8")))
    print(dict(store.counts), f"slowest {store.slowest} ms")
    assert not store.differences, "\n".join(store.differences[:3])
    served = sum(count for name, count in store.counts.items() if name.startswith("served"))
    assert served >= 60 and store.counts["served found"] >= 20, store.counts
    assert store.slowest < SLOW_MS
    assert store.counts["served none"] >= 20, store.counts
