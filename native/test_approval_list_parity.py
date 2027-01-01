"""List the procedures with approval entries through Python and through the built read engine, and compare the replies.

Python is the oracle: whatever the engine answers must be byte for byte what ``review_memory`` answers on the same
store, and whatever it does not answer it must refuse by name. Every approval is written by Python's own approve and
revoke, or signed with Python's own MAC where a case needs an entry that Python would not write.

``PYTHONPATH=tests pytest -p conftest native/test_approval_list_parity.py``. It builds the engine with cargo, or uses
the binary that ``EVERMATTER_READ_ENGINE_BINARY`` names. ``-rP`` shows how many calls each side answered.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import os
import random
import shutil
import statistics
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    INSIGHTS,
    engine_read,
    queued,
    save,
    stored,
    underived,
    vault_root,
)

from evermatter import (
    access,
    approvals_frame,
    commands,
    context_roles,
    held_fs,
    kbdir,
    memory_refs,
    procedure_approval,
    read_engine_client,
    reserved_paths,
)
from evermatter import server as server_module
from evermatter.vault_store import derivation
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(400)

MODE = {"mode": "procedure_approvals"}
NOON = datetime(2026, 3, 4, 12, 0, 0, 250, tzinfo=UTC)
METHOD = "- [technique] Start from a clean checkout ^start\n"


@contextmanager
def serving():
    """The service that owns the store's writes, on a thread of its own for as long as the block runs."""
    ready, state = threading.Event(), {}

    async def run() -> None:
        state["loop"], state["over"] = asyncio.get_running_loop(), asyncio.Event()
        async with Client(server_module.build_server(require_auth=False)):
            ready.set()
            await state["over"].wait()

    def main() -> None:
        try:
            asyncio.run(run())
        finally:
            ready.set()

    thread = threading.Thread(target=contextvars.copy_context().run, args=(main,))
    thread.start()
    try:
        assert ready.wait(120) and "over" in state, "the service did not start"
        yield
    finally:
        if "over" in state:
            state["loop"].call_soon_threadsafe(state["over"].set)
        thread.join(120)


def uuid(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012x}"


def ref_of(number: int) -> str:
    return memory_refs.REF_PREFIX + uuid(number)


def page(number: int, name: str = "Release steps", *, body: str = METHOD, note_type: str = "insight", extra: str = "") -> str:
    return f"---\ntype: {note_type}\n{extra}exomem_id: {uuid(number)}\n---\n\n# {name}\n\n{body}"


class Bench:
    """One vault, asked through both sides, with a count of what the engine answered and what it refused."""

    def __init__(self, root: Path, socket_path: Path):
        self.root = root
        self.client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
        self.client.reopen_store(1)
        self.ledger = procedure_approval.ledger_root(root)
        self.answered, self.refused = 0, Counter()
        self.secrets: set[str] = set()

    # --- both sides

    def python(self, args: dict) -> dict:
        return commands.op_review_memory(self.root, **args)

    def frame(self) -> dict:
        return approvals_frame.approvals_frame_state(self.root)

    def engine(self, args: dict = MODE, *, approvals: dict | None = None, **frame) -> read_engine_client.EngineReply:
        part = self.frame() if approvals is None else approvals
        frame.setdefault("state", lambda state: {**state, "approvals": part})
        reply = engine_read(self.client, self.root, args, op="reviews", **frame)
        said = json.dumps([reply.status, reply.reason, reply.reply, reply.records, reply.intents, reply.timings])
        # Never `assert secret not in said`: its failure would print the secret.
        assert not any(secret in said for secret in self.secrets), "the reply holds the key or something made from it"
        return reply

    def same(self, shape: str, args: dict | None = None, *, reason: str | None = None) -> dict | None:
        """Both answer alike, or the engine refuses with exactly the reason that the case names."""
        args = {**MODE, **(args or {})}
        try:
            oracle = self.python(args)
        except Exception as error:  # noqa: BLE001 - whatever Python raises, the engine must not answer
            oracle = None
            assert reason is not None, (shape, type(error).__name__)
        reply = self.engine(args)
        assert reply.reason == reason, (shape, reply.reason, oracle and oracle["outcome"])
        self.count(reply)
        if reason is None:
            assert json.dumps(reply.reply) == json.dumps(oracle), shape
        return oracle

    def count(self, reply) -> None:
        if reply.served:
            self.answered += 1
        else:
            assert reply.reply is None
            self.refused[reply.reason] += 1

    def report(self, *, answered: int, refused: int = 0) -> None:
        print(f"answered {self.answered}, refused {sum(self.refused.values())}: {dict(sorted(self.refused.items()))}")
        assert self.answered >= answered and sum(self.refused.values()) >= refused, "the test compared too little"

    # --- pages

    def save(self, pages: dict[str, str]) -> None:
        for rel, text in pages.items():
            save(self.root, rel, text)
        self.settle(pages)

    def settle(self, paths) -> None:
        deadline = time.monotonic() + 120
        for rel in paths:
            while underived(self.root, rel) or queued(self.root, rel):
                assert time.monotonic() < deadline, rel
                time.sleep(0.01)

    def version(self, rel: str) -> str:
        return hashlib.sha256(stored(self.root, rel).encode()).hexdigest()

    # --- entries

    def approve(self, number: int, rel: str, *, now: datetime = NOON, client: str = "quiet harbour", **words) -> str:
        facts = procedure_approval.page_facts(self.root, rel, stored(self.root, rel).encode())
        with reserved_paths._owner_authority_scope("approve_procedure"):  # noqa: SLF001 - dispatcher scope
            procedure_approval.approve(self.root, ref_of(number), facts, expected_version=facts.version, now=now,
                                       client=client, **{"principal": "owner", **words})
        self.learn()
        return facts.version

    def revoke(self, number: int, *, now: datetime = NOON) -> None:
        with reserved_paths._owner_authority_scope("approve_procedure"):  # noqa: SLF001 - dispatcher scope
            procedure_approval.revoke(self.root, ref_of(number), current_version=None, expected_version=None, now=now,
                                      principal="owner", client="quiet harbour")
        self.learn()

    @property
    def key(self) -> Path:
        return procedure_approval.key_path(self.root)

    def learn(self) -> None:
        """Keep what no reply may hold: the key, and each MAC that it made."""
        raw = self.key.read_bytes()
        self.secrets |= {raw.hex(), json.dumps(raw.decode("latin-1"))[1:-1]}
        for path in self.ledger.glob("*/*"):
            if path.is_file() and not path.is_symlink():
                try:
                    self.secrets.add(json.loads(path.read_bytes())["mac"])
                except (ValueError, KeyError, TypeError):
                    continue

    def entry(self, number: int, version: str, *, serial: int = 1, action: str = "approve", at: str | None = None,
              key: bytes | None = None, **changes) -> dict:
        """An entry with a right MAC over whatever it says."""
        fields = {
            "schema_version": 1, "entry_id": f"{serial:032x}", "ref": ref_of(number), "version": version,
            "action": action, "principal": "owner", "client": "quiet harbour",
            "recorded_at": at or procedure_approval._timestamp(NOON),  # noqa: SLF001
            **changes,
        }
        mac = procedure_approval._mac(self.key.read_bytes() if key is None else key, fields)  # noqa: SLF001
        self.secrets.add(mac)
        return {**fields, "mac": mac}

    def put(self, number: int, entry: dict | bytes, *, name: str | None = None) -> Path:
        folder = self.ledger / uuid(number)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (entry["entry_id"] if name is None else name)
        path.write_bytes(entry if isinstance(entry, bytes) else json.dumps(entry).encode())
        return path

    def clear(self) -> None:
        """Take the whole ledger away. It lies in this test's own temporary vault."""
        shutil.rmtree(self.ledger, ignore_errors=True)


