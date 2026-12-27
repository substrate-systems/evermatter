"""One item has one release decision, whichever of its files a caller names and however its bytes are held."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unicodedata
from pathlib import Path

import pytest
import yaml

from evermatter import artifact_recovery, preserve, state_paths
from evermatter.governance import egress, membership, policy, principal

SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FC0"
RULE = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
ISSUER = "https://archive.example"
OTHER = "01ARZ3NDEKTSV4RRFFQ69G5FC3"
GUEST = "external"
PROSE = "Notes on the trial of the blue kiln."
MARKED = f"---\ntype: note\ntags: [kiln]\n---\n{PROSE}\n".encode()
PLAIN = f"---\ntype: note\ntags: [garden]\n---\n{PROSE}\n".encode()


def _policy(vault: Path, *, rule: bool) -> None:
    governance = vault / "Knowledge Base/_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "scopes/kiln.yaml").write_text(
        f"governance_version: 1\nid: {SCOPE}\nname: Kiln\ntags: [kiln]\n", encoding="utf-8")
    if rule:
        (governance / "rules").mkdir(exist_ok=True)
        (governance / "rules/kiln.yaml").write_text(
            f'governance_version: 1\nid: {RULE}\nscope_ids: ["{SCOPE}"]\naudience: {GUEST}\nceiling: 0\n',
            encoding="utf-8")


@pytest.fixture(params=["rule", "ceiling"])
def guest(request, vault, tmp_path, monkeypatch):
    """A caller from whom the marked pages are withheld, once by a rule and once by the ceiling of their client."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    _policy(vault, rule=request.param == "rule")
    if request.param == "rule":
        return principal.RequestPrincipal(audience_id=GUEST)
    config = tmp_path / "boundary.json"
    config.write_text(json.dumps({
        "version": 1, "default_denied_scope_ids": [SCOPE],
        "clients": [{"issuer": ISSUER, "client_id": "limited", "denied_scope_ids": [SCOPE],
                     "writable_scope_ids": []}],
    }), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))
    monkeypatch.setenv("EVERMATTER_BASE_URL", ISSUER)
    from evermatter.activation_manifest import ensure_manifest

    with principal.request_scope(principal.owner_principal(surface="library")):
        ensure_manifest(vault)
    return principal.RequestPrincipal(
        principal.owner_principal().audience_id, surface="oauth", client_binding=principal.ClientBinding(ISSUER, "limited"),
    )


def _held(vault: Path, path: str, who) -> bytes | None:
    try:
        with artifact_recovery.stage(vault, path, who) as (copied, _):
            return artifact_recovery.reserved_paths.read_held(copied, 0, copied.size)
    except artifact_recovery.RecoveryUnavailable:
        return None


def _page(vault: Path, path: str, who) -> bool:
    with principal.request_scope(who):
        return bool(egress.release_level_for(vault, path, principal=who) == egress.LEVEL_FULL)


def _saved(vault: Path, text: bytes, name: str = "kiln.md"):
    with principal.request_scope(principal.owner_principal(surface="library")):
        return preserve.preserve_bytes(vault, scope="work", category="exports", filename=name, data=text)


@pytest.mark.parametrize("text, readable", [
    (MARKED, False), (PLAIN, True), (PROSE.encode(), True),
    (b"---\ntags: [kiln\n---\n" + PROSE.encode(), False),
], ids=["marked", "plain", "bare", "damaged"])
def test_a_stored_page_is_handed_out_only_to_a_caller_who_may_read_it(vault, guest, text, readable):
    path = _saved(vault, text).path
    assert _page(vault, path, guest) is readable
    assert _held(vault, path, guest) == (text if readable else None)
    assert _held(vault, path, principal.owner_principal()) == text


def test_the_held_copy_gives_each_right_that_the_page_gives_and_no_more(vault, guest):
    for text, name, readable in ((MARKED, "kiln.md", False), (PLAIN, "garden.MD", True)):
        path = _saved(vault, text, name).path
        with artifact_recovery.stage(vault, path, principal.owner_principal()) as (copied, _):
            with principal.request_scope(guest):
                assert egress.release_allows_download(vault, path, principal=guest, artifact_copy=copied) is readable
                assert egress.release_allows_frames(vault, path, principal=guest, artifact_copy=copied) is readable


