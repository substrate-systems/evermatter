"""A scene of an excluded video, or a part of an excluded Source, answers as if that video or Source were missing.

Such a page takes its scopes from its parent. The scopes of a missing parent are unknown, so the page is withheld. An
excluded parent must lend none either: `_access.yaml` names only the parent, and the child lies beside it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest
import yaml
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_access_doors import _scrubbed
from test_derived_identifier_egress import (
    KB,
    NOTES,
    _call,
    _filler,
    _materialize,
    _page,
    _principal,
    _reset,
    _text,
    _writer,
)
from test_derived_identifier_egress import granted_writer as granted_writer

from evermatter.extraction_parts import part_path
from evermatter.governance import egress
from evermatter.governance.connector_boundary import CONFIG_ENV
from evermatter.governance.principal import owner_principal, request_scope

VIDEO, SOURCE = f"{NOTES}/Reef/clip.mp4.md", f"{NOTES}/Reef/long.md"
SCENE = f"{VIDEO[:-3]}.frames/scene-0001.jpg.md"
PART = part_path(Path(SOURCE), 2).as_posix()
WORDS = {SCENE: "marmalade", PART: "quincetree"}
RULES = "excluded:\n  - Notes/Reef/clip.mp4.md\n  - Notes/Reef/long.md\n"
READS = [
    *((command, {"path": path}) for command in ("read_memory", "get") for path in WORDS),
    *((command, {"query": word, **extra}) for command in ("find", "ask_memory") for word in WORDS.values()
      for extra in ({}, {"mode": "keyword"}, {"limit": 1})),
    ("find", {"query": "marmalade", "result_level": "unit"}),
    ("activate_context", {"turn": "What do we know about marmalade?"}),
    ("browse_memory", {"path": f"{NOTES}/Reef"}),
    ("graph_context", {"path": SCENE}),
    ("overview", {}),
    *(("transfer_artifact", {"operation": "download", "artifact": path}) for path in WORDS),
]


def _vault(root: Path, *, parents: bool, rules: str, scope: str) -> Path:
    pages = {
        **_filler(),
        SCENE: _page("Scene", "- [fact] marmalade on the reef. ^fruit", type="source", parent_media=VIDEO[:-3]),
        PART: _page("Long 2", "quincetree in the second part.", type="source", part_of=SOURCE),
    }
    if parents:
        pages[VIDEO] = _page("Clip", "The clip.", type="source", media_type="video")
        pages[SOURCE] = _page("Long", "The first part.", type="source")
    if rules:
        pages[f"{KB}/_access.yaml"] = rules
    return _materialize(root / "vault", pages, "external", scope)


def _answers(vault: Path) -> dict[str, str]:
    return {f"{command} {asked}": _scrubbed(_text(_call(vault, _principal("external"), command, **asked)))
            for command, asked in READS}


@pytest.mark.parametrize("late", [False, True], ids=["from-the-start", "after-the-build"])
def test_a_child_of_an_excluded_parent_answers_as_one_of_a_missing_parent(tmp_path: Path, late: bool) -> None:
    rules = "" if late else RULES
    excluded, missing = (
        _vault(tmp_path / name, parents=name == "excluded", rules=rules, scope="Notes/Sealed/**")
        for name in ("excluded", "missing")
    )
    if late:
        before = _answers(excluded)
        assert any("marmalade on the reef" in text for text in before.values()), "the control: the scene is open"
        _answers(missing)
        for vault in (excluded, missing):
            (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
    one, two = _answers(excluded), _answers(missing)
    told = {read: (one[read][:600], two[read][:600]) for read in one if one[read] != two[read]}
    assert not told, told
    assert not any("marmalade on" in text or "quincetree in" in text for text in one.values())

    for command, asked in (("read_memory", {"path": SCENE}), ("find", {"query": WORDS[SCENE]})):
        answer = _text(_call(excluded, owner_principal(surface="mcp"), command, **asked))
        assert "marmalade on" in answer, f"the unrestricted owner excluded only the parent: {answer}"
    (excluded / KB / "_access.yaml").unlink()
    opened = _answers(excluded)
    assert "marmalade on" in opened["find {'query': 'marmalade'}"], "the removal counts from the next request"
    assert not late or opened == before


CLIP, PHOTO = VIDEO[:-3], f"{NOTES}/Reef/photo.jpg"
SHOT = f"{CLIP}.frames/scene-001-t10000ms.jpg"
TAGGED = {
    f"{KB}/_Governance/scopes/tagged.yaml": (
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC1\nname: Tagged\ntags: ["confidential"]\n'),
    f"{KB}/_Governance/rules/tagged.yaml": (
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC2\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FC1"]\n'
        f"audience: external\nceiling: {egress.LEVEL_NONE}\n"),
}


def _card(path: str, words: str, artifact_class: str, **more: object) -> str:
    """The page of the binary at `path`, which holds `words`, with the descriptor that binds the two."""
    bound = {
        "version": 1, "state": "classified", "artifact_class": artifact_class, "artifact_path": path,
        "artifact_sha256": hashlib.sha256(words.encode()).hexdigest(), "artifact_size": len(words),
        "semantics": {"projects": [], "tags": [], "types": ["source"], "classes": []}, **more,
    }
    fields = {"type": "source", "title": "Card", "evidence_file": path, "governance_companion": bound}
    return f"---\n{yaml.safe_dump(fields, sort_keys=False)}---\n# Card\n\nA card.\n"


@pytest.mark.parametrize(("picture", "hidden"), [
    (SHOT, (CLIP, VIDEO)), (SHOT, (CLIP,)), (SHOT, (VIDEO,)), (SHOT, (f"{SHOT}.md",)), (PHOTO, (f"{PHOTO}.md",)),
], ids=["video-and-page", "video", "page-of-the-video", "page-of-the-scene", "page-of-a-picture"])
def test_a_picture_shows_no_more_than_its_excluded_page_or_video(tmp_path: Path, picture: str, hidden: tuple[str, ...]) -> None:
    """A rule selects by tag, so the scopes of a picture come from the page and the video that its descriptor binds."""
    frame = {"parent_path": CLIP, "parent_sha256": hashlib.sha256(b"video bytes").hexdigest(), "frame_timestamp_ms": 10000}
    pages = {
        **_filler(), **TAGGED, CLIP: "video bytes", VIDEO: _page("Clip", "The clip.", type="source", media_type="video"),
        SHOT: "shot bytes", f"{SHOT}.md": _card(SHOT, "shot bytes", "scene_frame", **frame),
        PHOTO: "photo bytes",
        f"{PHOTO}.md": _card(PHOTO, "photo bytes", "media", media_type="image", original_filename="photo.jpg"),
    }
    vault = _materialize(tmp_path / "vault", pages, "external", "Notes/Sealed/**")

    def shown() -> tuple[bool, str]:
        _reset()
        with request_scope(_principal("external")):
            allowed = egress.release_allows_download(vault, picture)
        return allowed, _text(_call(vault, _principal("external"), "read_media", path=picture))

    assert shown()[0], "the control: the picture is open"
    (vault / KB / "_access.yaml").write_text(
        "excluded:\n" + "".join(f"  - {path.removeprefix(KB + '/')}\n" for path in hidden), encoding="utf-8")
    allowed, excluded = shown()
    assert not allowed, excluded
    (vault / picture).unlink()
    assert excluded == shown()[1], "a withheld picture answers as a missing one"


def _edit(old: str, **more: object) -> dict:
    return {"kind": "replace_string", "old_string": old, "new_string": "plain", **more}


CLAIM = {"type": "source", "parent_media": VIDEO[:-3]}
WRITES = [
    ("edit_memory", {"path": SCENE, "why": "w", "operation": _edit("marmalade", validate_only=True)}),
    ("edit_memory", {"path": SCENE, "why": "w", "operation": _edit("marmalade", expected_hash="0" * 64)}),
    *(("manage_memory_file", {"operation": operation, **asked}) for operation, asked in (
        ("move", {"old_path": SCENE, "new_path": f"{NOTES}/Reef/moved.md"}),
        ("append", {"path": SCENE, "content": "More."}),
        ("delete", {"path": PART, "confirm": True}),
        ("create", {"path": PART, "content": "# New", "overwrite": True}),
        # The writer's own page in the folder of the scenes guesses that the video exists.
        ("create", {"path": f"{Path(SCENE).parent.as_posix()}/scene-0009.jpg.md", "content": "# Mine", "frontmatter": CLAIM}),
    )),
]


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("late", [False, True], ids=["from-the-start", "after-the-build"])
def test_a_restricted_writer_learns_of_an_excluded_parent_from_no_write(tmp_path: Path, late: bool) -> None:
    config = Path(os.environ[CONFIG_ENV])  # An inbox takes no page that inherits its scopes, so it is a folder of its own.
    config.write_text(json.dumps({**json.loads(config.read_text()), "capture_paths": [f"{KB}/Inbox"]}), encoding="utf-8")
    vaults = [
        _vault(tmp_path / name, parents=name == "excluded", rules="" if late else RULES, scope="Notes/Sealed/**")
        for name in ("excluded", "missing")
    ]
    if late:
        before = _call(vaults[0], _writer("external"), *WRITES[0][:1], **WRITES[0][1])
        assert "__error__" not in before, f"the control: the writer may edit the scene: {before}"
        for vault in vaults:
            (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
    for command, asked in WRITES:
        one, two = (_scrubbed(_text(_call(vault, _writer("external"), command, **asked))) for vault in vaults)
        assert one == two, (command, asked, one[:600], two[:600])
        assert "__error__" in one, (command, asked, one[:600])


@pytest.mark.parametrize("late", [False, True], ids=["from-the-start", "after-the-build"])
def test_the_trash_shows_no_scene_that_an_excluded_video_withheld(tmp_path: Path, late: bool) -> None:
    """The copy in the trash leads to no parent, so the deletion decides that it stays withheld."""
    told = []
    for name in ("excluded", "missing"):
        vault = _vault(tmp_path / name, parents=name == "excluded", rules="" if late else RULES, scope="Notes/Sealed/**")
        (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
        owner = owner_principal(surface="mcp")
        gone = _call(vault, owner, "manage_memory_file", operation="delete", path=SCENE, confirm=True)
        assert "__error__" not in gone, gone
        listed = _text(_call(vault, owner, "browse_memory", path=f"{KB}/_trash"))
        [entry] = set(re.findall(r'[0-9-]{10}/[^"]*scene-0001[.]jpg[.]md(?=[".])', listed))
        copy = f"{KB}/_trash/{entry}"
        for command, asked in (
            ("read_memory", {"path": copy}), ("browse_memory", {"path": Path(copy).parent.as_posix()}),
            ("read_memory", {"path": SCENE}), ("find", {"query": "marmalade"}),
            ("manage_memory_file", {"operation": "recover", "trash_path": copy}),
        ):
            answer = _text(_call(vault, _principal("external"), command, **asked))
            for shown, sent in ((copy, "the copy"), (SCENE, "the scene"), (Path(copy).parent.as_posix(), "the trash")):
                answer = re.sub(re.escape(shown) + r"(?![.]meta)", sent, answer)  # What the call named itself.
            assert "marmalade on" not in answer and "scene-0001" not in answer, (command, answer)
            told.append(_scrubbed(answer))
    half = len(told) // 2
    assert told[:half] == told[half:]


def test_the_record_of_a_deletion_shows_with_what_was_deleted(tmp_path: Path) -> None:
    """The name of the record holds the path of the page or the folder that was deleted."""
    pages = {f"{NOTES}/{place}.md": _page(place, f"Word {place}.") for place in ("Sealed/one", "Sealed/deep/two", "Open/three", "Plain/four")}
    vault = _materialize(tmp_path / "vault", {**_filler(), **pages}, "external", "Notes/Sealed/**")
    owner = owner_principal(surface="mcp")
    for path in ("Sealed/one.md", "Sealed/deep", "Open/three.md", "Plain"):
        gone = _call(vault, owner, "manage_memory_file", operation="delete", path=f"{NOTES}/{path}", confirm=True, recursive=True)
        assert "__error__" not in gone, gone
    trash = f"{KB}/_trash"
    listed = _text(_call(vault, _principal("external"), "manage_memory_file", operation="list", path=NOTES))
    assert "Sealed" not in listed, listed
    numbered = _call(vault, _principal("external"), "manage_memory_file", operation="trash-list")["entries"]
    assert all(entry["inbound_link_count_at_trash"] is entry["force_orphan_used"] is None for entry in numbered), numbered
    for command, asked in (
        ("browse_memory", {"path": trash}), ("manage_memory_file", {"operation": "list", "path": trash, "recursive": True}),
        ("manage_memory_file", {"operation": "trash-list"}),
    ):
        guest, own = (_text(_call(vault, who, command, **asked)) for who in (_principal("external"), owner))
        assert "Sealed" not in guest, (command, guest)
        if asked.get("operation") != "trash-list":  # That list holds no stored page for a guest.
            assert "Notes__Open__three.md.meta.json" in guest and "Notes__Plain.meta.json" in guest, (command, guest)
        assert "Notes__Sealed__deep.meta.json" in own, (command, own)
