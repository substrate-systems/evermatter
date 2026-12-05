"""Every original meets only the hard floor; a hydration above the small-save size meets the upload floor.

The upload floor is sized for media that fills the disk faster than eviction frees it. A file the owner
attaches is kept by its exact bytes while the disk has real headroom, whatever its size. The hard floor
stops the disk actually filling and is sized from the real volume. An evicted original that comes back
to the disk meets the upload floor unless it is as small as a small save.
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

from exomem import media_capacity, originals, preserve
from exomem.cli_ops import OpError
from exomem.governance.principal import library_scope
from exomem.vault_store import derivation, read, relationships, write

MiB = 1024**2
GiB = 1024**3
UPLOAD_FLOOR = 50 * GiB  # an invented owner policy, as on a shared disk; the hard floor is far below it
VOLUME = 4096 * GiB  # the invented volume's size: 1 % of it passes the ten GiB ceiling of the hard floor
HARD_FLOOR = 10 * GiB  # what the volume above sizes the hard floor to


def personal_vault_with_floor(vault, monkeypatch, *, free, policy=None, total=VOLUME):  # noqa: F811
    """Give a personal vault the upload floor and report ``free`` bytes of free space on a ``total``-byte volume."""
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    entry = {"store": "test", "upload_floor_bytes": UPLOAD_FLOOR, **(policy or {})}
    config.write_text(json.dumps({"vaults": {str(vault): entry}}))
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free, total=total, used=total - free))


def save_evidence(vault, content, filename="recording.bin"):  # noqa: F811
    with library_scope():
        return preserve.preserve_stream(vault, scope="test", category="samples",
                                        filename=filename, stream=io.BytesIO(content))


@pytest.mark.parametrize("size", [3 * 1024, 3 * MiB, 10 * MiB], ids=["3-KB", "3-MB", "10-MB"])
def test_an_original_between_the_floors_is_kept_whatever_its_size(vault, monkeypatch, size):  # noqa: F811
    """Catches an upload floor sized for media refusing a file the disk has room for."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR + 10 * GiB)
    content = b"x" * size

    saved = save_evidence(vault, content)

    assert (vault / saved.path).read_bytes() == content


def test_an_original_below_the_hard_floor_is_refused_with_the_figures_that_decided_it(vault, monkeypatch):  # noqa: F811
    """Catches a refusal that hides the free space, the floor or the size, or that offers a retry no eviction backs."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR - GiB)

    with pytest.raises(OpError, match=f"{HARD_FLOOR:,}-byte floor") as refused:
        save_evidence(vault, b"x" * (2 * MiB))

    assert refused.value.code == media_capacity.UPLOAD_SPACE_BUSY
    assert f"{HARD_FLOOR - GiB:,} bytes free" in refused.value.message
    assert f"{2 * MiB:,}-byte original" in refused.value.message
    # Nothing is stored to evict, so waiting cannot help and the message does not promise it.
    assert refused.value.details["waiting_can_help"] is False
    assert "retry shortly" not in refused.value.message
    assert not list(vault.rglob("recording.bin*"))


def test_a_refusal_asks_the_eviction_worker_for_a_pass_off_the_request(vault, monkeypatch):  # noqa: F811
    """Catches a refusal that leaves the disk full until the worker's timer, or one that evicts on the request."""
    from exomem import media_worker

    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR - GiB)
    media_worker._EVICTION_REQUESTS.clear()

    with pytest.raises(OpError):
        save_evidence(vault, b"x" * MiB)

    assert media_worker._eviction_pending(vault) is True
    assert media_worker._take_eviction_shortfall(vault) > 0
    assert media_worker._eviction_pending(vault) is False  # taken once, so one request is one pass


def test_requests_for_one_vault_keep_the_largest_shortfall_until_they_expire(vault, monkeypatch):  # noqa: F811
    """Catches a later small refusal that lowers the room an earlier large one needs, and a stale figure that lingers."""
    from exomem import media_worker

    media_worker._EVICTION_REQUESTS.clear()
    now = [1_000.0]
    monkeypatch.setattr(media_worker, "_clock", lambda: now[0])
    media_worker.request_eviction(vault, 9 * MiB)
    media_worker.request_eviction(vault, 2 * MiB)
    assert media_worker._take_eviction_shortfall(vault) == 9 * MiB

    media_worker.request_eviction(vault, 5 * MiB)
    now[0] += media_worker._EVICTION_REQUEST_TTL_SECONDS
    assert media_worker._eviction_pending(vault) is False
    media_worker.request_eviction(vault, MiB)  # The expired 5 MiB does not outlive its refusal into this one.
    assert media_worker._take_eviction_shortfall(vault) == MiB
    media_worker.request_eviction(vault, 4 * MiB)
    now[0] += media_worker._EVICTION_REQUEST_TTL_SECONDS
    assert media_worker._take_eviction_shortfall(vault) == 0