def test_a_page_too_long_to_decide_is_not_handed_out(vault, guest, monkeypatch):
    path = _saved(vault, PLAIN).path
    monkeypatch.setattr(egress, "_MAX_DECIDED_TEXT", len(PLAIN) - 1)
    assert _held(vault, path, guest) is None
    assert _held(vault, path, principal.owner_principal()) == PLAIN


def _tag_page(vault: Path, saved, tag: str) -> None:
    page = vault / saved.sidecar_path
    text = page.read_text(encoding="utf-8")
    assert "\ntags:" in text
    head, _, rest = text.partition("\ntags:")
    held = ""
    if "\nbinary_sha256:" not in text:  # Extraction records these for a media file; a hold needs them.
        data = (vault / saved.path).read_bytes()
        held = (f"original_filename: {Path(saved.path).name}\n"
                f"binary_sha256: {hashlib.sha256(data).hexdigest()}\nbinary_size: {len(data)}\n")
    page.write_text(f"{head}\ntags: [{tag}]\n{held}{rest.partition(chr(10))[2]}", encoding="utf-8")


@pytest.mark.parametrize("name", ["clay.bin", "clay.pdf", "clay.png", "clay.txt", "clay.md"])
def test_a_stored_file_is_handed_out_only_to_a_caller_who_may_read_its_page(vault, guest, name):
    data = PROSE.encode()
    for tag, readable in (("garden", True), ("kiln", False)):
        saved = _saved(vault, data, f"{tag}-{name}")
        _tag_page(vault, saved, tag)
        assert _page(vault, saved.sidecar_path, guest) is readable
        assert _held(vault, saved.path, guest) == (data if readable else None)
        assert _download(vault, saved.path, guest) is readable
        assert _held(vault, saved.path, principal.owner_principal()) == data


def _download(vault: Path, path: str, who) -> bool:
    with principal.request_scope(who):
        return egress.release_allows_download(vault, path, principal=who)


def _select(vault: Path, selector: str) -> None:
    scope = vault / "Knowledge Base/_Governance/scopes/kiln.yaml"
    scope.write_text(scope.read_text(encoding="utf-8").replace("tags: [kiln]", selector), encoding="utf-8")


@pytest.mark.parametrize("selector", [
    "tags: [kiln]", 'paths: ["Evidence/work/exports/clip.mp4.md"]', 'paths: ["Evidence/work/exports/clip.mp4"]',
], ids=["tag", "page", "file"])
def test_a_picture_of_a_scene_follows_its_video(vault, guest, selector):
    data = b"\x00" * 64
    video = _saved(vault, data, "clip.mp4")
    picture = f"{video.path}.frames/scene-001-t0ms.jpg"
    (vault / picture).parent.mkdir()
    (vault / picture).write_bytes(b"picture")
    bound = {
        "version": 1, "state": "classified", "artifact_class": "scene_frame", "artifact_path": picture,
        "artifact_sha256": hashlib.sha256(b"picture").hexdigest(), "artifact_size": 7,
        "semantics": {"projects": [], "tags": [], "types": [], "classes": []},
        "parent_path": video.path, "parent_sha256": hashlib.sha256(data).hexdigest(), "frame_timestamp_ms": 0,
    }
    fields = {"type": "source", "title": "Scene", "parent_media": video.path, "evidence_file": picture,
              "governance_companion": bound}
    (vault / f"{picture}.md").write_text(f"---\n{yaml.safe_dump(fields)}---\n# Scene\n", encoding="utf-8")
    assert _download(vault, picture, guest)
    _select(vault, selector)
    if selector.startswith("tags"):
        _tag_page(vault, video, "kiln")
    assert not _download(vault, video.path, guest)
    assert not _download(vault, picture, guest)
    assert _download(vault, picture, principal.owner_principal())


