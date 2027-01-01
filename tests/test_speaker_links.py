"""A voice profile's person link, and a speaker-scoped search that returns the speaker's lines (D9, D10).

Everything runs on the real profile store, the real entity writer and the real search over a temporary vault.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from evermatter import __main__ as cli
from evermatter import access, commands, enroll_speaker, find, speaker_links, voice_profiles
from evermatter.governance import egress, membership, policy
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope

RECORDING = "Knowledge Base/Sources/Audio/garden-meeting.m4a.md"
TIMED = "\n".join([
    "[0:05] [Alice]: we should buy rain barrels before autumn",
    "[0:12] [Bob]: rain barrels cost too much this year",
    "[0:20] [Alice]: then we share the rain barrels with the school",
    "[0:31] [Bob]: fine by me",
])
MERGED = "\n".join([
    "[Alice]: we should buy rain barrels before autumn",
    "[Bob]: rain barrels cost too much this year",
    "[Alice]: then we share the rain barrels with the school",
])


def _recording(vault: Path, text: str) -> None:
    page = vault / RECORDING
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        "---\ntype: source\ntitle: garden-meeting.m4a\nsource_type: other\nmedia_type: audio\n"
        "evidence_file: Knowledge Base/Evidence/Audio/garden-meeting.m4a\n"
        "extracted_by: faster-whisper:large-v3+timed+diarized\nspeakers: [Alice, Bob]\n---\n\n"
        f"# garden-meeting.m4a\n\n## Extracted text\n\n{text}\n",
        encoding="utf-8",
    )


def _entity(vault: Path, entity_type: str, name: str, aliases: list[str] | None = None) -> str:
    created = commands.op_connect_memory(
        vault, operation="create-entity", entity_type=entity_type, name=name,
        summary=f"A synthetic {entity_type} for a voice link test.", aliases=aliases,
    )
    return created["path"]


def _profile(vault: Path, name: str = "Alice") -> Path:
    store = voice_profiles.voice_profiles_path(vault)
    voice_profiles.save_profile(store, name, np.array([1.0, 0.0, 0.0]), vault_root=vault)
    return store


def _hit(vault: Path, query: str, speakers: list[str]) -> dict:
    hits = commands.op_find(vault, query=query, speakers=speakers, mode="keyword")
    hits = hits["hits"] if isinstance(hits, dict) else hits
    return next(hit for hit in hits if hit["path"] == RECORDING)


def test_a_voice_cannot_link_to_a_page_whose_type_is_no_person(vault: Path, capsys) -> None:
    """Catches a profile that points at a company or a topic: a search by that page would name a voice."""
    store = _profile(vault)
    _entity(vault, "organization", "Kestrel Farm Partners")
    before = store.read_bytes()

    code = cli._enroll_speaker_main(["--name", "Alice", "--person", "Kestrel Farm Partners", "--vault", str(vault)])

    assert code == 1
    err = capsys.readouterr().err
    assert "LINK_NOT_A_PERSON" in err and "'person' trait" in err
    assert store.read_bytes() == before


def test_a_link_follows_its_person_page_through_a_rename_and_goes_with_it(vault: Path, capsys) -> None:
    """Catches a link that a rename breaks, or a removal that takes the profile's voice with it."""
    _recording(vault, TIMED)
    store = _profile(vault)
    path = _entity(vault, "person", "Alice Rivera", aliases=["Ally"])
    assert cli._enroll_speaker_main(["--name", "Alice", "--person", "Alice Rivera", "--vault", str(vault)]) == 0

    # The linked page's alias finds what the voice said.
    assert _hit(vault, "rain barrels", ["Ally"])
    renamed = Path(path).with_name("Alice Rivera-Stone.md").as_posix()
    commands.op_move_file(vault, path, renamed, fields={"title": "Alice Rivera-Stone"})
    assert _hit(vault, "rain barrels", ["Alice Rivera-Stone"])
    capsys.readouterr()
    cli._list_speakers_main(["--vault", str(vault)])
    assert "linked to Alice Rivera-Stone" in capsys.readouterr().out

    commands.op_delete(vault, renamed, confirm=True)
    assert speaker_links.drop_gone(vault) == ["Alice"]
    kept = voice_profiles.load_store(store, vault_root=vault)["Alice"]
    assert "entity" not in kept and kept["centroids"] and kept["samples"] == 1
    hits = commands.op_find(vault, query="rain barrels", speakers=["Ally"], mode="keyword")
    assert not any(hit["path"] == RECORDING for hit in (hits["hits"] if isinstance(hits, dict) else hits))


def _linked(vault: Path) -> tuple[Path, str]:
    """A profile linked to a person page; the profile store and the page's path."""
    store = _profile(vault)
    path = _entity(vault, "person", "Alice Rivera", aliases=["Quillfeather"])
    assert cli._enroll_speaker_main(["--name", "Alice", "--person", "Alice Rivera", "--vault", str(vault)]) == 0
    return store, path


