"""Task 6.9 -- bounded current-state Records lookup.

`working_set_state.current_state_for` resolves the newest Records observation
for a stateful anchor, Records first. That lookup must do bounded work: it
must never govern more than the one (or `limit`) row it actually returns, and
it must never build link governance's vault-wide candidate index to do it --
`working_set_state.py` asks for this through `late_link_projection=True`
(record_governance.query_collection / record_formats.query_collection); it
never narrows which fields it asks for, so a Records collection keeps
exactly its base-code semantic reach here, just done in bounded work. A
query that genuinely asks for a link field, or one whose row selection
cannot be proven link-independent, keeps full eager link governance
unaffected -- that half of the contract (and the disclosure regressions) is
covered in test_record_governance.py.
"""

from __future__ import annotations

import datetime
from dataclasses import replace
from pathlib import Path

import pytest
from record_fixtures import copy_vehicle_maintenance_fixture

from evermatter import (
    context_refs,
    record_governance,
    vault,
    working_set_resolve,
    working_set_state,
)
from evermatter import structured_collections as collections


def _anchor(manifest: collections.CollectionManifest) -> working_set_resolve.ResolvedAnchor:
    """An anchor that claims `manifest` directly, through its own path."""
    return working_set_resolve.ResolvedAnchor(
        anchor_id=manifest.collection_id,
        path=manifest.path,
        ref=manifest.path,
        title=manifest.title,
        kind="resource",
        lifecycle="active",
        status="resolved",
        evidence=(),
        categories=(),
        neighbourhood=frozenset(),
    )


def _write_item(path: Path, **fields: object) -> None:
    """Write one markdown-item record, matching the real Records file shape.

    A bare-title wikilink or a memory reference is quoted, exactly as the
    checked-in vehicle-maintenance fixture quotes its own link fields;
    everything else is written unquoted.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["---"]
    for key, value in fields.items():
        if isinstance(value, str) and (
            value.startswith("[[") or value.startswith("exomem://")
        ):
            lines.append(f'{key}: "{value}"')
        else:
            lines.append(f"{key}: {value}")
    lines.append("---")
    lines.append("")
    lines.append("Generated for a bounded current-state test.\n")
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_collection(root: Path, name: str, exomem_id: str, fields_yaml: str) -> Path:
    """A minimal Records collection, written like real manifests elsewhere."""
    coll_dir = root / "Knowledge Base" / "Records" / name
    coll_dir.mkdir(parents=True)
    (coll_dir / "_collection.md").write_text(
        "---\n"
        "type: collection\n"
        f"exomem_id: {exomem_id}\n"
        f"title: {name}\n"
        "semantic_profile: records\n"
        "collection_version: 1\n"
        "schema_version: 1\n"
        "lifecycle: active\n"
        "storage:\n"
        "  strategy: markdown-items\n"
        "  source: Items\n"
        "  format_version: 1\n"
        "item_schema:\n"
        f"{fields_yaml}"
        "---\n\n"
        f"{name} fixture.\n",
        encoding="utf-8",
    )
    (coll_dir / "Items").mkdir()
    return coll_dir


def test_current_state_never_scans_the_vault_for_an_unrelated_link_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1: the newest observation carries an unrelated bare-title link field
    and an unrelated memory-reference link field. Resolving current state
    must still succeed, and must never build link governance's vault-wide
    candidate index.
    """
    fixture = copy_vehicle_maintenance_fixture(tmp_path)
    manifest = collections.load_manifest(tmp_path, fixture / "_collection.md")
    _write_item(
        fixture / "Events" / "2026-07-15-bare-title.md",
        type="record",
        collection_id=manifest.collection_id,
        record_id="99999999-9999-4999-8999-999999999999",
        schema_version=1,
        occurred_on="2026-07-15",
        asset="[[Vehicle]]",
        receipt="exomem://memory/22222222-2222-4222-8222-222222222222",
        status="completed",
    )

    walks = 0
    real_walk = vault.walk_vault_md

    def counting_walk(root: Path) -> object:
        nonlocal walks
        walks += 1
        return real_walk(root)

    monkeypatch.setattr(vault, "walk_vault_md", counting_walk)

    entries = working_set_state.current_state_for(tmp_path, anchors=(_anchor(manifest),))

    assert walks == 0, "current-state lookup must not scan the vault for a link field it never asked for"
    assert entries, "the newest Records observation must still surface"
    entry = entries[0]
    assert entry["source"] == "records"
    assert entry["path"] == manifest.path
    assert entry["as_of"] == "2026-07-15"
    assert "completed" in entry["statement"]
    assert "Vehicle" not in entry["statement"]
    assert not any(f"{scheme}://memory" in entry["statement"] for scheme in context_refs.SCHEMES)


