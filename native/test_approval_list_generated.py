"""Hunt in the engine's list of procedure approvals: what differs from Python today, and a search for more.

Python is the oracle. The first three tests each hold one difference that a run has shown, on the smallest vault that
shows it, and fail until the engine answers as Python does or refuses. The generator asks both sides about random
vaults, in both layouts, and passes.

``PYTHONPATH=tests:native pytest -p conftest native/test_approval_list_generated.py`` as an ordinary user. A longer search:
``HUNT_SEED=7 HUNT_SECONDS=300`` before the same command, with ``-k random``.
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import shutil
import sqlite3
import time
from collections import Counter

import pytest
from test_approval_list_parity import (  # noqa: F401
    METHOD,
    MODE,
    NOON,
    Bench,
    bench,
    built_engine,
    coordinator_url,
    engine,
    page,
    ref_of,
    release,
    runtime_dir,
    serving,
    uuid,
    vault_root,
)
from test_read_page_parity import INSIGHTS, save

from evermatter import access, commands, held_fs, kbdir, procedure_approval, vault
from evermatter import init as init_module
from evermatter.collection_store import connection
from evermatter.vault_store import derivation
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(900)


def alike(bench, reply) -> None:  # noqa: F811
    """The engine refused, or its reply is Python's byte for byte."""
    oracle = bench.python(dict(MODE))
    if reply.served:
        said = [[(row["path"], row["verdict"]) for row in one["approvals"]] + [row["kind"] for row in one["findings"]] for one in (reply.reply, oracle)]
        assert said[0] == said[1], "the engine says one thing, and Python another"
        assert json.dumps(reply.reply) == json.dumps(oracle)


# --- the differences ----------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="the rights of a folder do not bind this user")
def test_an_approval_whose_key_python_cannot_hold_is_not_shown_as_approved(bench):  # noqa: F811
    """A person sees a procedure as approved while Evermatter itself cannot check the approval.

    The folder that holds the vault's state is read-only, and the service has started since. Python then reads no
    entry: it says `unapproved` and reports the ledger as unavailable. The engine opens the key without that check,
    says `approved` and reports nothing.
    """
    folder = bench.key.parent.parent
    rights = folder.stat().st_mode & 0o777
    folder.chmod(0o555)
    held_fs.reset_capability_cache_for_tests()  # what a start of the service does
    try:
        [row] = bench.python(dict(MODE))["approvals"]
        assert row["verdict"] == "unapproved", "the case no longer shows what it is for"
        alike(bench, bench.engine())
    finally:
        folder.chmod(rights)
        held_fs.reset_capability_cache_for_tests()


def test_a_folder_made_read_only_between_the_two_parts_of_a_frame_is_seen(bench):  # noqa: F811
    """A person makes a folder read-only, and the list still shows its procedure as approved.

    The access file changes after the worker built the approvals part of the frame and before it built the read part.
    Python never counts a page in a read-only folder. The engine takes the folders from the older part, and nothing
    in the frame tells it that they are from another moment, so it says `approved` instead of refusing.
    """
    older = bench.frame()
    rules = kbdir.managed_root(bench.root) / access.ACCESS_FILENAME
    rules.write_text("readonly: [Notes/Insights]\n", encoding="utf-8")
    [row] = bench.python(dict(MODE))["approvals"]
    assert row["verdict"] == "unapproved", "the case no longer shows what it is for"
    alike(bench, bench.engine(approvals=older))


def test_a_waiting_copy_in_the_archive_is_no_second_holder(bench, monkeypatch):  # noqa: F811
    """A person archives a copy of an approved procedure, and the list says that the procedure is not approved.

    While the copy waits for its derivation, the engine counts it as a second page with the same id. Python never
    counts a page in `_archive`, `_trash` or `_Schema`, waiting or not. The approval's own entry is missing from the
    engine's row too. The same happens when one of two pages with one id is deleted: its copy waits in the trash.
    """
    monkeypatch.setattr(derivation, "drain", lambda *a, **k: None)
    save(bench.root, f"{INSIGHTS}/_archive/Release steps.md", page(1))
    [row] = bench.python(dict(MODE))["approvals"]
    assert (row["path"], row["verdict"]) == (bench.rel, "approved"), "the case no longer shows what it is for"
    alike(bench, bench.engine())


# --- the generator ------------------------------------------------------------------------------

