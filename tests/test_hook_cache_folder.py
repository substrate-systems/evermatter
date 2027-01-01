"""Every installed script picks the same `.cache` folder: an earlier release's one while it exists."""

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
def test_new_install_uses_the_new_name(tmp_path, module, kind):
    assert module._cache_dir(tmp_path, kind) == tmp_path / ".cache" / f"evermatter-{kind}"


@pytest.mark.parametrize("module", COPIES, ids=lambda module: module.__name__.rsplit(".", 1)[-1])
@pytest.mark.parametrize("kind", ["nudge", "continuation"])
def test_existing_folder_is_kept(tmp_path, module, kind):
    old = tmp_path / ".cache" / f"exomem-{kind}"
    old.mkdir(parents=True)

    assert module._cache_dir(tmp_path, kind) == old
