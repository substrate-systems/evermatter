"""What the frames of recalls keep from one request to the next.

Reading the registries costs far more than a recall does. ``kept`` marks a builder whose value follows from the files of
the vault's schema folder, the settings and the caller's surface alone. ``basis`` reads those once for all the builders of
a frame, and a frame with another basis builds each value anew. The engine refuses a frame when such a file has changed
since.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")

#: How many files of the schema folder one read of the store lists.
_WINDOW = 16
#: How many bases keep their values: a vault is served on a few surfaces in turn.
_BASES = 4

_values: ContextVar[dict[Any, Any] | None] = ContextVar("read_engine_recall_steady", default=None)


@functools.lru_cache(maxsize=_BASES)
def _values_of(_basis: tuple[Any, ...]) -> dict[Any, Any]:
    return {}


def _schema_pages(root: Path) -> tuple[tuple[str, int, str], ...]:
    """The files of the folder that holds every registry and convention of the vault, as the store has them.

    Its own folders hold histories and reviews, which no builder reads and which only grow, so they are stepped over.
    """
    from .vault_store import read

    folder, found = _folder(), []
    after = folder
    with read.snapshot(root) as view:
        while True:
            window = [page for page in view.pages_after(after=after, limit=_WINDOW) if page.path.startswith(folder)]
            for page in window:
                within, below, _ = page.path.removeprefix(folder).partition("/")
                if below:
                    after = f"{folder}{within}/{read.AFTER}"
                    break
                found.append((page.path, page.revision, page.sha256))
                after = page.path
            else:
                if len(window) < _WINDOW:
                    return tuple(found)


def _folder() -> str:
    from .kbdir import managed_join
    from .vault import SCHEMA_OVERLAY_DIRNAME

    return managed_join(f"{SCHEMA_OVERLAY_DIRNAME}/")


def _basis(root: Path, pages: tuple[tuple[str, int, str], ...]) -> tuple[Any, ...] | None:
    """Every input of a steady builder, or None when more than these decides what a caller may read of a registry.

    Read before the builders run, so a change in the middle of a frame leaves a basis that no later frame has.
    """
    from . import access, activation_conventions, capabilities, env_compat, find, kbdir, ranking_config
    from .governance import egress, principal, raw_protection
    from .vault_store import read
    from .vocabulary import instances

    who = principal.effective_principal()
    if not (raw_protection.is_owner(who) and egress.unrestricted_content_access(root, who)
            and read.serves(root, f"{_folder()}any.yaml")):
        return None
    try:
        if instances.configuration(root) is not None:
            return None
    except instances.AssignmentRequired:
        return None
    policy, _tiers, unreadable = access._policy_state(root)  # noqa: SLF001
    prefixes = (env_compat.CANONICAL_PREFIX, env_compat.PREVIOUS_PREFIX)
    return (
        os.path.abspath(root), kbdir.managed_state(), pages, policy, unreadable,
        tuple(sorted(item for item in os.environ.items() if item[0].startswith(prefixes))),
        activation_conventions.is_fitted_later(), capabilities.current_active_surface(), find._active_ranking(), ranking_config.DEFAULT_RANKING,  # noqa: SLF001
    )


@contextmanager
def basis(root: Path) -> Iterator[dict[str, Any]]:
    """The scope of one frame: its ``kept`` builders answer from what a frame with the same basis built.

    Yields the frame's ``schema``, by which the engine sees that the folder changed after this.
    """
    pages = _schema_pages(root)
    found = _basis(root, pages)
    token = _values.set(None if found is None else _values_of(found))
    try:
        yield {"folder": _folder(), "pages": len(pages), "last": max((revision for _, revision, _ in pages), default=None)}
    finally:
        _values.reset(token)


def kept(builder: Callable[P, T]) -> Callable[P, T]:
    """``builder``, whose value nobody changes, run once for each basis and each set of arguments."""

    @functools.wraps(builder)
    def read(*args: P.args, **named: P.kwargs) -> T:
        values = _values.get()
        if values is None:
            return builder(*args, **named)
        key = (builder, args, *named.items())
        if key not in values:
            values[key] = builder(*args, **named)
        return values[key]

    return read