TYPES = ["insight"] * 30 + ["pattern", "failure", "Insight", " insight ", "source", "'insight'", "[insight]", "7", "true", "~"]
STATUS = ["active", "draft", "archived", "superseded", "Superseded", "dropped", "планы", "true", "1.50", "2026-01-01", "''", "~", "a" * 300]
FIELDS = [
    "title: Quiet harbour", "title: 7", "tags: [hub]", "tags: tide, hub", "tags: '#hub'", "tags: [1, true, 2.50]", "created: 2026-12-31T23:59:59.999999+14:00",
    "updated: 2026-01-01", "large: 123456789012345678901234567890", "small: 1e400", "count: '12'", "supersedes: '[[Release steps]]'",
    "superseded_by: '[[Release steps]]'", "folded: >-\n  one\n  two", "literal: |\n  one\n\n  two", "keyed: {a: 1, b: [x, y]}", "empty:",
]
LABELS = ["technique"] * 9 + ["Technique", "TECHNIQUE", "procedure", "method", "methods", "insight", "decision", "ｔｅｃｈｎｉｑｕｅ", "te\u0301chnique", "technique, insight", " technique ", "工房", ""]
WORDS = ["Start from a clean checkout", "工房 🌱 Начни", "e\u0301tape", "x" * 3000, "See [[Release steps]]", f"See [[{uuid(1)}]]", "`- [technique] no`", "", "1.0", "\u2028", "<!-- a note -->"]
TIMES = ["2026-03-04T12:00:00.000250Z"] * 5 + [
    "2026-03-04T12:00:00.000251Z", "2026-12-31T23:59:59.999999Z", "2027-01-01T00:00:00.000000Z", "2024-02-29T00:00:00.000000Z",
    "2026-02-29T00:00:00.000000Z", "2026-03-04T12:00:00.000250+00:00", "2026-03-04T12:00:00Z", "2026-03-04T24:00:00.000000Z",
]
NAMES = ["Tide table {}"] * 30 + ["Same title", "Pr\u00e9cis {}", "Pre\u0301cis {}", "Mooring 工房 {}", "Long " + "name " * 30 + "{}"]
LIMITS = [None] * 6 + [1, 3, 25, 25, 100, 100, 100, 0, 101, True, 1.0, "3", 10**30]


def _number(text: str) -> int:
    return int(text.split("-4000-8000-", 1)[1][:12], 16)


def random_page(r: random.Random, number: int) -> str:
    rows = [f"type: {r.choice(TYPES)}", f"{r.choice(['exomem_id', 'exomem_id', 'evermatter_id'])}: {uuid(number)}"]
    if r.random() < 0.2:
        rows.append(f"status: {r.choice(STATUS)}")
    # One field of a name: a page with a name twice stops every later move in Python.
    rows += {field.split(":")[0]: field for field in r.sample(FIELDS, r.choice([0, 0, 1, 1, 2]))}.values()
    r.shuffle(rows)
    parts = []
    for _ in range(r.choice([1, 1, 2, 3])):
        label, words = r.choice(LABELS), r.choice(WORDS)
        parts.append(r.choice([
            METHOD, METHOD, f"- [{label}] {words} ^start\n", f"* [{label}] {words}\n", f"    - [{label}] {words}\n", f"## {label}\n\n{words}\n",
            f"### {label}\n\n- category: {r.choice(LABELS)}\n- id: start\n\n{words}\n", f"```\n- [{label}] {words}\n```\n", f"> - [{label}] {words}\n", f"{words}\n",
        ]))
    text = "---\n" + "\n".join(rows) + f"\n---\n\n# {r.choice(['Same title', f'Tide table {number}'])}\n\n" + "\n".join(parts)
    return r.choice([text] * 25 + [text.replace("\n", "\r\n"), "\ufeff" + text, text.replace("\n", "\r\n", 3)])