@pytest.fixture
def bench(capfd, vault_root, engine):  # noqa: F811
    """A vault with one approved procedure behind both sides. What the engine prints holds no secret either."""
    with serving():
        made = Bench(vault_root, engine[1])
        made.rel = f"{INSIGHTS}/Release steps.md"
        made.save({made.rel: page(1)})
        made.now = made.approve(1, made.rel)
        yield made
        out, err = capfd.readouterr()
        assert not any(secret in out + err for secret in made.secrets), "the engine printed the key or something from it"
        print(out, end="")


# --- the verdicts --------------------------------------------------------------------------------


def test_approve_revoke_and_approve_again_read_alike(bench):
    seen = [bench.same("approved")["approvals"][0]["verdict"]]
    bench.revoke(1, now=NOON + timedelta(minutes=1))
    seen.append(bench.same("revoked")["approvals"][0]["verdict"])
    bench.approve(1, bench.rel, now=NOON + timedelta(minutes=2))
    seen.append(bench.same("approved again")["approvals"][0]["verdict"])
    bench.save({bench.rel: page(1) + "\nA later line.\n"})
    seen.append(bench.same("changed after approval")["approvals"][0]["verdict"])
    assert seen == ["approved", "unapproved", "approved", "stale"]
    reply = bench.engine()
    [record] = reply.records
    assert (record["path"], record["unit"], record["fragment"]) == (bench.rel, ref_of(1), "")

    bench.clear()
    assert bench.same("no folder")["total"] == 0
    bench.ledger.mkdir()
    assert bench.same("an empty folder")["total"] == 0
    (bench.ledger / uuid(1)).mkdir()
    assert bench.same("a ref without entries")["approvals"][0]["verdict"] == "unapproved"
    for serial, action in ((1, "approve"), (2, "revoke")):
        bench.put(1, bench.entry(1, bench.now, serial=serial, action=action))
    assert bench.same("two at one time, the revoke last")["approvals"][0]["latest_entry"]["action"] == "revoke"
    bench.clear()
    for serial, action in ((2, "approve"), (1, "revoke")):
        bench.put(1, bench.entry(1, bench.version(bench.rel), serial=serial, action=action))
    assert bench.same("two at one time, the approve last")["approvals"][0]["verdict"] == "approved"
    bench.report(answered=9)


def test_a_page_in_every_place_and_state_reads_alike(bench):
    archive = f"{INSIGHTS}/_archive/Old steps.md"
    bench.save({f"{INSIGHTS}/{name}.md": page(number, name) for number, name in enumerate(
        ("Deleted steps", "Moved steps", "Replaced steps", "Doubled steps", "Trashed steps"), start=2)})
    bench.save({archive: page(7, "Old steps"), f"{INSIGHTS}/Second copy.md": page(5, "Second copy")})
    for number, rel in ((2, "Deleted steps"), (3, "Moved steps"), (4, "Replaced steps"), (6, "Trashed steps")):
        bench.approve(number, f"{INSIGHTS}/{rel}.md", now=NOON + timedelta(seconds=number), client="øvre verksted 工房 🌱")
    bench.put(5, bench.entry(5, bench.version(f"{INSIGHTS}/Doubled steps.md")))
    bench.put(7, bench.entry(7, bench.version(archive)))
    bench.put(8, bench.entry(8, bench.now))
    before = bench.same("before")
    assert before["total"] == 8
    store_media.on_store_thread(bench.root, lambda: (
        commands.op_delete(bench.root, path=f"{INSIGHTS}/Deleted steps.md", confirm=True),
        commands.op_move_file(bench.root, f"{INSIGHTS}/Moved steps.md", "Knowledge Base/Notes/Patterns/Moved steps.md")))
    bench.save({f"{INSIGHTS}/Replaced steps.md": page(4, "Replaced steps", extra="status: superseded\n")})
    bench.settle(["Knowledge Base/Notes/Patterns/Moved steps.md"])
    rows = {row["ref"]: row for row in bench.same("deleted, moved, replaced, doubled and archived")["approvals"]}
    assert rows[ref_of(2)]["path"] is None and rows[ref_of(8)]["path"] is None
    assert rows[ref_of(3)]["path"].endswith("Patterns/Moved steps.md")
    assert [rows[ref_of(number)]["verdict"] for number in (1, 4, 5)] == ["approved", "unapproved", "unapproved"]

    # A capital letter makes another name, and Python lists only the ref that is written as it writes them.
    capitals = "ABCDEF00-0000-4000-8000-00000000000A"
    (bench.ledger / capitals).mkdir()
    assert bench.same("a folder in capitals")["total"] == 8
    (bench.ledger / capitals.lower()).mkdir()
    assert bench.same("both spellings")["total"] == 9
    bench.report(answered=4)


