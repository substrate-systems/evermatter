"""A voice profile's person link, and a speaker-scoped search that returns the speaker's lines (D9, D10).

Everything runs on the real profile store, the real entity writer and the real search over a temporary vault.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from evermatter import __main__ as cli
from evermatter import commands, enroll_speaker, speaker_links, voice_profiles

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

    assert speaker_links.linked_page(vault, rec["entity"]).path == path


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