def test_profile_state_carries_its_source_path(tmp_path: Path) -> None:
    from types import SimpleNamespace

    path = "Knowledge Base/Products/Cargo Sled.md"
    _write_item(tmp_path / path, type="note", state="in storage", updated="2026-09-10")
    entries = working_set_state.current_state_for(
        tmp_path, anchors=(SimpleNamespace(kind="resource", path=path, ref=path),),
    )

    assert entries[0]["source"] == "profile"
    assert entries[0]["path"] == path


def test_current_state_governs_exactly_the_returned_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2: with many records in the claiming collection, link governance's
    per-record projector runs exactly once per returned row (limit=1) --
    never zero (that would only prove it was bypassed, not bounded) and
    never once per stored record.
    """
    fixture = copy_vehicle_maintenance_fixture(tmp_path)
    manifest = collections.load_manifest(tmp_path, fixture / "_collection.md")
    total = 60
    start = datetime.date(2026, 1, 1)
    for index in range(total):
        occurred_on = (start + datetime.timedelta(days=index)).isoformat()
        _write_item(
            fixture / "Events" / "bulk" / f"{occurred_on}-bulk.md",
            type="record",
            collection_id=manifest.collection_id,
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-{index:012d}",
            schema_version=1,
            occurred_on=occurred_on,
            asset="[[Assets/Vehicle]]",
            status="completed",
        )

    calls = 0
    real_call = record_governance._LinkProjector.__call__

    def counting_call(self: object, values: object) -> object:
        nonlocal calls
        calls += 1
        return real_call(self, values)

    monkeypatch.setattr(record_governance._LinkProjector, "__call__", counting_call)

    entries = working_set_state.current_state_for(tmp_path, anchors=(_anchor(manifest),))

    assert entries and entries[0]["source"] == "records"
    assert calls == 1, f"expected link governance run exactly once (limit=1), got {calls} calls"


def test_current_state_still_reports_a_path_shaped_link_state_field(tmp_path: Path) -> None:
    """M4a: `location` is a link field and one of `_STATE_FIELDS`. A
    path-shaped target needs no candidate index and must still resolve and
    be reported, exactly as on base.
    """
    coll_dir = _write_collection(
        tmp_path,
        "places",
        "11111111-2222-4333-8444-555555555555",
        "  natural_key: [observed_on, location]\n"
        "  fields:\n"
        "    observed_on:\n"
        "      type: date\n"
        "      required: true\n"
        "    location:\n"
        "      type: link\n"
        "      required: true\n",
    )
    garage = tmp_path / "Knowledge Base" / "Places" / "Garage.md"
    garage.parent.mkdir(parents=True)
    garage.write_text("# Garage\n", encoding="utf-8")
    _write_item(
        coll_dir / "Items" / "2026-07-20-a.md",
        type="record",
        collection_id="11111111-2222-4333-8444-555555555555",
        record_id="11111111-1111-4111-8111-111111111111",
        schema_version=1,
        observed_on="2026-07-20",
        location="[[Places/Garage]]",
    )
    manifest = collections.load_manifest(tmp_path, coll_dir / "_collection.md")

    entries = working_set_state.current_state_for(tmp_path, anchors=(_anchor(manifest),))

    assert entries and entries[0]["source"] == "records"
    assert entries[0]["statement"] == "location: [[Places/Garage]]"


def test_current_state_falls_through_a_bare_title_link_to_a_truthful_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M4b: `location` (a `_STATE_FIELDS` name) is a bare-title link that
    cannot resolve without a cold candidate-index build. Current state must
    not disclose it, must not scan the vault, and must still report a
    truthful statement built from the record's other (scalar) fields.
    """
    coll_dir = _write_collection(
        tmp_path,
        "bare-places",
        "22222222-3333-4444-8555-666666666666",
        "  natural_key: [observed_on, location]\n"
        "  fields:\n"
        "    observed_on:\n"
        "      type: date\n"
        "      required: true\n"
        "    location:\n"
        "      type: link\n"
        "      required: true\n"
        "    provider:\n"
        "      type: string\n",
    )
    _write_item(
        coll_dir / "Items" / "2026-07-20-a.md",
        type="record",
        collection_id="22222222-3333-4444-8555-666666666666",
        record_id="11111111-1111-4111-8111-111111111111",
        schema_version=1,
        observed_on="2026-07-20",
        location="[[Garage]]",
        provider="Northside Garage",
    )
    manifest = collections.load_manifest(tmp_path, coll_dir / "_collection.md")

    walks = 0
    real_walk = vault.walk_vault_md

    def counting_walk(root: Path) -> object:
        nonlocal walks
        walks += 1
        return real_walk(root)

    monkeypatch.setattr(vault, "walk_vault_md", counting_walk)

    entries = working_set_state.current_state_for(tmp_path, anchors=(_anchor(manifest),))

    assert walks == 0
    assert entries and entries[0]["source"] == "records"
    statement = entries[0]["statement"]
    assert "Garage" not in statement.replace("Northside Garage", "")
    assert "provider: Northside Garage" in statement


