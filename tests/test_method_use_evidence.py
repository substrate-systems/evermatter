"""The owner readout says whether a served method was then used, from the served rows and the local logs.

Before, every readout said `unknown` for every method, so nobody could tell an activated method from an ignored one.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from exomem import memory_refs, method_use, served_context, sidecar_store
from exomem.governance import principal

SKILL = "Knowledge Base/Skills/signal-triage/SKILL.md"
MANIFEST = "Knowledge Base/Records/Engineering/Signals/_collection.md"
ITEM_NOTE = "Knowledge Base/Notes/Insights/unrelated.md"


def _vault(root: Path, *, links: bool = True) -> None:
    for path, text in {
        SKILL: "---\nname: signal-triage\ndescription: Triage a new tool for a project.\n---\n\n"
        + ("1. Record it in [[Knowledge Base/Records/Engineering/Signals/_collection]].\n" if links else "1. Think.\n"),
        MANIFEST: "---\ntype: collection\ntitle: Signals\n---\n\nOne item per signal.\n",
        ITEM_NOTE: "---\ntype: insight\ntitle: Unrelated\n---\n\nNothing.\n",
    }.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")


def _served(root: Path, at: float, skill: str = SKILL) -> Path:
    """One retained row that served `skill` at `at`."""
    with served_context._connect(root) as connection:  # noqa: SLF001 - the table's own writer
        connection.execute(
            "INSERT INTO served_context (id, timestamp, principal, view, map_unchanged, stance_refs, slice_refs, upkeep,"
            " task_context) VALUES (?, ?, 'owner', 'maps', 0, '[]', '[]', '[]', ?)",
            ("row-1", at, json.dumps({"methods": {"items": [{"ref": skill, "source_ref": skill, "read_ref": skill}]}})),
        )
    return served_context.sidecar_path(root)


def _log(directory: Path, name: str, field: str, events: list[tuple[float, str]]) -> None:
    lines = [
        json.dumps({"ts_utc": datetime.fromtimestamp(when, UTC).isoformat(), field: path, "outcome": "success"})
        for when, path in events
    ]
    (directory / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "logs"
    directory.mkdir()
    monkeypatch.setenv("EXOMEM_LOG_DIR", str(directory))
    return directory


def _evidence(root: Path, sidecar: Path, *, disabled: bool = False) -> dict:
    (entry,) = method_use.report(root, sidecar, resolver_for=lambda: None, disabled=disabled)["methods"]
    return entry


def test_a_write_into_the_linked_collection_after_serving_reads_followed(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    # Served three hours ago, so its two-hour window has closed.
    sidecar = _served(vault, now - 3 * 3600)
    _log(logs, "writes.jsonl", "written_path", [(now - 4 * 3600, ITEM_NOTE), (now - 3 * 3600 + 600, MANIFEST)])
    _log(logs, "reads.jsonl", "read_path", [(now - 4 * 3600, ITEM_NOTE)])

    entry = _evidence(vault, sidecar)

    assert entry["served"] == 1
    assert entry["followed"]["observed"] == 1
    assert entry["opened"]["not_observed"] == 1


def test_no_later_read_or_write_reads_not_observed_never_unknown(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    sidecar = _served(vault, now - 3 * 3600)
    # Both logs began before the serving and the window has closed, so a missing event is a real absence.
    _log(logs, "writes.jsonl", "written_path", [(now - 4 * 3600, ITEM_NOTE), (now - 3 * 3600 + 600, ITEM_NOTE)])
    _log(logs, "reads.jsonl", "read_path", [(now - 4 * 3600, ITEM_NOTE)])

    entry = _evidence(vault, sidecar)

    assert entry["followed"]["not_observed"] == 1
    assert entry["opened"]["not_observed"] == 1


def test_disabled_logs_and_a_method_with_no_destination_read_unknown(vault: Path, logs: Path) -> None:
    _vault(vault, links=False)
    now = time.time()
    sidecar = _served(vault, now - 3600)
    _log(logs, "writes.jsonl", "written_path", [(now - 7200, ITEM_NOTE)])
    _log(logs, "reads.jsonl", "read_path", [(now - 7200, ITEM_NOTE)])

    assert _evidence(vault, sidecar)["followed"]["unknown"] == 1
    disabled = _evidence(vault, sidecar, disabled=True)
    assert disabled["opened"]["unknown"] == 1 and disabled["followed"]["unknown"] == 1


def test_a_write_into_a_served_collection_itself_reads_followed_and_an_open_window_reads_unknown(
    vault: Path, logs: Path
) -> None:
    """A selected collection's own item writes were never counted, and a window still open read as not observed."""
    _vault(vault)
    now = time.time()
    with served_context._connect(vault) as connection:  # noqa: SLF001 - the table's own writer
        for row_id, at in (("closed", now - 3600 * 3), ("open", now - 600)):
            connection.execute(
                "INSERT INTO served_context (id, timestamp, principal, view, map_unchanged, stance_refs, slice_refs, upkeep,"
                " task_context) VALUES (?, ?, 'owner', 'maps', 0, '[]', '[]', '[]', ?)",
                (row_id, at, json.dumps({"methods": {"items": [{"ref": MANIFEST, "source_ref": MANIFEST, "read_ref": MANIFEST}]}})),
            )
    _log(logs, "writes.jsonl", "written_path", [(now - 3600 * 4, ITEM_NOTE), (now - 3600 * 3 + 60, MANIFEST)])
    _log(logs, "reads.jsonl", "read_path", [(now - 3600 * 4, ITEM_NOTE)])

    (entry,) = method_use.report(vault, served_context.sidecar_path(vault), resolver_for=lambda: None, disabled=False)["methods"]

    assert entry["followed"]["observed"] == 1  # the closed window saw a write into the collection
    assert entry["followed"]["unknown"] == 1  # the open window has seen nothing yet