# --- the entries --------------------------------------------------------------------------------


def _texts(bench) -> dict[str, tuple[object, str | None]]:
    """What an entry file may hold, by name: its bytes, and the reason if the engine leaves it to Python."""
    good = bench.entry(1, bench.now)
    text = json.dumps(good)
    signed = lambda **changes: bench.entry(1, **{"version": bench.now, **changes})  # noqa: E731
    head = text[:-1]
    return {
        "good": (good, None),
        "no JSON": (b"not an entry", None),
        "empty": (b"", None),
        "an array": (b"[]", None),
        "a text": (b'"entry"', None),
        "cut": (text[:-9].encode(), None),
        "a double key, the same": (f'{head}, "action": "approve"}}'.encode(), None),
        "a double key, the last one wrong": (f'{head}, "action": "revoke"}}'.encode(), None),
        "a double key, the first one wrong": (text.replace("{", '{"action": "revoke", ', 1).encode(), None),
        "a field more": ({**good, "note": "x"}, None),
        "a signed field more": (signed(note="x"), None),
        "a field less": ({k: v for k, v in good.items() if k != "client"}, None),
        "another name for a field": ({("agent" if k == "client" else k): v for k, v in good.items()}, None),
        "a number for a text": (signed(client=7), None),
        "null for a text": (signed(principal=None), None),
        "schema 2": (signed(schema_version=2), None),
        "schema true": (signed(schema_version=True), None),
        "schema 1.0": (signed(schema_version=1.0), None),
        "schema as a text": (signed(schema_version="1"), None),
        "a BOM": (b"\xef\xbb\xbf" + text.encode(), None),
        "CR LF": (json.dumps(good, indent=2).replace("\n", "\r\n").encode(), None),
        "space around": (f"\n\t {text} \r\n".encode(), None),
        "a form feed": (f"{text}\f".encode(), None),
        "a second value": (f"{text} {{}}".encode(), None),
        "a comma at the end": (f"{head},}}".encode(), None),
        "a comment": (f"{text} // note".encode(), None),
        "no UTF-8": (text.replace("quiet", "qui\u00e9t").encode("latin-1"), None),
        "UTF-16": (text.encode("utf-16"), None),
        "a raw control sign": (text.replace("quiet", "qui\x01et").encode(), None),
        "exactly the limit": (text.encode().ljust(8192), None),
        "one byte over the limit": (text.encode().ljust(8193), None),
        "other ref": (signed(ref=ref_of(2)), None),
        "the other scheme": (signed(ref="exomem://memory/" + uuid(1)), None),
        "a ref in capitals": (signed(ref=ref_of(0xABC).upper()), None),
        "a bare id for a ref": (signed(ref=uuid(1)), None),
        "a ref with a unit": (signed(ref=ref_of(1) + "#start"), None),
        "another action": (signed(action="Approve"), None),
        "no version": (signed(version="0" * 63), None),
        "a version in capitals": (signed(version=bench.now.upper()), None),
        "a version with a line end": (signed(version=bench.now + "\n"), None),
        "other scripts": (signed(client="Ærlig 工房 🌱 \u2028 \x7f \" \\ /", principal="владелец"), None),
        "escapes": (json.dumps(signed(client="工房"), ensure_ascii=False).replace("quiet", "\\u0071uiet").encode(), None),
        "a pair of surrogates": (json.dumps(signed(client="🌱")).encode(), None),
        "a NUL in a text": (signed(client="a\0b"), None),
        "another client than signed": ({**good, "client": "loud harbour"}, None),
        "another action than signed": ({**good, "action": "revoke"}, None),
        "another version than signed": ({**good, "version": "0" * 64}, None),
        "another time than signed": ({**good, "recorded_at": "2026-03-04T12:00:00.000251Z"}, None),
        "a wrong key": (bench.entry(1, bench.now, key=b"\0" * 32), None),
        "an empty key": (bench.entry(1, bench.now, key=b""), None),
        "the last hex digit of the MAC": ({**good, "mac": good["mac"][:-1] + ("0" if good["mac"][-1] != "0" else "1")}, None),
        "the first hex digit of the MAC": ({**good, "mac": ("0" if good["mac"][0] != "0" else "1") + good["mac"][1:]}, None),
        "a MAC in capitals": ({**good, "mac": good["mac"].upper()}, None),
        "a short MAC": ({**good, "mac": good["mac"][:32]}, None),
        "an empty MAC": ({**good, "mac": ""}, None),
        **{f"the time {at}": (signed(at=at), None) for at in (
            "2026-03-04T12:00:00Z", "2026-03-04T12:00:00.25Z", "2026-03-04T12:00:00.000250", "2026-03-04 12:00:00.000250Z",
            "2026-3-4T12:00:00.000250Z", "2026-02-29T12:00:00.000250Z", "2024-02-29T12:00:00.000250Z",
            "2026-13-01T12:00:00.000250Z", "2026-00-01T12:00:00.000250Z", "2026-03-04T24:00:00.000250Z",
            "2026-03-04T12:60:00.000250Z", "2026-03-04T12:00:60.000250Z", "2026-03-04T12:00:61.000250Z",
            "2026-03-04T12:00:00.000250z", "0000-03-04T12:00:00.000250Z", "٢٠٢٦-03-04T12:00:00.000250Z",
            "9999-12-31T23:59:59.999999Z", "2026-03-04T12:00:00.000250+00:00", "")},
        # Python reads each of these, or raises on it, by rules that the engine does not copy.
        "NaN": (f'{head}, "note": NaN}}'.encode(), "approval"),
        "half a pair of surrogates": (json.dumps(signed(client="\ud83c")).encode(), "approval"),
        "a number without end": (f'{head}, "note": {"9" * 400}}}'.encode(), "approval"),
        "lists in lists": (f'{head}, "note": {"[" * 150}{"]" * 150}}}'.encode(), "approval"),
        "the year 999": (signed(at="0999-03-04T12:00:00.000250Z"), "approval"),
    }


