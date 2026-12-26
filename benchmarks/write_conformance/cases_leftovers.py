"""Recaps in a vault where an interrupted save has left folders below the sources, which the index pages count.

`cases.py` takes these cases in, so import that module first. Everything here is invented.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .cases import _ROSTER, READ, TIDE, Case, Edit, Step, _episode, _observe, _reply

_HALF = "---\ntype: source\nsource_type: letter\ntitle: Half a letter\n---\n# Half a letter\n\nThe ink ran out.\n"
#: Files that the store does not own, by what Python makes of the folder that they lie in.
_IN_A_KIND = ("Harbor letters/.left-1/Half a letter.md",)
_DEEPER = ("Harbor letters/2026/.left-2/Half a letter.md", "Harbor letters/2026/.left-2/_old/Half a letter.md")
#: Python lists the first as a kind of source, and the others not at all: a batch and a probe work in such folders.
_AT_THE_TOP = (".left-3/Half a letter.md", ".exomem-batch-left/Half a letter.md", f".exomem-held-probe-{'0a' * 16}/Half a letter.md")
#: And one that is named like a page, which counts as a page itself.
_LIKE_A_PAGE = ("Harbor letters/.left-4/Old letters.md/Half a letter.md",)
#: The scratch of a batch below a kind of source counts there.
_BELOW_A_KIND = ("Harbor letters/.exomem-batch-left/Half a letter.md",)


def _left(*names: str, gone: bool = False) -> Step:
    """An interrupted save leaves these files below the sources, or a person clears their folders away, and the owner reads a
    page. No public call does it, and an `Edit` changes only pages that the store owns."""
    def arguments(_replies: Any) -> dict[str, Any]:
        from evermatter.kbdir import managed_join

        sources = Path(os.environ["EVERMATTER_VAULT_PATH"]) / managed_join("Sources")
        for name in names:
            file = sources / name
            if gone:
                [left] = [folder for folder in file.parents if folder.name.startswith(".") and folder.is_relative_to(sources)]
                shutil.rmtree(left, ignore_errors=True)
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(_HALF, encoding="utf-8")
        return {"page": TIDE}

    return Step("read_page", arguments, READ)


def _counted(subject: str, *names: str) -> tuple[Step, ...]:
    """Recaps while the files are there, and one after they are gone."""
    return (
        _left(*names), _episode(subject, "Sorted the letters", worked_on=["Read the first ones"]),
        _episode(subject, "Sorted all letters", worked_on=["Read the last ones"], episode=_reply(1, "episode")),
        _left(*names, gone=True), _episode(f"{subject} again", "Sorted them once more", worked_on=["Read them again"]),
    )


def _page(folder: str) -> Edit:
    """Another writer's new page in a folder below the sources."""
    return Edit(f"Sources/{folder}/Whole letter", None, _HALF.replace("Half a", "Whole"))


CASES: tuple[Case, ...] = (
    Case("save_episode/leftover_in_a_kind", _counted("Letters in a kind", *_IN_A_KIND)),
    Case("save_episode/leftover_deeper", _counted("Letters below a kind", *_DEEPER)),
    Case("save_episode/leftover_at_the_top", _counted("Letters at the top", *_AT_THE_TOP)),
    Case("save_episode/leftover_like_a_page", _counted("Letters like a page", *_LIKE_A_PAGE)),
    Case("save_episode/stored_folder_like_a_page", (
        _observe(_ROSTER, "The letters were sorted", meanwhile=(_page("Harbor letters/Old letters.md"),)),
        _episode("Letters in the store", "Sorted the letters", worked_on=["Read the first ones"]),
        _observe(_ROSTER, "The letters were filed", meanwhile=(Edit("Sources/Harbor letters/Old letters.md/Whole letter"),)),
        _episode("Letters in the store again", "Sorted them once more", worked_on=["Read them again"]),
    )),
    Case("save_episode/leftovers_of_all_kinds", _counted(
        "Letters all over", *_IN_A_KIND, *_DEEPER, *_AT_THE_TOP, *_LIKE_A_PAGE, *_BELOW_A_KIND)),
)