@pytest.mark.parametrize("selector", ["tags: [kiln]", 'paths: ["Notes/**"]'], ids=["tag", "place"])
def test_an_unreadable_page_keeps_its_file_from_a_limited_caller(vault, guest, selector):
    saved = _saved(vault, PROSE.encode(), "clay.bin")
    _select(vault, selector)
    assert _download(vault, saved.path, guest)
    (vault / saved.sidecar_path).write_bytes(b"\xff\xfe not a page")
    assert not _page(vault, saved.sidecar_path, guest)
    assert not _download(vault, saved.path, guest)
    if selector.startswith("paths"):  # No scope needs the page here, so its damage does not reach the owner.
        assert _download(vault, saved.path, principal.owner_principal())
        assert egress.release_level_for_path_only(vault, saved.path, principal=guest) < egress.RELEASE_FLOOR
        assert egress.release_level_for_path_only(
            vault, saved.path, principal=principal.owner_principal()) == egress.LEVEL_FULL


def test_a_path_outside_the_vault_has_no_decision(vault):
    _policy(vault, rule=False)
    _select(vault, 'paths: ["Notes/**"]')
    with pytest.raises(membership.MembershipUnresolved):
        membership.evaluate_path_only(vault, "../clay.pdf", policy.load(vault)).require_classified()


@pytest.mark.parametrize("typed", ["{}", "./{}", "{folder}//{rest}", "{folder}/./{rest}", "{folder}/Evidence/../{rest}"])
def test_every_spelling_of_a_path_gets_the_answer_of_its_file(vault, guest, monkeypatch, typed):
    from evermatter import commands

    governance = vault / "Knowledge Base/_Governance/scopes/kiln.yaml"
    governance.write_text(governance.read_text(encoding="utf-8").replace("tags: [kiln]", 'paths: ["Evidence/work/**"]'),
                          encoding="utf-8")
    saved = {name: _saved(vault, b"\x00" * 64, name).path for name in ("kiln.mp4", "kiln.wav")}
    opened = []

    def reader(root, path, **options):
        opened.append(path)
        raise ValueError("opened")

    monkeypatch.setattr(commands._video_frames_module(), "get_frames", reader)
    monkeypatch.setattr("evermatter.audio_read.read_audio", reader)
    for name, media in (("kiln.mp4", "video"), ("kiln.wav", "audio")):
        folder, _, rest = saved[name].partition("/")
        path = typed.format(saved[name], folder=folder, rest=rest)
        with principal.request_scope(guest):
            assert not egress.release_allows_frames(vault, path)
            with pytest.raises(ValueError, match="^NOT_FOUND"):
                commands.op_read_media(vault, media=media, path=path)
        assert opened == []
        with principal.request_scope(principal.owner_principal()), pytest.raises(ValueError, match="^opened"):
            commands.op_read_media(vault, media=media, path=path)
        assert opened.pop() == saved[name]


def _add_scope(vault: Path, selector: str) -> None:
    (vault / "Knowledge Base/_Governance/scopes/other.yaml").write_text(
        f"governance_version: 1\nid: {OTHER}\nname: Other\n{selector}\n", encoding="utf-8")


def test_a_file_with_a_scope_of_its_own_still_follows_its_page_into_the_rest(vault, guest):
    saved = _saved(vault, PROSE.encode(), "clay.bin")
    _add_scope(vault, f'paths: ["{saved.path.partition("/")[2]}"]')
    assert _download(vault, saved.path, guest)
    _select(vault, "residual: true")
    assert not _page(vault, saved.sidecar_path, guest)
    assert not _download(vault, saved.path, guest)
    assert _download(vault, saved.path, principal.owner_principal())


def test_a_scope_that_serves_a_view_also_keeps_a_file_with_its_page(vault, guest):
    saved = _saved(vault, PROSE.encode(), "clay.bin")
    _select(vault, "tags: [kiln]\nserves_view: owner_memory")
    assert _download(vault, saved.path, guest)
    _tag_page(vault, saved, "kiln")
    assert not _download(vault, saved.path, guest)