@pytest.mark.parametrize("shape,logged", [
    # `records.bulk_upsert_records` reports a bulk batch as `committed: true` with no `outcome` key.
    ({"operation": "bulk_upsert", "committed": True, "counts": {"inserted": 1}}, True),
    ({"operation": "bulk_upsert", "committed": False, "counts": {"rejected": 1}}, False),
])
def test_a_committed_bulk_upsert_reaches_the_write_log_under_its_manifest(
    tmp_path: Path, logs: Path, monkeypatch: pytest.MonkeyPatch, shape: dict, logged: bool
) -> None:
    """A bulk upsert once never reached the write log, because only `outcome: committed` counted as a commit."""
    from exomem import commands, query_log, structured_collections
    from exomem import record_memory as record_memory_module

    monkeypatch.setattr(query_log, "_disabled", lambda: False)  # the suite turns local logging off
    monkeypatch.setattr(record_memory_module, "record_memory", lambda *_args, **_kwargs: dict(shape))
    monkeypatch.setattr(
        structured_collections, "resolve_collection", lambda *_args, **_kwargs: type("M", (), {"path": MANIFEST})(),
    )

    commands.op_record_memory(tmp_path, action="bulk_upsert", collection=MANIFEST, rows=[{"item": {}}], why="Log it.")

    written = (logs / "writes.jsonl").read_text(encoding="utf-8").splitlines() if (logs / "writes.jsonl").exists() else []
    paths = [json.loads(line)["written_path"] for line in written]
    assert paths == ([MANIFEST] if logged else [])


# --------------------------------------------------------------------------- #
# The skills catalogue: offers, the reads that followed them, and the skills a read skill links
# --------------------------------------------------------------------------- #

LEAD = "Knowledge Base/Skills/lead/SKILL.md"
TAIL = "Knowledge Base/Skills/tail/SKILL.md"
HOUR = 3600


@pytest.fixture
def owner() -> Iterator[None]:
    """The owner's view, which the readout reads a skill's links under."""
    with principal.library_scope():
        yield


def _skill_pair(root: Path) -> None:
    """A skill that links a second skill in its step."""
    for path, text in {
        LEAD: "---\nname: lead\ndescription: Lead a task.\n---\n\n1. Then use [[Knowledge Base/Skills/tail/SKILL]].\n",
        TAIL: "---\nname: tail\ndescription: Finish a task.\n---\n\n1. Finish.\n",
    }.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")


def _offer(root: Path, row_id: str, at: float, generation: str | None, turn_refs: tuple[str, ...] = ()) -> None:
    """One retained row that carried the catalogue `generation` and chose `turn_refs` for its turn."""
    with served_context._connect(root) as connection:  # noqa: SLF001 - the table's own writer
        connection.execute(
            "INSERT INTO served_context (id, timestamp, principal, view, map_unchanged, stance_refs, slice_refs, upkeep,"
            " skills_generation, skills_turn_refs) VALUES (?, ?, 'owner', 'maps', 0, '[]', '[]', '[]', ?, ?)",
            (row_id, at, generation, json.dumps(list(turn_refs))),
        )