def test_every_text_of_an_entry_file_reads_alike(bench):
    texts = _texts(bench)
    good, verdicts = f"{1:032x}", Counter()
    for shape, (data, reason) in texts.items():
        bench.clear()
        bench.put(1, data, name=good)
        found = bench.same(shape, reason=reason)
        if found is not None:
            verdicts[found["approvals"][0]["verdict"], *(finding["kind"] for finding in found["findings"])] += 1
    print(dict(verdicts))
    assert len(verdicts) >= 3 and verdicts["approved",] >= 8, "the texts are not all of one kind"
    # The oldest entries read well, and one that does not read hides them.
    bench.put(1, bench.entry(1, bench.now))
    bench.put(1, b"{}", name=f"{2:032x}")
    assert [f["kind"] for f in bench.same("one of two")["findings"]] == ["unreadable"]
    bench.put(1, bench.entry(1, bench.now, serial=3, action="revoke", key=b"\1" * 32))
    assert [f["kind"] for f in bench.same("two of three")["findings"]] == ["unreadable", "foreign_or_tampered"]
    bench.report(answered=len(texts) - 3, refused=5)


def test_whatever_else_stands_between_the_entries_reads_alike(bench):
    folder, good = bench.ledger / uuid(1), bench.entry(1, bench.now)
    elsewhere = bench.root.parent / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / good["entry_id"]).write_text(json.dumps(good), encoding="utf-8")
    temporary = f"{approvals_frame.held_fs.PUBLISH_TEMP_PREFIX}{7:032x}"

    def hard_link(at: Path) -> None:
        at.unlink(missing_ok=True)
        os.link(bench.put(1, good), at)

    things = {
        "a folder": lambda: (folder / "a folder").mkdir(),
        "a folder with an entry's name": lambda: (folder / f"{9:032x}").mkdir(),
        "a foreign file": lambda: (folder / "Thumbs file.db").write_bytes(b"x"),
        "a name in other scripts": lambda: (folder / "工房 🌱 Å.txt").write_bytes(b"x"),
        "names in code point order": lambda: [(folder / name).write_bytes(b"x") for name in ("b", "B", "é", "\uffee", "🌱", "a")],
        "a name with a backslash": lambda: (folder / "back\\slash").write_bytes(b"x"),
        "a write that did not end": lambda: (folder / temporary).write_bytes(b"x"),
        "nearly a write that did not end": lambda: (folder / f"{temporary}0").write_bytes(b"x"),
        "a write in capitals": lambda: (folder / temporary.replace("7", "F")).write_bytes(b"x"),
        "a good entry by another name": lambda: bench.put(1, good, name=f"{5:032x}"),
        "a link to an entry": lambda: (folder / f"{5:032x}").symlink_to(elsewhere / good["entry_id"]),
        "a link to nothing": lambda: (folder / f"{5:032x}").symlink_to(elsewhere / "nothing"),
        "a link to a folder": lambda: (folder / f"{5:032x}").symlink_to(elsewhere),
        "a pipe": lambda: os.mkfifo(folder / f"{5:032x}"),
        "a second name for an entry": lambda: hard_link(folder / f"{5:032x}"),
        "a second name elsewhere": lambda: hard_link(elsewhere / "second name"),
        "an entry without a right to read": lambda: bench.put(1, good, name=f"{5:032x}").chmod(0),
        "a file between the refs": lambda: (bench.ledger / uuid(2)).write_bytes(b"x"),
        "a link between the refs": lambda: (bench.ledger / uuid(2)).symlink_to(folder),
        "the folder that quarantine fills": lambda: (bench.ledger / "_quarantine" / uuid(1)).mkdir(parents=True),
        "another ref without a page": lambda: bench.put(2, bench.entry(2, bench.now)),
        "an entry of another ref": lambda: bench.put(2, good),
        "an entry signed for another ref": lambda: bench.put(2, {**good, "ref": ref_of(2)}),
    }
    for shape, make in things.items():
        for beside in (True, False):
            bench.clear()
            folder.mkdir(parents=True)
            if beside:
                bench.put(1, good)
            make()
            bench.same(f"{shape}, {beside=}")

    # The folder of a ref that does not open is a finding, and a ledger that does not open is an error of Python's.
    bench.clear()
    bench.put(1, good)
    folder.chmod(0)
    if os.geteuid():
        assert [f["kind"] for f in bench.same("a ref's folder without a right")["findings"]] == ["unavailable"]
        folder.chmod(0o700)
        bench.ledger.chmod(0)
        bench.same("a ledger without a right", reason="approval")
        bench.ledger.chmod(0o700)
    folder.chmod(0o700)
    bench.clear()
    bench.ledger.symlink_to(elsewhere)
    bench.same("a ledger that is a link", reason="approval")
    bench.ledger.unlink()
    bench.ledger.write_bytes(b"x")
    bench.same("a ledger that is a file", reason="approval")
    bench.ledger.unlink()
    bench.report(answered=2 * len(things), refused=2)


def test_the_key_is_read_by_the_same_rules(bench):
    key = bench.key
    raw, away = key.read_bytes(), key.with_name("set aside")
    key.rename(away)
    link = lambda: key.symlink_to(away)  # noqa: E731
    # Evermatter writes the key for its own account alone. `rights` says what another file has.
    written = lambda data, rights=0o600: lambda: (key.write_bytes(data), key.chmod(rights))  # noqa: E731
    states = {
        "as it was": (written(raw), "approved"),
        "missing": (lambda: None, "foreign_or_tampered"),
        "short": (written(raw[:31]), "unavailable"),
        "empty": (written(b""), "unavailable"),
        "long": (written(raw + b"\n"), "unavailable"),
        "another key": (written(raw[::-1]), "foreign_or_tampered"),
        "one bit off": (written(raw[:-1] + bytes([raw[-1] ^ 1])), "foreign_or_tampered"),
        "a link": (link, "unavailable"),
        "a folder": (key.mkdir, "unavailable"),
        "a second name": (lambda: os.link(away, key), "unavailable"),
    }
    if os.geteuid():
        states["without a right to read"] = (written(raw, 0), "unavailable")
    # Python takes no key that another account can use, and says how to repair the file, so the engine leaves these to it.
    others = {"that others may read": (written(raw, 0o604), "unavailable"),
              "that others may write": (written(raw, 0o602), "unavailable"),
              "short, that others may read": (written(raw[:31], 0o604), "unavailable")}
    for shape, (make, expected) in (states | others).items():
        make()
        try:
            found = bench.same(shape, reason="approval" if shape in others else None)
            [row] = found["approvals"]
            said = [finding["kind"] for finding in found["findings"]] or [row["verdict"]]
            assert said == [expected], shape
        finally:
            if key.is_dir() and not key.is_symlink():
                key.rmdir()
            else:
                key.unlink(missing_ok=True)
    # Without an entry nobody looks at the key.
    bench.clear()
    (bench.ledger / uuid(1)).mkdir(parents=True)
    key.write_bytes(b"x")
    assert bench.same("no entry and a broken key")["findings"] == []
    bench.report(answered=len(states) + 1, refused=len(others))