def _link(vault: Path, store: Path) -> str | None:
    return voice_profiles.entities(store, vault_root=vault).get("Alice")


def test_a_closed_folder_hides_a_person_and_keeps_the_link(vault: Path) -> None:
    """Catches a link deleted for good because its page was closed for a while."""
    store, path = _linked(vault)
    linked = _link(vault, store)
    folder = Path(path).parent.relative_to("Knowledge Base").as_posix()
    (vault / "Knowledge Base" / "_access.yaml").write_text(f"excluded:\n  - {folder}\n", encoding="utf-8")
    access._CACHE.clear()
    assert access.refuse_if_excluded(vault, path)

    assert speaker_links.drop_gone(vault) == [] and _link(vault, store) == linked


def test_a_page_with_a_broken_header_keeps_the_link(vault: Path) -> None:
    """Catches a link deleted while a person edits the page's header."""
    store, path = _linked(vault)
    linked = _link(vault, store)
    page = vault / path
    whole = page.read_text(encoding="utf-8")
    page.write_text(whole.replace("---\n", "---\nbroken: [\n", 1), encoding="utf-8")

    assert speaker_links.drop_gone(vault) == [] and _link(vault, store) == linked

    # A page without an id that only cites the person does not hold the link.
    page.write_text(f"# Index\n\nSee {linked}.\n", encoding="utf-8")
    assert speaker_links.drop_gone(vault) == ["Alice"]


@pytest.mark.parametrize("missing", ["the whole vault", "its content"])
def test_a_vault_that_is_not_there_keeps_the_link(vault: Path, tmp_path: Path, missing: str) -> None:
    """Catches a link deleted because the disk that holds the pages was not mounted."""
    store, _path = _linked(vault)
    linked = _link(vault, store)
    pages, away = vault / "Knowledge Base", tmp_path / "away"
    pages.rename(away)
    if missing == "its content":
        pages.mkdir()

    assert speaker_links.drop_gone(vault) == []
    if missing == "its content":
        pages.rmdir()
    away.rename(pages)
    assert _link(vault, store) == linked and speaker_links.drop_gone(vault) == []


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a folder that this user cannot list")
def test_a_folder_that_cannot_be_listed_keeps_the_link(vault: Path) -> None:
    """Catches a link deleted because the census passed over a folder without a word."""
    store, path = _linked(vault)
    linked, folder = _link(vault, store), (vault / path).parent
    mode = folder.stat().st_mode
    folder.chmod(0)
    try:
        assert speaker_links.drop_gone(vault) == []
    finally:
        folder.chmod(mode)
    assert _link(vault, store) == linked


def test_a_page_that_the_first_scan_missed_keeps_the_link(vault: Path, monkeypatch) -> None:
    """Catches a link deleted because the page's disk came back between the two scans, or its index lagged."""
    _recording(vault, TIMED)
    store, path = _linked(vault)
    linked = _link(vault, store)
    monkeypatch.setattr(speaker_links.memory_refs, "paths_for_ids_read_only", lambda *_args: {})

    assert speaker_links.drop_gone(vault) == [] and _link(vault, store) == linked

    trashed = vault / "Knowledge Base" / "_trash" / "person.md"
    trashed.parent.mkdir(parents=True, exist_ok=True)
    (vault / path).rename(trashed)
    assert speaker_links.drop_gone(vault) == ["Alice"]


def test_a_link_made_during_the_scan_stays(vault: Path, monkeypatch) -> None:
    """Catches the removal of a link that the person changed to another page meanwhile."""
    store, _path = _linked(vault)
    other = "evermatter://memory/6d1c8f52-0a51-4c2e-9a37-2f0d1f6a7b11"

    def gone(_root: Path, refs: list[str]) -> frozenset[str]:
        voice_profiles.set_entity(store, "Alice", other, vault_root=vault)
        return frozenset(refs)

    monkeypatch.setattr(speaker_links, "refs_gone", gone)
    assert speaker_links.drop_gone(vault) == [] and _link(vault, store) == other


def test_a_search_by_speaker_goes_on_while_the_index_of_ids_catches_up(vault: Path, monkeypatch) -> None:
    """Catches a search that fails as a whole because one link of a voice leads to no page yet, and a reply that leaves
    out the lines of a linked name without a word."""
    _recording(vault, TIMED)
    _linked(vault)

    def warming(*_args, **_kwargs):
        raise find.RetrievalIndexWarming(site="reference_sidecar")

    with monkeypatch.context() as broken:
        broken.setattr(speaker_links.page_names, "resolve_reference", warming)
        find.clear_cache()
        reply = commands.op_find(vault, query="rain barrels", speakers=["Alice"], mode="keyword")
        assert [hit["path"] for hit in reply["hits"]] == [RECORDING]
        assert reply["warming"]["components"] == [speaker_links.NAMES_COMPONENT]
        assert "known by another name" in commands._search_notice(reply)
        assert not commands.op_find(vault, query="rain barrels", speakers=["Quillfeather"], mode="keyword")["hits"]

    # The answer without the names is no answer to keep.
    assert _hit(vault, "rain barrels", ["Quillfeather"])


