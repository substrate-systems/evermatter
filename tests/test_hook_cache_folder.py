"""Every installed script picks the same `.cache` folder, and finds one a later release made."""

from __future__ import annotations

import pytest

from evermatter import install_hook
from evermatter._hooks import (
    evermatter_antigravity,
    evermatter_capture_nudge,
    evermatter_continuation_checkpoint,
    evermatter_retrieve_nudge,
)

COPIES = [
    install_hook,
    evermatter_antigravity,
    evermatter_capture_nudge,
    evermatter_continuation_checkpoint,
    evermatter_retrieve_nudge,
]


@pytest.mark.parametrize("module", COPIES, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
@pytest.mark.parametrize("kind", ["nudge", "continuation"])
def test_new_install_keeps_the_earlier_name_until_readers_ship(tmp_path, module, kind):
    assert module._cache_dir(tmp_path, kind) == tmp_path / ".cache" / f"exomem-{kind}"


@pytest.mark.parametrize("module", COPIES, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
@pytest.mark.parametrize("kind", ["nudge", "continuation"])
def test_existing_folder_is_kept(tmp_path, module, kind):
    (tmp_path / ".cache" / f"exomem-{kind}").mkdir(parents=True)

    assert module._cache_dir(tmp_path, kind) == tmp_path / ".cache" / f"exomem-{kind}"


@pytest.mark.parametrize("module", COPIES, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
@pytest.mark.parametrize("kind", ["nudge", "continuation"])
def test_a_folder_a_later_release_made_is_found(tmp_path, module, kind):
    (tmp_path / ".cache" / f"evermatter-{kind}").mkdir(parents=True)

    assert module._cache_dir(tmp_path, kind) == tmp_path / ".cache" / f"evermatter-{kind}"


@pytest.mark.parametrize("module", COPIES, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
@pytest.mark.parametrize("kind", ["nudge", "continuation"])
def test_the_earlier_folder_wins_when_both_stand(tmp_path, module, kind):
    (tmp_path / ".cache" / f"exomem-{kind}").mkdir(parents=True)
    (tmp_path / ".cache" / f"evermatter-{kind}").mkdir(parents=True)

    assert module._cache_dir(tmp_path, kind) == tmp_path / ".cache" / f"exomem-{kind}"