def test_current_state_reports_an_all_link_schema_when_its_link_resolves(tmp_path: Path) -> None:
    """M4c: every declared field is a link (no scalar field at all). Base
    code never special-cases this; a resolving path-shaped link must still
    produce a Records-sourced entry.
    """
    coll_dir = _write_collection(
        tmp_path,
        "all-link",
        "33333333-4444-4555-8666-777777777777",
        "  natural_key: [asset]\n  fields:\n    asset:\n      type: link\n      required: true\n",
    )
    (tmp_path / "Knowledge Base" / "Assets").mkdir(parents=True, exist_ok=True)
    (tmp_path / "Knowledge Base" / "Assets" / "Vehicle.md").write_text("# Vehicle\n", encoding="utf-8")
    _write_item(
        coll_dir / "Items" / "a.md",
        type="record",
        collection_id="33333333-4444-4555-8666-777777777777",
        record_id="22222222-2222-4222-8222-222222222222",
        schema_version=1,
        asset="[[Assets/Vehicle]]",
    )
    manifest = collections.load_manifest(tmp_path, coll_dir / "_collection.md")

    entries = working_set_state.current_state_for(tmp_path, anchors=(_anchor(manifest),))

    assert entries and entries[0]["source"] == "records"
    assert entries[0]["statement"] == "one row of the list · asset: [[Assets/Vehicle]]"


@pytest.mark.parametrize(("day_type", "statement"), [
    # One date field in the schema is the list's day, whatever its name: the newest row is read.
    ("date", "code: a · day: 2026-05-09"),
    # No date field: the row read is one of the list's, not its newest.
    ("string", f"{working_set_state.UNORDERED_ROW} · code: "),
])
def test_a_list_takes_its_day_from_its_own_schema(tmp_path: Path, day_type: str, statement: str) -> None:
    coll = _write_collection(
        tmp_path, "Log", "12345678-1234-4234-8234-123456789012",
        "  natural_key: [code]\n"
        "  fields:\n"
        "    code: {type: string, required: true}\n"
        f"    day: {{type: {day_type}}}\n",
    )
    for number, (code, day) in enumerate((("z", "2026-05-01"), ("a", "2026-05-09"))):
        _write_item(
            coll / "Items" / f"{code}.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-00000000000{number}", schema_version=1, code=code, day=day,
        )
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")

    entry = working_set_state._from_records(tmp_path, _anchor(manifest), [manifest], purpose=None)

    assert entry is not None
    assert entry["statement"].startswith(statement)