def _offered(root: Path, generation: str, refs: list[str]) -> None:
    with served_context._connect(root) as connection:  # noqa: SLF001 - the table's own writer
        connection.execute("INSERT INTO catalogue_offers (generation, refs, recorded_at) VALUES (?, ?, 0)", (generation, json.dumps(refs)))


def _catalogue(root: Path, *, disabled: bool = False) -> dict:
    return method_use.report(root, served_context.sidecar_path(root), resolver_for=lambda: None, disabled=disabled)["catalogue"]


def _skill(catalogue: dict, path: str) -> dict:
    (entry,) = [entry for entry in catalogue["skills"] if entry["path"] == path]
    return entry


def test_three_name_only_offers_and_one_later_read_count_three_offers_and_one_read(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    # The catalogue names the skill without a line in all three responses; its page is read ten minutes after the last.
    _offered(vault, "gen-a", [SKILL])
    for index, at in enumerate((now - 3 * HOUR - 1200, now - 3 * HOUR - 600, now - 3 * HOUR)):
        _offer(vault, f"row-{index}", at, "gen-a")
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE), (now - 3 * HOUR + 600, SKILL)])

    entry = _skill(_catalogue(vault), SKILL)

    assert entry["offered"] == 3
    assert entry["opened"] == {"state": "observed", "count": 1}
    assert "followed" not in entry


def test_a_newer_open_offer_does_not_hide_closed_ones(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    _offered(vault, "gen-a", [SKILL])
    _offer(vault, "old", now - 3 * HOUR, "gen-a")
    _offer(vault, "new", now - 600, "gen-a")
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE)])

    entry = _skill(_catalogue(vault), SKILL)

    assert entry["opened"] == {"state": "not_observed", "count": 0}
    assert entry["offers_open"] == 1 and entry["offers_uncovered"] == 0


def test_an_offer_from_before_the_read_log_began_reads_unknown_not_absent(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    _offered(vault, "gen-a", [SKILL])
    _offer(vault, "old", now - 3 * HOUR, "gen-a")
    _log(logs, "reads.jsonl", "read_path", [(now - HOUR, ITEM_NOTE)])  # the log rotated past the offer's window

    entry = _skill(_catalogue(vault), SKILL)

    assert entry["opened"]["state"] == "unknown"
    assert entry["offers_uncovered"] == 1


def test_disabled_logs_read_every_catalogue_offer_as_unknown(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    _offered(vault, "gen-a", [SKILL])
    _offer(vault, "old", now - 3 * HOUR, "gen-a")
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE), (now - 3 * HOUR + 60, SKILL)])

    entry = _skill(_catalogue(vault, disabled=True), SKILL)

    assert entry["opened"] == {"state": "unknown", "count": None}
    assert entry["linked_opened"] == {"state": "unknown", "count": None}


def test_a_row_whose_generation_has_no_offers_row_counts_as_unrecorded(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    _offered(vault, "gen-a", [SKILL])
    _offer(vault, "recorded", now - 3 * HOUR, "gen-a")
    # Its offers row was never written; it still names the skill that its turn chose, which is recorded on the row.
    _offer(vault, "lost", now - 2 * HOUR, "gen-lost", turn_refs=(MANIFEST,))
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE)])

    catalogue = _catalogue(vault)

    assert catalogue["offers_unrecorded"] == 1
    assert _skill(catalogue, SKILL)["offered"] == 1  # the lost row is not counted as offering it, nor as offering nothing


def test_a_response_offers_a_skill_once_however_it_lists_and_chooses_it(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    _offered(vault, "gen-a", [SKILL])
    _offer(vault, "listed-and-chosen", now - 3 * HOUR, "gen-a", turn_refs=(SKILL,))
    _offer(vault, "chosen-twice", now - 2 * HOUR, None, turn_refs=(SKILL, SKILL))
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE)])

    entry = _skill(_catalogue(vault), SKILL)

    assert entry["offered"] == 2


