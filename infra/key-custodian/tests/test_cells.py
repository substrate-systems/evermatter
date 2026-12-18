"""rename-stored-identifiers-to-evermatter D7: the closed pair of cell namespace names."""

import pytest

from keycustodian.cells import (
    LEGACY_NAMESPACE_PREFIX,
    NEW_NAMESPACE_PREFIX,
    cell_id_from_namespace,
    namespace_name,
    namespace_names,
)

CELL = "aaaaaaaaaaaaaaaa"


def test_the_two_namespace_prefixes_have_the_same_length() -> None:
    assert len(LEGACY_NAMESPACE_PREFIX) == len(NEW_NAMESPACE_PREFIX) == 9


def test_both_namespace_names_parse_to_their_cell_id() -> None:
    assert namespace_names(CELL) == (f"exo-cell-{CELL}", f"evm-cell-{CELL}")
    assert cell_id_from_namespace(namespace_name(CELL)) == CELL
    assert cell_id_from_namespace(namespace_name(CELL, new=True)) == CELL


@pytest.mark.parametrize("name", [
    "exo-cell-aaaaaaaaaaaaaaa",
    "evm-cell-aaaaaaaaaaaaaaa",
    "exo-cell-aaaaaaaaaaaaaaaaa",
    "evm-cell-AAAAAAAAAAAAAAAA",
    "scratch-aaaaaaaaaaaaaaaa",
    "exo-scratch-aaaaaaaaaaaaaaaa-0123abcd",
])
def test_other_namespace_shapes_do_not_parse(name: str) -> None:
    assert cell_id_from_namespace(name) is None
