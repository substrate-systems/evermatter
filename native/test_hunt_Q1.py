"""A hunt for calls of `browse_memory` that the read engine answers in another way than Python does.

Each of the first tests holds one difference that the engine once had, on the smallest vault that shows it, and its
docstring says what the engine answered. The engine now gives Python's reply there or refuses. The generator makes vaults and
calls from a fixed seed and compares both sides. It leaves out the folders with two spellings, which have their own tests.

Run it as ``native/test_read_page_parity.py`` says. ``EVERMATTER_HUNT_SECONDS`` and ``EVERMATTER_HUNT_SEED`` make a
longer hunt or another one.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import json
import os
import random
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import pytest
from test_browse_parity import (  # noqa: F401
    Shelf,
    built_engine,
    coordinator_url,
    engine,
    release,
    runtime_dir,
    shelf,
)
from test_query_records_parity import HARBOR, VESSELS, published

from evermatter import commands, overview, reserved_paths, vault
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability
from evermatter.governance.principal import library_scope
from evermatter.vault_store import media as store_media
from evermatter.vault_store import mode

pytestmark = pytest.mark.timeout(400)

SECONDS = float(os.environ.get("EVERMATTER_HUNT_SECONDS", "10"))
SEED = int(os.environ.get("EVERMATTER_HUNT_SEED", "20261224"))


def settle(root: Path) -> None:
    """Give the store a moment to write its pages out. It never writes one whose name another file has in part."""
    until = time.monotonic() + 1.5
    while mode.projections_queued(root) and time.monotonic() < until:
        time.sleep(0.02)


def answers(shelf: Shelf, args: dict) -> tuple[str, str]:  # noqa: F811
    """Python's reply and the engine's as text. An error of Python's, and a refusal of the engine's, start with `!`."""
    try:
        oracle = json.dumps(shelf.python(args))
    except (ValueError, overview.OverviewError, RuntimeError, OSError) as error:
        oracle = f"!{type(error).__name__}: {error}"
    served = shelf.engine(args)
    return oracle, json.dumps(served.reply) if served.status == "served" else f"!{served.status}: {served.reason}"


def agree(shelf: Shelf, args: dict) -> str:  # noqa: F811
    """Fail when the engine answers and Python does not answer the same. Return the engine's side."""
    for attempt in range(20):
        oracle, served = answers(shelf, args)
        # A vault that is still opening refuses each call, which says nothing about this one.
        opening = served == "!not_served: store_closed" and attempt < 19
        if not opening and (served.startswith("!not_served") or served == oracle):
            return served
        # The service may have written a file between the two answers.
        settle(shelf.root)
        time.sleep(0.05)
    raise AssertionError(f"{args}\nPython: {oracle[:3000]}\nengine: {served[:3000]}")


# Each repaired difference on its smallest vault.


def test_a_container_folder_in_wide_letters_keeps_its_files_private(shelf):  # noqa: F811
    """A person who lists the folder of a signed container sees nothing, however its name is spelled.

    Python reads `scan.ａsice.documents`, with one full-width letter, as the folder that holds the unpacked files of
    `scan.asice`, and gives an empty list. The engine took it for an ordinary folder and showed the name, the size and
    the day of each file in it.
    """
    folder = f"{shelf.loose}/scan.ａsice.documents"
    shelf.file(f"{folder}/garden plan.txt", "x")
    shelf.served += 1
    assert not shelf.python({"path": folder, "mode": "list"})["entries"]
    agree(shelf, {"path": folder, "mode": "list"})