@pytest.mark.parametrize("last_subject", ["Kiln shelf", "Kiln shelf cover", "Tent"])
def test_a_claimed_list_gives_a_thing_only_a_row_that_names_it(tmp_path: Path, last_subject: str) -> None:
    """The newest row of a shared list was given to every thing the list claims, with its place and date."""
    coll = _write_collection(
        tmp_path, "Places", "12345678-1234-4234-8234-123456789012",
        "  natural_key: [item, seen_on]\n"
        "  fields:\n"
        "    item: {type: string, required: true}\n"
        "    seen_on: {type: date, required: true}\n"
        "    location: {type: string}\n"
        "claims:\n  terms: [kiln, shelf]\n",
    )
    for number, (item, day, location) in enumerate(
        (("Kiln shelf", "2026-03-01", "garage"), (last_subject, "2026-05-01", "attic"))
    ):
        _write_item(
            coll / "Items" / f"{day}.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-{number:012d}", schema_version=1, item=item, seen_on=day,
            location=location,
        )
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")
    anchor = replace(_anchor(manifest), path="Knowledge Base/Products/kiln-shelf.md", title="Kiln shelf")

    entry = working_set_state._from_records(
        tmp_path, anchor, [manifest], purpose=None, date_fields=("seen_on",), state_fields=("location",),
    )

    about_it = last_subject == "Kiln shelf"
    assert entry is not None
    assert (entry["as_of"], entry["statement"]) == (
        ("2026-05-01", "location: attic") if about_it else ("2026-03-01", "location: garage")
    )


def test_a_collections_own_state_says_whose_row_it_is(tmp_path: Path) -> None:
    coll = _write_collection(
        tmp_path, "Places", "12345678-1234-4234-8234-123456789012",
        "  natural_key: [item, seen_on]\n"
        "  fields:\n"
        "    item: {type: string, required: true}\n"
        "    seen_on: {type: date, required: true}\n"
        "    location: {type: string}\n",
    )
    for number, item, seen_on, location in ((1, "Lamp", "2026-04-01", "shed"), (2, "Tent", "2026-05-01", "attic")):
        _write_item(
            coll / "Items" / f"{seen_on}.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-{number:012d}", schema_version=1, item=item, seen_on=seen_on,
            location=location,
        )
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")

    entry = working_set_state._from_records(
        tmp_path, _anchor(manifest), [manifest], purpose=None, date_fields=("seen_on",), state_fields=("location",),
    )

    assert entry is not None and entry["statement"] == "item: Tent · location: attic"


LOG_ID = "12345678-1234-4234-8234-123456789012"
LOG_FIELDS = (
    "  natural_key: [item, seen_on]\n"
    "  fields:\n"
    "    item: {type: string, required: true}\n"
    "    seen_on: {type: date, required: true}\n"
    "    status: {type: string}\n"
)


@pytest.mark.parametrize(("title", "items", "said"), [
    ("Repairs", ["loft-boiler"], False),
    ("Loft boiler log", ["Loft boiler", "loft-boiler"], False),
    # Another thing has rows too, so the newest one could be read as that thing's.
    ("Loft boiler log", ["cellar-boiler", "loft-boiler"], True),
    # An older row that is not read may be about another thing.
    ("Loft boiler log", ["cellar-boiler", *["loft-boiler"] * 2], True),
    # The title does not tell which boiler.
    ("Boiler log", ["loft-boiler", "loft-boiler"], True),
])
def test_a_list_about_one_thing_does_not_say_whose_row_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, title: str, items: list[str], said: bool,
) -> None:
    monkeypatch.setattr(working_set_state, "_SUBJECT_ROWS", 2)
    coll = _write_collection(tmp_path, title, LOG_ID, LOG_FIELDS)
    for at, item in enumerate(items, 1):
        _write_item(
            coll / "Items" / f"r{at}.md", type="record", collection_id=LOG_ID, schema_version=1, item=item,
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-{at:012d}", status=f"locked out {at}",
            seen_on=f"2026-{at // 28 + 1:02d}-{at % 28 + 1:02d}",
        )
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")

    entry = working_set_state._from_records(tmp_path, _anchor(manifest), [manifest], purpose=None, date_fields=("seen_on",))

    assert entry is not None
    assert entry["statement"] == (f"item: {items[-1]} · " if said else "") + f"status: locked out {len(items)}"


