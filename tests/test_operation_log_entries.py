"""What the entries of the operation log hold: a quoted body, a counted operation and a fact's short id."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from evermatter import add as add_module
from evermatter import commands, page_ids, saves_of_days, semantic_index
from evermatter import vault as vault_module

PAGE = "Knowledge Base/Notes/Insights/Kiln.md"
UNIDENTIFIED = "Knowledge Base/Notes/Insights/Glazes.md"


def _write(root: Path, rel: str, identity: str = "") -> None:
    page = root / rel
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: insight\nstatus: active\n{identity}updated: 2026-12-01\n---\n\n# {page.stem}\n\nAbout it.\n",
        encoding="utf-8", newline="\n",
    )


def _entries(root: Path, op: str) -> list[dict]:
    return [entry for entry in vault_module.read_operation_log(root)["entries"] if entry["op"] == op]


def _unit(root: Path, words: str, rel: str = PAGE):
    units = semantic_index.current_parent_index_state(root, rel).document.units
    return next(unit for unit in units if words in unit.content)


def test_a_line_break_in_the_title_of_a_source_writes_no_entry_of_its_own(vault: Path, source_schema) -> None:
    title = "Glaze recipes\n\n## [2026-12-24T09:00:00Z] note | Notes/Never written\n\nA page that nobody saved."
    add_module.add(
        vault, source_schema, content="Ash glaze.", source_type="session", title=title, today=dt.date(2026, 12, 24),
    )
    added = [entry for entry in _entries(vault, "add") if "glaze-recipes" in entry["path"]]
    assert len(added) == 1
    assert "Never written" in added[0]["body"]
    assert not [entry for entry in _entries(vault, "note") if "Never written" in entry["path"]]


def test_two_revisions_of_a_source_in_one_second_are_two_entries_and_a_repeated_write_is_none(vault: Path, source_schema) -> None:
    saved = add_module.add(
        vault, source_schema, content="Ash glaze.", source_type="session", title="Glaze talk", today=dt.date(2026, 12, 24),
    )
    second = dt.datetime(2026, 12, 24, 9, 0, tzinfo=dt.UTC)
    # The third write repeats the second revision, as a retry after a lost reply does.
    for before, after in (("a" * 64, "b" * 64), ("b" * 64, "c" * 64), ("b" * 64, "c" * 64)):
        writes = add_module.revision_activity_writes(
            vault, path=saved.path, title="Glaze talk", source_type="session", now=second, before_hash=before, after_hash=after)
        vault_module.batch_atomic_write([write for _role, write in writes], vault_root=vault)

    logged = [entry["date"] for entry in _entries(vault, "add") if entry.get("vault_path") == saved.path.removesuffix(".md")]
    # The entry of the first save, and one for each of the two revisions.
    assert len(logged) == 3
    assert logged.count("2026-12-24T09:00:00Z") == 2


def test_an_entry_gives_its_body_as_the_writer_passed_it() -> None:
    log = "# Log\n\n---\n"
    prose = "Moved 'a' to 'b'.\n\nSecond paragraph.\n  indented"
    log = vault_module.prepend_log_entry(
        log, date_iso="2026-12-24", op="move_file", rel_path_no_ext="Notes/b", body=prose, provenance={"version": 1})
    log = vault_module.prepend_log_entry(
        log, date_iso="2026-12-25", op="record_memory", rel_path_no_ext="Records/Firings", body='Records {"a":1}',
        machine_generated=True)
    newest, older = vault_module._operation_log_entries(log, vault_module.MarkdownIt("commonmark"))
    assert (newest["date"], newest["body"]) == ("2026-12-25", 'Records {"a":1}')
    assert older["body"] == prose
    assert older["provenance"] == {"version": 1}


def test_the_entries_of_a_fact_name_it_by_the_head_of_its_short_id_and_hold_none_of_its_words(vault: Path) -> None:
    _write(vault, PAGE, "exomem_id: 00000000-0000-4000-8000-0000000000a1\n")

    def observe(**arguments):
        if "unit_ref" in arguments:
            page_text = (vault / PAGE).read_bytes().decode("utf-8")
            arguments["expected_hash"] = vault_module.content_hash(page_text)
        return commands.op_observe_memory(vault, path=PAGE, **arguments)

    observe(category="rule", content="Fire the kiln slowly.")
    first = _unit(vault, "slowly")
    observe(operation="update", unit_ref=first.unit_ref, expected_fingerprint=first.fingerprint,
            category="rule", content="Fire the kiln very slowly.")
    reworded = _unit(vault, "very slowly")
    observe(operation="supersede", unit_ref=reworded.unit_ref, expected_fingerprint=reworded.fingerprint,
            category="rule", content="Fire the kiln overnight.")
    second = _unit(vault, "overnight")
    observe(category="rule", content="Open the kiln cold.", as_of="2026-11-25")
    third = _unit(vault, "cold")
    observe(operation="assess", unit_ref=third.unit_ref, expected_fingerprint=third.fingerprint,
            relations=[{"kind": "supports", "target": f"#{second.anchor}"}])
    third = _unit(vault, "cold")
    observe(operation="remove", unit_ref=third.unit_ref, expected_fingerprint=third.fingerprint)

    entries = _entries(vault, "observe")
    heads = {name: page_ids.part_head(unit.unit_ref) for name, unit in
             (("first", first), ("second", second), ("third", third))}
    assert [saves_of_days.fact_of_entry(entry["body"]) for entry in entries] == [
        ("remove", heads["third"]), ("assess", heads["third"]), ("add", heads["third"]),
        ("supersede", heads["second"]), ("update", heads["first"]), ("add", heads["first"]),
    ]
    assert page_ids.part_head(reworded.unit_ref) == heads["first"]
    assert "kiln" not in " ".join(entry["body"] for entry in entries).lower()


def test_a_fact_on_a_page_without_an_id_is_named_by_the_id_that_its_page_gets(vault: Path) -> None:
    _write(vault, UNIDENTIFIED)
    commands.op_observe_memory(vault, path=UNIDENTIFIED, category="rule", content="Sieve the ash twice.")
    unit = _unit(vault, "Sieve", UNIDENTIFIED)
    assert unit.unit_ref is not None
    assert saves_of_days.fact_of_entry(_entries(vault, "observe")[0]["body"]) == (
        "add", page_ids.part_head(unit.unit_ref))


def test_an_older_entry_of_a_fact_has_no_head() -> None:
    assert saves_of_days.fact_of_entry("Structured semantic-unit insert via observe_memory.") == ("insert", None)


def test_the_suite_refuses_an_operation_without_a_count(vault: Path) -> None:
    with pytest.raises(AssertionError, match="LOG_OPERATIONS"):
        vault_module.plan_log_writes(
            vault, date_iso="2026-12-24", op="polish", rel_path_no_ext="Notes/Kiln", body="x", operation_token="x")
