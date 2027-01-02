"""The advice for a page without a link must be followable from every route.

The page is saved, so the advice names an edit of it and no parameter of one writer: a field that the
called operation does not have sends the caller hunting for another tool. The optional decision that no
link applies stays expressible on every guarded edit.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from evermatter import capabilities, edit_operations, relation_registry, semantic_contract
from evermatter.edit_operations import EDIT_OPERATION_ADAPTER

# Every guarded edit kind that can provoke a relation-disposition finding.
GUARDED_KINDS = [
    {"kind": "replace_body", "new_body": "body", "expected_hash": "a" * 64},
    {"kind": "replace_tags", "tags": ["a"]},
    {"kind": "replace_string", "old_string": "a", "new_string": "b"},
    {"kind": "batch_replace", "edits": [{"old_string": "a", "new_string": "b"}]},
    {"kind": "edit_section", "heading": "## Notes", "new_string": "text"},
    {"kind": "patch_frontmatter", "field": "status", "value": "active"},
    {"kind": "fill_row", "row_key": "Film (2026)", "take": "Sharp."},
]

DISPOSITION_FIELDS = (
    "relation_disposition",
    "relation_review_hash",
    "relation_review_reason",
)


def _remediation() -> str:
    finding = semantic_contract._disposition_finding(
        SimpleNamespace(
            eligible_compiled=True,
            path="Knowledge Base/Notes/Insights/example.md",
            identity_kind="exomem_id",
        ),
        SimpleNamespace(satisfied=False, kind="stale"),
        SimpleNamespace(registry_for=lambda _path: relation_registry.core_registry()),
    )
    assert finding is not None
    text = finding.remediation
    return text


@pytest.mark.parametrize("payload", GUARDED_KINDS, ids=lambda p: p["kind"])
def test_every_guarded_kind_accepts_the_disposition_recovery_fields(payload):
    """Every guarded edit can record that no link applies."""
    operation = EDIT_OPERATION_ADAPTER.validate_python(
        {
            **payload,
            "relation_disposition": "reviewed_none",
            "relation_review_hash": "a" * 64,
            "relation_review_reason": "no qualifying relation applies",
        }
    )
    for field in DISPOSITION_FIELDS:
        assert hasattr(operation, field), f"{payload['kind']} cannot carry {field}"


@pytest.mark.parametrize("field", DISPOSITION_FIELDS)
def test_recovery_fields_live_on_the_shared_semantic_base(field):
    """Shared base, so a new edit kind inherits the fields instead of forgetting them."""
    assert field in edit_operations._SemanticEditOperation.model_fields


def test_every_guarded_kind_accepts_validate_only():
    for payload in GUARDED_KINDS:
        operation = EDIT_OPERATION_ADAPTER.validate_python(
            {**payload, "validate_only": True}
        )
        assert operation.validate_only is True


def test_the_remediation_names_an_edit_and_no_parameter():
    text = _remediation()
    assert text.startswith("Optional.") and "edit the saved page" in text
    for token in (
        *DISPOSITION_FIELDS,
        "unlinked_reason",
        "validate_only",
        "transition_token",
        "draft_",
        "operation=validate",
    ):
        assert token not in text
    assert len(text.encode("utf-8")) <= 288


def _public() -> capabilities.ActiveSurfaceDescriptor:
    return capabilities.ActiveSurfaceDescriptor(
        surface="mcp",
        profile="product",
        tier2_enabled=True,
        product_commands=(),
        tool_shape="public",
    )


def test_the_validate_route_of_an_observe_write_is_spelled_for_the_serving_surface():
    """The public surface has no `observe_memory(operation=validate)`; use `add_observation(preview=True)`."""
    assert semantic_contract.validate_form("observe") == "observe_memory(operation='validate')"
    with capabilities.active_surface(_public()):
        public = semantic_contract.validate_form("observe")
    assert public.startswith("add_observation(")
    assert "observe_memory" not in public
    # An operation whose validate is the shared `validate_only` parameter keeps that spelling.
    assert semantic_contract.validate_form("edit") == semantic_contract.VALIDATE_FORM


@pytest.mark.parametrize("code", sorted(semantic_contract.RELATION_QUALITY_CODES))
def test_a_relation_quality_advisory_names_a_relation_read_the_surface_serves(code):
    grouped = semantic_contract.relation_quality_advisory(code)["remediation"]
    assert "schema_memory(" in grouped
    with capabilities.active_surface(_public()):
        public = semantic_contract.relation_quality_advisory(code)["remediation"]
    assert "inspect_memory(" in public
    assert "schema_memory" not in public


def test_validate_only_lives_on_the_shared_semantic_base():
    assert "validate_only" in edit_operations._SemanticEditOperation.model_fields
    for payload in GUARDED_KINDS:
        operation = EDIT_OPERATION_ADAPTER.validate_python(payload)
        assert operation.validate_only is False
