"""The three-way comparison of one part, one case for each row of the design's table (D9)."""

from __future__ import annotations

import pytest

from evermatter.domain_packs import compare
from evermatter.domain_packs.format import is_higher

BASE, MINE, NEW = frozenset({"base"}), "mine", frozenset({"new"})


def test_the_pack_not_changing_a_part_keeps_the_users_edit():
    assert compare.decide(BASE, MINE, frozenset({"base"})) == compare.KEEP


def test_an_untouched_part_takes_the_new_version():
    assert compare.decide(BASE, "base", NEW) == compare.APPLY


def test_a_part_the_user_already_made_equal_to_the_new_version_becomes_the_new_base():
    assert compare.decide(BASE, "new", NEW) == compare.REBASE


def test_a_part_changed_by_both_is_held():
    assert compare.decide(BASE, MINE, NEW) == compare.HOLD


def test_a_part_the_user_deleted_and_the_pack_changed_is_held():
    assert compare.decide(BASE, None, NEW) == compare.HOLD


def test_a_part_the_user_deleted_and_the_pack_did_not_change_stays_deleted():
    assert compare.decide(BASE, None, frozenset({"base"})) == compare.LEAVE_DELETED


def test_a_mapped_part_is_never_applied_and_is_held_when_the_pack_changed_it():
    assert compare.decide(BASE, "base", NEW, mapped=True) == compare.HOLD
    assert compare.decide(BASE, None, frozenset({"base"}), mapped=True) == compare.KEEP


def test_two_spellings_of_one_text_count_as_the_pack_not_changing_it():
    # The pack's text and the page as the vault stores it hash differently, and either spelling of the base equals the new text.
    assert compare.decide(frozenset({"as written", "as stored"}), "as stored", frozenset({"as written", "as stored"})) == compare.KEEP


@pytest.mark.parametrize(("version", "than", "higher"), [
    ("1.1.0", "1.0.0", True),
    ("1.0.0", "1.0.0", False),
    ("1.0.0", "1.1.0", False),
    ("1.10.0", "1.9.0", True),
    ("2.0.0", "2.0.0-rc.1", True),
    ("2.0.0-rc.2", "2.0.0-rc.10", False),
    ("1.0.0+later", "1.0.0", False),
    pytest.param("9" * 4301 + ".0.0", "2.0.0", True, id="long-core-number"),
    pytest.param("2.0.0-rc." + "9" * 4301, "2.0.0-rc.3", True, id="long-prerelease-number"),
])
def test_only_a_higher_version_by_semver_precedence_upgrades(version, than, higher):
    assert is_higher(version, than) is higher