def test_a_field_the_collection_declares_for_nothing_gives_no_state(tmp_path: Path) -> None:
    """A value that only mentions the thing, as a note of where something else stands, is not its row."""
    coll = _write_collection(
        tmp_path, "Places", "12345678-1234-4234-8234-123456789012",
        "  natural_key: [code]\n"
        "  fields:\n"
        "    code: {type: string, required: true}\n"
        "    seen_on: {type: date, required: true}\n"
        "    near: {type: string}\n"
        "    location: {type: string}\n"
        "claims:\n  terms: [kiln, shelf]\n",
    )
    _write_item(
        coll / "Items" / "2026-05-01.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
        record_id="aaaaaaaa-aaaa-4aaa-8aaa-000000000001", schema_version=1, code="q", seen_on="2026-05-01",
        near="Kiln shelf", location="attic",
    )
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")
    anchor = replace(_anchor(manifest), path="Knowledge Base/Products/kiln-shelf.md", title="Kiln shelf")

    entry = working_set_state._from_records(
        tmp_path, anchor, [manifest], purpose=None, date_fields=("seen_on",), state_fields=("location",),
    )

    assert entry is working_set_state._UNSCOPED


def test_an_untied_row_lets_no_older_page_state_pass_for_current(tmp_path: Path) -> None:
    """The list speaks of the shelf in a field it declares for nothing, and the page still says where it was."""
    coll = _write_collection(
        tmp_path, "Places", "12345678-1234-4234-8234-123456789012",
        "  natural_key: [code]\n"
        "  fields:\n"
        "    code: {type: string, required: true}\n"
        "    seen_on: {type: date, required: true}\n"
        "    thing: {type: string}\n"
        "    location: {type: string}\n"
        "claims:\n  terms: [kiln, shelf]\n",
    )
    _write_item(
        coll / "Items" / "2026-05-01.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
        record_id="aaaaaaaa-aaaa-4aaa-8aaa-000000000001", schema_version=1, code="q", seen_on="2026-05-01",
        thing="Kiln shelf", location="attic",
    )
    page = tmp_path / "Knowledge Base" / "Products" / "kiln-shelf.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntype: resource\nlocation: cellar\nupdated: 2026-01-01\n---\n\n# Kiln shelf\n", encoding="utf-8")
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")
    anchor = replace(_anchor(manifest), path="Knowledge Base/Products/kiln-shelf.md", title="Kiln shelf")

    entries = working_set_state.current_state_for(
        tmp_path, anchors=[anchor], date_fields=("seen_on",), state_fields=("location",),
    )

    assert entries == ()


def test_a_list_longer_than_the_rows_read_lets_no_older_page_state_pass(tmp_path: Path, monkeypatch) -> None:
    """The thing's latest row may be further back than was read, so the page's location is not known to hold."""
    coll = _write_collection(
        tmp_path, "Places", "12345678-1234-4234-8234-123456789012",
        "  natural_key: [item, seen_on]\n"
        "  fields:\n"
        "    item: {type: string, required: true}\n"
        "    seen_on: {type: date, required: true}\n"
        "    location: {type: string}\n"
        "claims:\n  terms: [kiln, shelf]\n",
    )
    for number, (item, seen_on) in enumerate((("Kiln shelf", "2026-04-01"), ("Tent", "2026-05-01")), start=1):
        _write_item(
            coll / "Items" / f"{seen_on}.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-00000000000{number}", schema_version=1, item=item, seen_on=seen_on,
            location="attic",
        )
    page = tmp_path / "Knowledge Base" / "Products" / "kiln-shelf.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntype: resource\nlocation: cellar\nupdated: 2026-01-01\n---\n\n# Kiln shelf\n", encoding="utf-8")
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")
    anchor = replace(_anchor(manifest), path="Knowledge Base/Products/kiln-shelf.md", title="Kiln shelf")
    monkeypatch.setattr(working_set_state, "_SUBJECT_ROWS", 1)

    entries = working_set_state.current_state_for(
        tmp_path, anchors=[anchor], date_fields=("seen_on",), state_fields=("location",),
    )

    assert entries == ()


