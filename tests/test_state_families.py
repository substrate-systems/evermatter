"""Every file of a cell's state has one answer: carried, built again, or a reason to stop (`state_families`)."""

from __future__ import annotations

import pytest

from evermatter import reserved_paths, state_families
from evermatter.reserved_paths import StatePlacement
from evermatter.state_families import Fate, Tree

NAMES = [(family, name) for family in state_families.families() for name in family.names]


def test_each_family_says_who_owns_it_and_why():
    """Defect: an entry that says nothing, so the next reader cannot tell a decision from a guess."""
    families = state_families.families()
    assert len({family.id for family in families}) == len(families)
    for family in families:
        assert family.owner.strip() and family.why.strip() and "\n" not in family.why and family.names, family.id
        assert not (family.stops and family.rebuildable), family.id


@pytest.mark.parametrize(("family", "name"), NAMES, ids=[f"{family.id}: {name}" for family, name in NAMES])
def test_a_file_of_each_family_gets_the_answer_of_the_family(family, name):
    """Defect: a name that a broader entry or the reserved registry answers first, and otherwise."""
    file = name.replace("*", "one") + ("one" if name.endswith("/") else "")
    expected = Fate.STOPS if family.stops else Fate.LEFT if family.rebuildable else Fate.CARRIED
    assert state_families.fate(family.tree, file) is expected
    if family.tree is Tree.STATE and file.endswith(".sqlite"):
        for companion in state_families.SQLITE_COMPANIONS:
            assert state_families.database_name(file + companion) == file


def test_every_reserved_state_file_has_an_answer_that_fits_its_rebuild():
    """Defect: a family that a rebuild cannot give back, or the part of one that it cannot, is left behind."""
    for descriptor in reserved_paths.internal_state_registry():
        if descriptor.placement is not StatePlacement.EXTERNAL_STATE:
            assert not descriptor.kept, descriptor.id
            continue
        assert descriptor.rebuildable or not descriptor.kept, f"{descriptor.id} is carried whole already"
        assert set(descriptor.kept) <= set(descriptor.exact), descriptor.id
        for name in descriptor.exact:
            if state_families.fate(Tree.STATE, name) is Fate.STOPS:
                continue
            kept = state_families.database_name(name) in descriptor.kept or not descriptor.rebuildable
            assert state_families.fate(Tree.STATE, name) is (Fate.CARRIED if kept else Fate.LEFT), name


@pytest.mark.parametrize("tree", [Tree.STATE, Tree.HOST, Tree.INIT])
def test_a_file_that_no_registry_names_has_no_answer(tree):
    """Defect: a file of a later release is carried or dropped by a default."""
    assert state_families.fate(tree, "a-new-feature.sqlite") is None
    assert state_families.fate(tree, "a-new-folder/one.json") is None


def test_the_owners_own_files_are_carried_whatever_their_name():
    """Defect: a folder of the owner's that is called like a folder of the state is left behind or stops the run."""
    for name in ("Knowledge Base/Notes/Tides.md", "dreamer.sqlite", "imports/one.pdf", "sensing/projection.sqlite"):
        assert state_families.fate(Tree.VAULT, name) is Fate.CARRIED