@pytest.mark.parametrize("selector, tag, admitted", [
    ('paths: ["Evidence/**"]', "garden", True),
    ("tags: [garden]", "garden", False),
    ('paths: ["Evidence/**"]\nexclude: {tags: [garden]}', "garden", False),
], ids=["both", "page-alone", "file-alone"])
def test_a_view_shows_a_file_only_with_its_page(vault, selector, tag, admitted):
    _policy(vault, rule=False)
    saved = _saved(vault, PROSE.encode(), "clay.bin")
    _add_scope(vault, f"{selector}\nserves_view: owner_memory")
    _tag_page(vault, saved, tag)
    viewer = principal.owner_principal().with_read_view("owner_memory")
    assert _download(vault, saved.path, viewer) is admitted
    assert _download(vault, saved.path, principal.owner_principal())


@pytest.mark.parametrize("selector, released", [
    ("tags: [kiln]", False), ('paths: ["Notes/**"]', True),
], ids=["tag", "place"])
def test_a_dataset_card_counts_where_a_scope_needs_it(vault, guest, selector, released):
    path, card, data = "Knowledge Base/Data/firings.csv", "Knowledge Base/Notes/firings.md", b"amount\n42\n"
    (vault / path).parent.mkdir(parents=True, exist_ok=True)
    (vault / path).write_bytes(data)
    (vault / card).write_text("---\n" + yaml.safe_dump({
        "type": "dataset", "title": "Firings", "tags": ["kiln"], "data_file": path, "format": "csv",
        "governance_companion": {
            "version": 1, "state": "classified", "artifact_class": "dataset", "artifact_path": path,
            "artifact_sha256": hashlib.sha256(data).hexdigest(), "artifact_size": len(data), "format": "csv",
            "semantics": {"projects": [], "tags": [], "types": [], "classes": []},
        },
    }) + "---\nThe firings of the kiln.\n", encoding="utf-8")
    _select(vault, selector)
    assert not _page(vault, card, guest)
    assert _download(vault, path, guest) is released
    assert _download(vault, path, principal.owner_principal())


def test_a_page_that_only_shares_the_name_of_a_file_says_nothing_about_it(vault, guest):
    path = "Knowledge Base/Notes/clay.jpg"
    (vault / path).parent.mkdir(parents=True, exist_ok=True)
    (vault / path).write_bytes(b"photo")
    (vault / f"{path}.md").write_text("---\ntype: insight\ntags: [kiln]\n---\nOn clay.\n", encoding="utf-8")
    _select(vault, 'paths: ["Notes/clay.jpg.md"]')
    assert not _page(vault, f"{path}.md", guest)
    assert _download(vault, path, guest)


@pytest.mark.parametrize("excluded", ["clip.mp4", "clip.mp4.md"], ids=["video", "page"])
def test_an_excluded_video_keeps_the_pictures_of_its_scenes(vault, guest, excluded):
    video = _saved(vault, b"\x00" * 64, "clip.mp4")
    picture = f"{video.path}.frames/scene-001-t0ms.jpg"
    (vault / picture).parent.mkdir()
    (vault / picture).write_bytes(b"picture")
    _select(vault, 'paths: ["Notes/**"]')
    assert _download(vault, picture, guest)
    (vault / "Knowledge Base/_access.yaml").write_text(f"excluded:\n  - Evidence/work/exports/{excluded}\n", encoding="utf-8")
    assert not _download(vault, picture, guest)


def test_a_picture_of_a_scene_takes_the_rest_that_holds_its_video(vault, guest):
    video = _saved(vault, b"\x00" * 64, "clip.mp4")
    picture = f"{video.path}.frames/scene-001-t0ms.jpg"
    (vault / picture).parent.mkdir()
    (vault / picture).write_bytes(b"picture")
    place = "Evidence/work/exports/clip.mp4"
    _add_scope(vault, f'paths: ["{place}", "{place}.md", "{place}.frames/**"]')
    _select(vault, "residual: true")
    assert _download(vault, picture, guest)
    _add_scope(vault, f'paths: ["{place}.md", "{place}.frames/**"]')
    assert not _download(vault, video.path, guest)
    assert not _download(vault, picture, guest)