@pytest.mark.parametrize(("total", "policy", "expected"), [
    (100 * GiB, {}, 1 * GiB),
    (500 * GiB, {}, 5 * GiB),
    (VOLUME, {}, HARD_FLOOR),
    (500 * GiB, {"max_temporary_bytes": 12 * GiB, "max_hydrations": 2}, 12 * GiB),
    (VOLUME, {"small_save_floor_bytes": 6 * GiB}, 6 * GiB),
], ids=["minimum", "one-percent", "maximum", "offload-temporary-file", "owner-override"])
def test_the_hard_floor_is_sized_from_the_real_volume_and_the_owner_can_set_it(
    vault, monkeypatch, total, policy, expected,  # noqa: F811
):
    """Catches a hard floor written into code instead of sized from the disk, and one below offload's temporary file."""
    personal_vault_with_floor(vault, monkeypatch, free=total // 2, policy=policy, total=total)

    assert media_capacity.floors(vault) == (UPLOAD_FLOOR, expected)


def set_policy(vault, entry):  # noqa: F811
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"vaults": {str(vault): entry}}))


@pytest.mark.parametrize("entry", [{"store": "test"}, None], ids=["policy-without-a-floor", "no-policy-at-all"])
def test_a_personal_vault_without_an_upload_floor_still_meets_the_hard_floor(vault, monkeypatch, entry):  # noqa: F811
    """Catches a vault whose owner set no floor filling its disk: the key is optional, the hard floor is not."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR - GiB)
    set_policy(vault, entry) if entry is not None else originals.local_configuration_path(vault).unlink()

    assert media_capacity.floors(vault) == media_capacity.Floors(None, HARD_FLOOR)
    with pytest.raises(OpError, match=f"{HARD_FLOOR:,}-byte floor") as refused:
        save_evidence(vault, b"x" * MiB)
    assert refused.value.code == media_capacity.UPLOAD_SPACE_BUSY
    assert not list(vault.rglob("recording.bin*"))


def test_a_policy_entry_without_a_store_may_set_only_the_floor(vault, monkeypatch):  # noqa: F811
    """Catches a half-written store entry that is read as "no store", which would make evicted originals look deleted."""
    personal_vault_with_floor(vault, monkeypatch, free=MiB)
    set_policy(vault, {"small_save_floor_bytes": 0, "eviction_enabled": True})

    with pytest.raises(ValueError, match="stable store identity"):
        media_capacity.floors(vault)
    with pytest.raises(ValueError, match="stable store identity"):
        originals.configuration(vault)


def test_a_vault_with_no_media_store_is_told_only_what_it_can_do(vault, monkeypatch):  # noqa: F811
    """Catches advice to turn on a store's eviction, or to lower a floor that this vault cannot reach, when it has no store."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR - GiB)
    originals.local_configuration_path(vault).unlink()

    with pytest.raises(OpError) as refused:
        save_evidence(vault, b"x" * MiB)

    message = refused.value.message
    assert "no media store" in message and "add one" in message and "`small_save_floor_bytes`" in message
    assert "turn it on" not in message and "turned off" not in message
    assert refused.value.details["eviction_blocked"] == "no_store" and refused.value.details["waiting_can_help"] is False


def test_a_vault_without_an_upload_floor_keeps_an_original_above_the_hard_floor(vault, monkeypatch):  # noqa: F811
    """Catches a hard floor that turns an owner's save away while the disk has real headroom."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR + GiB)
    set_policy(vault, {"store": "test"})

    assert (vault / save_evidence(vault, b"x" * MiB).path).read_bytes() == b"x" * MiB


def test_a_hydration_with_no_upload_floor_meets_the_hard_floor(vault, monkeypatch):  # noqa: F811
    """Catches a large hydration that no floor stops on a vault whose owner set none: it meets the hard floor."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR + GiB)
    set_policy(vault, {"store": "test"})
    with media_capacity.upload_room(vault, device=vault.stat().st_dev) as room:
        assert room.floor_for(2 * MiB, hydration=True) == HARD_FLOOR
        assert room.floor_for(2 * MiB, hydration=False) == HARD_FLOOR