def random_entry(r: random.Random, bench, number: int, serial: int, version: str) -> bytes:  # noqa: F811
    changes: dict = {}
    if r.random() < 0.08:
        changes[r.choice(["client", "principal"])] = r.choice(["🌱", "e\u0301", "\x7f", "a\0b", "", "\u2028", "x" * 7000, None, 7, "\\u0071", "\ud83c"])
    if r.random() < 0.05:
        changes["schema_version"] = r.choice([1.0, True, "1", 2, 10**30])
    if r.random() < 0.05:
        changes["ref"] = r.choice(["exomem://memory/" + uuid(number), ref_of(number + 1), ref_of(number).upper(), ref_of(number) + "#start"])
    entry = bench.entry(
        number, r.choice([version] * 24 + ["0" * 64, "0" * 64, version.upper()]), serial=serial, at=r.choice(TIMES[:7] if r.random() < 0.95 else TIMES),
        action=r.choice(["approve"] * 24 + ["revoke"] * 6 + ["Approve"]), key=r.choice([None] * 14 + [bytes(32)]), **changes)
    text = json.dumps(entry, ensure_ascii=r.random() < 0.5)
    odd = r.randrange(60)
    if odd == 0:
        text = text[:-1] + ', "action": "revoke"}'  # signed over the first of two, shown as the second
    elif odd == 1:
        text = '{"action": "revoke", ' + text[1:]
    elif odd == 2:
        text = text.replace("quiet", "\\u0071uiet")
    elif odd == 3:
        text = text.replace('"action"', '"\\u0061ction"')
    elif odd == 4:
        text = text.replace('"schema_version": 1', f'"schema_version": {r.choice(["1.0", "1e0", "01", "18446744073709551617"])}')
    elif odd == 5:
        at = r.randrange(len(text))
        text = text[:at] + r.choice("0a\\\" ") + text[at + 1:]
    elif odd == 6:
        text = r.choice(["", "[]", "null", text[:-2], text + "\n", "\ufeff" + text, text.replace(", ", ",\r\n")])
    elif odd == 7:
        text = text.ljust(r.choice([8191, 8192, 8193]))
    return text.encode("utf-8", "surrogatepass")


def drained(root) -> None:
    """Wait until no page waits. The difference about a waiting copy, above, would show here too."""
    end = time.monotonic() + 120
    with contextlib.closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        while store.execute("SELECT count(*) FROM store_derivation_queue WHERE operation = 'derive'").fetchone()[0]:
            assert time.monotonic() < end, "a page still waits for its derivation"
            time.sleep(0.01)


class Hunt:
    """Random vaults and random calls. A refused list is asked again in halves, down to one ref."""

    def __init__(self, bench, r: random.Random, folder: str):  # noqa: F811
        self.bench, self.r, self.folder = bench, r, folder
        self.pages: dict[str, int] = {}
        self.calls, self.rows, self.refused, self.singles = Counter(), Counter(), Counter(), Counter()
        self.made, self.unsaved = 0, Counter()

    def saved(self, writes: dict[str, str]) -> dict[str, int]:
        """Save the pages at once, or one by one without those that Python will not save. It gives each one's id."""
        def work(some: dict[str, str]) -> None:
            planned = [vault.PlannedWrite(path=self.bench.root / rel, content=text) for rel, text in some.items()]
            vault.batch_atomic_write(planned, vault_root=self.bench.root)

        done = {}
        for some in (writes, *({rel: text} for rel, text in writes.items())):
            try:
                store_media.on_store_thread(self.bench.root, lambda some=some: work(some))
            except Exception as error:  # noqa: BLE001 - a page that Python refuses to save is not in the vault
                if len(some) == 1:
                    self.unsaved[type(error).__name__] += 1
                continue
            done |= {rel: _number(text) for rel, text in some.items()}
            if len(done) == len(writes):
                break
        return done

    def change(self) -> None:
        """Save some pages, then move, delete, archive and copy a few."""
        r, root = self.r, self.bench.root
        writes = {}
        for _ in range(14):
            self.made += 1
            known = self.pages and (r.random() < 0.3 or len(self.pages) > 200)
            rel = r.choice(sorted(self.pages)) if known else f"{self.folder}/{r.choice(NAMES).format(self.made)}.md"
            number = self.pages.get(rel, r.choice([0x100 + self.made] * 6 + [0x100 + r.randint(1, self.made)]))
            writes[rel] = random_page(r, number)
        for rel, number in self.saved(writes).items():
            self.pages[rel] = number
        for rel in r.sample(sorted(self.pages), 3):
            number, kind = self.pages[rel], r.choice(["move", "delete", "archive", "copy"])
            self.made += 1
            to = f"{self.folder}/{'_archive/' if kind == 'archive' else ''}Tide table {self.made}.md"
            if kind == "copy":
                if not self.saved({to: page(number)}):
                    continue
            else:
                try:
                    store_media.on_store_thread(root, lambda kind=kind, rel=rel, to=to: (
                        commands.op_delete(root, path=rel, confirm=True) if kind == "delete" else commands.op_move_file(root, rel, to)))
                except Exception as error:  # noqa: BLE001 - Python will not move or delete it, so it stays where it is
                    self.unsaved[f"{kind} {type(error).__name__}"] += 1
                    continue
            if kind != "copy":
                del self.pages[rel]
            if kind in ("move", "copy"):
                self.pages[to] = number
        drained(root)

    def ledger(self) -> list[int]:
        """New entries for the ids of the pages, and for some that no page holds."""
        r, held = self.r, {}
        for rel, number in self.pages.items():
            held.setdefault(number, []).append(rel)
        numbers = r.sample(sorted(held), min(len(held), 24)) + [0xF00, 0xF01]
        self.entries = {}
        for number in numbers:
            version = self.bench.version(r.choice(held[number])) if number in held else "1" * 64
            serials = r.sample(range(1, 40), r.choice([0, 1, 1, 1, 1, 2, 2, 3]))
            self.entries[number] = {f"{serial:032x}": random_entry(r, self.bench, number, serial, version) for serial in serials}
        return numbers

    def ask(self, numbers: list[int], limit) -> None:
        shutil.rmtree(self.bench.ledger, ignore_errors=True)
        for number in numbers:
            folder = self.bench.ledger / uuid(number)
            folder.mkdir(parents=True)
            for name, data in self.entries[number].items():
                (folder / name).write_bytes(data)
        args = {**MODE, **({} if limit is None else {"limit": limit})}
        try:
            oracle = json.dumps(self.bench.python(args))
        except Exception as error:  # noqa: BLE001 - whatever Python raises, the engine must not answer
            oracle = type(error).__name__
        started = time.monotonic()
        reply = self.bench.engine(args)
        assert time.monotonic() - started < 10, "the engine hangs"
        if reply.served:
            assert json.dumps(reply.reply) == oracle, (numbers, limit, {rel: number for rel, number in self.pages.items() if number in numbers})
            self.calls["answered"] += 1
            self.rows.update(row["verdict"] for row in reply.reply["approvals"])
            self.rows.update(finding["kind"] for finding in reply.reply["findings"])
            return
        self.calls["refused"] += 1
        self.refused[reply.reason] += 1
        if reply.reason in ("vault_layout", "args_unported") or not oracle.startswith("{"):
            return
        if len(numbers) > 1:
            half = len(numbers) // 2
            self.ask(numbers[:half], 100)
            self.ask(numbers[half:], 100)
        else:
            self.singles[reply.reason] += 1

    def run(self, rounds: int, seconds: float) -> None:
        end = time.monotonic() + seconds
        while rounds > 0 and time.monotonic() < end:
            rounds -= 1
            self.change()
            for _ in range(3):
                self.ask(self.ledger(), self.r.choice(LIMITS))
        print(f"{self.folder}: calls {dict(self.calls)}, refused {dict(self.refused)}, one ref alone {dict(self.singles)}, rows and findings {dict(self.rows)}, not saved {dict(self.unsaved)}")


