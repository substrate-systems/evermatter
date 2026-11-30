"""A small save is held to a hard floor, and only media is held to the upload floor.

The upload floor is sized for media uploads that fill the disk faster than eviction frees it. A few
kilobytes of evidence, or a page move, cannot do that, so neither may be refused for it.
"""

import io
import json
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
from exomem.vault_store import derivation, read, write

MiB = 1024**2
GiB = 1024**3
UPLOAD_FLOOR = 8 * GiB  # an invented owner policy; the hard floor defaults to 1 GiB


def personal_vault_with_floor(vault, monkeypatch, *, free, policy=None):  # noqa: F811
    """Give a personal vault the upload floor and report ``free`` bytes of free space."""
    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    entry = {"store": "test", "upload_floor_bytes": UPLOAD_FLOOR, **(policy or {})}
    config.write_text(json.dumps({"vaults": {str(vault): entry}}))
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free))


def save_evidence(vault, content):  # noqa: F811
    with library_scope():
        return preserve.preserve_stream(vault, scope="test", category="samples",
                                        filename="recording.bin", stream=io.BytesIO(content))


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
], ids=["hard-floor", "small-save-size"])
def test_the_owner_policy_sets_the_hard_floor_and_the_small_save_size(vault, monkeypatch, policy, refusing_floor):  # noqa: F811
    """Catches a hard floor or size written into code, where the owner's policy cannot change it."""
    personal_vault_with_floor(vault, monkeypatch, free=4 * GiB, policy=policy)

    with pytest.raises(OpError, match=f"{refusing_floor:,}-byte floor"):
        save_evidence(vault, b"synthetic capture " * 120)


def test_a_move_of_a_large_original_is_not_held_to_the_upload_floor_for_its_own_page(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    """Catches a move that counts the bytes of the page it rewrites as a media upload."""
    config = tmp_path / "media.json"
    config.write_text(json.dumps({"vaults": {str(served): {"store": "test", "upload_floor_bytes": UPLOAD_FLOOR}}}))
    monkeypatch.setenv("EXOMEM_MEDIA_STORE_CONFIG", str(config))
    free = [UPLOAD_FLOOR + 512 * MiB]
    monkeypatch.setattr(media_capacity.shutil, "disk_usage", lambda _path: SimpleNamespace(free=free[0]))
    body = ("# Long meeting minutes\n\n" + "One recorded item.\n" * 60_000).encode()
    assert len(body) > MiB  # media, by the default small-save size
    source = "Knowledge Base/Evidence/Tests/Minutes/minutes.md"
    destination = "Knowledge Base/Evidence/Tests/Minutes/archived.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file minutes",
                                           puts=(write.PagePut(source, body, media_allocation=True),)))
    derive_again(served, writer)
    assert queued(writer, source) == []

    free[0] = 4 * GiB  # above the hard floor, below the upload floor
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "rename minutes",
                                           moves=(write.PageMove(source, destination),)))
    derivation.drain(served.resolve(), writer)

    assert read.owned_bytes(served, destination) == body and not read.page_exists(served, source)
    assert queued(writer, destination) == []