@pytest.mark.parametrize("entry", [{"store": "test", "small_save_floor_bytes": 0}, {"small_save_floor_bytes": 0}],
                         ids=["with-a-media-store", "without-a-media-store"])
def test_a_hard_floor_of_zero_switches_the_floor_off(vault, monkeypatch, entry):  # noqa: F811
    """Catches an owner who cannot turn the volume-sized floor off: 0 is the documented switch.

    A personal install with no media store meets the floor too, so its owner must be able to set it there.
    """
    personal_vault_with_floor(vault, monkeypatch, free=MiB)
    set_policy(vault, entry)

    assert media_capacity.floors(vault) == media_capacity.Floors(None, 0)
    assert (vault / save_evidence(vault, b"x" * 100).path).read_bytes() == b"x" * 100


@pytest.mark.parametrize(("size", "refused"), [(MiB, False), (2 * MiB, True)],
                         ids=["at-the-small-save-size", "above-it"])
def test_hydration_between_the_floors_is_refused_above_the_small_save_size_only(
    vault, monkeypatch, size, refused,  # noqa: F811
):
    """Catches a hydration of a large original that fills the room the upload floor protects, and one that
    refuses a small original the disk has room for. A new original of the same size is kept in both cases."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR + 10 * GiB)
    device = vault.stat().st_dev
    chunk = [b"x" * size]

    assert list(media_capacity.metered_chunks(vault, device, iter(chunk), upload_size=size)) == chunk
    if not refused:
        assert list(media_capacity.metered_chunks(vault, device, iter(chunk), upload_size=size, hydration=True)) == chunk
        return
    with pytest.raises(OpError, match=f"{UPLOAD_FLOOR:,}-byte floor") as short:
        list(media_capacity.metered_chunks(vault, device, iter(chunk), upload_size=size, hydration=True))
    assert short.value.code == media_capacity.UPLOAD_SPACE_BUSY


def test_the_owner_sets_the_size_up_to_which_a_hydration_meets_only_the_hard_floor(vault, monkeypatch):  # noqa: F811
    """Catches a `small_save_bytes` setting that changes nothing, so a hydration cannot be given more or less room."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR + 10 * GiB, policy={"small_save_bytes": 4 * MiB})
    device = vault.stat().st_dev

    admitted = [b"x" * (3 * MiB)]
    assert list(media_capacity.metered_chunks(vault, device, iter(admitted), upload_size=3 * MiB, hydration=True)) == admitted
    with pytest.raises(OpError, match=f"{UPLOAD_FLOOR:,}-byte floor"):
        list(media_capacity.metered_chunks(vault, device, iter([b"x" * (5 * MiB)]), upload_size=5 * MiB, hydration=True))


@pytest.mark.parametrize("policy", [
    {"small_save_floor_bytes": "1 GiB"},
    {"small_save_floor_bytes": -5},
    {"small_save_floor_bytes": True},
], ids=["text", "negative", "boolean"])
def test_an_invalid_hard_floor_setting_is_sized_from_the_volume_and_warns_once(vault, monkeypatch, caplog, policy):  # noqa: F811
    """Catches a bad policy value that stops every save, or a warning that repeats for each one."""
    personal_vault_with_floor(vault, monkeypatch, free=HARD_FLOOR + GiB, policy=policy)
    media_capacity._warn_once.cache_clear()

    with caplog.at_level(logging.WARNING, logger=media_capacity.log.name):
        first = save_evidence(vault, b"x" * MiB)
        save_evidence(vault, b"y" * MiB, "second.bin")

    assert (vault / first.path).read_bytes() == b"x" * MiB
    assert media_capacity.floors(vault) == (UPLOAD_FLOOR, HARD_FLOOR)
    assert len([r for r in caplog.records if r.name == media_capacity.log.name]) == 1


