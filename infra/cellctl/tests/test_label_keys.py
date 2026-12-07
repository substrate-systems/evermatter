"""Unit tests for the exomem.io -> evermatter.ai dual-key readers (D7)."""

from __future__ import annotations

import pytest

from cellctl.label_keys import (
    KEY_DOMAIN,
    LEGACY_KEY_DOMAIN,
    has_key,
    key_selectors,
    read_key,
    renamed_key,
)

KEY = "exomem.io/cloud-cell"
NEW_KEY = "evermatter.ai/cloud-cell"


def test_renamed_key_maps_only_the_exomem_domain() -> None:
    assert renamed_key(KEY) == NEW_KEY
    assert (LEGACY_KEY_DOMAIN, KEY_DOMAIN) == ("exomem.io", "evermatter.ai")
    with pytest.raises(ValueError):
        renamed_key("evermatter.ai/cloud-cell")
    with pytest.raises(ValueError):
        renamed_key("app.kubernetes.io/name")


def test_read_key_accepts_a_resource_labelled_only_with_the_new_key() -> None:
    assert read_key({NEW_KEY: "abc"}, KEY) == "abc"


def test_read_key_falls_back_to_the_old_key() -> None:
    assert read_key({KEY: "abc"}, KEY) == "abc"


def test_read_key_prefers_the_new_key_and_accepts_consistent_dual() -> None:
    assert read_key({KEY: "abc", NEW_KEY: "abc"}, KEY) == "abc"


def test_read_key_refuses_both_keys_with_different_values() -> None:
    with pytest.raises(ValueError):
        read_key({KEY: "old", NEW_KEY: "new"}, KEY)


def test_read_key_absent_is_none() -> None:
    assert read_key({}, KEY) is None
    assert read_key({"unrelated": "x"}, KEY) is None


def test_has_key_matches_either_spelling() -> None:
    assert has_key({KEY: "x"}, KEY)
    assert has_key({NEW_KEY: "x"}, KEY)
    assert has_key({KEY: "a", NEW_KEY: "b"}, KEY)
    assert not has_key({}, KEY)


def test_key_selectors_lists_both_spellings_old_first() -> None:
    assert key_selectors(KEY) == (KEY, NEW_KEY)
