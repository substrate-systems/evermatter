"""The settings of this process that leave a search or a recall to Python.

The read engine reads no setting of its own: the frame carries each value that it obeys. The settings here change a
reply as well, and the engine knows only one side of each. While one of them has the other side, Python answers.
``tests/test_read_engine_settings.py`` fails when Python's reads obey a setting that neither the frame nor this module
knows.
"""

from __future__ import annotations

from collections.abc import Iterator


def of_a_search() -> Iterator[tuple[str, bool]]:
    """Each setting that decides what a search ranks by, and whether the engine ranks so too."""
    from . import lexstore, picture_words, vecstore

    # The engine ranks words by the store's own rows, never by an index in memory.
    yield "EVERMATTER_LEXICAL_BACKEND", lexstore.backend() != "python"
    # It scores every stored vector, as numpy does.
    yield "EVERMATTER_VEC_BACKEND", vecstore.backend() == "numpy"
    # Python then ranks pictures by the words on them as well. The engine does not look for those.
    yield "EVERMATTER_SEARCH_PICTURE_WORDS", not picture_words.enabled()


def of_a_recall() -> Iterator[tuple[str, bool]]:
    """Each setting that decides what a recall says, and whether the engine says so too."""
    from . import (
        domain_profiles,
        recall_library,
        record_word_recall,
        vault_skills,
        working_set_index,
        working_set_runtime,
    )

    yield from of_a_search()
    yield working_set_index.DISABLE_ENV, not working_set_index.disabled()
    yield "EVERMATTER_ACTIVATION_PACKET", working_set_runtime.activation_packet_mode() == "maps"
    yield "EVERMATTER_ACTIVATION_TURN_SLICE", working_set_runtime.activation_turn_slice()
    yield "EVERMATTER_ACTIVATION_PROFILES", domain_profiles.enabled()
    yield "EVERMATTER_ACTIVATION_SKILLS", vault_skills.enabled()
    # It finds a collection by its name and its links, never by the words inside its rows.
    yield "EVERMATTER_RECALL_RECORD_WORDS", not record_word_recall.enabled()
    # It loads no library.
    yield recall_library.ENV, not recall_library.named()


def leaves_search() -> str | None:
    """The first setting that leaves every search to Python now, or None."""
    return next((name for name, known in of_a_search() if not known), None)


def leaves_recall() -> str | None:
    """The first setting that leaves every recall to Python now, or None."""
    return next((name for name, known in of_a_recall() if not known), None)