def configure_floor(served, tmp_path, monkeypatch, *, free):  # noqa: F811
    """Give a served store vault the upload floor; the returned list holds the free bytes it reports."""
    config = tmp_path / "media.json"
    config.write_text(json.dumps({"vaults": {str(served): {"store": "test", "upload_floor_bytes": UPLOAD_FLOOR}}}))
    monkeypatch.setenv("EXOMEM_MEDIA_STORE_CONFIG", str(config))
    reported = [free]
    monkeypatch.setattr(media_capacity.shutil, "disk_usage",
                        lambda _path: SimpleNamespace(free=reported[0], total=VOLUME, used=VOLUME - reported[0]))
    return reported


def a_note(topic, lines):
    """A page of ``lines`` recorded items, 19 bytes each: 60,000 of them make a page of more than 1 MiB."""
    return f"# {topic}\n\n".encode() + b"One recorded item.\n" * lines


def test_originals_of_any_size_in_one_commit_meet_the_hard_floor_not_the_upload_floor(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    """Catches a commit that reads one large original, or the sum of several, as media."""
    configure_floor(served, tmp_path, monkeypatch, free=HARD_FLOOR + 10 * GiB)
    notes = {f"Knowledge Base/Evidence/Tests/Minutes/minutes {number}.md": a_note(f"Minutes {number}", 60_000)
             for number in range(2)}
    assert all(len(body) > MiB for body in notes.values())

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file two long minutes", puts=tuple(
        write.PagePut(rel, body, media_allocation=True) for rel, body in notes.items())))

    assert all(read.owned_bytes(served, rel) == body for rel, body in notes.items())


def test_a_commit_below_the_hard_floor_is_refused_whole(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Catches a commit that writes some of its originals and then meets the floor."""
    configure_floor(served, tmp_path, monkeypatch, free=HARD_FLOOR - GiB)
    small = "Knowledge Base/Evidence/Tests/Minutes/short.md"
    large = "Knowledge Base/Evidence/Tests/Minutes/long.md"

    with pytest.raises(OpError, match=f"{HARD_FLOOR:,}-byte floor") as refused:
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file two minutes", puts=(
            write.PagePut(small, a_note("Short", 3), media_allocation=True),
            write.PagePut(large, a_note("Long", 60_000), media_allocation=True))))

    assert refused.value.code == media_capacity.UPLOAD_SPACE_BUSY
    assert not read.page_exists(served, small) and not read.page_exists(served, large)


def test_a_move_below_the_hard_floor_is_refused_before_it_changes_anything(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    """Catches a move that commits and then cannot write the new file, so the page is lost from the disk."""
    free = configure_floor(served, tmp_path, monkeypatch, free=HARD_FLOOR + 10 * GiB)
    body = a_note("Long meeting minutes", 60_000)
    source = "Knowledge Base/Evidence/Tests/Minutes/minutes.md"
    destination = "Knowledge Base/Evidence/Tests/Minutes/archived.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file minutes",
                                           puts=(write.PagePut(source, body, media_allocation=True),)))
    derive_again(served, writer)

    free[0] = HARD_FLOOR - GiB
    with pytest.raises(OpError) as refused:
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "rename minutes",
                                               moves=(write.PageMove(source, destination),)))

    assert refused.value.code == media_capacity.UPLOAD_SPACE_BUSY
    assert read.owned_bytes(served, source) == body and not read.page_exists(served, destination)


@pytest.mark.parametrize(("free_after_move", "resumes"), [(HARD_FLOOR + 10 * GiB, True), (HARD_FLOOR - GiB, False)],
                         ids=["room-above-the-hard-floor", "room-below-it"])
def test_the_links_to_a_moved_original_resume_only_with_room_above_the_hard_floor(
    served, writer, tmp_path, monkeypatch, free_after_move, resumes,  # noqa: F811
):
    """Catches a graph continuation that runs below the hard floor, or one that stays queued above it."""
    free = configure_floor(served, tmp_path, monkeypatch, free=2 * UPLOAD_FLOOR)
    original = "Knowledge Base/Evidence/Tests/Surveys/Survey.md"
    raw = a_note("Survey", 3) + b"\n- [rule] Read the gauge. ^reading\n"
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

    def with_the_room_given(*args, **kwargs):
        free[0] = free_after_move
        return resume(*args, **kwargs)

    with monkeypatch.context() as pause:
        pause.setattr(derivation, "_derive_dependency_pass", with_the_room_given)
        derivation.drain(served, writer)

    assert (queued(writer, moved) == []) is resumes
