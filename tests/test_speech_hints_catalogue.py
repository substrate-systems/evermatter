"""Speech hint terms: vocabularies, the name catalogue and claim-time ranking.

A Records collection may declare `speech_hints` and become a term vocabulary; the serving process publishes
one catalogue snapshot the worker resolves at claim. Every candidate except the recording's own terms passes
the disclosure rule against the recording; withheld names are counted, never named. The recording's own
declaration is tested in `tests/test_speech_hints_request.py`.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from test_collection_store_s1_gate import LATER
from test_collection_store_service import CID, call
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import manifest_path, manifest_text

from evermatter import (
    commands,
    freshness,
    media_jobs,
    media_models,
    preserve,
    speech_hints,
    speech_hints_catalogue,
    structured_collections,
)
from evermatter.cli_ops import OpError
from evermatter.epistemic_graph import EpistemicGraphIndex
from evermatter.governance import egress
from evermatter.governance import policy as governance_policy
from evermatter.query_engine import runtime as query_runtime
from evermatter.vault import parse_frontmatter

WHY = "testing speech hints"


def _switch_layers(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, **switches: bool
) -> None:
    """Set `speech.hints.layers` in the shipped hints policy as the evaluation writes it."""
    shipped = media_models.model_spec

    def patched(kind: str) -> dict:
        spec = shipped(kind)
        if kind == "speech":
            layers = {**spec["hints"].get("layers", {}), **switches}
            spec = {**spec, "hints": {**spec["hints"], "layers": layers}}
        return spec

    monkeypatch.setattr(media_models, "model_spec", patched)
    speech_hints.hints_policy.cache_clear()  # the policy is read once per process
    request.addfinalizer(speech_hints.hints_policy.cache_clear)


# --- vocabulary collections --------------------------------------------------------------------------------------


def _vocabulary(vault: Path, match: dict | None = None, title: str = "Lexicon") -> None:
    declaration = {"term": "term", **({"match": match} if match else {})}
    commands.op_record_memory(
        vault, "append", collection=title, item={"term": "Vantor"}, why=WHY,
        new_collection={"natural_key": ["term"], "speech_hints": declaration},
    )


def _add_term(vault: Path, term: str) -> None:
    commands.op_record_memory(vault, "append", collection="Lexicon", item={"term": term}, why=WHY)


def _item_files(vault: Path) -> list[Path]:
    manifest = next(
        entry for entry in structured_collections.discover_collections(vault) if entry.title == "Lexicon"
    )
    return sorted((vault / manifest.path).parent.rglob("*.md"))


def test_a_new_collection_may_declare_itself_a_vocabulary_and_the_inventory_shows_it(vault: Path) -> None:
    _vocabulary(vault, match={"tags": ["field-recorder"]})

    inventory = {row["title"]: row for row in commands.op_record_memory(vault, "inspect")["collections"]}

    declaration = inventory["Lexicon"]["speech_hints"]
    assert declaration["term"] == "term" and declaration["match"] == {"tags": ["field-recorder"]}


def test_a_row_whose_term_is_invalid_is_refused_by_the_write_path(vault: Path) -> None:
    _vocabulary(vault)

    with pytest.raises(OpError):
        _add_term(vault, "x" * 65)

    with pytest.raises(OpError):
        commands.op_record_memory(
            vault, "update", collection="Lexicon", item={"term": "two\nlines"}, why=WHY,
        )


def test_a_bulk_write_with_one_invalid_term_writes_no_row(vault: Path) -> None:
    _vocabulary(vault)
    before = _item_files(vault)

    with pytest.raises(OpError):
        commands.op_record_memory(
            vault, "bulk_upsert", collection="Lexicon", why=WHY,
            rows=[{"item": {"term": "Kestrel"}}, {"item": {"term": "x" * 65}}],
        )

    assert _item_files(vault) == before


def test_build_reads_the_vocabulary_newest_row_first(vault: Path) -> None:
    _vocabulary(vault)
    _add_term(vault, "Mu 630")

    doc = speech_hints_catalogue.build(vault)

    assert [[row["term"] for row in entry["terms"]] for entry in doc["vocabularies"]] == [
        ["Mu 630", "Vantor"]
    ]
    assert doc["vocabularies"][0]["skipped"] == 0


def test_a_term_written_after_the_build_reaches_the_next_one(vault: Path) -> None:
    _vocabulary(vault)
    first = speech_hints_catalogue.build(vault)

    _add_term(vault, "Kestrel")
    second = speech_hints_catalogue.build(vault)

    assert [row["term"] for row in first["vocabularies"][0]["terms"]] == ["Vantor"]
    assert [row["term"] for row in second["vocabularies"][0]["terms"]][0] == "Kestrel"


def test_a_row_the_validator_would_refuse_is_skipped_and_counted(vault: Path) -> None:
    _vocabulary(vault)
    item = next(path for path in _item_files(vault) if path.name != "_collection.md")
    manifest = next(
        entry for entry in structured_collections.discover_collections(vault) if entry.title == "Lexicon"
    )
    frontmatter = parse_frontmatter(item.read_text(encoding="utf-8"))[0]
    bad = item.with_name("bad-term.md")
    bad.write_text(
        "---\ntype: record\n"
        f"collection_id: {frontmatter.get('collection_id')}\n"
        "record_id: b8d391a5-c2dc-4e79-b57b-6b2bbcaefd65\n"
        "schema_version: 1\n"
        f'term: "{"t" * 70}"\n---\n',
        encoding="utf-8",
    )
    assert manifest is not None

    doc = speech_hints_catalogue.build(vault)

    entry = next(entry for entry in doc["vocabularies"] if entry["title"] == "Lexicon")
    assert entry["skipped"] == 1
    assert [row["term"] for row in entry["terms"]] == ["Vantor"]


def test_a_vocabulary_longer_than_the_bound_gives_only_its_newest_rows(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    shipped = media_models.model_spec

    def two_rows(kind: str) -> dict:
        spec = shipped(kind)
        return {**spec, "hints": {**spec["hints"], "vocabulary_rows": 2}} if kind == "speech" else spec

    monkeypatch.setattr(media_models, "model_spec", two_rows)
    speech_hints.hints_policy.cache_clear()  # the policy is read once per process
    request.addfinalizer(speech_hints.hints_policy.cache_clear)
    _vocabulary(vault)
    item = next(path for path in _item_files(vault) if path.name != "_collection.md")
    collection_id = parse_frontmatter(item.read_text(encoding="utf-8"))[0].get("collection_id")
    item.with_name("bad-term.md").write_text(
        f"---\ntype: record\ncollection_id: {collection_id}\n"
        "record_id: b8d391a5-c2dc-4e79-b57b-6b2bbcaefd65\nschema_version: 1\n"
        f'term: "{"t" * 70}"\n---\n',
        encoding="utf-8",
    )
    _add_term(vault, "Kestrel")
    _add_term(vault, "Mu 630")

    entry = speech_hints_catalogue.build(vault)["vocabularies"][0]

    # The invalid row is older than the two read, so it is neither offered nor counted.
    assert [row["term"] for row in entry["terms"]] == ["Mu 630", "Kestrel"]
    assert (entry["skipped"], entry["rows_read"]) == (0, 2)


def test_status_reports_the_vocabulary_and_its_skipped_count(vault: Path) -> None:
    _vocabulary(vault)
    speech_hints_catalogue.publish(vault, speech_hints_catalogue.build(vault))

    section = media_jobs.tool_status(vault)["speech_hints"]

    assert section["state"] == "current" and section["vocabularies"] == 1
    assert section["skipped_terms"] == []


# --- resolution ordering and withholding -------------------------------------------------------------------------


def _doc(
    vocabularies: list[tuple[str, dict | None, list[tuple[str, str]]]] | None = None,
    entities: list[dict] | None = None,
) -> dict:
    return {
        "format": speech_hints_catalogue._FORMAT,
        "digest": "d",
        "vocabularies": [
            {
                "collection": key, "title": key, "manifest": "Lexicon/_collection.md",
                "match": match, "skipped": 0,
                "terms": [{"term": value, "row": "row.md", "d": d} for value, d in terms],
            }
            for key, match, terms in (vocabularies or [])
        ],
        "entities": entities or [],
    }


def _entity_entry(path: str, title: str, d: str, notes: list[tuple[str, str, dict]]) -> dict:
    return {
        "path": path, "title": title, "d": d,
        "notes": [
            {"path": note_path, "d": note_d, "at": "2026-11-20", "channels": channels}
            for note_path, note_d, channels in notes
        ],
    }


def _resolved(doc: dict | None, frontmatter: dict | None = None) -> speech_hints_catalogue.ResolvedHints:
    return speech_hints_catalogue.resolve(
        doc, frontmatter or {"type": "source", "tags": []}, "k"
    )


def test_recording_terms_rank_first_and_everything_dedupes_case_insensitively() -> None:
    doc = _doc(
        vocabularies=[
            ("matched", {"tags": ["field"]}, [("vantor", "k"), ("Jarn", "k")]),
            ("open", None, [("Kestrel", "k"), ("VANTOR", "k")]),
        ],
        entities=[_entity_entry("e", "jarn", "k", [("n", "k", {"tags": ["field"], "project": []})])],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"], "speech_hints": ["VANTOR", "Own"]})

    assert resolved.strings == ("VANTOR", "Own", "Jarn", "Kestrel")
    assert [(t.source, t.origin) for t in resolved.terms] == [
        ("recording", None), ("recording", None),
        ("vocabulary_scoped", "matched"), ("vocabulary_unscoped", "open"),
    ]
    assert resolved.withheld == 0


def test_a_vocabulary_whose_match_fails_contributes_nothing() -> None:
    doc = _doc(vocabularies=[("matched", {"tags": ["field"]}, [("Jarn", "k")]),
                             ("open", None, [("Kestrel", "k")])])

    resolved = _resolved(doc, {"type": "source", "tags": ["other"]})

    assert resolved.strings == ("Kestrel",)


def test_the_channel_prior_ranks_after_matched_vocabularies_and_before_unscoped_ones(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    doc = _doc(
        vocabularies=[("matched", {"tags": ["field"]}, [("Matched", "k")]),
                      ("open", None, [("Open", "k")])],
        entities=[_entity_entry("e", "Prior", "k", [("n", "k", {"tags": ["field"], "project": []})])],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"]})

    assert resolved.strings == ("Matched", "Prior", "Open")
    assert [t.source for t in resolved.terms] == [
        "vocabulary_scoped", "channel", "vocabulary_unscoped"
    ]


def test_a_candidate_under_other_readers_is_withheld_and_counted_never_named(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    doc = _doc(
        vocabularies=[("open", None, [("Shown", "k"), ("Hidden", "other")])],
        entities=[_entity_entry("e", "Secret", "other", [("n", "k", {"tags": ["field"]})])],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"]})

    assert resolved.strings == ("Shown",) and resolved.withheld == 2


def test_a_linking_note_under_other_readers_withholds_the_entity_name(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    doc = _doc(
        entities=[
            _entity_entry("e", "Secret", "k", [("n", "other", {"tags": ["field"]})]),
        ],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"]})

    assert resolved.terms == () and resolved.withheld == 1


def test_an_unreadable_snapshot_keeps_the_recording_terms_and_marks_the_state() -> None:
    resolved = _resolved(None, {"speech_hints": ["Vantor"], "tags": []})

    assert resolved.strings == ("Vantor",)
    assert resolved.state == "vocabulary_unreadable"


def test_a_zero_hint_budget_in_the_engine_policy_marks_the_engine_as_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Policy `speech.<engine block>.hints.max_tokens: 0` — the reply note and the engine state say hints are off."""
    from evermatter import extract, speech_hints

    monkeypatch.setattr(speech_hints, "engine_budget", lambda _block: 0)
    monkeypatch.setattr(extract, "get_transcriber", lambda: extract.FasterWhisperBackend())

    assert speech_hints.engine_hints_state() == "disabled"
    assert speech_hints.hints_off_note() is not None


