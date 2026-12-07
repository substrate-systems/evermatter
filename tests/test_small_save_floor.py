"""A small save is held to a hard floor, and only media is held to the upload floor.

The upload floor is sized for media uploads that fill the disk faster than eviction frees it. A few
kilobytes of evidence cannot do that, so it is not refused for it. The floor follows the largest single
original that an allocation writes.
"""

import io
import json
import logging
import shutil
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_personal_store_upload_floor import derive_again, queued
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_write_path import served, stored, writer  # noqa: F401

from evermatter import media_capacity, originals, preserve
from evermatter.cli_ops import OpError
from evermatter.governance.principal import library_scope
from evermatter.vault_store import derivation, read, relationships, write

MiB = 1024**2
GiB = 1024**3
UPLOAD_FLOOR = 8 * GiB  # an invented owner policy; the hard floor defaults to 1 GiB
VOLUME = 4096 * GiB  # the invented volume's size, for the policy's hydration capacity


def personal_vault_with_floor(vault, monkeypatch, *, free, policy=None):  # noqa: F811
    """Give a personal vault the upload floor and report ``free`` bytes of free space."""
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    entry = {"store": "test", "upload_floor_bytes": UPLOAD_FLOOR, **(policy or {})}
    config.write_text(json.dumps({"vaults": {str(vault): entry}}))
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free, total=VOLUME))


def save_evidence(vault, content, filename="recording.bin"):  # noqa: F811
    with library_scope():
        return preserve.preserve_stream(vault, scope="test", category="samples",
                                        filename=filename, stream=io.BytesIO(content))


def test_a_small_evidence_save_is_refused_only_below_the_hard_floor(vault, monkeypatch):  # noqa: F811
    """Catches a 2 KB save refused because free space is under the floor sized for media."""
    personal_vault_with_floor(vault, monkeypatch, free=4 * GiB)
    content = b"synthetic capture " * 120

    saved = save_evidence(vault, content)

    assert (vault / saved.path).read_bytes() == content


def test_media_above_the_small_save_size_still_meets_the_upload_floor(vault, monkeypatch):  # noqa: F811
    """Catches a small-save rule that lets a large upload through the room meant for media."""
    personal_vault_with_floor(vault, monkeypatch, free=4 * GiB)

    with pytest.raises(OpError, match=f"{UPLOAD_FLOOR:,}-byte floor") as refused:
        save_evidence(vault, b"x" * (2 * MiB))

    assert refused.value.code == media_capacity.UPLOAD_SPACE_BUSY
    assert not list(vault.rglob("recording.bin*"))


def test_a_small_evidence_save_below_the_hard_floor_is_refused(vault, monkeypatch):  # noqa: F811
    """Catches a small-save rule that removes the floor, and a refusal that names the wrong floor."""
    personal_vault_with_floor(vault, monkeypatch, free=512 * MiB)

    with pytest.raises(OpError, match=f"{GiB:,}-byte floor") as refused:
        save_evidence(vault, b"synthetic capture " * 120)

    assert refused.value.code == media_capacity.UPLOAD_SPACE_BUSY
    assert not list(vault.rglob("recording.bin*"))


@pytest.mark.parametrize(("policy", "refusing_floor"), [
    ({"small_save_floor_bytes": 6 * GiB}, 6 * GiB),
    ({"small_save_bytes": 1024}, UPLOAD_FLOOR),
    ({"max_temporary_bytes": 6 * GiB, "max_hydrations": 2}, 6 * GiB),
], ids=["hard-floor", "small-save-size", "offload-temporary-file"])
def test_the_owner_policy_sets_the_hard_floor_and_the_small_save_size(vault, monkeypatch, policy, refusing_floor):  # noqa: F811
    """Catches a hard floor or size written into code, and a default hard floor below offload's temporary file."""
    personal_vault_with_floor(vault, monkeypatch, free=4 * GiB, policy=policy)

    with pytest.raises(OpError, match=f"{refusing_floor:,}-byte floor"):
        save_evidence(vault, b"synthetic capture " * 120)


@pytest.mark.parametrize("policy", [
    {"small_save_bytes": "1 MiB", "small_save_floor_bytes": -5},
    {"small_save_bytes": True, "small_save_floor_bytes": 1.5},
], ids=["text-and-negative", "boolean-and-fraction"])
def test_an_invalid_small_save_setting_falls_back_to_its_default_and_warns_once(
    vault, monkeypatch, caplog, policy,  # noqa: F811
):
    """Catches a bad policy value that stops every save, or a warning that repeats for each one."""
    personal_vault_with_floor(vault, monkeypatch, free=4 * GiB, policy=policy)
    media_capacity._warn_once.cache_clear()
    content = b"synthetic capture " * 120

    with caplog.at_level(logging.WARNING, logger=media_capacity.log.name):
        first = save_evidence(vault, content)
        second = save_evidence(vault, content + b"!", "second.bin")

    assert (vault / first.path).read_bytes() == content
    assert (vault / second.path).read_bytes() == content + b"!"
    warned = [record.getMessage() for record in caplog.records if record.name == media_capacity.log.name]
    assert len(warned) == 2
    assert any("small_save_bytes" in message for message in warned)
    assert any("small_save_floor_bytes" in message for message in warned)