def mounted(request: pytest.FixtureRequest) -> bool:
    """Whether this process may mount a folder. When not, run the test that asks in a process that may."""
    if os.environ.get("EVERMATTER_HUNT_MOUNTS"):
        return True
    if subprocess.run(["unshare", "-Urm", "true"], capture_output=True).returncode:
        pytest.skip("this machine gives a user no mounts of their own")
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST")}
    ran = subprocess.run(
        ["unshare", "-Urm", sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider",
         f"{request.node.path}::{request.node.name}"],
        cwd=Path(__file__).parents[1], env={**env, "EVERMATTER_HUNT_MOUNTS": "1"}, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stdout[-6000:]
    return False


def test_a_private_folder_mounted_elsewhere_stays_private(shelf, request):  # noqa: F811
    """A private folder that is mounted at a second place in the vault lists none of its files there.

    Python opens no folder across a mount, and answers that the path does not exist. The engine compared only the
    device, which a bind mount of the same file system shares, and so it showed the names of the private files.
    """
    shelf.served += 1
    if not mounted(request):
        return
    shelf.file(f"{shelf.base}_Approvals/garden plan.txt", "x")
    second = shelf.folder(f"{shelf.loose}/Tools copy")
    subprocess.run(["mount", "--bind", shelf.root / f"{shelf.base}_Approvals", shelf.root / second], check=True)
    try:
        # A warm inventory of the vault would not know the mount yet.
        reserved_paths.invalidate_identity_catalogue(shelf.root)
        agree(shelf, {"path": second, "mode": "list"})
    finally:
        subprocess.run(["umount", "-l", shelf.root / second], check=True)


@pytest.mark.parametrize("name", ["garden plan.pdf", "garden plan.md"])
def test_a_companion_beside_the_composed_spelling_of_a_folder_decides(shelf, name):  # noqa: F811
    """Of two folders whose names differ in composed and decomposed letters alone, the composed one decides for a file.

    Python looks for the companion of a file under the composed (NFKC) spelling of its whole path. The companion there
    says that the file belongs to a container, and Python leaves the file out without a word. The engine looked only
    beside the file, found no companion, and listed it. A Markdown file is judged by the page of its own name there.
    """
    folder = f"{shelf.loose}/A\u030aland map"
    shelf.file(f"{folder}/{name}", "x")
    shelf.file(f"{shelf.loose}/\u00c5land map/{name.removesuffix('.md')}.md", "---\ncontainer_member: 1\n---\n")
    shelf.served += 1
    if not name.endswith(".md"):
        assert not shelf.python({"path": folder, "mode": "list"})["entries"]
    agree(shelf, {"path": folder, "mode": "list"})


def test_a_file_in_the_place_of_the_composed_spelling_of_a_folder_makes_the_listing_partial(shelf):  # noqa: F811
    """A listing says that some files could not be opened when a file stands where the companions would be looked for.

    The folder's name is in decomposed letters, and a file beside it has the same name in composed letters. Python
    looks for each companion through the composed name, meets the file there, and cannot decide. The engine listed the
    files and gave no warning. The cause is that of the test above.
    """
    folder = f"{shelf.loose}/A\u030aland map"
    shelf.file(f"{folder}/garden plan.pdf", "x")
    shelf.file(f"{shelf.loose}/\u00c5land map", "x")
    shelf.served += 1
    assert "partial" in shelf.python({"path": folder, "mode": "list"})["outcome"]
    agree(shelf, {"path": folder, "mode": "list"})


# The generator.

WORDS = ["Copper kettle", "river atlas", "Moss garden", "Tin whistle", "õun", "Žanr", "ΟΔΟΣ Αθήνα", "straße", "ışık", "Iğdır", "книга",
         "地図 帳", "كتاب قديم", "नदी", "🪴 fern", "ﬁeld guide", "№ 5 map", "½ inch", "a%20b", "x~1", "Kelvin K", "ſpade", "Ǆ ǆ", "‏rtl mark",
         "zero​width", "ＡＢ tool", "①②", "٣ day", "１ day", "n" * 120, "Å ring", "ộ mark", "'quoted' \"name\"", "tab-less", "[brackets] (round)", "-dash", "#hash"]
LEAVES = [".md", ".MD", ".Md", ".bin", ".pdf", ".yaml", ".YAML", ".txt", "", ".tar.gz", ".md.txt", ".html", ".bin.md", ".sync-conflict-1.md", " (conflicted copy).bin", ".ｍｄ", ".md~"]
MARKED = [".hidden", "_attachments", "_trash", "_archive", "node_modules", ".git", "_Schema", "_Sources", ".trash", "_Governance", "_governance", "_Approvals",
          "_approvals", "_Collections", "collections.sqlite", ".exomem-batch-" + "0" * 32, "b: colon", "end dot.", "end blank ", "c℀ account", "full：colon", "x／y",
          "_Approvals.", "_Approvals:x", "_ＡＰＰＲＯＶＡＬＳ", "_Originals", "_UploadStage", "x.md.evermatter-relations.jsonl", "folder.md", "Knowledge Base", "knowledge base", "faces",
          "Records", "Planning", "~$lock", "CON", "_Compiled", "back\\slash", "new\nline", "scan.asice.documents"]
VALUES = ["note", "5", "0", "-0", "+7", "1.50", "1e3", "1.5e+3", ".5", "3.", "-0.0", "0.0", ".inf", ".nan", "true", "True", "TRUE", "yes", "no", "on", "off", "y", "~", "null", "", "''", '""', "'5'",
          "0x1F", "0x0", "0o17", "017", "08", "0b101", "1_000", "1:30", "1:30.5", "190:20:30", "2026-01-02", "2026-1-2", "2026-02-30", "2026-01-02 10:00:00", "2026-01-02T03:04:05Z", "99999999999999999999", "-9223372036854775808", "9223372036854775808",
          "1e400", "1e16", "1e-5", "0.1", "123456789.123456789", "[a, b]", "[]", "{}", "{a: 1}", "!!str 5", "!!int '7'", "!!float 3", "!thing x", "&a note", "*a", "|\n  note\n  two", ">-\n  note\n  two", "'it''s'", '"tab\\tend"', '"\\u00e9"', "a # comment",
          "a: b", "a\n  wrapped", "- x", "'  spaced '", "Õhtu", "e\u0301", "地図", "#x", "=", "<<", "%x", "@x", "`x", "note\ntype: other", "'open", "x" * 3000, "None", "NaN", "0.30000000000000004", "1.0e+5", "+.5", "1__0", "0_0"]
KEYS = ["type", "type", "type", "type", "type", "'type'", '"type"', '"\\x74ype"', "Type", "? type\n", " type", "type ", "!!str type", "types", "1", "true"]
ENDS = ["\n", "\n", "\n", "\r\n", "\r\n", "\r"]


def header_page(rng: random.Random) -> bytes:
    lines = ["title: A thing"] if rng.random() < 0.5 else []
    if rng.random() < 0.85:
        lines.append(f"{rng.choice(KEYS)}: {rng.choice(VALUES)}")
    if rng.random() < 0.15:
        lines.append(rng.choice(["a: [", "a: 1\na: 2", "- x", "\tx: 1", "a: \"\\x41\"", "x: {type: inner}", "container_member: 1", "# type: c", "status: superseded", "base: &b {type: merged}\n<<: *b", "z: 'a\u2028b'", "z: \x07", "...", "--- "]))
        rng.shuffle(lines)
    text = rng.choice(["---\n"] * 12 + ["--- \n", "----\n", "\n---\n", "\ufeff---\n", "\ufeff\ufeff---\n", "-- -\n", ""]) + "".join(line + "\n" for line in lines)
    text += rng.choice(["---\n"] * 12 + ["---", "--- \n", "...\n", "----\n", "", " ---\n"])
    marks = ["[[a]]", "[[a", "]]", "[a](b)", "[a]()", "[[a](b)", "![x](y z)", "[", "]", "(", ")", "[[]]", "[[x|y]] ", "[b\nc](d\ne)", "[[p\nq]]", "\\[x](y)", "[é](ü)", "text ", "\x00", "```", "[[[z]]]"]
    text += "".join(rng.choice(marks) for _ in range(rng.choice([0, 0, 1, 5, 40])))
    data = text.replace("\n", rng.choice(ENDS)).encode()
    if rng.random() < 0.06:
        at = rng.randrange(len(data) + 1)
        data = data[:at] + rng.choice([b"\xff", b"\xc3", b"\xe2\x82", b"\xed\xa0\x80"]) + data[at:]
    return data


MOMENTS = [0, 1, 86_399, 86_399.9999999, 86_400, 951_782_400, 1_711_846_799.5, 1_711_846_800, 1_729_990_800, 1_720_569_599.9999996, 1_798_761_599.9999999, 4_102_444_800, 32_503_680_000, 1_600_000_000, 1_600_000_000]


class Hunt:
    """One generated vault after another, and the calls that both sides answer about it."""

    def __init__(self, shelf: Shelf, rng: random.Random) -> None:  # noqa: F811
        self.shelf, self.rng = shelf, rng
        self.tally: collections.Counter[str] = collections.Counter()
        self.at = 0
        self.spelled: dict[tuple[str, str], dict[str, bool]] = {}

    def twin(self, path: str, folder: bool = False) -> bool:
        """Whether the path brings a folder two spellings of one name, which is a known difference. If not, note it."""
        parts, found = path.split("/"), []
        for at, name in enumerate(parts):
            names = self.spelled.setdefault(("/".join(parts[:at]), reserved_paths.open_spelling(name)), {})
            is_folder = folder or at < len(parts) - 1
            if any(other != name and (is_folder or other_is_folder) for other, other_is_folder in names.items()):
                self.tally["known shapes left out"] += 1
                return True
            found.append((names, name, is_folder))
        for names, name, is_folder in found:
            names[name] = names.get(name, False) or is_folder
        return False

    def ask(self, args: dict) -> dict | None:
        served = agree(self.shelf, args)
        self.tally["compared"] += 1
        kind = args.get("mode") or "overview"
        self.tally[f"{kind} {served}" if served.startswith("!") else f"{kind} answered"] += 1
        return None if served.startswith("!") else json.loads(served)

    def name(self, odd: float) -> str:
        rng = self.rng
        name = rng.choice(MARKED) if rng.random() < odd else rng.choice(WORDS)
        if rng.random() < 0.2:
            name += f" {rng.randint(0, 11)}"
        if rng.random() < 0.15:
            name = unicodedata.normalize(rng.choice(["NFD", "NFC"]), name)
        if rng.random() < 0.1:
            name = rng.choice([str.upper, str.lower, str.title])(name)
        return name

    def grow(self, top: str, stored: bool) -> tuple[list[str], list[str]]:
        """Make a tree of files, and of stored pages when `stored`. Return its folders and its files."""
        rng, shelf = self.rng, self.shelf  # noqa: F811
        odd = rng.choice([0, 0, 0.03, 0.15])
        folders, files, writes = [top], [], {}
        for _ in range(rng.choice([0, 1, 4, 9, 20, 45])):
            within, name = rng.choice(folders), self.name(odd)
            if len((within + name).encode()) > 700:
                continue
            kind = rng.random()
            if kind < 0.25:
                path = f"{within}/{name}"
                if self.twin(path, folder=True):
                    continue
                try:
                    if rng.random() < 0.8:
                        (shelf.root / path).mkdir(parents=True, exist_ok=True)
                    folders.append(path)
                except OSError:
                    pass  # A file has the name of the folder, or of one above it.
                continue
            if rng.random() < 0.85:
                name += rng.choice(LEAVES[:5] if rng.random() < 0.6 else LEAVES)
            if len(name.encode()) > 240:
                continue
            path, data = f"{within}/{name}", header_page(rng)
            if self.twin(path):
                continue
            if stored and rng.random() < 0.5 and name.lower().endswith(".md"):
                try:
                    writes[path] = data.decode()
                    continue
                except UnicodeDecodeError:
                    pass
            if not name.lower().endswith(".md"):
                data = data[: rng.choice([0, 3, 100, 10_000])]
            if rng.random() < 0.02:
                data += b"[[a]]" * (overview.CONTENT_READ_CAP // 5 + rng.randint(-60, 60))
            try:
                shelf.file(path, data, at=rng.choice(MOMENTS) if rng.random() < 0.3 else None)
                files.append(path)
                if rng.random() < odd / 4:
                    self.oddity(path, within, files)
            except OSError:
                continue
        for path, text in writes.items():
            # The store refuses some names. Such a page is then no part of the vault.
            try:
                store_media.on_store_thread(shelf.root, lambda path=path, text=text: vault.batch_atomic_write(
                    [vault.PlannedWrite(path=shelf.root / path, content=text)], vault_root=shelf.root))
                files.append(path)
                self.tally["saved pages"] += 1
            except (ValueError, OSError, OpError):
                self.tally["pages that the store refused"] += 1
        if writes and rng.random() < 0.8:
            settle(shelf.root)
        return folders, files

    def oddity(self, path: str, within: str, files: list[str]) -> None:
        root, rng = self.shelf.root, self.rng
        link = root / within / f"link {rng.randint(0, 9)}{rng.choice(['.md', '.bin', ''])}"
        if link.exists() or link.is_symlink():
            return
        kind = rng.randrange(6)
        if kind == 0:
            link.symlink_to(root / path)
        elif kind == 1:
            link.symlink_to(root, target_is_directory=True)
        elif kind == 2:
            os.link(root / path, link)
        elif kind == 3:
            os.mkfifo(link)
        elif kind == 4:
            link.symlink_to("nowhere at all")
        else:
            (root / f"{path}.md").is_dir() or (root / f"{path}.md").write_bytes(header_page(rng))

    def change(self, files: list[str]) -> None:
        """Another writer between two calls."""
        rng, root = self.rng, self.shelf.root
        if not files:
            return
        path = rng.choice(files)
        file, kind = root / path, rng.randrange(5)
        try:
            if kind == 0:
                file.unlink()
            elif kind == 1:
                renamed = str(Path(path).with_name(self.name(0)))
                self.twin(renamed) or file.rename(root / renamed)
            elif kind == 2:
                file.write_bytes(header_page(rng))
            elif kind == 3:
                added = str(Path(path).with_name(self.name(0.05) + ".bin"))
                self.twin(added) or self.shelf.file(added, b"new")
            elif path.lower().endswith(".md") and rng.random() < 0.6:
                moved = str(Path(path).with_name(f"moved {rng.randint(0, 999)}.md")) if rng.random() < 0.5 else None

                def retire() -> None:
                    with library_scope():
                        if moved is None:
                            commands.op_delete(root, path, confirm=True, force_orphan=True)
                        else:
                            commands.op_move_file(root, path, moved)

                store_media.on_store_thread(root, retire)
                self.tally["deleted or moved pages"] += 1
        except (OSError, ValueError, OpError):
            self.tally["changes that the store refused"] += 1

    def calls(self, folders: list[str], files: list[str]) -> None:
        rng = self.rng
        for _ in range(rng.randint(4, 14)):
            path = rng.choice(folders)
            if rng.random() < 0.06:
                path = rng.choice([f" /{path}", path.replace("/", "\\"), path + "/", path.lower(), unicodedata.normalize("NFD", path),
                                   unicodedata.normalize("NFKC", path), f"{path}/nothing here", "", ".", *files[:3], path + " ", f"{path}//", f"./{path}"])
            if rng.random() < 0.45:
                args: dict = {"path": path}
                if rng.random() < 0.4:
                    args["max_depth"] = rng.choice([-1, 0, 1, 2, 50, 2**63 - 1, 2**64, True, 1.0])
                if rng.random() < 0.4:
                    args["samples"] = rng.choice([-1, 0, 1, 2, 50, 2**63 - 1, 2**64])
                if rng.random() < 0.3:
                    args["include_hidden"] = rng.random() < 0.8
                self.ask(args)
                continue
            args = {"path": path, "mode": "list", "recursive": rng.random() < 0.5, "include_hidden": rng.random() < 0.3}
            if rng.random() < 0.7:
                args["limit"] = rng.choice([1, 1, 2, 3, 7, 200, 1000, 5000, 0, -3])
            page = self.ask(args)
            for _page in range(12):
                if page is None or not page["next_cursor"]:
                    break
                cursor = page["next_cursor"]
                if rng.random() < 0.06:
                    at = rng.randrange(len(cursor))
                    self.ask({**args, "cursor": cursor[:at] + rng.choice("AZaz09-_=+/ ") + cursor[at + 1:]})
                if rng.random() < 0.05:
                    self.ask({**args, "recursive": not args["recursive"], "cursor": cursor})
                    self.ask({**args, "path": rng.choice(folders), "cursor": cursor})
                    self.ask({**args, "cursor": cursor + "=" * (-len(cursor) % 4)})
                    kind, lower, exact = json.loads(base64.urlsafe_b64decode(cursor + "=="))["after"]
                    forged = {"v": 1, "path": args["path"], "recursive": args["recursive"], "after": [1 - kind, lower, exact]}
                    self.ask({**args, "cursor": base64.urlsafe_b64encode(json.dumps(forged, separators=(",", ":")).encode()).decode().rstrip("=")})
                if rng.random() < 0.15:
                    self.change(files)
                page = self.ask({**args, "cursor": cursor})
            if rng.random() < 0.1:
                self.change(files)

    def run(self, seconds: float) -> None:
        until = time.monotonic() + seconds
        zones = ["UTC", "Europe/Tallinn", "America/St_Johns", "Asia/Kolkata", "Pacific/Kiritimati", "America/New_York"]
        while time.monotonic() < until:
            self.at += 1
            self.spelled.clear()
            stored = self.rng.random() < 0.6
            base = f"{self.shelf.base}Shapes" if stored else self.shelf.loose
            top = f"{base}/Plot {self.at}"
            os.environ["TZ"] = self.rng.choice(zones)
            time.tzset()
            try:
                (self.shelf.root / top).mkdir(parents=True)
                folders, files = self.grow(top, stored)
                self.calls(folders, files)
                if self.rng.random() < 0.05:
                    for path in ("", self.shelf.base.rstrip("/")):
                        self.ask({"path": path})
                        self.ask({"path": path, "mode": "list"})
            except AssertionError as error:
                raise AssertionError(f"plot {self.at}: {error}") from error
            shutil.rmtree(self.shelf.root / top, ignore_errors=True)


@pytest.mark.parametrize("beside", ["alone", "beside a collection"])
def test_generated_vaults_and_calls_agree(shelf, monkeypatch, beside):  # noqa: F811
    shelf.page("Shapes/near page.md")
    if beside != "alone":
        monkeypatch.setattr(
            capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
        shelf.collection(f"{shelf.base}Records/Works/_collection.md", HARBOR, VESSELS)
        asyncio.run(published(shelf.root))
    monkeypatch.setenv("TZ", "UTC")
    hunt = Hunt(shelf, random.Random(f"{SEED} {beside} {shelf.base}"))
    try:
        hunt.run(SECONDS)
    finally:
        os.environ["TZ"] = "UTC"
        time.tzset()
        print(json.dumps(dict(sorted(hunt.tally.items())), ensure_ascii=False))
    answered = hunt.tally["list answered"] + hunt.tally["overview answered"]
    shelf.served += answered
    assert hunt.tally["list answered"] > 5 and hunt.tally["overview answered"] > 5, hunt.tally
