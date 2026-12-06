"""Speech hint terms: the recording's own declaration, the name catalogue and claim-time ranking.

The request surface pins `speech_hints` on the recording's sidecar; a Records collection may declare
`speech_hints` and become a term vocabulary; the serving process publishes one catalogue snapshot the
worker resolves at claim. Every candidate except the recording's own terms passes the disclosure rule
against the recording; withheld names are counted, never named.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from exomem import commands, media_jobs, preserve, speech_hints_catalogue, structured_collections
from exomem.cli_ops import OpError
from exomem.epistemic_graph import EpistemicGraphIndex
from exomem.vault import parse_frontmatter

WHY = "testing speech hints"


# --- the sidecar declaration -------------------------------------------------------------------------------------


def _recorded(vault: Path, name: str) -> tuple[str, Path]:
    binary = vault / "Knowledge Base" / "Evidence" / "Recordings" / name
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"stand-in recording bytes")
    relative = binary.relative_to(vault).as_posix()
    commands.op_process_media(vault, path=relative, operation="process")
    return relative, binary.with_name(binary.name + ".md")


def _hints_pin(sidecar: Path) -> object:
    return preserve.speech_hints_pin(sidecar.read_text(encoding="utf-8"))


def test_process_media_pins_the_declared_terms_on_the_sidecar(vault: Path) -> None:
    relative, sidecar = _recorded(vault, "call.mp3")

    commands.op_process_media(vault, path=relative, operation="reprocess", hints=["Vantor", "Mu 630"])

    assert _hints_pin(sidecar) == ["Vantor", "Mu 630"]
    assert media_jobs.MediaJobStore(vault).next_pending() is not None


def test_reprocess_without_hints_keeps_the_pin_and_an_empty_list_clears_it(vault: Path) -> None:
    relative, sidecar = _recorded(vault, "call.mp3")
    commands.op_process_media(vault, path=relative, operation="reprocess", hints=["Vantor"])

    commands.op_process_media(vault, path=relative, operation="reprocess")
    assert _hints_pin(sidecar) == ["Vantor"]

    commands.op_process_media(vault, path=relative, operation="reprocess", hints=[])
    assert _hints_pin(sidecar) is None


def test_an_empty_declaration_on_process_names_reprocess_as_the_way_to_clear_it(vault: Path) -> None:
    relative, sidecar = _recorded(vault, "call.mp3")
    page = sidecar.read_bytes()

    with pytest.raises(OpError) as refused:
        commands.op_process_media(vault, path=relative, operation="process", hints=[])

    assert "reprocess it with hints: []" in json.dumps(refused.value.as_public_dict())
    assert sidecar.read_bytes() == page


def test_an_overlong_or_multiline_term_refuses_before_anything_is_written(vault: Path) -> None:
    relative, sidecar = _recorded(vault, "call.mp3")
    page = sidecar.read_bytes()

    for term in ("x" * 65, "one\ntwo"):
        with pytest.raises(OpError):
            commands.op_process_media(vault, path=relative, operation="reprocess", hints=[term])
    assert sidecar.read_bytes() == page


# --- vocabulary collections --------------------------------------------------------------------------------------


def _vocabulary(vault: Path, match: dict | None = None) -> None:
    declaration = {"term": "term", **({"match": match} if match else {})}
    commands.op_record_memory(
        vault, "append", collection="Lexicon", item={"term": "Vantor"}, why=WHY,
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
        ("recording", None), ("recording", None), ("vocabulary", "matched"), ("vocabulary", "open"),
    ]
    assert resolved.withheld == 0


def test_a_vocabulary_whose_match_fails_contributes_nothing() -> None:
    doc = _doc(vocabularies=[("matched", {"tags": ["field"]}, [("Jarn", "k")]),
                             ("open", None, [("Kestrel", "k")])])

    resolved = _resolved(doc, {"type": "source", "tags": ["other"]})

    assert resolved.strings == ("Kestrel",)


def test_the_channel_prior_ranks_after_matched_vocabularies_and_before_unscoped_ones() -> None:
    doc = _doc(
        vocabularies=[("matched", {"tags": ["field"]}, [("Matched", "k")]),
                      ("open", None, [("Open", "k")])],
        entities=[_entity_entry("e", "Prior", "k", [("n", "k", {"tags": ["field"], "project": []})])],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"]})

    assert resolved.strings == ("Matched", "Prior", "Open")
    assert [t.source for t in resolved.terms] == ["vocabulary", "channel", "vocabulary"]


def test_a_candidate_under_other_readers_is_withheld_and_counted_never_named() -> None:
    doc = _doc(
        vocabularies=[("open", None, [("Shown", "k"), ("Hidden", "other")])],
        entities=[_entity_entry("e", "Secret", "other", [("n", "k", {"tags": ["field"]})])],
    )

    resolved = _resolved(doc, {"type": "source", "tags": ["field"]})

    assert resolved.strings == ("Shown",) and resolved.withheld == 2


def test_a_linking_note_under_other_readers_withholds_the_entity_name() -> None:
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


def test_a_name_an_earlier_source_of_the_family_mentions_joins_the_channel_prior(vault: Path) -> None:
    entity_rel = _entity(vault, "Vantor")
    _note(vault, _preserved(vault, "first.mp3"), entity_rel)
    EpistemicGraphIndex(vault).rebuild_all()
    second = _preserved(vault, "second.mp3")

    resolved = _resolve_for(vault, second)

    assert [(t.term, t.source) for t in resolved.terms] == [("Vantor", "channel")]
    assert resolved.withheld == 0


def test_an_entity_marked_name_mentions_skip_never_enters_the_catalogue(vault: Path) -> None:
    entity_rel = _entity(vault, "Vantor", **{"name_mentions": "skip"})
    _note(vault, _preserved(vault, "first.mp3"), entity_rel)
    EpistemicGraphIndex(vault).rebuild_all()
    second = _preserved(vault, "second.mp3")

    assert _resolve_for(vault, second).terms == ()


def test_a_page_moved_into_a_restricted_scope_is_withheld_from_that_channel(vault: Path) -> None:
    """Spec scenario: an Entity page that moves into a restricted scope leaves the usable names."""
    entity_rel = _entity(vault, "Vantor")
    _note(vault, _preserved(vault, "first.mp3"), entity_rel)
    EpistemicGraphIndex(vault).rebuild_all()
    second = _preserved(vault, "second.mp3")

    before = _resolve_for(vault, second)
    governance = vault / "Knowledge Base" / "_Governance" / "scopes"
    governance.mkdir(parents=True, exist_ok=True)
    (governance / "restricted.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC9\npaths: ["**/Entities/People/Vantor.md"]\n',
        encoding="utf-8",
    )
    from exomem.governance import egress, policy

    policy._CACHE.clear()
    egress.clear_decision_memo()
    after = _resolve_for(vault, second)

    assert before.strings == ("Vantor",)
    assert after.terms == () and after.withheld == 1