@pytest.mark.parametrize("ceiling", [0, 1, 4])
def test_a_speaker_filter_confirms_no_name_of_a_page_the_caller_may_not_see(vault: Path, ceiling: int) -> None:
    """Catches a restricted caller that learns a person's name or alias by guessing it as a speaker."""
    _recording(vault, TIMED)
    _store, path = _linked(vault)
    rules = vault / "Knowledge Base" / "_Governance"
    scope, rule = "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FB0"
    for folder in ("scopes", "rules"):
        (rules / folder).mkdir(parents=True, exist_ok=True)
    glob = json.dumps([Path(path).relative_to("Knowledge Base").as_posix()])
    (rules / "scopes" / "w.yaml").write_text(
        f"governance_version: 1\nid: {scope}\nname: Withheld\npaths: {glob}\n", encoding="utf-8")
    (rules / "rules" / "w.yaml").write_text(
        f'governance_version: 1\nid: {rule}\nscope_ids: ["{scope}"]\naudience: external\nceiling: {ceiling}\n',
        encoding="utf-8")
    policy._CACHE.clear()
    policy._LAST_GOOD.clear()
    membership.clear_memo()
    egress.clear_decision_memo()
    find.clear_cache()

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", resolved=True)):
        for guess in ("Quillfeather", "Alice Rivera"):
            assert speaker_links.with_linked_names(vault, [guess]) == [guess]
        assert _hit(vault, "rain barrels", ["Alice"])
    with library_scope():
        assert speaker_links.with_linked_names(vault, ["Quillfeather"]) == ["Quillfeather", "Alice"]


def test_a_speaker_scoped_search_returns_only_that_speaker_s_lines_with_their_times(vault: Path) -> None:
    """Catches another speaker's words reaching an agent as the requested speaker's, or a line with no end."""
    _recording(vault, TIMED)

    passage = _hit(vault, "share the rain barrels", ["Alice"])["passage"]
    assert passage["lines"] == [{
        "start": "0:20", "end": "0:31", "text": "[0:20] [Alice]: then we share the rain barrels with the school",
    }]
    assert "Bob" not in passage["text"]

    missed = _hit(vault, "cost too much", ["Alice"])["passage"]
    assert missed["lines"] == [] and missed["note"] == "The matched passage holds no line of Alice."

    # The last line of a transcript has no next line, so its end is unknown.
    last = _hit(vault, "fine by me", ["Bob"])["passage"]
    assert last["lines"] == [{"start": "0:31", "end": "unknown", "text": "[0:31] [Bob]: fine by me"}]

    # Without a speaker the passage is the search's own.
    plain = commands.op_find(vault, query="share the rain barrels", mode="keyword")
    plain = next(hit for hit in (plain["hits"] if isinstance(plain, dict) else plain) if hit["path"] == RECORDING)
    assert "lines" not in plain["passage"]


def test_merged_turns_give_each_line_of_the_speaker_unknown_times(vault: Path) -> None:
    """Catches a time made up for a transcript that carries none."""
    _recording(vault, MERGED)

    passage = _hit(vault, "share the rain barrels", ["Alice"])["passage"]
    assert passage["lines"]
    assert all(line["start"] == "unknown" and line["end"] == "unknown" for line in passage["lines"])
    assert all(line["text"].startswith("[Alice]:") for line in passage["lines"])


def test_enrolling_with_a_person_links_the_new_profile(vault: Path, tmp_path: Path, monkeypatch) -> None:
    """Catches `enroll-speaker --person` storing the voice but not the link it was asked for."""
    from evermatter import voice_embed

    path = _entity(vault, "person", "Alice Rivera")
    sample = tmp_path / "voice.wav"
    sample.write_bytes(b"RIFF....")
    monkeypatch.setattr(voice_embed, "embed_spans", lambda p, spans: np.array([1.0, 0.0, 0.0]))

    rec = enroll_speaker.enroll_speaker(sample, "Alice", person="Alice Rivera", vault_root=vault)

    assert speaker_links.linked_page(vault, rec["entity"], visible=None).path == path


def test_a_kept_voice_takes_its_person_in_one_command(vault: Path, monkeypatch) -> None:
    """Defect: `--voice` with `--person` links a profile and never keeps the voice."""
    kept = []

    def keep_voice(voice, name, **options):
        kept.append((voice, name, options["person"]))
        return {"samples": 1, "relabelled": [], "not_relabelled": []}

    monkeypatch.setattr(enroll_speaker, "keep_voice", keep_voice)
    assert cli._enroll_speaker_main(
        ["--voice", "voice-1", "--name", "Alice", "--person", "Alice Rivera", "--yes", "--vault", str(vault)]) == 0
    assert kept == [("voice-1", "Alice", "Alice Rivera")]