def test_a_key_is_read_only_from_a_folder_that_python_can_hold(bench):
    """The frame says so of the key's own anchor. Anything but a plain yes is refused, before the key is opened."""
    part = bench.frame()
    assert part["key_held_fs"] is True and part["key"]["anchor"] != str(bench.root)
    assert bench.same("a folder that Python holds")["approvals"][0]["verdict"] == "approved"
    assert bench.engine(approvals={**part, "key_held_fs": False}).reason == "held_fs"
    for other in (None, "yes", 1):
        assert bench.engine(approvals={**part, "key_held_fs": other}).reason == "bad_frame"
    if os.geteuid():
        folder = Path(part["key"]["anchor"])
        rights = folder.stat().st_mode & 0o777
        folder.chmod(0o555)
        held_fs.reset_capability_cache_for_tests()  # what a start of the service does
        try:
            assert bench.same("a folder that takes no probe", reason="held_fs")["approvals"][0]["verdict"] == "unapproved"
        finally:
            folder.chmod(rights)
            held_fs.reset_capability_cache_for_tests()
        bench.same("the folder as it was")


# --- the call ------------------------------------------------------------------------------------


def test_the_limit_and_the_other_arguments_read_alike(bench):
    for number in range(2, 106):
        bench.put(number, bench.entry(number, bench.now))
    for limit in (None, 1, 2, 25, 99, 100):
        found = bench.same(f"limit {limit}", {} if limit is None else {"limit": limit})
        assert (found["returned"], found["total"], found["truncated"]) == (limit or 25, 105, True)
    for limit in (0, -1, 101, 10**30, True, False, "5", 1.0, 2.5, [1]):
        with pytest.raises(Exception):  # noqa: B017 - Python words the refusal; the engine only stays out
            bench.python({**MODE, "limit": limit})
        bench.same(f"limit {limit!r}", {"limit": limit}, reason="args_unported")
    for args in ({}, {"mode": "attention"}, {**MODE, "categories": ["stale_review"]}, {**MODE, "continuation": "x"},
                 {**MODE, "other": 1}, {"mode": None}):
        reply = bench.engine(args)
        assert reply.reason == "args_unported", args
        bench.count(reply)
    reply = bench.engine({**MODE, "limit": None, "categories": None})
    assert reply.served and json.dumps(reply.reply) == json.dumps(bench.python(MODE))
    bench.report(answered=6, refused=16)


def test_only_the_unrestricted_owner_is_answered_and_nothing_is_read_for_anyone_else(bench):
    broken = lambda _state: {}  # noqa: E731 - a frame without any state: reading it would be `bad_frame`
    others = {
        "not_owner": lambda who: {**who, "is_owner": False},
        "connector_boundary": lambda who: {**who, "ceiling": {**who["ceiling"], "denied_scope_ids": ["s"]}},
    }
    for reason, change in others.items():
        for frame in ({}, {"state": broken}):
            reply = bench.engine(principal=change, **frame)
            assert reply.reason == reason
            bench.count(reply)
    reply = bench.engine(state=broken)
    assert reply.reason == "bad_frame"
    for part in ({"unheard": 1}, {"max_limit": "x"}):
        assert bench.engine(approvals={**bench.frame(), **part}).reason == "bad_frame"
    no_held = bench.frame()
    reply = bench.engine(state=lambda state: {"approvals": no_held, "read": {
        **state["read"], "vault": {**state["read"]["vault"], "held_fs": False}}})
    assert reply.reason == "held_fs"
    rules = kbdir.managed_root(bench.root) / access.ACCESS_FILENAME
    rules.write_text("excluded: [Archive]\n", encoding="utf-8")
    bench.same("a policy that hides pages", reason="governance")
    bench.report(answered=0, refused=5)


# --- the pages -------------------------------------------------------------------------------------

#: A page by its name, folder and text after the opening `type` line. Each is signed as approved at its own version, so
#: a page that one side alone finds eligible reads differently.
_FOLDER = "Notes/Insights"


def _pages() -> dict[str, tuple[str, dict]]:
    rich = "## {0}\n\nStart from a clean checkout.\n"
    made = {
        "plain": {},
        "no method": {"body": "- [insight] Tides turn twice ^one\n"},
        "no unit": {"body": "Only prose.\n"},
        "the second unit": {"body": f"- [insight] Tides turn twice ^one\n{METHOD}"},
        "two categories": {"body": "- [insight, technique] Tides turn twice ^one\n"},
        "category in capitals": {"body": "- [Technique] Tides turn twice ^one\n"},
        "an unknown category": {"body": "- [mooring] Tides turn twice ^one\n"},
        "procedure category": {"body": "- [procedure] Tie up twice ^one\n"},
        **{f"heading {name}": {"body": rich.format(name)} for name in (
            "Technique", "Procedure", "Design", "Method", "Methods", "Decision", "Background", "TECHNIQUE", "Techniques:")},
        **{f"row category {name}": {"body": f"## Decision\n\n- category: {name}\n\nText here.\n"} for name in (
            "technique", "insight", "Design", "no such one")},
        "a fenced unit": {"body": f"```\n{METHOD}```\n"},
        "no space in the unit": {"body": "-[technique] Close\n"},
        **{f"type {name}": {"note_type": name} for name in (
            "source", "entity", "evidence", "Insight", "'  insight '", "procedure", "pattern", "failure", "unheard", "''",
            "[insight]", "7", "experiment", "research-note", "profile", "hub")},
        **{f"status {name}": {"extra": f"status: {name}\n"} for name in (
            "active", "draft", "Draft", "' archived '", "superseded", "dropped", "planned", "unheard", "архив", "7", "[draft]",
            "''", "true", "published", "'!!'")},
        **{f"tags {tags}": {"extra": f"tags: {tags}\n"} for tags in (
            "[hub]", "['#Hub']", "[' HUB ']", "['##snapshot']", "[tide, table]", "hub", "[1, true, null]", "[[hub]]", "{hub: 1}")},
        "a last line without an end": {"body": METHOD.rstrip("\n")},
        "other scripts": {"body": "- [technique] Начни с чистого листа 工房 🌱 ^start\n"},
    }
    placed = {
        "Tide-snapshot": {}, "Tide-Architecture": {}, "Tide snapshot": {}, "Index": {}, "log": {}, "Tide ærlig vær 工房": {}, "Release (v2), steps": {},
    }
    named = {f"{_FOLDER}/Case {number:03d}.md": (shape, page_of) for number, (shape, page_of) in enumerate(made.items())}
    named |= {f"{_FOLDER}/{name}.md": (f"file {name}", page_of) for name, page_of in placed.items()}
    named |= {f"{folder}/Case place {number}.md": (f"folder {folder}", {}) for number, folder in enumerate(
        ("Notes/Patterns", "Sources/Articles", "Evidence/Letters", "Projects/Tide table", "Entities/Concepts",
         "Notes/Insights/_archive"))}
    return named