# --- the per-layer switches --------------------------------------------------------------------------------------


def test_an_off_scoped_vocabulary_layer_contributes_no_terms_and_withholds_none(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, vocabulary_scoped=False, channel=True)
    doc = _doc(
        vocabularies=[("matched", {"tags": ["field"]}, [("Jarn", "k"), ("Hidden", "other")]),
                      ("open", None, [("Kestrel", "k"), ("Kept", "other")])],
        entities=[_entity_entry("e", "Prior", "k", [("n", "k", {"tags": ["field"]})])],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"], "speech_hints": ["Own"]})

    assert [(term.term, term.source) for term in resolved.terms] == [
        ("Own", "recording"), ("Prior", "channel"), ("Kestrel", "vocabulary_unscoped"),
    ]
    # The off kind's row is not a candidate and withholds nothing; the on kind's still counts.
    assert resolved.withheld == 1
    assert resolved.layers_off == ("vocabulary_scoped",)


def test_an_off_unscoped_vocabulary_layer_contributes_no_terms_and_withholds_none(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, vocabulary_unscoped=False, channel=True)
    doc = _doc(
        vocabularies=[("matched", {"tags": ["field"]}, [("Jarn", "k"), ("Hidden", "other")]),
                      ("open", None, [("Kestrel", "k"), ("Kept", "other")])],
        entities=[_entity_entry("e", "Prior", "k", [("n", "k", {"tags": ["field"]})])],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"], "speech_hints": ["Own"]})

    assert [(term.term, term.source) for term in resolved.terms] == [
        ("Own", "recording"), ("Jarn", "vocabulary_scoped"), ("Prior", "channel"),
    ]
    assert resolved.withheld == 1  # the scoped kind's unreadable row still counts
    assert resolved.layers_off == ("vocabulary_unscoped",)


def test_an_off_channel_prior_contributes_no_terms(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=False)
    doc = _doc(
        vocabularies=[("open", None, [("Open", "k")])],
        entities=[_entity_entry("e", "Prior", "k", [("n", "k", {"tags": ["field"]})]),
                  _entity_entry("s", "Secret", "other", [("n", "k", {"tags": ["field"]})])],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"], "speech_hints": ["Own"]})

    assert [(term.term, term.source) for term in resolved.terms] == [
        ("Own", "recording"), ("Open", "vocabulary_unscoped"),
    ]
    assert resolved.withheld == 0
    assert resolved.layers_off == ("channel",)


def test_an_off_recording_layer_drops_the_declared_terms(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, recording=False, channel=True)
    doc = _doc(vocabularies=[("open", None, [("Kestrel", "k")])])

    resolved = _resolved(doc, {"type": "source", "tags": [], "speech_hints": ["Vantor"]})

    assert [(term.term, term.source) for term in resolved.terms] == [
        ("Kestrel", "vocabulary_unscoped")
    ]
    assert resolved.layers_off == ("recording",)


def test_an_unreadable_snapshot_with_every_catalogue_layer_off_is_not_a_fault(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(
        monkeypatch, request, vocabulary_scoped=False, vocabulary_unscoped=False, channel=False
    )

    resolved = _resolved(None, {"speech_hints": ["Vantor"], "tags": []})

    assert resolved.strings == ("Vantor",) and resolved.state == "ok"
    assert resolved.layers_off == ("vocabulary_scoped", "channel", "vocabulary_unscoped")


def test_the_catalogue_build_leaves_out_the_layers_the_policy_switches_off(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _vocabulary(vault)
    _family(vault)
    _switch_layers(
        monkeypatch, request, vocabulary_scoped=False, vocabulary_unscoped=False, channel=False
    )

    doc = speech_hints_catalogue.build(vault)

    assert doc["vocabularies"] == [] and doc["entities"] == []
    assert doc["layers_off"] == ["vocabulary_scoped", "channel", "vocabulary_unscoped"]


def test_the_catalogue_build_keeps_the_vocabulary_kind_still_on(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _vocabulary(vault)
    _vocabulary(vault, match={"tags": ["field"]}, title="Field names")
    _switch_layers(monkeypatch, request, vocabulary_scoped=False, channel=True)

    doc = speech_hints_catalogue.build(vault)

    assert [entry["title"] for entry in doc["vocabularies"]] == ["Lexicon"]
    assert doc["layers_off"] == ["vocabulary_scoped"]


def test_the_catalogue_build_drops_the_unscoped_kind_and_keeps_the_scoped(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _vocabulary(vault)
    _vocabulary(vault, match={"tags": ["field"]}, title="Field names")
    _switch_layers(monkeypatch, request, vocabulary_unscoped=False, channel=True)

    doc = speech_hints_catalogue.build(vault)

    assert [entry["title"] for entry in doc["vocabularies"]] == ["Field names"]
    assert doc["layers_off"] == ["vocabulary_unscoped"]


def test_an_update_empties_a_layer_switched_off_and_refills_one_switched_on(
    vault: Path, live_vault, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _vocabulary(vault)
    live_vault()
    speech_hints_catalogue.rebuild(vault)
    assert [row["term"] for row in speech_hints_catalogue.load(vault)["vocabularies"][0]["terms"]] == ["Vantor"]

    _switch_layers(monkeypatch, request, vocabulary_unscoped=False, channel=True)
    speech_hints_catalogue.update(vault)
    doc = speech_hints_catalogue.load(vault)

    assert doc["vocabularies"] == [] and doc["layers_off"] == ["vocabulary_unscoped"]

    _switch_layers(monkeypatch, request, vocabulary_unscoped=True, channel=True)
    speech_hints_catalogue.update(vault)
    doc = speech_hints_catalogue.load(vault)

    assert [row["term"] for row in doc["vocabularies"][0]["terms"]] == ["Vantor"]
    assert "layers_off" not in doc


def test_an_update_keeps_the_vocabulary_kind_still_on(
    vault: Path, live_vault, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _vocabulary(vault)
    _vocabulary(vault, match={"tags": ["field"]}, title="Field names")
    live_vault()
    speech_hints_catalogue.rebuild(vault)
    assert {entry["title"] for entry in speech_hints_catalogue.load(vault)["vocabularies"]} == {
        "Lexicon", "Field names"
    }

    _switch_layers(monkeypatch, request, vocabulary_scoped=False, channel=True)
    speech_hints_catalogue.update(vault)
    doc = speech_hints_catalogue.load(vault)

    assert [entry["title"] for entry in doc["vocabularies"]] == ["Lexicon"]
    assert doc["layers_off"] == ["vocabulary_scoped"]

    _switch_layers(monkeypatch, request, vocabulary_scoped=True, channel=True)
    speech_hints_catalogue.update(vault)
    doc = speech_hints_catalogue.load(vault)

    assert {entry["title"] for entry in doc["vocabularies"]} == {"Lexicon", "Field names"}
    assert "layers_off" not in doc


def test_an_unscoped_vocabulary_write_while_its_kind_is_off_says_the_name_is_kept_not_used(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _vocabulary(vault)
    _vocabulary(vault, match={"tags": ["field"]}, title="Field names")
    _switch_layers(monkeypatch, request, vocabulary_unscoped=False)

    reply = commands.op_record_memory(vault, "append", collection="Lexicon", item={"term": "Kestrel"}, why=WHY)

    assert any(
        "does not use vocabularies that apply to every recording yet" in str(warning)
        for warning in reply.get("warnings", ())
    )
    assert len(_item_files(vault)) == 3  # the row lands: the vocabulary keeps the name

    # The kind still on carries no note.
    reply = commands.op_record_memory(
        vault, "append", collection="Field names", item={"term": "Jarn"}, why=WHY
    )
    assert not any("does not use vocabularies" in str(warning) for warning in reply.get("warnings", ()))


def test_a_scoped_vocabulary_write_while_its_kind_is_off_says_the_name_is_kept_not_used(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _vocabulary(vault, match={"tags": ["field"]}, title="Field names")
    _vocabulary(vault)
    _switch_layers(monkeypatch, request, vocabulary_scoped=False)

    reply = commands.op_record_memory(
        vault, "append", collection="Field names", item={"term": "Jarn"}, why=WHY
    )

    assert any(
        "does not use vocabularies that apply to some recordings yet" in str(warning)
        for warning in reply.get("warnings", ())
    )

    # A write to the unscoped kind carries no note while only the scoped kind is off.
    reply = commands.op_record_memory(vault, "append", collection="Lexicon", item={"term": "Kestrel"}, why=WHY)
    assert not any("does not use vocabularies" in str(warning) for warning in reply.get("warnings", ()))


# --- the channel prior over the real graph ------------------------------------------------------------------------


def _entity(vault: Path, name: str, **extra: object) -> str:
    page = vault / "Knowledge Base" / "Entities" / "People" / f"{name}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    frontmatter = {"type": "entity", "entity_type": "person", **extra}
    lines = ["---"] + [f"{key}: {value}" for key, value in frontmatter.items()] + ["---", "", f"# {name}"]
    page.write_text("\n".join(lines), encoding="utf-8")
    return page.relative_to(vault).as_posix()


def _note(vault: Path, source_rel: str, entity_rel: str) -> None:
    page = vault / "Knowledge Base" / "Notes" / "compiled.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: research-note\nstatus: active\ncreated: 2026-11-20\nupdated: 2026-11-20\n"
        f'sources:\n  - "[[{source_rel.removesuffix(".md")}]]"\n---\n\n# Compiled\n\n'
        f"Mentions [[{entity_rel.removesuffix('.md')}]].\n",
        encoding="utf-8",
    )


def _preserved(vault: Path, name: str) -> str:
    held = preserve.preserve_bytes(
        vault, scope="Rental", category="audio", filename=name, data=b"stand-in recording bytes"
    )
    assert held.sidecar_path is not None
    return held.sidecar_path


def _resolve_for(vault: Path, sidecar_rel: str) -> speech_hints_catalogue.ResolvedHints:
    doc = speech_hints_catalogue.build(vault)
    frontmatter = parse_frontmatter((vault / sidecar_rel).read_text(encoding="utf-8"))[0]
    key = speech_hints_catalogue.disclosure_key(vault, sidecar_rel)
    return speech_hints_catalogue.resolve(doc, frontmatter, key)


def test_a_name_an_earlier_source_of_the_family_mentions_joins_the_channel_prior(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    entity_rel = _entity(vault, "Vantor")
    _note(vault, _preserved(vault, "first.mp3"), entity_rel)
    EpistemicGraphIndex(vault).rebuild_all()
    second = _preserved(vault, "second.mp3")

    resolved = _resolve_for(vault, second)

    assert [(t.term, t.source) for t in resolved.terms] == [("Vantor", "channel")]
    assert resolved.withheld == 0


def test_an_entity_marked_name_mentions_skip_never_enters_the_catalogue(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    entity_rel = _entity(vault, "Vantor", **{"name_mentions": "skip"})
    _note(vault, _preserved(vault, "first.mp3"), entity_rel)
    EpistemicGraphIndex(vault).rebuild_all()
    second = _preserved(vault, "second.mp3")

    assert _resolve_for(vault, second).terms == ()


SCOPE_IDS = ("01ARZ3NDEKTSV4RRFFQ69G5FC9", "01ARZ3NDEKTSV4RRFFQ69G5FCA")


def _scope(vault: Path, name: str, *paths: str) -> Path:
    """Declare a governance scope over the given path globs and drop the policy memos."""
    directory = vault / "Knowledge Base" / "_Governance" / "scopes"
    directory.mkdir(parents=True, exist_ok=True)
    written = directory / f"{name}.yaml"
    written.write_text(
        f"governance_version: 1\nid: {SCOPE_IDS[len(list(directory.glob('*.yaml'))) - 1]}\n"
        f"paths: {json.dumps(list(paths))}\n",
        encoding="utf-8",
    )
    governance_policy._CACHE.clear()  # noqa: SLF001 - the policy loader memoises by file signature
    egress.clear_decision_memo()
    return written


def _family(vault: Path) -> tuple[str, str]:
    """A person's Entity page linked by a note compiled from the first recording; returns the entity and the
    sidecar of a later recording in the same family."""
    entity_rel = _entity(vault, "Vantor")
    _note(vault, _preserved(vault, "first.mp3"), entity_rel)
    EpistemicGraphIndex(vault).rebuild_all()
    return entity_rel, _preserved(vault, "second.mp3")


def _published_resolve(vault: Path, sidecar_rel: str) -> speech_hints_catalogue.ResolvedHints:
    """What a worker resolves from the catalogue file on disk, as a claim does."""
    frontmatter = parse_frontmatter((vault / sidecar_rel).read_text(encoding="utf-8"))[0]
    key = speech_hints_catalogue.disclosure_key(vault, sidecar_rel)
    return speech_hints_catalogue.resolve(speech_hints_catalogue.load(vault), frontmatter, key)


@pytest.fixture
def live_vault(vault: Path):
    """The vault's change feed, seeded with the files that exist, as the serving process seeds it."""
    freshness.clear()

    def seed() -> None:
        # The same membership the freshness walk applies, so the feed reconciles to what it was seeded with.
        entries = [
            (str(path), freshness.stat_signature(path))
            for path in vault.rglob("*.md")
            if freshness.scopes_for(vault, path)[1]
        ]
        freshness.seed(vault, "vault", entries)

    seed.vault = vault  # type: ignore[attr-defined]
    yield seed
    freshness.clear()


def _changed(vault: Path, *paths: Path) -> None:
    freshness.on_files_changed(vault, changed=paths)


def test_a_page_in_another_governance_scope_than_the_recording_is_withheld_and_counted(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    _entity_rel, second = _family(vault)
    _scope(vault, "restricted", "**/Entities/People/Vantor.md")  # after the pages: a scope also guards writes

    resolved = _resolve_for(vault, second)

    assert resolved.terms == () and resolved.withheld == 1


def test_a_page_that_moves_into_a_restricted_scope_is_withheld_on_the_next_resolve_after_the_update(
    vault: Path, live_vault, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    _entity_rel, second = _family(vault)
    live_vault()
    EpistemicGraphIndex(vault).rebuild_all()  # the graph's own freshness is the live feed's, as in the serving process
    speech_hints_catalogue.rebuild(vault)
    assert _published_resolve(vault, second).strings == ("Vantor",)

    _scope(vault, "restricted", "**/Entities/People/Vantor.md")
    speech_hints_catalogue.update(vault)

    resolved = _published_resolve(vault, second)
    assert resolved.terms == () and resolved.withheld == 1


def test_a_page_the_access_policy_excludes_is_never_offered(
    vault: Path, live_vault, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    _entity_rel, second = _family(vault)
    live_vault()
    EpistemicGraphIndex(vault).rebuild_all()
    speech_hints_catalogue.rebuild(vault)
    assert _published_resolve(vault, second).strings == ("Vantor",)

    config = vault / "Knowledge Base" / "_access.yaml"
    config.write_text("excluded:\n  - Entities/People\n", encoding="utf-8")
    speech_hints_catalogue.update(vault)

    resolved = _published_resolve(vault, second)
    assert resolved.terms == () and "Vantor" not in repr(resolved)


def test_a_read_write_entity_page_and_an_append_only_recording_in_the_same_scope_match(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    _entity_rel, second = _family(vault)
    _scope(vault, "family", "**/Entities/People/Vantor.md", "**/Notes/compiled.md", "**/Evidence/Rental/**")

    resolved = _resolve_for(vault, second)

    assert resolved.strings == ("Vantor",) and resolved.withheld == 0


# --- the published catalogue follows the vault --------------------------------------------------------------------


def test_a_vocabulary_row_under_other_readers_than_the_recording_is_withheld_and_counted(vault: Path) -> None:
    _vocabulary(vault)
    second = _preserved(vault, "second.mp3")
    _scope(vault, "restricted", "**/Lexicon/**")

    resolved = _resolve_for(vault, second)

    assert resolved.terms == () and resolved.withheld >= 1


def test_the_update_after_a_row_write_publishes_the_new_term_under_a_new_digest(vault: Path, live_vault) -> None:
    _vocabulary(vault)
    live_vault()
    speech_hints_catalogue.rebuild(vault)
    before = speech_hints_catalogue.load(vault)

    _add_term(vault, "Mu 630")
    _changed(vault, *_item_files(vault))
    speech_hints_catalogue.update(vault)
    after = speech_hints_catalogue.load(vault)

    assert [row["term"] for row in after["vocabularies"][0]["terms"]] == ["Mu 630", "Vantor"]
    assert after["digest"] != before["digest"]


def test_an_update_after_a_change_the_catalogue_cannot_reach_keeps_the_published_digest(
    vault: Path, live_vault
) -> None:
    _vocabulary(vault)
    live_vault()
    speech_hints_catalogue.rebuild(vault)
    before = speech_hints_catalogue.load(vault)

    unrelated = vault / "Knowledge Base" / "Evidence" / "Rental" / "audio" / "later.mp3"
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    unrelated.write_bytes(b"stand-in recording bytes")
    _changed(vault, unrelated)
    speech_hints_catalogue.update(vault)

    assert speech_hints_catalogue.load(vault)["digest"] == before["digest"]


def test_a_catalogue_built_before_the_graph_exists_says_so_and_recovers_on_the_next_update(
    vault: Path, live_vault, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    entity_rel = _entity(vault, "Vantor")
    _note(vault, _preserved(vault, "first.mp3"), entity_rel)
    live_vault()
    speech_hints_catalogue.rebuild(vault)
    first = speech_hints_catalogue.status_section(speech_hints_catalogue.load(vault))

    EpistemicGraphIndex(vault).rebuild_all()
    speech_hints_catalogue.update(vault)
    later = speech_hints_catalogue.status_section(speech_hints_catalogue.load(vault))

    assert (first["channel_state"], first["channel_prior"]) == ("unavailable", 0)
    assert (later["channel_state"], later["channel_prior"]) == ("current", 1)


def test_a_graph_that_cannot_be_read_during_an_update_keeps_the_names_already_published(
    vault: Path, live_vault, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    entity_rel, _second = _family(vault)
    live_vault()
    EpistemicGraphIndex(vault).rebuild_all()
    speech_hints_catalogue.rebuild(vault)
    assert [entry["title"] for entry in speech_hints_catalogue.load(vault)["entities"]] == ["Vantor"]

    monkeypatch.setattr(EpistemicGraphIndex, "_open_read_snapshot", lambda self: None)
    note = vault / "Knowledge Base" / "Notes" / "compiled.md"
    note.write_text(note.read_text(encoding="utf-8") + "\nOne more line.\n", encoding="utf-8")
    _changed(vault, note)
    speech_hints_catalogue.update(vault)

    assert [entry["title"] for entry in speech_hints_catalogue.load(vault)["entities"]] == ["Vantor"]


def _eventually(condition) -> bool:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_the_serving_threads_catalogue_follows_a_term_written_after_it_started(
    vault: Path, live_vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech_hints_catalogue, "_POLL_SECONDS", 0.05)
    _vocabulary(vault)
    live_vault()
    speech_hints_catalogue.start(vault)
    try:
        assert _eventually(lambda: speech_hints_catalogue.load(vault) is not None)

        _add_term(vault, "Mu 630")
        _changed(vault, *_item_files(vault))

        def published_terms() -> list[str]:
            doc = speech_hints_catalogue.load(vault)
            return [row["term"] for entry in (doc or {}).get("vocabularies", []) for row in entry["terms"]]

        assert _eventually(lambda: published_terms() == ["Mu 630", "Vantor"]), published_terms()
    finally:
        speech_hints_catalogue.stop()


# --- vocabularies the collection store holds ----------------------------------------------------------------------

#: Summary collection C of the store service fixture, declared a speech vocabulary over its `title` field.
STORE_VOCABULARY = sqlite_text(
    manifest_text().replace("lifecycle: active\n", "lifecycle: active\nspeech_hints: {term: title}\n")
)


def _store_terms(doc: dict | None) -> list[str]:
    return sorted(
        row["term"]
        for entry in (doc or {}).get("vocabularies", [])
        if entry["collection"] == CID
        for row in entry["terms"]
    )


@pytest.mark.parametrize("service", [STORE_VOCABULARY], ids=["store-vocabulary"], indirect=True)
def test_the_maintainer_thread_reads_a_vocabulary_the_store_holds(service, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(speech_hints_catalogue, "_POLL_SECONDS", 0.05)

    speech_hints_catalogue.start(service.root)
    try:
        assert _eventually(lambda: _store_terms(speech_hints_catalogue.load(service.root)) == ["Canonical"])
    finally:
        speech_hints_catalogue.stop()


@pytest.mark.parametrize("service", [STORE_VOCABULARY], ids=["store-vocabulary"], indirect=True)
def test_a_store_vocabulary_too_large_for_one_whole_read_still_gives_its_terms(
    service, monkeypatch: pytest.MonkeyPatch
) -> None:
    call(service.root, "record_memory", action="append", collection=CID, item={"title": "Kestrel"},
         item_key=LATER, why=WHY)
    # One row fewer than C holds: a whole read of C is now refused, as one past 100,000 rows is.
    monkeypatch.setitem(query_runtime.PROFILES["interactive"], "max_row_visits", 1)

    entry = next(
        entry for entry in speech_hints_catalogue.build(service.root)["vocabularies"] if entry["collection"] == CID
    )

    assert "unreadable" not in entry
    assert sorted(row["term"] for row in entry["terms"]) == ["Canonical", "Kestrel"]


@pytest.mark.parametrize("service", [STORE_VOCABULARY], ids=["store-vocabulary"], indirect=True)
def test_a_store_vocabulary_longer_than_the_bound_gives_its_last_added_terms_to_the_prompt(
    service, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    shipped = media_models.model_spec

    def two_rows(kind: str) -> dict:
        spec = shipped(kind)
        return {**spec, "hints": {**spec["hints"], "vocabulary_rows": 2}} if kind == "speech" else spec

    monkeypatch.setattr(media_models, "model_spec", two_rows)
    speech_hints.hints_policy.cache_clear()  # the policy is read once per process
    request.addfinalizer(speech_hints.hints_policy.cache_clear)
    # The fixture's "Canonical" holds the lowest key and the term added last the highest: key order leaves it out.
    call(service.root, "record_memory", action="append", collection=CID, item={"title": "Kestrel"},
         item_key=LATER, why=WHY)
    call(service.root, "record_memory", action="append", collection=CID, item={"title": "Vantor"},
         item_key="ffffffff-ffff-4fff-bfff-ffffffffffff", why=WHY)

    doc = speech_hints_catalogue.build(service.root)
    recording_key = speech_hints_catalogue.disclosure_key(service.root, manifest_path())
    resolved = speech_hints_catalogue.resolve(doc, {}, recording_key)
    packed = speech_hints.pack_terms(resolved.terms, 1, lambda text: text.split(","))  # room for one term

    entry = next(entry for entry in doc["vocabularies"] if entry["collection"] == CID)
    assert [row["term"] for row in entry["terms"]] == ["Vantor", "Kestrel"]
    assert [term.term for term in packed.applied] == ["Vantor"]


@pytest.mark.parametrize("service", [STORE_VOCABULARY], ids=["store-vocabulary"], indirect=True)
def test_a_store_row_write_reaches_the_next_update_with_no_file_event(service) -> None:
    root = service.root
    freshness.clear()
    freshness.seed(root, "vault", [
        (str(path), freshness.stat_signature(path))
        for path in root.rglob("*.md")
        if freshness.scopes_for(root, path)[1]
    ])
    try:
        speech_hints_catalogue.rebuild(root)
        assert _store_terms(speech_hints_catalogue.load(root)) == ["Canonical"]

        call(root, "record_memory", action="append", collection=CID, item={"title": "Kestrel"},
             item_key=LATER, why=WHY)
        speech_hints_catalogue.update(root)

        assert _store_terms(speech_hints_catalogue.load(root)) == ["Canonical", "Kestrel"]
    finally:
        freshness.clear()


@pytest.mark.parametrize("service", [STORE_VOCABULARY], ids=["store-vocabulary"], indirect=True)
def test_a_refused_store_vocabulary_read_keeps_the_published_terms_and_marks_them_unreadable(
    service, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = service.root
    freshness.clear()
    freshness.seed(root, "vault", [
        (str(path), freshness.stat_signature(path))
        for path in root.rglob("*.md")
        if freshness.scopes_for(root, path)[1]
    ])
    try:
        speech_hints_catalogue.rebuild(root)
        assert _store_terms(speech_hints_catalogue.load(root)) == ["Canonical"]

        def refused(*_args, **_kwargs):
            raise query_runtime.RecordVisitLimit

        monkeypatch.setattr(speech_hints_catalogue, "_store_rows", refused)
        # The row write moves the collection version, so the update reads the vocabulary again.
        call(root, "record_memory", action="append", collection=CID, item={"title": "Kestrel"},
             item_key=LATER, why=WHY)
        speech_hints_catalogue.update(root)

        entry = next(
            entry for entry in speech_hints_catalogue.load(root)["vocabularies"] if entry["collection"] == CID
        )
        assert entry["unreadable"]
        assert [row["term"] for row in entry["terms"]] == ["Canonical"]
    finally:
        freshness.clear()


# --- the channel prior follows a change incrementally -------------------------------------------------------------


def test_a_note_change_updates_the_entity_it_links_and_leaves_every_other_entity_as_published(
    vault: Path, live_vault, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    _switch_layers(monkeypatch, request, channel=True)
    vantor = _entity(vault, "Vantor")
    kestrel = _entity(vault, "Kestrel")
    source = _preserved(vault, "first.mp3")
    _note(vault, source, vantor)
    other = vault / "Knowledge Base" / "Notes" / "other.md"
    other.write_text(
        "---\ntype: research-note\nstatus: active\ncreated: 2026-11-20\nupdated: 2026-11-20\n"
        f'sources:\n  - "[[{source.removesuffix(".md")}]]"\n---\n\n# Other\n\n'
        f"Mentions [[{kestrel.removesuffix('.md')}]].\n",
        encoding="utf-8",
    )
    live_vault()
    EpistemicGraphIndex(vault).rebuild_all()
    speech_hints_catalogue.rebuild(vault)
    published = speech_hints_catalogue.load(vault)
    # A title only a whole rebuild would overwrite: it shows whether the update read Kestrel again.
    marked = next(entry for entry in published["entities"] if entry["path"] == kestrel)
    marked["title"] = "Kestrel as published"
    speech_hints_catalogue.publish(vault, published)

    later = vault / "Knowledge Base" / "Notes" / "later.md"
    later.write_text(other.read_text(encoding="utf-8").replace("Kestrel", "Vantor").replace("Other", "Later"),
                     encoding="utf-8")
    _changed(vault, later)
    EpistemicGraphIndex(vault).rebuild_all()
    speech_hints_catalogue.update(vault)
    updated = {entry["path"]: entry for entry in speech_hints_catalogue.load(vault)["entities"]}

    assert [note["path"] for note in updated[vantor]["notes"]] == [
        "Knowledge Base/Notes/compiled.md", "Knowledge Base/Notes/later.md"
    ]
    assert updated[kestrel] == marked
