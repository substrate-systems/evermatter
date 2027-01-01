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


#: What a carry may leave behind, each read in the module that writes it: the vault or a repeat of the same work gives it
#: back whole. A new family is not in this list, so whoever adds one reads its module and then decides.
BUILT_AGAIN = frozenset({
    "..app-update-notices.json.lock", ".authorization-projections", ".claims.sqlite", ".clip.sqlite",
    ".deferred-index.json", ".deferred_index.sqlite", ".due-state-candidates.json", ".due-state.json",
    ".embeddings.active", ".embeddings.sqlite", ".freshness.sqlite", ".generated-fragments.sqlite",
    ".graph-commit-receipts", ".graph-coordination", ".graph-sync-floor.json", ".graph-sync-recovery.json",
    ".graph-sync.json", ".graph.sqlite", ".lexical-staged-build.lock", ".lexical.sqlite", ".media-previews",
    ".record-words.sqlite", ".references.sqlite", ".refs.sqlite", ".row-names.sqlite",
    # It holds the prints of voices and the owner's yes to them. A Cloud account has neither (`voice_prints.deployment_refusal`).
    "voice-prints",
})


def test_only_files_that_were_checked_one_by_one_are_left_behind():
    """Defect: a registry entry that says "rebuildable" of a file with a decision, a receipt or a count of the past."""
    left = {state_families.database_name(name) for descriptor in reserved_paths.internal_state_registry()
            if descriptor.placement is StatePlacement.EXTERNAL_STATE for name in (*descriptor.exact, *descriptor.trees)
            if state_families.fate(Tree.STATE, name) is Fate.LEFT}
    assert left == BUILT_AGAIN
    for name in (".read-door-shadow.sqlite", ".brief-watermarks.sqlite", ".maintenance-jobs.sqlite",
                 ".app-update-notices.json", ".due-state-emission.json", ".served-context.sqlite"):
        assert state_families.fate(Tree.STATE, name) is Fate.CARRIED, name


@pytest.mark.parametrize(("tree", "name", "expected"), [
    (Tree.STATE, "collections.sqlite", True),
    (Tree.STATE, ".governance.sqlite", True),
    (Tree.STATE, "sensing/readings.sqlite", True),
    (Tree.STATE, "outside-renames/pending.sqlite", True),
    (Tree.STATE, "public-page-spending/credits.sqlite", True),
    (Tree.STATE, "held-uploads/one/library.sqlite", False),
    (Tree.STATE, "upload-sessions/one.db", False),
    (Tree.STATE, "kept-files/collections.sqlite", False),
    (Tree.STATE, ".due-state-emission.json", False),
    (Tree.HOST, ".local/state/evermatter/standalone-host-control-v1/grants.sqlite", True),
    (Tree.HOST, ".local/state/evermatter/standalone-host-control-v1/binding.json", False),
    (Tree.VAULT, "Knowledge Base/Evidence/library.sqlite", False),
])
def test_only_a_declared_name_is_a_database_of_the_service(tree, name, expected):
    """Defect: a SQLite file that a person sent is written anew, or a database of the service keeps its deleted rows."""
    assert state_families.is_database(tree, name) is expected


def test_a_lock_file_that_a_person_sent_is_kept():
    """Defect: a file is dropped for its name, although a person sent it."""
    assert state_families.fate(Tree.STATE, "held-uploads/one/package.lock") is Fate.CARRIED
    assert state_families.fate(Tree.STATE, "commit.lock") is Fate.LEFT


@pytest.mark.parametrize("tree", [Tree.STATE, Tree.HOST, Tree.INIT])
def test_a_file_that_no_registry_names_has_no_answer(tree):
    """Defect: a file of a later release is carried or dropped by a default."""
    assert state_families.fate(tree, "a-new-feature.sqlite") is None
    assert state_families.fate(tree, "a-new-folder/one.json") is None


def test_the_owners_own_files_are_carried_whatever_their_name():
    """Defect: a folder of the owner's that is called like a folder of the state is left behind or stops the run."""
    for name in ("Knowledge Base/Notes/Tides.md", "dreamer.sqlite", "imports/one.pdf", "sensing/projection.sqlite"):
        assert state_families.fate(Tree.VAULT, name) is Fate.CARRIED