def _saved(bench, pages: dict[str, tuple[str, dict]], *, first: int = 0x100) -> dict[str, tuple[int, str]]:
    """Save each page under an id of its own, and give the id and the path of each case."""
    cases, texts = {}, {}
    for number, (below, (shape, made)) in enumerate(pages.items(), start=first):
        rel = f"Knowledge Base/{below}"
        texts[rel] = made["text"].format(id=uuid(number)) if "text" in made else page(number, "Tie up twice", **made)
        cases[shape] = number, rel
    bench.save(texts)
    return cases


def _alone(bench, number: int, rel: str) -> None:
    bench.clear()
    bench.put(number, bench.entry(number, bench.version(rel)))


def test_whether_a_page_is_eligible_reads_alike(bench):
    cases = _saved(bench, _pages())
    verdicts = Counter()
    for shape, (number, rel) in cases.items():
        _alone(bench, number, rel)
        [row] = bench.same(shape)["approvals"]
        # The index of ids leaves an archived page out, so its ref has no page.
        assert row["path"] == (None if "_archive/" in rel else rel), shape
        verdicts[row["verdict"]] += 1
    assert min(verdicts["approved"], verdicts["unapproved"]) >= 20 and len(verdicts) == 2, verdicts
    bench.report(answered=len(cases))


def test_a_page_whose_frontmatter_python_alone_judges_is_refused_or_reads_alike(bench):
    head = "---\ntype: insight\nexomem_id: {id}\n"
    shapes = {
        "no frontmatter": ("# Bare page\n\n" + METHOD, None),
        "frontmatter that does not end": (head + "\n" + METHOD, None),
        "frontmatter that is no YAML": ("---\ntype: [insight\nexomem_id: {id}\n---\n\n" + METHOD, None),
        "a list for frontmatter": ("---\n- insight\n---\n\n" + METHOD, None),
        "an id in capitals": ("---\ntype: insight\nexomem_id: ABCDEF00-0000-4000-8000-0000000000FF\n---\n\n" + METHOD, None),
        "CR LF": ((head + "---\n\n# Tie up\n\n" + METHOD).replace("\n", "\r\n"), None),
        "superseded by a page": (head + "superseded_by: '[[Release steps]]'\n---\n\n" + METHOD, None),
        "a vocabulary scope": (head + "registry_scope: tide\n---\n\n" + METHOD, "page_unported"),
    }
    pages = {f"{_FOLDER}/Odd {number}.md": (shape, {"text": text}) for number, (shape, (text, _)) in enumerate(shapes.items())}
    # The list judges a page whose name a read by its path takes. A read refuses the first two names, so the list does too.
    names = {"Ærlig vær": "page_unported", "Tide [new]": "page_unported", "Release 2.0": None, "Steps.v2-snapshot": None, "Tie up/SKILL": None}
    pages |= {f"{_FOLDER}/{name}.md": (f"file {name}", {}) for name in names}
    reasons = {shape: reason for shape, (_, reason) in shapes.items()} | {f"file {name}": reason for name, reason in names.items()}
    for shape, (number, rel) in _saved(bench, pages).items():
        _alone(bench, number, rel)
        bench.same(shape, reason=reasons[shape])
    bench.report(answered=10, refused=3)


def test_a_page_that_its_derivation_has_not_reached_reads_alike(bench, monkeypatch):
    fresh = f"{INSIGHTS}/Fresh steps.md"
    with monkeypatch.context() as parked:
        parked.setattr(derivation, "drain", lambda *_a, **_k: None)
        save(bench.root, fresh, page(2, "Fresh steps"))
        save(bench.root, bench.rel, page(1) + "\nA later line.\n")
        while queued(bench.root, fresh) or queued(bench.root, bench.rel):
            time.sleep(0.01)
        assert underived(bench.root, fresh) and underived(bench.root, bench.rel)
        bench.put(2, bench.entry(2, bench.version(fresh)))
        rows = bench.same("two pages just saved")["approvals"]
        assert [row["verdict"] for row in rows] == ["stale", "approved"]
    bench.report(answered=1)


def _parked(bench, monkeypatch, rel: str, text: str) -> None:
    """Save a page whose derivation does not come."""
    monkeypatch.setattr(derivation, "drain", lambda *_a, **_k: None)
    save(bench.root, rel, text)
    assert underived(bench.root, rel)


@pytest.mark.parametrize("folder", [f"{INSIGHTS}/_archive", "Knowledge Base/_trash", "Knowledge Base/_Schema"])
def test_a_waiting_copy_where_the_scan_does_not_look_leaves_the_approval_alone(bench, monkeypatch, folder):
    _parked(bench, monkeypatch, f"{folder}/Release steps.md", page(1))
    _parked(bench, monkeypatch, f"{folder}/Lone steps.md", page(2, "Lone steps"))
    bench.put(2, bench.entry(2, bench.version(f"{folder}/Lone steps.md")))
    rows = bench.same(folder)["approvals"]
    assert [(row["path"], row["verdict"]) for row in rows] == [(bench.rel, "approved"), (None, "unapproved")]