def test_the_catalogue_joins_at_most_the_newest_rows_and_says_so(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    _offered(vault, "gen-a", [SKILL])
    with served_context._connect(vault) as connection:  # noqa: SLF001 - the table's own writer
        connection.executemany(
            "INSERT INTO served_context (id, timestamp, principal, view, map_unchanged, stance_refs, slice_refs, upkeep,"
            " skills_generation) VALUES (?, ?, 'owner', 'maps', 0, '[]', '[]', '[]', 'gen-a')",
            [(f"row-{index}", now - 3 * HOUR - index) for index in range(method_use.MAX_JOINED_ROWS + 1)],
        )

    catalogue = _catalogue(vault)

    assert catalogue["rows_joined"] == method_use.MAX_JOINED_ROWS and catalogue["rows_capped"] is True
    assert _skill(catalogue, SKILL)["offered"] == method_use.MAX_JOINED_ROWS


def test_a_linked_skill_read_after_a_catalogue_skill_read_reads_linked_opened(vault: Path, logs: Path, owner: None) -> None:
    _skill_pair(vault)
    now = time.time()
    _offered(vault, "gen-a", [LEAD])
    _offer(vault, "row", now - 3 * HOUR, "gen-a")
    first, second = now - 3 * HOUR + 300, now - 3 * HOUR + 1800
    # The linked skill is read five minutes after the first read of the lead skill, and not after its second.
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE), (first, LEAD), (first + 300, TAIL), (second, LEAD)])

    entry = _skill(_catalogue(vault), LEAD)

    assert entry["opened"] == {"state": "observed", "count": 2}
    assert entry["linked_opened"] == {"state": "observed", "count": 1}


def test_a_skill_that_links_no_skill_reports_linked_opened_unknown(vault: Path, logs: Path, owner: None) -> None:
    _skill_pair(vault)
    now = time.time()
    _offered(vault, "gen-a", [TAIL])
    _offer(vault, "row", now - 3 * HOUR, "gen-a")
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE), (now - 3 * HOUR + 300, TAIL)])

    entry = _skill(_catalogue(vault), TAIL)

    assert entry["opened"]["state"] == "observed"
    assert entry["linked_opened"] == {"state": "unknown", "count": None}