def _how_long(rounds: int) -> tuple[int, float]:
    longer = os.environ.get("HUNT_SECONDS")
    return (10**9, float(longer)) if longer else (rounds, 40.0)


def test_random_lists_read_alike_in_a_nested_vault(bench):  # noqa: F811
    hunt = Hunt(bench, random.Random(int(os.environ.get("HUNT_SEED", "20261223"))), INSIGHTS)
    hunt.run(*_how_long(6))
    assert hunt.calls["answered"] >= 10 and hunt.rows["approved"] >= 5 and hunt.rows["unapproved"] >= 10, "the test compared too little"


@pytest.fixture
def root_bench(_fixture_vaults_are_nested, monkeypatch, request, engine):  # noqa: F811
    """The same bench on a vault as `init` makes one today: its own root is the managed root."""
    monkeypatch.setattr(init_module, "NEW_VAULT_LAYOUT", kbdir.Layout.ROOT)
    root = request.getfixturevalue("vault_root")
    with serving():
        made = Bench(root, engine[1])
        made.rel = "Insights/Release steps.md"
        made.save({made.rel: page(1)})
        made.now = made.approve(1, made.rel, now=NOON)
        yield made


def test_random_lists_read_alike_in_a_root_vault(root_bench):
    """Python must know these vaults, and the engine answers as Python does or refuses.

    Today it refuses each of them as `vault_layout`, so this test compares refusals until it learns the layout.
    """
    assert root_bench.python(dict(MODE))["approvals"][0]["verdict"] == procedure_approval.APPROVED
    hunt = Hunt(root_bench, random.Random(int(os.environ.get("HUNT_SEED", "20261224"))), "Insights")
    hunt.run(*_how_long(3))
    assert sum(hunt.calls.values()) >= 6, "the test asked too little"
    assert hunt.calls["answered"] or set(hunt.refused) <= {"vault_layout", "args_unported"}