@pytest.mark.parametrize("folder", [INSIGHTS, f"{INSIGHTS}/Archive", "Knowledge Base/Notes/trash"])
def test_a_waiting_copy_in_any_other_folder_is_a_second_holder(bench, monkeypatch, folder):
    _parked(bench, monkeypatch, f"{folder}/Second copy.md", page(1))
    [row] = bench.same(folder)["approvals"]
    assert row["verdict"] == "unapproved"


# --- the vocabularies ------------------------------------------------------------------------------


def _overlays(root: Path) -> dict[str, tuple[Path, str]]:
    schema = kbdir.managed_root(root) / "_Schema"
    return {
        "types": (schema / "note-types.yaml",
                  "schema_version: 1\nentries:\n  tide-method:\n    attributes: {role: compiled, folder: Tides}\n"),
        "statuses": (schema / "statuses.yaml",
                     "schema_version: 1\nentries:\n  in-dry-dock:\n    attributes: {class: retired}\n    aliases: [laid up]\n"
                     "  afloat:\n    attributes: {class: live}\n"),
        "language": (schema / "semantic-language-registry.yaml",
                     "schema_version: 1\ncategories:\n  mooring:\n    description: How to tie up\n    aliases: [tie up]\n"
                     "  spring_line:\n    description: A line for one project\n    scope: {projects: [tide-table]}\n"
                     "kinds:\n  sailing:\n    description: How to sail\n    heading_aliases: [Under sail]\n"
                     "  towing:\n    description: How to tow\n    scope: {projects: [tide-table]}\n"),
        "roles": (context_roles.override_path(root),
                  f"schema_version: {context_roles.SCHEMA_VERSION}\nroles:\n  methods:\n    add_categories: [mooring, sailing]\n"),
    }


def _write_overlay(bench, path: Path, text: str) -> None:
    rel = path.relative_to(bench.root).as_posix()
    save(bench.root, rel, text)
    bench.settle([rel])
    context_roles.clear_cache()


def test_the_vaults_own_vocabulary_decides_alike_and_a_change_of_it_is_refused(bench):
    pages = {f"{_FOLDER}/Case {number}.md": case for number, case in enumerate({
        "own type": {"note_type": "tide-method"},
        "own status": {"extra": "status: In dry dock\n"},
        "alias of a status": {"extra": "status: laid up\n"},
        "own live status": {"extra": "status: afloat\n"},
        "own category": {"body": "- [mooring] Tie up twice ^one\n"},
        "alias of a category": {"body": "- [Tie up] Twice ^one\n"},
        "own kind": {"body": "## Sailing\n\nKeep the wind behind.\n"},
        "heading of a kind": {"body": "## Under sail\n\nKeep the wind behind.\n"},
        "scoped category": {"body": "- [spring line] Twice ^one\n"},
        "scoped kind": {"body": "## Towing\n\nSlowly.\n"},
    }.items())}
    cases, before = _saved(bench, pages), {}
    for shape, (number, rel) in cases.items():
        _alone(bench, number, rel)
        before[shape] = bench.same(f"{shape}, before")["approvals"][0]["verdict"]
    overlays = _overlays(bench.root)
    stale = bench.frame()
    for path, text in overlays.values():
        _write_overlay(bench, path, text)
    assert bench.frame()["pages"] is not None, "the overlays are sound"
    turned = 0
    for shape, (number, rel) in cases.items():
        _alone(bench, number, rel)
        found = bench.same(shape, reason="page_unported" if shape.startswith("scoped") else None)
        turned += found["approvals"][0]["verdict"] != before[shape]
    assert turned >= 6, "the overlays decide"
    # What Python stated before a change no longer holds after it.
    reply = bench.engine(approvals=stale)
    assert reply.reason == "registry_skew"
    bench.count(reply)
    # A registry with a fault: Python answers by its rules for it, the engine stays out.
    for name in ("types", "statuses", "language"):
        path, text = overlays[name]
        _alone(bench, *cases["own type"])
        _write_overlay(bench, path, "schema_version: 1\nentries: [tide]\n")
        reply = bench.engine()
        assert reply.reason == "registry_skew", name
        bench.count(reply)
        bench.clear()
        bench.put(0x90, bench.entry(0x90, bench.now))
        bench.same(f"no page to judge, {name}")
        _write_overlay(bench, path, text)
    bench.report(answered=21, refused=6)


def test_folders_that_the_access_file_keeps_from_writes_hold_no_procedure(bench):
    rules = kbdir.managed_root(bench.root) / access.ACCESS_FILENAME
    for text, expected, reason in (
        ("readonly: [Notes/Insights]", "unapproved", None), ("readonly: [Notes/Insight]", "approved", None),
        ("readonly: [/Notes/]", "unapproved", None), ("readonly: []", "approved", None),
        ("readonly: [notes]", "approved", "governance"),  # only Python tells the owner that the entry covers nothing
    ):
        rules.write_text(f"{text}\n", encoding="utf-8")
        assert bench.same(text, reason=reason)["approvals"][0]["verdict"] == expected, text
    bench.report(answered=4, refused=1)


def test_the_two_parts_of_a_frame_must_be_from_one_access_file(bench):
    """Either way round: rules that came since, and rules that have gone since. Parts of one moment are answered."""
    rules = kbdir.managed_root(bench.root) / access.ACCESS_FILENAME
    without = bench.frame()
    assert bench.same("no access file")["approvals"][0]["verdict"] == "approved"
    rules.write_text("readonly: [Notes/Insights]\n", encoding="utf-8")
    kept = bench.frame()
    assert bench.same("a read-only folder")["approvals"][0]["verdict"] == "unapproved"
    assert bench.engine(approvals=without).reason == "governance"
    rules.write_text("readonly: [Notes/Patterns]\n", encoding="utf-8")
    assert bench.same("another read-only folder")["approvals"][0]["verdict"] == "approved"
    assert bench.engine(approvals=kept).reason == "governance"
    rules.unlink()
    assert bench.engine(approvals=kept).reason == "governance"
    assert bench.same("no access file again")["approvals"][0]["verdict"] == "approved"