def test_the_links_of_many_read_skills_cost_one_catalogue_query(
    vault: Path, logs: Path, owner: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalogue was queried once per read skill, so the readout slowed with every skill the owner had read."""
    from test_context_catalogue import _built

    from exomem import context_catalogue

    paths = [f"Knowledge Base/Skills/chain-{index:02d}/SKILL.md" for index in range(12)]
    for index, path in enumerate(paths):
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        step = f"1. Then [[{paths[index + 1].removesuffix('.md')}]].\n" if index + 1 < len(paths) else "1. Done.\n"
        (vault / path).write_text(f"---\nname: chain-{index:02d}\ndescription: Step {index}.\n---\n\n{step}", encoding="utf-8")
    _built(vault).close()
    now = time.time()
    _offered(vault, "gen-a", paths)
    _offer(vault, "row", now - 3 * HOUR, "gen-a")
    # Every skill is read after the offer, each a minute after the skill before it, which links it.
    reads = [(now - 3 * HOUR + 300 + 60 * index, path) for index, path in enumerate(paths)]
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE), *reads])
    queries = []
    real = context_catalogue.ContextCatalogue.current_skill_rows
    monkeypatch.setattr(
        context_catalogue.ContextCatalogue, "current_skill_rows", lambda self, spellings: queries.append(spellings) or real(self, spellings),
    )

    catalogue = _catalogue(vault)

    assert len(queries) == 1
    assert _skill(catalogue, paths[0])["linked_opened"] == {"state": "observed", "count": 1}
    assert _skill(catalogue, paths[-1])["linked_opened"] == {"state": "unknown", "count": None}  # it links no skill


def test_a_served_method_skill_reports_linked_opened_as_a_catalogue_skill_does(vault: Path, logs: Path, owner: None) -> None:
    _skill_pair(vault)
    now = time.time()
    sidecar = _served(vault, now - 3 * HOUR, skill=LEAD)
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE), (now - 3 * HOUR + 300, LEAD), (now - 3 * HOUR + 600, TAIL)])

    (entry,) = method_use.report(vault, sidecar, resolver_for=lambda: None, disabled=False)["methods"]

    assert entry["linked_opened"] == {"state": "observed", "count": 1}


def test_a_write_to_a_linked_skill_is_not_followed(vault: Path, logs: Path, owner: None) -> None:
    _skill_pair(vault)
    now = time.time()
    sidecar = _served(vault, now - 3 * HOUR, skill=LEAD)
    _log(logs, "writes.jsonl", "written_path", [(now - 5 * HOUR, ITEM_NOTE), (now - 3 * HOUR + 600, TAIL)])
    _log(logs, "reads.jsonl", "read_path", [(now - 5 * HOUR, ITEM_NOTE)])

    (entry,) = method_use.report(vault, sidecar, resolver_for=lambda: None, disabled=False)["methods"]

    assert entry["destinations"] == []
    assert entry["followed"] == {"observed": 0, "not_observed": 0, "unknown": 1}


def test_rows_from_before_the_catalogue_columns_count_nothing(vault: Path, logs: Path) -> None:
    """A sidecar that a release before this one wrote has neither the columns nor the offers table."""
    _vault(vault)
    now = time.time()
    path = served_context.sidecar_path(vault)
    sidecar_store.ensure_sidecar_parent(path)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE served_context (id TEXT PRIMARY KEY, timestamp REAL NOT NULL, principal TEXT NOT NULL,"
            " view TEXT NOT NULL, session_key TEXT, map_generation TEXT, map_unchanged INTEGER NOT NULL, stance_state TEXT,"
            " stance_refs TEXT NOT NULL, slice_state TEXT, slice_refs TEXT NOT NULL, next_action_state TEXT,"
            " upkeep TEXT NOT NULL, task_context TEXT NOT NULL DEFAULT '{}', positions TEXT NOT NULL DEFAULT '{}')"
        )
        connection.execute(
            "INSERT INTO served_context (id, timestamp, principal, view, map_unchanged, stance_refs, slice_refs, upkeep,"
            " task_context) VALUES ('old', ?, 'owner', 'maps', 0, '[]', '[]', '[]', ?)",
            (now - 3 * HOUR, json.dumps({"methods": {"items": [{"ref": SKILL, "read_ref": SKILL}]}})),
        )

    before = method_use.report(vault, path, resolver_for=lambda: None, disabled=False)
    with served_context._connect(vault):  # noqa: SLF001 - the migration the next activation runs
        pass
    after = method_use.report(vault, path, resolver_for=lambda: None, disabled=False)

    for report in (before, after):
        assert report["methods"][0]["served"] == 1
        assert report["catalogue"]["skills"] == [] and report["catalogue"]["offers_unrecorded"] == 0
        assert report["catalogue"]["rows_joined"] == 0


def test_sweep_keeps_the_offers_that_a_retained_row_names_and_drops_the_rest(vault: Path) -> None:
    now = time.time()
    _offered(vault, "gen-kept", [SKILL])
    _offered(vault, "gen-expired", [SKILL])
    _offered(vault, "gen-orphan", [SKILL])
    _offer(vault, "kept", now - HOUR, "gen-kept")
    _offer(vault, "expired", now - (served_context.SERVED_CONTEXT_RETENTION_DAYS + 1) * 86400, "gen-expired")

    removed = served_context.sweep(vault, now=now)

    with closing(sqlite3.connect(served_context.sidecar_path(vault))) as connection:
        assert [row[0] for row in connection.execute("SELECT generation FROM catalogue_offers")] == ["gen-kept"]
    assert removed == 1  # the rows removed: the offers rows are not rows of the record


def test_every_reference_of_the_report_resolves_in_one_identity_census(
    vault: Path, logs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lookup once ran per reference, which grew with the vault: a reference costs no query of its own."""
    refs = []
    for index in range(6):
        identifier = str(uuid.uuid4())
        path = f"Knowledge Base/Skills/skill-{index}/SKILL.md"
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_text(
            f"---\nexomem_id: {identifier}\nname: skill-{index}\ndescription: Do {index}.\n---\n\n1. Do it.\n", encoding="utf-8",
        )
        refs.append(memory_refs.memory_ref(identifier))
    now = time.time()
    _offered(vault, "gen-a", refs[:4])
    _offer(vault, "row", now - 3 * HOUR, "gen-a", turn_refs=(refs[4],))
    sidecar = _served(vault, now - 3 * HOUR, skill=refs[5])
    censuses = []
    real = memory_refs.paths_for_ids_read_only
    monkeypatch.setattr(memory_refs, "paths_for_ids_read_only", lambda *args, **kwargs: censuses.append(args[1]) or real(*args, **kwargs))

    report = method_use.report(vault, sidecar, resolver_for=lambda: None, disabled=False)

    assert len(censuses) == 1 and len(list(censuses[0])) == 6
    assert sorted(entry["path"] for entry in report["catalogue"]["skills"]) == [
        f"Knowledge Base/Skills/skill-{index}/SKILL.md" for index in range(5)
    ]
    assert report["methods"][0]["path"] == "Knowledge Base/Skills/skill-5/SKILL.md"


def test_a_served_method_whose_ref_names_no_page_leaves_the_rest_of_the_report_standing(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    gone = memory_refs.memory_ref(str(uuid.uuid4()))
    sidecar = _served(vault, now - 3 * HOUR, skill=gone)
    _offered(vault, "gen-a", [SKILL])
    _offer(vault, "row", now - 3 * HOUR, "gen-a")

    report = method_use.report(vault, sidecar, resolver_for=lambda: None, disabled=False)

    (entry,) = report["methods"]
    assert entry["path"] is None and entry["opened"]["unknown"] == 1
    assert _skill(report["catalogue"], SKILL)["offered"] == 1


def test_the_catalogue_section_carries_its_meaning_with_every_limit(vault: Path, logs: Path) -> None:
    _vault(vault)
    _offered(vault, "gen-a", [SKILL])

    meaning = _catalogue(vault)["meaning"].lower()

    # Each limit is named by the word a reader needs to understand it, any of which a rewording may use instead.
    limits = {
        "reads come from any work on the host": ("host", "machine"),
        "offers count responses, not conversations": ("conversation",),
        "a skill can also appear under methods": ("also", "both", "each section"),
        "catalogue collections are not counted": ("collection",),
        "a named skill keeps its first reference within a generation": ("first",),
        "a skill delivered as a method contract is never read": ("contract",),
        "responses from before the release count nothing": ("release",),
    }
    missing = [limit for limit, words in limits.items() if not any(word in meaning for word in words)]
    assert missing == []


def _extension_read(root: Path, at: float, ref: str = SKILL) -> None:
    with served_context._connect(root) as connection:  # noqa: SLF001 - the table's own writer
        connection.execute(
            "INSERT INTO skill_invocations (id, timestamp, principal, view, ref) VALUES (?, ?, 'owner', 'maps', ?)",
            (f"read-{at}", at, ref),
        )


def _extension(root: Path) -> dict:
    return method_use.report(root, served_context.sidecar_path(root), resolver_for=lambda: None, disabled=False)["extension_reads"]


def test_each_extension_read_of_a_skill_counts_once_as_an_extension_read(vault: Path, logs: Path) -> None:
    _vault(vault)
    now = time.time()
    _extension_read(vault, now - 600)
    _extension_read(vault, now - 300)

    (entry,) = _extension(vault)["skills"]

    assert (entry["path"], entry["extension_reads"]) == (SKILL, 2)


def test_an_extension_read_past_the_retention_is_swept(vault: Path, logs: Path) -> None:
    now = time.time()
    _extension_read(vault, now - (served_context.SERVED_CONTEXT_RETENTION_DAYS + 1) * 86400, "old")
    _extension_read(vault, now - 60, "recent")
    served_context.sweep(vault, now=now)

    refs = [entry["ref"] for entry in _extension(vault)["skills"]]

    assert refs == ["recent"]


def test_a_sidecar_from_before_the_release_reports_no_extension_reads(vault: Path, logs: Path) -> None:
    _vault(vault)
    sidecar = _served(vault, time.time() - 3 * HOUR)
    with closing(sqlite3.connect(sidecar)) as connection, connection:
        connection.execute("DROP TABLE skill_invocations")

    report = method_use.report(vault, sidecar, resolver_for=lambda: None, disabled=False)

    assert report["extension_reads"]["skills"] == []


def test_the_extension_section_says_what_the_service_cannot_see(vault: Path, logs: Path) -> None:
    _extension_read(vault, time.time())

    meaning = _extension(vault)["meaning"].lower()

    # Each limit is named by the words a reader needs, any of which a rewording may use instead.
    limits = {
        "a client's own skills are invisible": ("own skill folder", "client's own"),
        "a cached copy is invisible": ("cached",),
        "a read is not a use": ("not a use", "reads track uses"),
        "no key reaches both a recall and a read": ("no key",),
    }
    missing = [limit for limit, words in limits.items() if not any(word in meaning for word in words)]
    assert missing == []