@pytest.mark.parametrize("page", [
    "---\ntype: source\nsource_type: other\n---\nOlder.\n",
    "---\ntags: [kiln]\n---\nNo type.\n",
    "---\ntype: insight\ntype: source\n---\nTwice.\n",
    "---\ntype: insight\ntitle: [\n---\nDamaged.\n",
    "---\ntype: insight\n\nNo end.\n",
], ids=["older-capture", "no-type", "two-types", "damaged", "no-end"])
def test_a_file_follows_a_page_beside_it_that_may_describe_it(vault, guest, page):
    path = "Knowledge Base/Evidence/work/exports/plan.pdf"
    (vault / path).parent.mkdir(parents=True, exist_ok=True)
    (vault / path).write_bytes(b"plan")
    _select(vault, 'paths: ["Evidence/work/exports/plan.pdf.md"]')
    assert _download(vault, path, guest)
    (vault / f"{path}.md").write_text(page, encoding="utf-8")
    assert not _download(vault, path, guest)


def test_a_picture_of_a_scene_is_held_when_the_labels_of_its_video_are_damaged(vault, guest):
    video = _saved(vault, b"\x00" * 64, "clip.mp4")
    picture = f"{video.path}.frames/scene-001-t0ms.jpg"
    (vault / picture).parent.mkdir()
    (vault / picture).write_bytes(b"picture")
    page = vault / f"{video.path}.md"
    page.write_text(page.read_text(encoding="utf-8").replace("type: source\n", "type: source\ntype: source\n", 1),
                    encoding="utf-8")
    assert not _download(vault, video.path, guest)
    assert not _download(vault, picture, guest)


@pytest.mark.parametrize("page", ["---\ntype: source\n---\nOlder.\n", "---\ntype: own-card\n---\nCard.\n", "Bare.\n"],
                         ids=["older-capture", "own-type", "bare"])
@pytest.mark.parametrize("path, beside", [
    ("Evidence/work/exports/plan.md", "plan-notes.md"),
    ("Evidence/work/exports/plan.md", "plan.md.md"),
    ("Sources/Other/plan.md", "plan-notes.md"),
    ("Sources/Other/plan.md", "plan.md.md"),
    ("evidence/work/exports/plan.md", "plan-notes.md"),
])
def test_a_markdown_file_follows_a_page_beside_it_in_each_place_a_page_may_have(vault, guest, path, beside, page):
    stored = f"Knowledge Base/{path}"
    (vault / stored).parent.mkdir(parents=True, exist_ok=True)
    (vault / stored).write_bytes(PLAIN)
    _select(vault, f'paths: ["{Path(path).with_name(beside).as_posix()}"]')

    def answers() -> list[bool]:
        with principal.request_scope(guest):
            return [
                egress.release_allows_download(vault, stored, principal=guest),
                egress.release_download_filter(vault, principal=guest)(stored),
                egress.original_download_filter(vault, principal=guest)(stored),
            ]

    assert answers() == [True] * 3
    (vault / stored).with_name(beside).write_text(page, encoding="utf-8")
    assert answers() == [False] * 3
    (vault / stored).with_name(beside).write_text("---\ntype: insight\n---\nA note of its own.\n", encoding="utf-8")
    assert answers() == [True] * 3


def test_a_file_whose_page_would_have_too_long_a_name_has_none(vault, guest):
    stored = f"Knowledge Base/Evidence/work/exports/{'n' * 250}.md"
    (vault / stored).parent.mkdir(parents=True, exist_ok=True)
    (vault / stored).write_bytes(PLAIN)
    _select(vault, 'paths: ["Notes/**"]')
    assert _download(vault, stored, guest)


@pytest.mark.parametrize("name", ["plan.md", "plan-notes.md", "Plan.MD", "a.b.md"])
@pytest.mark.parametrize("protected", [False, True])
def test_each_name_of_a_page_leads_back_to_its_markdown_file(name, protected):
    page = preserve.sidecar_page(Path("Sources") / name, protected=protected).as_posix()
    assert f"Sources/{name}" in preserve.markdown_originals(page)