# --- changes while the list is made ------------------------------------------------------------------


def test_no_list_mixes_two_states_of_the_ledger(bench):
    """A thread adds a revoke to the first ref, then to the last one, and takes them away in the other order.

    So no moment has a revoke on the last ref alone. A list that says so has read the two at different times.
    """
    last = 100
    for number in range(2, last + 1):
        bench.put(number, bench.entry(number, bench.now))
    aside = bench.root.parent / "aside"
    aside.mkdir()
    ends = []
    for number in (1, last):
        entry = bench.entry(number, bench.now, serial=9, action="revoke", key=b"\1" * 32)  # a finding on any page
        (aside / uuid(number)).write_text(json.dumps(entry), encoding="utf-8")
        ends.append((aside / uuid(number), bench.ledger / uuid(number) / entry["entry_id"]))
    part, over = bench.frame(), threading.Event()

    pause = random.Random(5)

    def turn() -> None:
        first, final = ends
        while not over.is_set():
            for source, target in (first, final, final[::-1], first[::-1]):
                source.rename(target)
                time.sleep(pause.uniform(0, 0.003))
            time.sleep(pause.choice((0, 0.04)))  # long enough for a whole list between two rounds

    thread = threading.Thread(target=turn)
    thread.start()
    states, started = Counter(), time.monotonic()
    try:
        while time.monotonic() - started < 12:
            reply = bench.engine({**MODE, "limit": 100}, approvals=part)
            assert reply.reason in (None, "approval"), reply.reason
            bench.count(reply)
            if reply.served:
                found = {finding["ref"] for finding in reply.reply["findings"]}
                states[ref_of(1) in found, ref_of(last) in found] += 1
    finally:
        over.set()
        thread.join(30)
    print({f"revoked first {one}, last {two}": count for (one, two), count in states.items()})
    assert states[False, True] == 0, "a state that never was"
    bench.report(answered=5, refused=5)


# --- a generator over the traps -----------------------------------------------------------------------


def test_stores_from_a_fixed_seed_read_alike(bench):
    seed, started = random.Random(20260304), time.monotonic()
    pool = {f"Knowledge Base/{_FOLDER}/Pool {number}.md": number for number in range(0x40, 0x4C)}
    bodies = [METHOD, METHOD, METHOD, "Only prose.\n", "## Procedure\n\nSlowly.\n", "- [insight] Twice ^one\n", "## Decision\n\n- category: design\n\nSo.\n"]
    extras = ["", "", "", "", "status: draft\n", "status: superseded\n", "tags: [hub]\n", "status: Active\n"]
    text_of = lambda number: page(number, "Pool", body=seed.choice(bodies), extra=seed.choice(extras))  # noqa: E731
    bench.save({rel: text_of(number) for rel, number in pool.items()})
    versions = {number: bench.version(rel) for rel, number in pool.items()}
    raw = bench.key.read_bytes()
    texts = [data for data, reason in _texts(bench).values() if reason is None]
    verdicts, rounds = Counter(), 0
    while rounds < 260 and time.monotonic() - started < 45:
        rounds += 1
        if rounds % 20 == 0:
            rel, number = seed.choice(list(pool.items()))
            bench.save({rel: text_of(number)})
            versions[number] = bench.version(rel)
        bench.clear()
        bench.ledger.mkdir()
        for number in seed.sample([*versions, 0x90, 0x91], seed.randint(0, 9)):
            (bench.ledger / uuid(number)).mkdir()
            for serial in seed.sample(range(1, 40), seed.choice((0, 1, 1, 2, 3))):
                entry = bench.entry(
                    number, seed.choice((versions.get(number, bench.now), bench.now)), serial=serial,
                    action=seed.choice(("approve", "approve", "revoke")), client=seed.choice(("quiet harbour", "工房", "")),
                    at=procedure_approval._timestamp(NOON + timedelta(microseconds=seed.randint(0, 2))),  # noqa: SLF001
                    key=raw if seed.random() < 0.9 else bytes(32),
                )
                bench.put(number, entry)
                if seed.random() < 0.08:
                    bench.put(number, seed.choice(texts), name=f"{serial:032x}")
                if seed.random() < 0.05:
                    (bench.ledger / uuid(number) / seed.choice(("odd file", f"{77:032x}"))).write_bytes(b"{}")
        if seed.random() < 0.1:
            bench.key.write_bytes(seed.choice((raw[:5], raw[::-1])))
        try:
            found = bench.same(f"round {rounds}", {"limit": seed.choice((1, 3, 25, 100))})
        finally:
            bench.key.write_bytes(raw)
        verdicts.update(row["verdict"] for row in found["approvals"])
        verdicts.update(finding["kind"] for finding in found["findings"])
    print(rounds, dict(verdicts))
    assert min(verdicts[name] for name in (
        "approved", "stale", "unapproved", "unreadable", "foreign_or_tampered", "unavailable")) >= 10, verdicts
    bench.report(answered=150)


def test_how_long_a_list_takes(bench):
    """Prints the times; it only checks that both sides gave the same list."""
    pages = {f"{INSIGHTS}/Timed {number}.md": number for number in range(0x200, 0x263)}
    bench.save({rel: page(number, "Timed") for rel, number in pages.items()})
    signed = {number: bench.version(rel) for rel, number in pages.items()}
    for total in (5, 100):
        for number, version in list(signed.items())[: total - 1]:
            bench.put(number, bench.entry(number, version))
        args = {**MODE, "limit": 100}
        assert bench.same(f"{total} entries", args)["total"] == total
        part, times = bench.frame(), {"Python": [], "engine": [], "engine wall": [], "frame part": []}
        for _ in range(15):
            for side, ask, given, named in (("Python", bench.python, (args,), {}), ("engine", bench.engine, (args,), {"approvals": part}),
                                            ("frame part", bench.frame, (), {})):
                started = time.perf_counter()
                reply = ask(*given, **named)
                times[side].append((time.perf_counter() - started) * 1000)
                if side == "engine":
                    times["engine wall"].append(reply.timings["wall_ms"])
        print(total, {side: round(statistics.median(taken), 1) for side, taken in times.items()})
    bench.report(answered=2)