def _boiler(root: Path, *items: str) -> tuple[Path, object]:
    """A page that says it is active, and a list that claims the thing, with one dated row per item, oldest first."""
    coll = _write_collection(root, "Repairs", LOG_ID, f"{LOG_FIELDS}claims:\n  terms: [loft, boiler]\n")
    (coll / "Items").mkdir(exist_ok=True)
    for number, item in enumerate(items, start=1):
        _write_item(
            coll / "Items" / f"r{number}.md", type="record", collection_id=LOG_ID,
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-{number:012d}", schema_version=1, item=item, seen_on=f"2026-05-0{number}",
            status=f"locked out {number}",
        )
    page = root / "Knowledge Base" / "Systems" / "loft-boiler-page.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntype: resource\nstatus: active\nupdated: 2026-12-30\n---\n\n# Loft boiler\n", encoding="utf-8")
    manifest = collections.load_manifest(root, coll / "_collection.md")
    anchor = replace(_anchor(manifest), path="Knowledge Base/Systems/loft-boiler-page.md", title="Loft boiler")
    return coll, anchor


def _states(root: Path, anchor: object) -> list[tuple[str, str]]:
    return [
        (entry["source"], entry["statement"]) for entry in
        working_set_state.current_state_for(root, anchors=[anchor], date_fields=("seen_on",), state_fields=("status",))
    ]


@pytest.mark.parametrize("item", ["loft-boiler", "Loft boiler", "LOFT-BOILER", "loft_boiler", "[[Systems/loft-boiler]]"])
def test_a_key_with_hyphens_names_the_thing_of_that_title(tmp_path: Path, item: str) -> None:
    """Such a key tied no row, so the page's own "active" passed for the state of a thing that is locked out."""
    _coll, anchor = _boiler(tmp_path, item, "garden-pump")
    assert _states(tmp_path, anchor) == [("records", "status: locked out 1")]
    hyphened = replace(anchor, title="Loft-boiler")
    assert _states(tmp_path, hyphened) == [("records", "status: locked out 1")]


@pytest.mark.parametrize("items", [("boiler",), ("loft-boiler-cover",), ("garden-pump",), ()])
def test_a_page_does_not_speak_for_a_thing_that_a_list_claims_and_does_not_name(
    tmp_path: Path, items: tuple[str, ...],
) -> None:
    """Nothing shows that the list and the page agree, so neither gives a current state."""
    _coll, anchor = _boiler(tmp_path, *items)
    assert _states(tmp_path, anchor) == []


