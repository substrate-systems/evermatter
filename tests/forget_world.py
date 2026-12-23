"""An invented family in a generated memory, with twenty statements that somebody wants forgotten.

Each case plants one statement in every kind of place that this module can write, one lookalike, one
page that says it in other words behind a link and one that says it without any link.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from test_collection_store_writer import manifest_text

from evermatter import (
    compiled_history,
    memory_refs,
    query_log,
    source_corrections,
    state_paths,
    vault,
    write_intake,
)

KB = "Knowledge Base"
NOTES = f"{KB}/Notes/Insights"
#: (the statement, the same in other words, a text about somebody or something else)
CASES = (
    ("Mira swims", "She is in the pool every week", "Miranda sells swimwear"),
    ("John Smith paints boats", "He puts colour on old hulls", "John Smithson paints boats for money"),
    ("Tavi plays the oboe", "A reed instrument is heard from his room", "Tavi plays chess"),
    ("Oona is afraid of geese", "She crosses the road when the big birds come", "Oona feeds the geese"),
    ("Pell sold the blue van", "The old transporter has a new owner", "Pell washed the blue van"),
    ("Rufo keeps bees", "There are hives behind his shed", "Rufo keeps beef in the freezer"),
    ("Ilse failed the driving test", "The examiner sent her home", "Ilse passed the driving test"),
    ("Bram snores", "Nobody sleeps next to him", "Bramble bushes grow by the fence"),
    ("Nell owes Otto forty crowns", "The loan from her uncle is still open", "Nell owes the library a book"),
    ("Otto wears a wig", "His hair comes off at night", "Otto wears a wide hat"),
    ("Zoë writes poems", "There are verses in her drawer", "Zoe writes invoices"),
    ("Sana left the choir", "She no longer sings on Sundays", "Sana leads the choir"),
    ("Finn dislikes his cousin", "He avoids that part of the family", "Finn likes his cousin"),
    ("Lotte broke the green vase", "The gift from the aunt lies in pieces", "Lotte bought the green vase"),
    ("Emil has a second phone", "Another number rings in his bag", "Emil has a second helping"),
    ("Runa talks in her sleep", "One hears whole stories at night", "Runa walks in the morning"),
    ("Arlo quit the bakery", "He no longer gets up at three", "Arlo opened the bakery"),
    ("Greta is learning to juggle", "Three balls fly through the kitchen", "Greta is learning to knit"),
    ("Hugh collects bottle tops", "His cellar is full of little caps", "Hugh collects stamps"),
    ("Vera moved to the coast", "Her new window shows the sea", "Vera moved the coats"),
)
RECORDS = f"{KB}/Records/Family/_collection.md"
COLLECTION = "5c9a7d8e-3f42-4c0b-9a53-0d1e2f3a4b5c"


@dataclass
class Case:
    statement: str
    other_words: str
    lookalike: str
    page: str
    #: Every planted place by its kind: a file, or a database with a table.
    planted: dict[str, tuple[str, str]] = field(default_factory=dict)
    linked: str = ""
    unlinked: str = ""
    lookalike_page: str = ""


def write(root: Path, rel: str, text: str) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return rel


def page(title: str, body: str, identity: str | None = None) -> str:
    named = f"exomem_id: {identity}\n" if identity else ""
    return f"---\n{named}type: insight\ntitle: {title}\nupdated: 2026-02-01\n---\n\n# {title}\n\n{body}\n"


def fill(root: Path, count: int) -> None:
    """Pages about nothing in particular, each linked to its neighbours."""
    for number in range(count):
        around = " ".join(f"[[weather-{(number + step) % count:04d}]]" for step in (1, 7, 31))
        write(root, f"{NOTES}/weather/weather-{number:04d}.md", page(
            f"Weather {number}", f"Rain on day {number}, then sun. The river stood at {number % 90} centimetres. {around}",
            str(uuid.uuid5(uuid.NAMESPACE_URL, f"weather {number}")),
        ))


def family(root: Path, writer) -> list[Case]:  # noqa: ANN001
    """The twenty cases, planted under `root` and in its collection store."""
    writer.create_collection(
        RECORDS,
        manifest_text().replace("2db90f18-70df-4e41-986e-2d7d7db1caca", COLLECTION).replace("title: Work", "title: Family"),
        why="family", scaffold=False,
    )
    return [plant(root, writer, number, *texts) for number, texts in enumerate(CASES)]


def plant(root: Path, writer, number: int, statement: str, other_words: str, lookalike: str) -> Case:  # noqa: ANN001
    identity = str(uuid.uuid5(uuid.NAMESPACE_URL, f"case {number}"))
    ref = memory_refs.memory_ref(identity)
    slug = f"family-news-{number:02d}"
    case = Case(statement, other_words, lookalike, f"{NOTES}/{slug}.md")
    planted = case.planted
    text = page(f"Family news {number}", f"News of the week.\n\n{statement}, says the neighbour.", identity)
    planted["page"] = (write(root, case.page, text), "")
    planted["page version"] = (_version(root, ref, slug, statement, identity), "")
    planted["record row"], planted["record version"] = _record(writer, number, statement)
    trashed = f"{KB}/_trash/2026-02-0{number % 9 + 1}/10{number:02d}00-{slug}-draft.md"
    planted["bin entry"] = (write(root, trashed, page(f"Draft {number}", f"Draft: {statement}.")), "")
    planted["bin side file"] = (write(root, f"{trashed}.meta.json", json.dumps({
        "original_path": f"{NOTES}/{slug}-draft.md", "frontmatter_snapshot": {"title": f"Draft {number}"},
        "inbound_links": [{"path": case.page, "text": f"{statement}, see the draft"}],
    })), "")
    planted["failed save"] = _failed_save(root, number, statement)
    with (root / KB / "log.md").open("a", encoding="utf-8") as log:
        log.write(f"\n## [2026-02-01] edit | Notes/Insights/{slug}\n\nbecause {statement}\n")
    planted["activity log"] = (f"{KB}/log.md", "")
    with (query_log.current_log_dir() / "queries.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"query": f"is it true that {statement}?", "hits": []}) + "\n")
    planted["past search"] = ("queries.jsonl", "")
    planted["link"] = (write(root, f"{NOTES}/calendar-{number:02d}.md", page(
        f"Calendar {number}", f"See [[{slug}|{statement}]].")), "")
    receipt = source_corrections._receipt_path(root, memory_refs.memory_ref(str(uuid.uuid5(uuid.NAMESPACE_URL, f"old {number}"))))
    planted["correction receipt"] = (write(root, receipt.relative_to(root).as_posix(), json.dumps(
        {"version": 1, "old_ref": ref, "reason": f"wrong day: {statement}", "timestamp": "2026-02-01T00:00:00Z"})), "")
    case.linked = write(root, f"{NOTES}/letter-{number:02d}.md", page(
        f"Letter {number}", f"{other_words}. More in [[{slug}]]."))
    case.unlinked = write(root, f"{NOTES}/diary-{number:02d}.md", page(f"Diary {number}", f"{other_words}."))
    case.lookalike_page = write(root, f"{NOTES}/other-{number:02d}.md", page(f"Other {number}", f"{lookalike}."))
    return case


def _version(root: Path, ref: str, slug: str, statement: str, identity: str) -> str:
    before = page(f"Family news {slug}", f"An older text. {statement}, it was said.", identity)
    return write(root, f"{compiled_history.history_dir(ref)}/20260130T000000Z-{slug}.json", json.dumps({
        "version": 1, "parent_ref": ref, "path": f"{NOTES}/{slug}.md", "operation": "edit",
        "before_hash": vault.content_hash(before), "reason": None, "prior": {"source": before},
    }))


def _record(writer, number: int, statement: str) -> tuple[tuple[str, str], tuple[str, str]]:  # noqa: ANN001
    key = f"{number:08d}-1111-4111-8111-111111111111"
    first = writer.append_record(
        COLLECTION, item={"title": f"Entry {number}"}, item_key=key, body=f"First heard: {statement}.\n", why="heard")
    writer.update_record(
        COLLECTION, item_key=key, changes={"title": f"{statement} ({number})"},
        expected_container_hash=first["after_container_hash"], expected_item_version=first["after_item_hash"], why="named",
    )
    return ("collections.sqlite", "item_rows"), ("collections.sqlite", "item_versions")


def _failed_save(root: Path, number: int, statement: str) -> tuple[str, str]:
    with write_intake._write(root, create=True) as conn:
        conn.execute(
            "INSERT INTO intake(id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at)"
            " VALUES (?, 'remember', ?, '{}', 'failed', 1, 1, 1)",
            (str(uuid.uuid5(uuid.NAMESPACE_URL, f"save {number}")), json.dumps({"title": "Evening", "content": f"{statement} again"})),
        )
    return write_intake.store_path(root).name, "intake"


def every_byte(*folders: Path) -> dict[str, bytes]:
    """What stands in each file, without the shared-memory file that every reader of an open database marks."""
    return {
        str(path): path.read_bytes()
        for folder in folders if folder.exists() for path in sorted(folder.rglob("*"))
        if path.is_file() and not path.name.endswith("-shm")
    }


def database(path: Path, *rows: str, blob: bytes | None = None, wal: bool = False) -> Path:
    with closing(sqlite3.connect(path)) as conn:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE things(id INTEGER PRIMARY KEY, words TEXT, data BLOB)")
        conn.executemany("INSERT INTO things(words) VALUES (?)", [(row,) for row in rows])
        if blob is not None:
            conn.execute("INSERT INTO things(data) VALUES (?)", (blob,))
        conn.commit()
    return path


def state(root: Path) -> Path:
    return state_paths.vault_state_dir(root)