@pytest.mark.parametrize("name", ["trip plan.md", "trip\u00a0plan.md", "cafe\u0301.md"])
def test_a_captured_file_follows_its_page_under_each_name(vault, guest, name):
    """The disk can hold a name in another form than the one that a door opens. A client's ceiling refuses such a page."""
    readable = guest.client_binding is None or unicodedata.is_normalized("NFKC", name)
    folder = "Knowledge Base/Sources/Other"
    (vault / folder).mkdir(parents=True, exist_ok=True)
    (vault / folder / name).write_text("---\ntype: source\n---\nThe trial.\n", encoding="utf-8")
    for tag, released in (("garden", True), ("kiln", False)):
        (vault / folder / f"{name[:-3]}-notes.md").write_text(
            f"---\ntype: source\ntags: [{tag}]\n---\nAbout the file.\n", encoding="utf-8")
        assert _page(vault, f"{folder}/{name}", guest) is (released and readable)
        assert _page(vault, f"{folder}/{name}", principal.owner_principal())


@pytest.mark.parametrize("beside", ["k-notes.md", "K-Notes.MD", "k.md.md"])
def test_a_request_for_many_files_of_a_folder_finds_each_page_and_looks_for_few_of_them(vault, guest, monkeypatch, beside):
    """A request that has looked for enough pages of a folder reads its names once. Each file gets the same answer."""
    folder = vault / "Knowledge Base/Sources/Other"
    folder.mkdir(parents=True, exist_ok=True)
    names = [f"{letter}.md" for letter in "abcdefghijkl"]
    for name in names:
        (folder / name).write_text("---\ntype: source\n---\nThe trial.\n", encoding="utf-8")
    (folder / beside).write_text("---\ntype: source\ntags: [kiln]\n---\nAbout the file.\n", encoding="utf-8")
    looked = []
    for name in ("_page_is_there", "_may_be_there"):
        monkeypatch.setattr(membership, name, lambda *args, look=getattr(membership, name): looked.append(args) or look(*args))

    def answers(ask) -> dict[str, bool]:
        looked.clear()
        with principal.request_scope(guest):
            return {name: ask(f"Knowledge Base/Sources/Other/{name}") for name in names}

    def released(path: str) -> bool:
        return egress.captured_page_permits(vault, path, guest, purpose=None)

    def has_none(path: str) -> bool:
        return not membership.has_page_beside(vault, path)

    expected = {name: name != "k.md" or beside == "K-Notes.MD" for name in names}
    for ask in (released, has_none):
        assert answers(ask) == expected
        assert len(looked) > len(names)
        with state_paths.resolution_scope():
            assert answers(ask) == expected
        assert len(looked) <= membership._ABSENT_BEFORE_LISTING + 3
    (folder / "a-notes.md").write_text("---\ntype: source\ntags: [kiln]\n---\nAbout the file.\n", encoding="utf-8")
    for ask in (released, has_none):
        with state_paths.resolution_scope():
            assert answers(ask) == {**expected, "a.md": False}  # The next request reads the names again.


def test_the_names_of_a_linked_folder_never_release_a_file(vault, guest):
    """A door refuses a folder that is a link, so what its names lack says nothing for a file in it."""
    folder, linked = (vault / f"Knowledge Base/Sources/{name}" for name in ("Other", "Linked"))
    folder.mkdir(parents=True, exist_ok=True)
    for letter in "abcdefghijkl":
        (folder / f"{letter}.md").write_text("---\ntype: source\n---\nThe trial.\n", encoding="utf-8")
    linked.symlink_to(folder, target_is_directory=True)
    paths = [f"Knowledge Base/Sources/Linked/{letter}.md" for letter in "abcdefghijkl"]
    with principal.request_scope(guest):
        alone = [egress.captured_page_permits(vault, path, guest, purpose=None) for path in paths]
        with state_paths.resolution_scope():
            assert not any(membership.has_page_beside(vault, path) for path in paths)
            assert [egress.captured_page_permits(vault, path, guest, purpose=None) for path in paths] == alone
    assert not any(alone)
