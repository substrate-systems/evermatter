"""The hot-path YAML loader must stay on the SAFE schema.

`vault.yaml_safe_load` uses libyaml's CSafeLoader (~7x faster than the pure-
Python SafeLoader) — which is the C implementation of the SAME safe schema.
These tests pin that property so a future edit can never quietly widen the
loader to one that constructs arbitrary Python objects from `!!python/*` tags.
"""

from __future__ import annotations

import pytest
import yaml

from evermatter import vault


@pytest.mark.parametrize("value", [
    "ordinary text", "null", "true", "2026-10-02", "1.25", "a: b",
    "text\twith tab", "line\nnext", "你好",
    "!!python/object/apply:builtins.str [unsafe]",
    # A text whose own construction fails: an impossible date or time, a tag without a value or with one of another
    # type, a number without digits.
    "2023-02-29", "2023-02-29T03:04:05", "2026-01-02T23:59:60", "2026-01-02T24:00:00Z", "!!int ", "!!int x", "!!bool x",
    "!!timestamp x", "!!float x", "0b_", "-0x_",
])
def test_scalar_rendering_preserves_authored_string_with_either_safe_parser(value):
    # Scalar-looking titles must stay strings; control characters must not make
    # existing canonical views invalid or differ across optional YAML parsers.
    rendered = vault.yaml_scalar(value)
    assert yaml.load(rendered, Loader=yaml.SafeLoader) == value
    if hasattr(yaml, "CSafeLoader"):
        assert yaml.load(rendered, Loader=yaml.CSafeLoader) == value
    if "\t" in value:
        assert rendered.startswith('"')


def test_scalar_rendering_keeps_uncodable_text_quoted():
    assert vault.yaml_scalar("\ud800") == '"\ud800"'


def test_hot_loader_is_a_safe_schema_loader() -> None:
    safe = (yaml.SafeLoader, getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    assert issubclass(vault._BoundedMergeSafeLoader, safe), (
        "The frontmatter loader must extend SafeLoader or CSafeLoader, never a "
        "loader that constructs arbitrary Python objects"
    )


def test_python_object_tags_do_not_construct() -> None:
    evil = (
        "---\n"
        'x: !!python/object/apply:os.system ["echo pwned"]\n'
        "---\n"
        "body\n"
    )
    fm, body, _ = vault.parse_frontmatter(evil)
    # ConstructorError (a YAMLError) → parse_frontmatter's guard returns {}.
    assert fm == {}
    assert body.startswith("body")


@pytest.mark.parametrize("merge_key", ["<<", "!!merge inherited"], ids=["implicit", "explicit"])
def test_an_over_budget_merge_cannot_certify_empty_frontmatter_for_admission(monkeypatch, merge_key):
    monkeypatch.setattr(vault, "_YAML_MERGE_PAIRS", 3)
    page = (
        "---\ndefaults: &defaults {mode: normal, label: example}\n"
        f"settings: {{{merge_key}: *defaults, mark: checked}}\n---\n\nBody\n"
    )

    with pytest.raises(vault.FrontmatterError, match="FRONTMATTER_WORK_LIMIT"):
        vault.parse_frontmatter(page, reject_invalid_values=True)


@pytest.mark.parametrize("text", ["a: &x [*x]", "a: &x {k: *x}", "a: &x !!omap [{k: *x}]", "a: &x !!pairs [{k: *x}]"])
def test_an_alias_that_contains_itself_is_malformed_yaml(text) -> None:
    # Every reader that walks a front-matter value (freezing, JSON, the index) would recurse until it crashes.
    with pytest.raises(yaml.YAMLError):
        vault.yaml_safe_load(text)
    assert vault.yaml_safe_load("a: &x [1]\nb: [*x, *x]") == {"a": [1], "b": [[1], [1]]}