def configure_floor(served, tmp_path, monkeypatch, *, free):  # noqa: F811
    """Give a served store vault the upload floor; the returned list holds the free bytes it reports."""
    config = tmp_path / "media.json"
    config.write_text(json.dumps({"vaults": {str(served): {"store": "test", "upload_floor_bytes": UPLOAD_FLOOR}}}))
    monkeypatch.setenv("EVERMATTER_MEDIA_STORE_CONFIG", str(config))
    reported = [free]
    monkeypatch.setattr(media_capacity.shutil, "disk_usage", lambda _path: SimpleNamespace(free=reported[0], total=VOLUME))
    return reported


def a_note(topic, lines):
    """A page of ``lines`` recorded items: 19 bytes each, so 60,000 of them pass the 1 MiB small-save size."""
    return f"# {topic}\n\n".encode() + b"One recorded item.\n" * lines


def test_several_small_originals_in_one_commit_meet_the_hard_floor_not_the_upload_floor(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    """Catches a commit that adds its small originals together and reads their sum as media."""
    configure_floor(served, tmp_path, monkeypatch, free=4 * GiB)
    notes = {f"Knowledge Base/Evidence/Tests/Minutes/minutes {number}.md": a_note(f"Minutes {number}", 20_000)
             for number in range(4)}
    assert all(len(body) <= MiB for body in notes.values()) and sum(map(len, notes.values())) > MiB

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file four minutes", puts=tuple(
        write.PagePut(rel, body, media_allocation=True) for rel, body in notes.items())))

    assert all(read.owned_bytes(served, rel) == body for rel, body in notes.items())


def test_a_commit_with_one_original_above_the_small_save_size_meets_the_upload_floor(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    """Catches a small original that carries a large one in its commit past the upload floor."""
    configure_floor(served, tmp_path, monkeypatch, free=4 * GiB)
    small = "Knowledge Base/Evidence/Tests/Minutes/short.md"
    large = "Knowledge Base/Evidence/Tests/Minutes/long.md"

    with pytest.raises(OpError, match=f"{UPLOAD_FLOOR:,}-byte floor") as refused:
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file two minutes", puts=(
            write.PagePut(small, a_note("Short", 3), media_allocation=True),
            write.PagePut(large, a_note("Long", 60_000), media_allocation=True))))

    assert refused.value.code == media_capacity.UPLOAD_SPACE_BUSY
    assert not read.page_exists(served, small) and not read.page_exists(served, large)


def test_a_move_of_a_page_above_the_small_save_size_is_refused_before_it_changes_anything(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    """Catches a move that commits and then cannot write the new file, so the page is lost from the disk."""
    free = configure_floor(served, tmp_path, monkeypatch, free=UPLOAD_FLOOR + 512 * MiB)
    body = a_note("Long meeting minutes", 60_000)
    assert len(body) > MiB
    source = "Knowledge Base/Evidence/Tests/Minutes/minutes.md"
    destination = "Knowledge Base/Evidence/Tests/Minutes/archived.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file minutes",
                                           puts=(write.PagePut(source, body, media_allocation=True),)))
    derive_again(served, writer)

    free[0] = 4 * GiB  # above the hard floor, below the upload floor
    with pytest.raises(OpError) as refused:
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "rename minutes",
                                               moves=(write.PageMove(source, destination),)))

    assert refused.value.code == media_capacity.UPLOAD_SPACE_BUSY
    assert read.owned_bytes(served, source) == body and not read.page_exists(served, destination)


@pytest.mark.parametrize(("lines", "resumes"), [(3, True), (60_000, False)], ids=["small-original", "large-original"])
def test_the_links_to_a_moved_original_resume_at_the_floor_its_own_size_sets(
    served, writer, tmp_path, monkeypatch, lines, resumes,  # noqa: F811
):
    """Catches a graph continuation that measures no original, so it meets one floor whatever the original's size."""
    free = configure_floor(served, tmp_path, monkeypatch, free=2 * UPLOAD_FLOOR)
    original = "Knowledge Base/Evidence/Tests/Surveys/Survey.md"
    raw = a_note("Survey", lines) + b"\n- [rule] Read the gauge. ^reading\n"
    assert (len(raw) <= MiB) is resumes
    targets = [f"Knowledge Base/Notes/Survey review {number}.md" for number in range(3)]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "File the survey and its reviews.",
        puts=(write.PagePut(original, raw, media_allocation=True),
              *(write.PagePut(path, b"# Review\n\n- [rule] Compare the survey. ^review\n") for path in targets)),
        relationship_change=relationships.Change(
            "owner",
            identities=(relationships.UnitIdentity("reading-id", original, "reading"),
                        *(relationships.UnitIdentity(f"review-{number}", path, "review")
                          for number, path in enumerate(targets))),
            added=tuple(relationships.Relationship(f"survey-{number}", f"review-{number}", "supports", "reading-id")
                        for number in range(len(targets))),
        ),
    ))
    monkeypatch.setattr(derivation, "BATCH_PAGES", 2)
    moved = original.replace("Survey.md", "Moved Survey.md")
    with monkeypatch.context() as pause:
        pause.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Move the retained survey.", moves=(write.PageMove(original, moved),),
        ))
    resume = derivation._derive_dependency_pass

    def between_the_floors(*args, **kwargs):
        free[0] = 4 * GiB
        return resume(*args, **kwargs)

    with monkeypatch.context() as pause:
        pause.setattr(derivation, "_derive_dependency_pass", between_the_floors)
        derivation.drain(served, writer)

    assert (queued(writer, moved) == []) is resumes