def test_a_list_that_cannot_be_read_now_leaves_the_page_to_speak_only_where_the_list_is_withheld(tmp_path: Path) -> None:
    from test_governance_egress import _external, write_rule, write_scope

    from evermatter.governance.principal import owner_principal, request_scope

    coll, anchor = _boiler(tmp_path, "loft-boiler")
    (coll / "Items" / "r1.md").write_text("---\nitem: [loft\n---\n", encoding="utf-8")
    with request_scope(owner_principal(surface="mcp")):
        assert _states(tmp_path, anchor) == []
    # To a caller who may not see the list, it is as if there were none, readable or not.
    write_scope(tmp_path, paths="Records/Repairs/**")
    write_rule(tmp_path, ceiling=0)
    with request_scope(_external()):
        withheld = _states(tmp_path, anchor)
    for path in sorted(coll.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    with request_scope(_external()):
        assert withheld == _states(tmp_path, anchor) == [("profile", "status: active")]


@pytest.mark.parametrize("natural_key", ["[side_a, side_b, seen_on]", "[side_b, side_a, seen_on]"])
def test_a_key_of_two_things_ties_a_row_to_neither(tmp_path: Path, natural_key: str) -> None:
    """The location is one side's, and the other was only the pattern: the key does not say which."""
    coll = _write_collection(
        tmp_path, "Places", "12345678-1234-4234-8234-123456789012",
        f"  natural_key: {natural_key}\n"
        "  fields:\n"
        "    side_a: {type: string, required: true}\n"
        "    side_b: {type: string, required: true}\n"
        "    seen_on: {type: date, required: true}\n"
        "    location: {type: string}\n"
        "claims:\n  terms: [kiln, shelf, tent, cover]\n",
    )
    _write_item(
        coll / "Items" / "2026-05-01.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
        record_id="aaaaaaaa-aaaa-4aaa-8aaa-000000000001", schema_version=1, side_a="Kiln shelf", side_b="Tent cover",
        seen_on="2026-05-01", location="attic",
    )
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")
    for title in ("Kiln shelf", "Tent cover"):
        anchor = replace(_anchor(manifest), path=f"Knowledge Base/Products/{title}.md", title=title)

        entry = working_set_state._from_records(
            tmp_path, anchor, [manifest], purpose=None, date_fields=("seen_on",), state_fields=("location",),
        )

        assert entry is working_set_state._UNSCOPED


def test_a_newer_row_with_no_readable_subject_lets_no_older_row_pass(tmp_path: Path) -> None:
    coll = _write_collection(
        tmp_path, "Places", "12345678-1234-4234-8234-123456789012",
        "  natural_key: [code]\n"
        "  fields:\n"
        "    code: {type: string, required: true}\n"
        "    item: {type: string}\n"
        "    seen_on: {type: date, required: true}\n"
        "    location: {type: string}\n"
        "claims:\n  terms: [kiln, shelf]\n"
        "item_presentation:\n  version: 1\n  title: {field: item}\n",
    )
    _write_item(
        coll / "Items" / "2026-04-01.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
        record_id="aaaaaaaa-aaaa-4aaa-8aaa-000000000001", schema_version=1, code="q", item="Kiln shelf",
        seen_on="2026-04-01", location="attic",
    )
    _write_item(
        coll / "Items" / "2026-05-01.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
        record_id="aaaaaaaa-aaaa-4aaa-8aaa-000000000002", schema_version=1, code="r", seen_on="2026-05-01",
        location="cellar",
    )
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")
    anchor = replace(_anchor(manifest), path="Knowledge Base/Products/kiln-shelf.md", title="Kiln shelf")

    entry = working_set_state._from_records(
        tmp_path, anchor, [manifest], purpose=None, date_fields=("seen_on",), state_fields=("location",),
    )

    assert manifest.item_presentation is not None and entry is working_set_state._UNSCOPED


def test_a_collections_own_state_is_led_by_its_declared_key(tmp_path: Path) -> None:
    coll = _write_collection(
        tmp_path, "Places", "12345678-1234-4234-8234-123456789012",
        "  natural_key: [code]\n"
        "  fields:\n"
        "    code: {type: string, required: true}\n"
        "    thing: {type: string}\n"
        "    seen_on: {type: date, required: true}\n"
        "    location: {type: string}\n",
    )
    for number, code, thing, seen_on, location in (
        (1, "p", "Lamp", "2026-04-01", "shed"), (2, "q", "Tent", "2026-05-01", "attic"),
    ):
        _write_item(
            coll / "Items" / f"{seen_on}.md", type="record", collection_id="12345678-1234-4234-8234-123456789012",
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-{number:012d}", schema_version=1, code=code, thing=thing,
            seen_on=seen_on, location=location,
        )
    manifest = collections.load_manifest(tmp_path, coll / "_collection.md")

    entry = working_set_state._from_records(
        tmp_path, _anchor(manifest), [manifest], purpose=None, date_fields=("seen_on",), state_fields=("location",),
    )

    assert entry is not None and entry["statement"] == "code: q · location: attic"
