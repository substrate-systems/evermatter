"""Unit-level supersession inside a note (OpenSpec `add-unit-level-supersession`).

One governed write supersedes, assesses or links a single claim in place: the
successor's `supersedes` relation is the only record, `superseded_by` is derived
at read, and an entity page's facet prose converts to addressable units in place.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from evermatter import (
    agent_refusal,
    audit_fix,
    capabilities,
    commands,
    maintenance_jobs,
    operation_entries,
    public_surface,
    public_tools,
)
from evermatter import audit as audit_module
from evermatter.governance.principal import owner_principal, request_scope

PAGE_ID = "00000000-0000-4000-8000-000000000091"
PAGE = "Knowledge Base/Notes/Insights/supersede.md"
ENTITY_PAGE = "Knowledge Base/Entities/Harbour Co-op.md"
ENTITY_ID = "00000000-0000-4000-8000-000000000092"


def _page_source(body: str, *, type: str = "insight", extra: str = "") -> str:
    return (
        "---\n"
        "title: Supersede\n"
        f"type: {type}\n"
        "status: active\n"
        f"exomem_id: {PAGE_ID}\n"
        "updated: 2026-07-15\n"
        f"{extra}---\n\n"
        f"{body.rstrip()}\n"
    )


def _entity_source(body: str) -> str:
    return (
        "---\n"
        "title: Harbour Co-op\n"
        "type: entity\n"
        "entity_type: organisation\n"
        "status: active\n"
        f"exomem_id: {ENTITY_ID}\n"
        "updated: 2026-07-15\n"
        "---\n\n"
        f"{body.rstrip()}\n"
    )


def _write_page(root: Path, *, rel: str = PAGE, source: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(source.encode("utf-8"))
    return path


def _observations_unit(body: str) -> str:
    return f"# Entity\n\n## Suppliers\n- Juniper takes preorders in November.\n\n## Observations\n{body}"


def _translate(tool: str, arguments: dict) -> tuple[str, dict]:
    """The grouped command and leaf call one public tool call stands for."""
    wire_tool = public_tools.TOOLS[tool]
    wire = wire_tool.model.model_validate(arguments).model_dump(exclude_none=True)
    return wire_tool.translate(wire, public_surface._CONTEXT)  # noqa: SLF001


def _call(tool: str, root: Path, arguments: dict):
    """Drive the public tool through its real translation into the leaf command."""
    command, leaf = _translate(tool, arguments)
    leaf_fn = {
        "observe_memory": commands.op_observe_memory,
        "edit_memory": commands.op_edit_memory,
        "replace_memory": commands.op_replace_memory,
    }[command]
    return leaf_fn(root, **leaf)


def _edit_note(root: Path, **arguments):
    arguments.setdefault("note", PAGE)
    arguments.setdefault("why", "correct the claim")
    return _call("edit_note", root, arguments)


def _units_of(root: Path, rel: str) -> list[dict]:
    return commands.op_read_memory(root, path=rel, units=True)["units"]


def _body(page: Path) -> str:
    return page.read_bytes().decode("utf-8").split("---\n", 2)[-1]


# --------------------------------------------------------------------------- #
# 1.1  Entity pages accept unit writes
# --------------------------------------------------------------------------- #


def test_add_observation_appends_a_compact_unit_to_an_entity_page(tmp_path: Path) -> None:
    page = _write_page(
        tmp_path,
        rel=ENTITY_PAGE,
        source=_entity_source("# Harbour Co-op\n\n## Suppliers\n- Sells seeds.\n\n## Observations\n\n- [vendors] Opens at nine. ^seed-1\n"),
    )
    before = page.read_bytes()

    with request_scope(owner_principal(surface="cli")):
        result = commands.op_observe_memory(
            tmp_path, path=ENTITY_PAGE, operation="add",
            category="vendors", content="Opens at ten on Sundays.",
        )

    assert result["mutated"] is True
    after = before.decode("utf-8").splitlines(keepends=True)
    added = [
        line for line in page.read_bytes().decode("utf-8").splitlines(keepends=True)
        if line not in after
    ]
    # One new compact line under `## Observations`; the frontmatter `updated` row may move.
    compact = [line for line in added if line.startswith("- [vendors] Opens at ten on Sundays.")]
    assert len(compact) == 1 and " ^" in compact[0]
    text = page.read_bytes().decode("utf-8")
    assert "Opens at ten on Sundays." in text.split("## Observations", 1)[1]
    # No other body line changed.
    before_body = before.decode("utf-8").split("---\n", 2)[-1]
    after_body = text.split("---\n", 2)[-1]
    for line in before_body.splitlines():
        assert line in after_body.splitlines()


def test_add_observation_rich_with_links_and_as_of_on_an_entity_page(tmp_path: Path) -> None:
    _write_page(
        tmp_path,
        rel=ENTITY_PAGE,
        source=_entity_source("# Harbour Co-op\n\n## Observations\n"),
    )

    with request_scope(owner_principal(surface="cli")):
        result = commands.op_observe_memory(
            tmp_path, path=ENTITY_PAGE, operation="add",
            category="vendors", content="Winter hours start in December.",
            kind="correction", as_of="2026-12-01",
            relations=[{"kind": "supports", "target": "[[Harbour Co-op]]"}],
        )

    assert result["mutated"] is True
    unit = result["unit"]
    assert unit["kind"] == "correction"
    assert unit["as_of"] == "2026-12-01"
    assert any(relation["kind"] == "supports" for relation in unit["relations"])


@pytest.mark.parametrize("tier", ["readonly", "excluded"])
def test_a_policy_bound_entity_page_still_refuses(tmp_path: Path, tier: str) -> None:
    page = _write_page(
        tmp_path,
        rel=ENTITY_PAGE,
        source=_entity_source("# Harbour Co-op\n\n## Observations\n"),
    )
    (tmp_path / "Knowledge Base" / "_access.yaml").write_text(
        f"{tier}:\n  - Entities\n", encoding="utf-8"
    )
    before = page.read_bytes()

    code = "NOT_FOUND" if tier == "excluded" else "OBSERVE_TARGET_NOT_WRITABLE_COMPILED_PAGE"
    with pytest.raises(ValueError, match=code) as raised:
        commands.op_observe_memory(
            tmp_path, path=ENTITY_PAGE, operation="add",
            category="vendors", content="Policy refusal.",
        )

    assert (tier in str(raised.value)) is (tier == "readonly")
    assert page.read_bytes() == before


# --------------------------------------------------------------------------- #
# 1.2/1.3  Rich-kind refusals name the governed kinds
# --------------------------------------------------------------------------- #


def test_links_on_a_compact_unit_list_the_admitted_kinds(tmp_path: Path) -> None:
    _write_page(tmp_path, source=_page_source("# Observe\n\nExisting prose.\n"))

    with pytest.raises(ValueError, match="COMPACT_RELATIONS_REQUIRE_RICH_KIND") as raised:
        commands.op_observe_memory(
            tmp_path, path=PAGE, operation="add",
            category="rule", content="A claim.",
            relations=[{"kind": "supports", "target": "[[Other]]"}],
        )

    message = str(raised.value)
    assert "correction" in message
    assert "claim" in message
    assert "kind" in message


def test_the_listed_kinds_leave_out_a_kind_this_write_refuses(tmp_path: Path) -> None:
    """A credence kind needs a holder this tool cannot take, so the remediation never offers it."""
    from evermatter import semantic_language_registry

    _write_page(tmp_path, source=_page_source("# Observe\n\nExisting prose.\n"))

    with pytest.raises(ValueError, match="COMPACT_RELATIONS_REQUIRE_RICH_KIND") as raised:
        commands.op_observe_memory(
            tmp_path, path=PAGE, operation="add",
            category="rule", content="A claim.",
            relations=[{"kind": "supports", "target": "[[Other]]"}],
        )

    listed = set(str(raised.value).split("admitted kinds: ", 1)[1].rstrip(".").split(", "))
    credence = semantic_language_registry.core_registry().kinds_with("credence")
    assert credence and not listed & credence
    assert "claim" in listed


def test_a_kind_passed_as_category_is_named(tmp_path: Path) -> None:
    _write_page(tmp_path, source=_page_source("# Observe\n\nExisting prose.\n"))

    with pytest.raises(ValueError, match="COMPACT_RELATIONS_REQUIRE_RICH_KIND") as raised:
        commands.op_observe_memory(
            tmp_path, path=PAGE, operation="add",
            category="correction", content="A claim.",
            relations=[{"kind": "supports", "target": "[[Other]]"}],
        )

    message = str(raised.value)
    assert 'kind="correction"' in message or "kind=`correction`" in message or "kind=correction" in message


def test_a_vault_kind_that_declares_the_dated_default_trait_is_ignored_and_the_diagnostic_names_it(
    tmp_path: Path,
) -> None:
    """Catches a second carrier: the shipped kind is always admitted, so a vault carrier would refuse every dated save."""
    from evermatter import semantic_language_registry

    page = _write_page(tmp_path, source=_page_source("# Observe\n\nExisting prose.\n"))
    overlay = semantic_language_registry.registry_path(tmp_path)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        "schema_version: 1\nkinds:\n  vault_claim:\n"
        "    description: A vault claim.\n    labels: {en: Vault claim}\n"
        "    traits: [dated_default]\n",
        encoding="utf-8",
    )

    result = commands.op_observe_memory(
        tmp_path, path=PAGE, operation="add",
        category="rule", content="A claim.", as_of="2026-07-01",
    )

    assert result["kind_defaulted"] == "record"
    text = page.read_text(encoding="utf-8")
    assert "## Record" in text and "- as_of: 2026-07-01" in text and "A claim." in text
    registry = semantic_language_registry.load_registry(tmp_path)
    assert registry.kinds_with("dated_default") == {"record"}
    assert [(item["code"], item["path"], item["severity"]) for item in registry.findings] == [
        ("trait_ignored", "kinds.vault_claim.traits", "warning")
    ]


def test_metadata_on_a_compact_unit_lists_the_admitted_kinds(tmp_path: Path) -> None:
    from evermatter import semantic_language_registry

    _write_page(tmp_path, source=_page_source("# Observe\n\nExisting prose.\n"))
    overlay = semantic_language_registry.registry_path(tmp_path)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        "schema_version: 1\nkinds:\n  vault_claim:\n"
        "    description: A vault claim.\n    labels: {en: Vault claim}\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="COMPACT_METADATA_REQUIRES_RICH_KIND") as raised:
        commands.op_observe_memory(
            tmp_path, path=PAGE, operation="add",
            category="rule", content="A claim.", check_by="2026-07-01",
        )

    message = str(raised.value)
    assert "correction" in message
    assert "vault_claim" in message


def test_dates_with_the_compact_kind_named_are_still_refused(tmp_path: Path) -> None:
    _write_page(tmp_path, source=_page_source("# Observe\n\nExisting prose.\n"))

    with pytest.raises(ValueError, match="COMPACT_METADATA_REQUIRES_RICH_KIND") as refused:
        commands.op_observe_memory(
            tmp_path, path=PAGE, operation="add", kind="observation",
            category="rule", content="A claim.", as_of="2026-07-01",
        )

    assert "admitted kinds:" in str(refused.value) and "correction" in str(refused.value)
    assert "A claim." not in (tmp_path / PAGE).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# 1.4  supersede_observation
# --------------------------------------------------------------------------- #


def _compact_entity_page(root: Path) -> Path:
    return _write_page(
        root,
        rel=ENTITY_PAGE,
        source=_entity_source(
            "# Harbour Co-op\n\n"
            "## Suppliers\n- Sells seeds.\n\n"
            "## Observations\n\n- [vendors] Juniper takes preorders in November. ^claim-1\n"
            "- [vendors] Opens at nine. ^claim-2\n"
        ),
    )


def test_supersede_observation_replaces_one_compact_claim_on_an_entity_page(
    tmp_path: Path,
) -> None:
    page = _compact_entity_page(tmp_path)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            note=ENTITY_PAGE,
            action="supersede_observation",
            unit="claim-1",
            text="Cedar Two replaces the Juniper preorder.",
            category="vendors",
            as_of="2026-11-10",
            links=[{"relation": "owns", "page": "[[Cedar Two]]"}],
            why="preorder corrected after the gift arrived",
        )

    assert result["mutated"] is True
    text = page.read_bytes().decode("utf-8")
    # The target's bytes are unchanged; the successor is one appended rich unit.
    assert "- [vendors] Juniper takes preorders in November. ^claim-1" in text
    successor = result["unit"]
    relations = {relation["kind"]: relation["target"] for relation in successor["relations"]}
    assert "supersedes" in relations and "#claim-1" in relations["supersedes"]
    assert relations.get("owns") == "[[Cedar Two]]"
    assert successor["as_of"] == "2026-11-10"
    # History records `why` and both units.
    with request_scope(owner_principal(surface="cli")):
        history = commands.op_read_memory(
            tmp_path, path=ENTITY_PAGE, include_history=True
        )["revision_history"]["revisions"]
    assert history[0]["reason"] == "preorder corrected after the gift arrived"
    affected = {unit["unit_ref"] for unit in history[0]["affected_units"]}
    assert successor["unit_ref"] in affected
    assert any(ref.rsplit("#", 1)[-1] == "claim-1" for ref in affected)


@pytest.mark.parametrize("replaces", ["claim-1", "Juniper takes preorders in November."])
def test_a_new_line_replaces_an_old_one_and_leaves_its_text(tmp_path: Path, replaces: str) -> None:
    """Defect: a client that refuses tools marked as destructive stopped the correction, an action of edit_note."""
    page = _compact_entity_page(tmp_path)

    with request_scope(owner_principal(surface="cli")):
        result = _call("add_observation", tmp_path, {
            "note": ENTITY_PAGE, "category": "vendors", "text": "Cedar Two replaces the Juniper preorder.",
            "replaces": replaces, "why": "the shop changed",
        })
        history = commands.op_read_memory(tmp_path, path=ENTITY_PAGE, include_history=True)["revision_history"]["revisions"]

    assert "- [vendors] Juniper takes preorders in November. ^claim-1" in page.read_bytes().decode("utf-8")
    supersedes = [r["target"] for r in result["unit"]["relations"] if r["kind"] == "supersedes"]
    assert len(supersedes) == 1 and "#claim-1" in supersedes[0]
    assert history[0]["reason"] == "the shop changed"
    assert not public_tools.TOOLS["add_observation"].destructive


def _corrections(tmp_path: Path, *steps: tuple[str, str]) -> list[dict]:
    """The replies of one correction after another, each as (the old line, the new text)."""
    with request_scope(owner_principal(surface="cli")):
        return [
            _call("add_observation", tmp_path, {
                "note": ENTITY_PAGE, "category": "vendors", "text": text, "replaces": replaces, "why": "the shop changed",
            })
            for replaces, text in steps
        ]


def _targets(result: dict) -> list[str]:
    return [r["target"] for r in result["unit"]["relations"] if r["kind"] == "supersedes"]


def test_a_corrected_line_is_corrected_again_by_its_text(tmp_path: Path) -> None:
    """Defect: the lookup by text skipped each line that was itself a correction, so the second correction failed."""
    _compact_entity_page(tmp_path)

    first, second = _corrections(
        tmp_path,
        ("Juniper takes preorders in November.", "Juniper takes preorders in October."),
        ("Juniper takes preorders in October.", "Juniper takes no preorders."),
    )

    assert first["unit"]["anchor"] in _targets(second)[0]


def test_two_lines_that_say_the_same_replace_neither(tmp_path: Path) -> None:
    """Defect: once one of two equal lines was replaced, its old text replaced the other one, of another subject."""
    page = _compact_entity_page(tmp_path)
    page.write_text(
        page.read_text(encoding="utf-8") + "\n## Roof\n- [vendors] Done ^roof\n\n## Gate\n- [vendors] Done ^gate\n",
        encoding="utf-8",
    )
    _corrections(tmp_path, ("roof", "The roof leaks again."))
    before = page.read_bytes()

    with pytest.raises(ValueError, match="SUPERSEDE_TARGET_AMBIGUOUS.*Give the id"):
        _corrections(tmp_path, ("Done", "The roof is half done."))
    assert page.read_bytes() == before


def test_one_sentence_of_a_block_does_not_replace_the_block(tmp_path: Path) -> None:
    """Defect: one bullet of a decision replaced the whole decision, so its other rules left the current answer."""
    page = _write_page(tmp_path, rel=ENTITY_PAGE, source=_entity_source(
        "# Harbour Co-op\n\n## Decision\n\nThe shed stays shared.\n\n- Juniper holds the key.\n- Cedar pays the rent.\n"
    ))
    before = page.read_bytes()

    with pytest.raises(ValueError, match="only a part of a longer observation"):
        _corrections(tmp_path, ("Juniper holds the key.", "Birch holds the key."))
    assert page.read_bytes() == before


def test_a_part_of_two_lines_replaces_neither(tmp_path: Path) -> None:
    """Defect: once one of two lines that hold the text was replaced, the text silently replaced the other one."""
    page = _compact_entity_page(tmp_path)
    page.write_text(
        page.read_text(encoding="utf-8") + "- [vendors] Juniper takes preorders by phone. ^claim-3\n", encoding="utf-8",
    )
    _corrections(tmp_path, ("Juniper takes preorders in November.", "Juniper stopped selling early."))
    before = page.read_bytes()

    with pytest.raises(ValueError, match="SUPERSEDE_TARGET_AMBIGUOUS"):
        _corrections(tmp_path, ("Juniper takes preorders", "Juniper takes orders in the shop."))
    assert page.read_bytes() == before


def test_a_part_of_a_correction_and_of_another_line_replaces_neither(tmp_path: Path) -> None:
    """Defect: a list item came before a correction that held the same text, so the wrong claim was replaced."""
    page = _compact_entity_page(tmp_path)
    page.write_text(
        page.read_text(encoding="utf-8") + "- [vendors] The cafe next door opens at ten on Sundays. ^claim-3\n",
        encoding="utf-8",
    )
    _corrections(tmp_path, ("Juniper takes preorders in November.", "The shop opens at ten on Saturdays."))
    before = page.read_bytes()

    with pytest.raises(ValueError, match="SUPERSEDE_TARGET_AMBIGUOUS"):
        _corrections(tmp_path, ("opens at ten on", "The shop opens at nine on Saturdays."))
    assert page.read_bytes() == before


def test_a_correction_is_found_by_the_text_that_recall_shows(tmp_path: Path) -> None:
    page = _compact_entity_page(tmp_path)
    (first,) = _corrections(tmp_path, ("Juniper takes preorders in November.", "Juniper takes preorders in October."))
    anchor = first["unit"]["anchor"]
    body = page.read_text(encoding="utf-8")
    assert body.count(f"- id: {anchor}\n") == 1
    page.write_text(body.replace(f"- id: {anchor}\n", f"- id: {anchor}\n- context: said by Juniper\n"), encoding="utf-8")

    (second,) = _corrections(
        tmp_path, ("Juniper takes preorders in October. (said by Juniper)", "Juniper takes no preorders."),
    )

    assert anchor in _targets(second)[0]


def test_a_kept_correction_finds_its_line_as_a_direct_call_does(tmp_path: Path) -> None:
    """Defect: a kept save that named its line by one word was refused, and the same call sent directly was not."""
    from evermatter import write_intake_bound_target

    page = _compact_entity_page(tmp_path)
    page.write_text(page.read_text(encoding="utf-8") + "- [vendors] Closed ^claim-3\n", encoding="utf-8")
    leaf = {"operation": "supersede", "path": ENTITY_PAGE, "unit": "Closed", "content": "Open again."}

    with request_scope(owner_principal(surface="cli")):
        found = write_intake_bound_target._observation(tmp_path, ENTITY_PAGE, leaf)

    assert found is not None and found.unit.anchor == "claim-3"


def test_a_kept_correction_of_a_word_without_a_label_sends_it_as_text(tmp_path: Path) -> None:
    """Defect: the guard of a kept save took the word away with the field for an id, so the line had no name left."""
    from evermatter import write_intake_bound_target

    page = _compact_entity_page(tmp_path)
    page.write_text(page.read_text(encoding="utf-8") + "- Shut\n", encoding="utf-8")
    leaf = {"operation": "supersede", "path": ENTITY_PAGE, "unit": "Shut", "content": "Open again."}

    with request_scope(owner_principal(surface="cli")):
        found = write_intake_bound_target._observation(tmp_path, ENTITY_PAGE, leaf)

    assert found is not None and found.leaf["span"] == "Shut" and "unit" not in found.leaf


def test_a_word_that_names_one_line_and_is_another_replaces_neither(tmp_path: Path) -> None:
    """Defect: the line that carries the word as its name was replaced, and the line that says it was meant."""
    page = _compact_entity_page(tmp_path)
    page.write_text(page.read_text(encoding="utf-8") + "- [vendors] claim-1 ^claim-3\n", encoding="utf-8")
    before = page.read_bytes()

    with pytest.raises(ValueError, match="SUPERSEDE_TARGET_AMBIGUOUS.*quote its whole text"):
        _corrections(tmp_path, ("claim-1", "Juniper takes no preorders."))
    assert page.read_bytes() == before

    (by_text,) = _corrections(tmp_path, ("Juniper takes preorders in November.", "Juniper takes no preorders."))
    assert "#claim-1" in _targets(by_text)[0]


@pytest.mark.parametrize("old", ["The shop is closed in July.", "Only on weekdays."])
def test_a_text_that_is_no_line_of_its_own_says_where_it_stands(tmp_path: Path, old: str) -> None:
    """Defect: a sentence of a paragraph and a nested item were answered with "no line says this text"."""
    page = _compact_entity_page(tmp_path)
    page.write_text(
        page.read_text(encoding="utf-8") + "- [vendors] Juniper delivers. ^claim-3\n  - Only on weekdays.\n\n"
        "Juniper is a family shop. The shop is closed in July. It has one door.\n", encoding="utf-8",
    )
    before = page.read_bytes()

    with pytest.raises(ValueError, match="SUPERSEDE_TARGET_NOT_A_CLAIM.*no line of its own.*change the text of the note"):
        _corrections(tmp_path, (old, "The shop is closed in August."))
    assert page.read_bytes() == before


def test_a_text_that_no_read_of_the_note_shows_stands_nowhere(tmp_path: Path) -> None:
    """The answer that names a place in the note is for a text that the caller reads there."""
    page = _compact_entity_page(tmp_path)
    key = "ghp_" + "Ab3dE6gH9k" * 4
    page.write_text(page.read_text(encoding="utf-8") + f"\nThe shop's key is {key} for now.\n", encoding="utf-8")

    with pytest.raises(ValueError, match="SUPERSEDE_TARGET_NOT_FOUND"):
        _corrections(tmp_path, (f"The shop's key is {key[:12]}", "The shop has no key."))


@pytest.mark.parametrize("line", ["Discontinued.", "Closed", "月曜日は休みです。"])
def test_a_line_without_a_space_is_found_by_its_text(tmp_path: Path, line: str) -> None:
    """Defect: a value without a space was only read as a unit id."""
    page = _compact_entity_page(tmp_path)
    page.write_text(page.read_text(encoding="utf-8") + f"- [vendors] {line} ^claim-3\n", encoding="utf-8")

    (result,) = _corrections(tmp_path, (line, "Open again."))

    assert "#claim-3" in _targets(result)[0]


def test_the_reply_names_the_line_that_was_replaced(tmp_path: Path) -> None:
    _compact_entity_page(tmp_path)
    (result,) = _corrections(tmp_path, ("claim-1", "Juniper takes no preorders."))
    assert result["outcome"] == "It replaces “Juniper takes preorders in November.”, which stays readable."


def test_a_line_named_by_a_part_of_it_is_quoted_whole(tmp_path: Path) -> None:
    """The second statement goes too, so the reply shows it; a line named by its id is still shortened."""
    first = "Juniper opens the small shop by the harbour at nine in the morning on every weekday of the season"
    line = f"{first}, and the bakery next door lends it two folding tables."
    page = _compact_entity_page(tmp_path)
    page.write_text(
        page.read_text(encoding="utf-8") + f"- [vendors] {line} ^claim-3\n- [vendors] Also, {line} ^claim-4\n",
        encoding="utf-8",
    )

    (by_part,) = _corrections(tmp_path, (f"Also, {first}", "Juniper opens at ten."))
    (by_id,) = _corrections(tmp_path, ("claim-3", "Juniper opens at ten on weekdays."))

    assert f"“Also, {line}”" in by_part["outcome"]
    assert "folding tables" not in by_id["outcome"] and "…”" in by_id["outcome"]


@pytest.mark.parametrize("replaces", ["claim-9", "No such line here."])
def test_a_refusal_names_no_field_that_the_caller_does_not_have(tmp_path: Path, replaces: str) -> None:
    _compact_entity_page(tmp_path)
    with pytest.raises(ValueError) as refused:
        _corrections(tmp_path, (replaces, "Open again."))
    said = str(refused.value)
    assert "span" not in said and "`unit`" not in said and "text" in said


def test_a_field_that_a_correction_cannot_write_is_named() -> None:
    with pytest.raises(public_tools.Refusal, match="takes no until, anchor"):
        _translate("add_observation", {"note": PAGE, "category": "vendors", "text": "Opens at ten.",
                                       "replaces": "claim-1", "until": "2030-01-01", "anchor": "hours", "kind": "claim"})


def test_a_reason_without_an_old_line_is_refused() -> None:
    with pytest.raises(public_tools.Refusal, match="replaces"):
        _translate("add_observation", {"note": PAGE, "category": "vendors", "text": "Opens at ten.", "why": "new sign"})


def test_a_line_type_sent_as_the_kind_labels_the_new_line(tmp_path: Path) -> None:
    """Defect: a changed fact was refused, because the caller put the line's own label `fact` in `kind`."""
    page = _compact_entity_page(tmp_path)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path, note=ENTITY_PAGE, action="supersede_observation", unit="claim-2",
            text="Opens at ten.", kind="fact", why="The hours changed.",
        )

    assert result["mutated"] is True and result["unit"]["category"] == "fact"
    assert "Opens at ten." in page.read_text(encoding="utf-8")


def test_a_kind_that_is_no_line_type_either_is_refused_with_the_kinds(tmp_path: Path) -> None:
    page = _compact_entity_page(tmp_path)
    before = page.read_bytes()

    with request_scope(owner_principal(surface="cli")), pytest.raises(ValueError) as refused:
        _edit_note(
            tmp_path, note=ENTITY_PAGE, action="supersede_observation", unit="claim-2",
            text="Opens at ten.", kind="hypothesys", why="The hours changed.",
        )

    assert "UNSUPPORTED_SEMANTIC_KIND" in str(refused.value) and "hypothesis" in str(refused.value)
    assert "`category`" in str(refused.value) and page.read_bytes() == before


def test_supersede_observation_keeps_the_target_kind_for_a_rich_target(
    tmp_path: Path,
) -> None:
    _write_page(
        tmp_path,
        source=_page_source(
            "# Observe\n\n"
            "## Claim\n- category: rule\n- id: old-claim\n\nOpens at nine.\n"
        ),
    )
    units = _units_of(tmp_path, PAGE)
    (target,) = units

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            action="supersede_observation",
            unit=target["id"],
            text="Opens at ten.",
        )

    assert result["unit"]["kind"] == "claim"


def test_supersede_observation_uses_the_replacement_kind_for_a_compact_target(
    tmp_path: Path,
) -> None:
    _write_page(
        tmp_path,
        source=_page_source("# Observe\n\n## Observations\n\n- [rule] Opens at nine. ^old-1\n"),
    )
    units = _units_of(tmp_path, PAGE)
    (target,) = units

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            action="supersede_observation",
            unit=target["id"],
            text="Opens at ten.",
        )

    assert result["unit"]["kind"] == "correction"


@pytest.mark.parametrize(("requested_kind", "stored_kind"), [(None, "correction"), ("reviewed_change", "reviewed_change")])
def test_a_custom_replacement_kind_does_not_disable_the_default(tmp_path: Path, requested_kind, stored_kind) -> None:
    from evermatter import semantic_language_registry

    _write_page(tmp_path, source=_page_source("# Observe\n\n## Observations\n\n- [rule] Opens at nine. ^old-1\n"))
    overlay = semantic_language_registry.registry_path(tmp_path)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        "schema_version: 1\nkinds:\n  reviewed_change:\n"
        "    description: A reviewed change.\n    labels: {en: Reviewed change}\n"
        "    traits: [assertion, replacement]\n",
        encoding="utf-8",
    )
    target, = _units_of(tmp_path, PAGE)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path, action="supersede_observation", unit=target["id"], text="Opens at ten.", kind=requested_kind,
        )

    assert result["unit"]["kind"] == stored_kind
    assert any(edge["kind"] == "supersedes" for edge in result["unit"]["relations"])


def test_a_stale_unit_id_refuses_and_leaves_the_page_unchanged(tmp_path: Path) -> None:
    page = _write_page(
        tmp_path,
        source=_page_source("# Observe\n\n## Observations\n\n- [rule] Opens at nine. ^old-1\n"),
    )
    before = page.read_bytes()
    stale = _units_of(tmp_path, PAGE)[0]["id"] + "stale"

    with request_scope(owner_principal(surface="cli")), pytest.raises(
        ValueError, match="STALE_UNIT_REFERENCE"
    ):
        _edit_note(
            tmp_path,
            action="supersede_observation",
            unit=stale,
            text="Opens at ten.",
        )

    assert page.read_bytes() == before


# --------------------------------------------------------------------------- #
# 1.5  Span targets and their refusals
# --------------------------------------------------------------------------- #


def _facet_entity_page(root: Path) -> Path:
    return _write_page(
        root,
        rel=ENTITY_PAGE,
        source=_entity_source(
            "# Harbour Co-op\n\n"
            "## Suppliers\n"
            "- Juniper One takes preorders in November.\n"
            "- Sells seeds.\n\n"
            "## Observations\n\n- [vendors] Opens at nine. ^claim-2\n"
        ),
    )


def test_a_span_inside_a_facet_item_converts_only_that_item_and_supersedes_it(
    tmp_path: Path,
) -> None:
    page = _facet_entity_page(tmp_path)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            note=ENTITY_PAGE,
            action="supersede_observation",
            span="takes preorders in November",
            text="Cedar Two replaces the Juniper preorder.",
            category="vendors",
            why="preorder corrected",
        )

    text = page.read_bytes().decode("utf-8")
    # The prose item became a compact unit under its heading's category, text unchanged.
    assert "- [suppliers] Juniper One takes preorders in November. ^" in text
    assert "- Sells seeds.\n" in text
    relations = {relation["kind"]: relation["target"] for relation in result["unit"]["relations"]}
    supersedes = relations["supersedes"]
    assert supersedes.startswith("[[#")
    anchor = supersedes.removeprefix("[[#").removesuffix("]]")
    assert f"^{anchor}" in text
    # The converted item is the superseded one.
    units = _units_of(tmp_path, ENTITY_PAGE)
    converted = next(unit for unit in units if unit["category"] == "suppliers")
    assert converted["superseded_by"] == [result["unit_id"]]


def test_an_ambiguous_span_refuses_naming_the_match_count(tmp_path: Path) -> None:
    page = _write_page(
        tmp_path,
        rel=ENTITY_PAGE,
        source=_entity_source(
            "# Harbour Co-op\n\n"
            "## Suppliers\n- Juniper sells seeds.\n\n"
            "## Staff\n- Juniper runs the desk.\n"
        ),
    )
    before = page.read_bytes()

    with request_scope(owner_principal(surface="cli")), pytest.raises(
        ValueError, match="SUPERSEDE_TARGET_AMBIGUOUS"
    ) as raised:
        _edit_note(
            tmp_path, note=ENTITY_PAGE, action="supersede_observation",
            span="Juniper", text="Corrected.", category="vendors",
        )

    assert "2" in str(raised.value)
    assert page.read_bytes() == before


def test_a_missing_span_refuses_saying_how_to_read_unit_ids(tmp_path: Path) -> None:
    page = _facet_entity_page(tmp_path)
    before = page.read_bytes()

    with request_scope(owner_principal(surface="cli")), pytest.raises(
        ValueError, match="SUPERSEDE_TARGET_NOT_FOUND"
    ):
        _edit_note(
            tmp_path, note=ENTITY_PAGE, action="supersede_observation",
            span="no such claim anywhere", text="Corrected.", category="vendors",
        )

    assert page.read_bytes() == before


@pytest.mark.parametrize(
    ("item", "span", "next_step"),
    [
        ("- supplies [[Cedar Two]]", "supplies", "relation"),
        ("- [[Cedar Two]], [[Winter catalog]]", "Winter catalog", "only links"),
        ("- rating:: high", "rating", "Dataview"),
        ("- [ ] Buy seeds for spring", "Buy seeds", "task"),
        ("- Juniper One takes\n  preorders in November.", "Juniper One takes", "one line"),
    ],
)
def test_a_span_on_an_item_that_is_no_claim_refuses_and_names_the_next_step(
    tmp_path: Path, item: str, span: str, next_step: str
) -> None:
    page = _write_page(
        tmp_path,
        rel=ENTITY_PAGE,
        source=_entity_source(f"# Harbour Co-op\n\n## Suppliers\n{item}\n- Sells seeds.\n"),
    )
    before = page.read_bytes()

    with request_scope(owner_principal(surface="cli")), pytest.raises(
        ValueError, match="SUPERSEDE_TARGET_NOT_A_CLAIM"
    ) as raised:
        _edit_note(
            tmp_path, note=ENTITY_PAGE, action="supersede_observation",
            span=span, text="Corrected.", category="vendors",
        )

    assert next_step in str(raised.value)
    assert "Remediation:" in str(raised.value)
    assert page.read_bytes() == before


def test_an_already_superseded_target_names_its_successor(tmp_path: Path) -> None:
    page = _write_page(
        tmp_path,
        source=_page_source(
            "# Observe\n\n"
            "## Observations\n\n- [rule] Opens at nine. ^old-1\n\n"
            "## Correction\n- category: rule\n- id: newer\n"
            "- relations: supersedes: [[#old-1]]\n\nOpens at ten.\n"
        ),
    )
    before = page.read_bytes()
    units = _units_of(tmp_path, PAGE)
    target = next(unit for unit in units if unit["category"] == "rule" and "nine" in unit["text"])

    with request_scope(owner_principal(surface="cli")), pytest.raises(
        ValueError, match="SUPERSEDE_TARGET_ALREADY_SUPERSEDED"
    ) as raised:
        _edit_note(
            tmp_path, action="supersede_observation",
            unit=target["id"], text="Opens at eleven.",
        )

    successor = next(unit for unit in units if unit["id"] != target["id"])
    assert successor["id"] in str(raised.value)
    assert page.read_bytes() == before


# --------------------------------------------------------------------------- #
# 1.5a  assess_observation / link_observation
# --------------------------------------------------------------------------- #


def _rich_claim_page(root: Path) -> Path:
    return _write_page(
        root,
        source=_page_source(
            "# Observe\n\n"
            "## Claim\n- category: rule\n- id: claim-1\n\nThe wall is load-bearing.\n"
        ),
    )


def test_assess_observation_refutes_a_claim_with_evidence_keeping_its_text(
    tmp_path: Path,
) -> None:
    _rich_claim_page(tmp_path)
    (target,) = _units_of(tmp_path, PAGE)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            action="assess_observation",
            unit=target["id"],
            verdict="refuted",
            links=[{"relation": "evidenced_by", "page": "[[Surveyor report]]"}],
            why="the surveyor says otherwise",
        )

    unit = result["unit"]
    assert unit["verdict"] == "refuted"
    assert unit["content"] == "The wall is load-bearing."
    assert {r["kind"] for r in unit["relations"]} == {"evidenced_by"}
    with request_scope(owner_principal(surface="cli")):
        history = commands.op_read_memory(
            tmp_path, path=PAGE, include_history=True
        )["revision_history"]["revisions"]
    assert history[0]["reason"] == "the surveyor says otherwise"


def test_link_observation_adds_a_link_keeping_existing_relations(tmp_path: Path) -> None:
    _write_page(
        tmp_path,
        source=_page_source(
            "# Observe\n\n"
            "## Claim\n- category: rule\n- id: claim-1\n"
            "- relations: supports: [[Design]]\n\nThe wall is load-bearing.\n"
        ),
    )
    (target,) = _units_of(tmp_path, PAGE)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            action="link_observation",
            unit=target["id"],
            links=[{"relation": "evidenced_by", "page": "[[Surveyor report]]"}],
        )

    relations = {r["kind"] for r in result["unit"]["relations"]}
    assert relations == {"supports", "evidenced_by"}
    assert result["unit"]["content"] == "The wall is load-bearing."


def test_assess_on_a_compact_target_promotes_only_with_a_kind(tmp_path: Path) -> None:
    page = _write_page(
        tmp_path,
        source=_page_source(
            "# Observe\n\n"
            "## Observations\n\n- [rule] Opens at nine. ^obs-1\n- [rule] Opens Saturdays. ^obs-2\n"
        ),
    )
    units = _units_of(tmp_path, PAGE)
    target = next(unit for unit in units if "nine" in unit["text"])
    sibling = next(unit for unit in units if "Saturdays" in unit["text"])

    with request_scope(owner_principal(surface="cli")), pytest.raises(
        ValueError, match="COMPACT_METADATA_REQUIRES_RICH_KIND"
    ) as raised:
        _edit_note(
            tmp_path, action="assess_observation", unit=target["id"], verdict="confirmed",
        )
    assert "correction" in str(raised.value)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            action="assess_observation",
            unit=target["id"],
            verdict="confirmed",
            kind="claim",
        )

    unit = result["unit"]
    assert unit["kind"] == "claim"
    assert unit["verdict"] == "confirmed"
    assert unit["anchor"] == "obs-1"
    assert unit["content"] == "Opens at nine."
    text = page.read_bytes().decode("utf-8")
    # Promotion removes the compact line and appends the rich block at the end of the body.
    assert "- [rule] Opens at nine. ^obs-1" not in text
    assert text.rindex("## Claim") > text.rindex("## Observations")
    # Every other unit parses exactly as before.
    remaining = {unit["id"]: unit for unit in _units_of(tmp_path, PAGE)}
    assert any(
        other["text"] == "Opens Saturdays." and other["id"] == sibling["id"]
        for other in remaining.values()
    )


def test_an_unknown_verdict_refuses_listing_the_admitted_verdicts(tmp_path: Path) -> None:
    _rich_claim_page(tmp_path)
    (target,) = _units_of(tmp_path, PAGE)

    with request_scope(owner_principal(surface="cli")), pytest.raises(
        ValueError, match="INVALID_SEMANTIC_VERDICT"
    ) as raised:
        _edit_note(
            tmp_path, action="assess_observation", unit=target["id"], verdict="bogus",
        )

    message = str(raised.value)
    for admitted in ("refuted", "confirmed"):
        assert admitted in message


def test_edit_observation_forwards_kind_as_of_and_verdict(tmp_path: Path) -> None:
    _rich_claim_page(tmp_path)
    (target,) = _units_of(tmp_path, PAGE)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            action="edit_observation",
            observation=target["id"],
            category="rule",
            text="The wall is load-bearing.",
            verdict="qualified",
            as_of="2026-07-01",
        )

    assert result["unit"]["verdict"] == "qualified"
    assert result["unit"]["as_of"] == "2026-07-01"


# --------------------------------------------------------------------------- #
# 1.6  Units show their supersession
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("called", "action"),
    [
        ({"operation": "supersede", "path": PAGE, "unit": "claim-1", "content": "Opens at ten.",
          "reason": "hours changed"}, "supersede_observation"),
        ({"operation": "assess", "path": PAGE, "unit": "claim-1", "verdict": "confirmed",
          "reason": "checked the sign"}, "assess_observation"),
        ({"operation": "assess", "path": PAGE, "unit": "claim-1",
          "relations": [{"kind": "supports", "target": "[[Shop sign]]"}],
          "reason": "found the source"}, "link_observation"),
    ],
)
def test_a_claim_write_refused_busy_is_retried_through_edit_note(called: dict, action: str) -> None:
    """The public surface lists no observe_memory, so its retry names the edit_note action that sends the call."""
    public = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public"
    )
    busy = {"code": "MUTATION_BUSY", "status": "retryable", "wait_ms": 0}
    with capabilities.active_surface(public):
        reply = agent_refusal.reply(
            busy, None, command="observe_memory", called=called, parameters=(),
            write=True, full=False, envelope=busy,
        )
        tool, spelled = capabilities.active_spell_call("observe_memory", called)

    assert reply["error"]["retry"] == {"tool": "edit_note", "after_s": 5}
    assert spelled["action"] == action
    assert operation_entries.unspell_call(tool, spelled, "public") == ("observe_memory", called)


def test_a_replacement_with_a_category_is_retried_through_the_tool_that_only_adds() -> None:
    called = {"operation": "supersede", "path": PAGE, "unit": "claim-1", "content": "Opens at ten.",
              "category": "fact", "reason": "hours changed"}
    public = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public"
    )
    with capabilities.active_surface(public):
        tool, spelled = capabilities.active_spell_call("observe_memory", called)

    assert (tool, spelled["replaces"]) == ("add_observation", "claim-1")
    assert operation_entries.unspell_call(tool, spelled, "public") == ("observe_memory", called)


def test_page_units_show_both_ends_of_a_supersession(tmp_path: Path) -> None:
    _compact_entity_page(tmp_path)

    with request_scope(owner_principal(surface="cli")):
        result = _edit_note(
            tmp_path,
            note=ENTITY_PAGE,
            action="supersede_observation",
            unit="claim-1",
            text="Cedar Two replaces the Juniper preorder.",
            category="vendors",
            as_of="2026-11-10",
        )

    units = _units_of(tmp_path, ENTITY_PAGE)
    target = next(unit for unit in units if "preorders" in unit["text"])
    successor = next(unit for unit in units if "Cedar" in unit["text"])
    assert target["superseded_by"] == [result["unit_id"]]
    assert successor["supersedes"] == [target["id"]]
    assert successor["as_of"] == "2026-11-10"
    assert successor["superseded_by"] == []


def test_a_block_reference_supersession_is_read_like_an_anchor_one(tmp_path: Path) -> None:
    """Recall resolves `#^anchor` as `#anchor`; the unit list and the supersede guard agree."""
    page = _write_page(
        tmp_path,
        source=_page_source(
            "# Observe\n\n## Observations\n\n- [vendors] Juniper takes preorders. ^claim-1\n\n"
            "## Correction\n- category: vendors\n- id: newer\n"
            "- relations: supersedes: [[#^claim-1]]\n\nCedar Two takes preorders.\n"
        ),
    )
    before = page.read_bytes()

    units = _units_of(tmp_path, PAGE)
    target = next(unit for unit in units if "Juniper" in unit["text"])
    successor = next(unit for unit in units if "Cedar" in unit["text"])
    assert target["superseded_by"] == [successor["id"]]
    with request_scope(owner_principal(surface="cli")), pytest.raises(
        ValueError, match="SUPERSEDE_TARGET_ALREADY_SUPERSEDED"
    ):
        _edit_note(tmp_path, action="supersede_observation", unit="claim-1", text="Opens at eleven.")
    assert page.read_bytes() == before


def test_history_counts_a_supersession_through_a_vault_extension(tmp_path: Path) -> None:
    """The history entry reads the page's own relation registry, not the core one."""
    _write_page(
        tmp_path,
        rel="Knowledge Base/_Schema/relation-registry.yaml",
        source=(
            "schema_version: 1\nextensions:\n"
            "  x.retires: {parent: supersedes, description: Retires an earlier view}\n"
        ),
    )
    _write_page(
        tmp_path,
        source=_page_source("# Observe\n\n## Observations\n\n- [vendors] Juniper takes preorders. ^claim-1\n"),
    )

    with request_scope(owner_principal(surface="cli")):
        commands.op_observe_memory(
            tmp_path, path=PAGE, operation="add", kind="correction", category="vendors",
            content="Cedar Two takes preorders.",
            relations=[{"kind": "x.retires", "target": "[[#claim-1]]"}],
            reason="the preorder moved",
        )
        history = commands.op_read_memory(tmp_path, path=PAGE, include_history=True)[
            "revision_history"
        ]["revisions"]

    affected = {unit["unit_ref"].rsplit("#", 1)[-1] for unit in history[0]["affected_units"]}
    assert "claim-1" in affected


def test_the_currency_dimension_groups_the_same_page_pair(tmp_path: Path) -> None:
    from evermatter import epistemic_graph, graph_sync
    from evermatter import find as find_module

    _compact_entity_page(tmp_path)
    with request_scope(owner_principal(surface="cli")):
        _edit_note(
            tmp_path,
            note=ENTITY_PAGE,
            action="supersede_observation",
            unit="claim-1",
            text="Cedar Two replaces the Juniper preorder.",
            category="vendors",
        )
    assert graph_sync.drain_active_rebuilds()
    epistemic_graph.EpistemicGraphIndex(tmp_path).rebuild_all()
    find_module.clear_cache()

    reply = commands.op_ask_memory(
        tmp_path,
        query="",
        mode="keyword",
        scope="kb-only",
        result_level="unit",
        filters={"unit.dimension": {"$eq": "currency"}},
        limit=20,
    )

    replaced = [
        hit for hit in reply["hits"]
        if (hit.get("display") or {}).get("replaced")
    ]
    assert replaced, reply["hits"]
    assert any("preorders" in hit["excerpt"] for hit in replaced)


# --------------------------------------------------------------------------- #
# 1.7  The audit finds and fixes entity facet claims
# --------------------------------------------------------------------------- #


def _facet_audit_vault(root: Path) -> Path:
    return _write_page(
        root,
        rel=ENTITY_PAGE,
        source=_entity_source(
            "# Harbour Co-op\n\n"
            "## Suppliers\n"
            "- Juniper One takes preorders in November.\n"
            "  - Cedar Two ships on Mondays.\n"
            "- [[Cedar Two]], [[Winter catalog]]\n"
            "- supplies [[Cedar Two]]\n"
            "- rating:: high\n"
            "- [x] Call them back\n\n"
            "## Observations\n\n- [vendors] Opens at nine. ^claim-2\n"
        ),
    )


def _facet_findings(root: Path) -> list:
    report = audit_module.audit(root, categories=["entity_facet_unaddressed"])
    return [f for f in report.findings if f.category == "entity_facet_unaddressed"]


def test_the_audit_reports_facet_prose_items_but_not_links_units_or_relations(
    tmp_path: Path,
) -> None:
    _facet_audit_vault(tmp_path)

    findings = _facet_findings(tmp_path)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.path == ENTITY_PAGE
    assert "Suppliers" in finding.detail
    assert "preorders" in finding.detail


def test_a_line_separator_inside_an_item_does_not_shift_the_relation_lines(
    tmp_path: Path,
) -> None:
    """The relation scanner splits U+2028 as a line, markdown does not; offsets keep them aligned."""
    _write_page(
        tmp_path,
        rel=ENTITY_PAGE,
        source=_entity_source(
            "# Harbour Co-op\n\n"
            "## Suppliers\n"
            "- Juniper One takes\u2028preorders in November.\n"
            "- supplies [[Cedar Two]]\n"
            "- Sells seeds.\n"
        ),
    )

    findings = _facet_findings(tmp_path)

    assert [finding.detail.rsplit(": ", 1)[-1] for finding in findings] == ["'Sells seeds.'"]


def _facet_and_link_vault(root: Path) -> Path:
    """An entity page with one facet claim and one link that the fix canonicalises."""
    _write_page(
        root,
        rel="Knowledge Base/Entities/Cedar Two.md",
        source=(
            "---\ntitle: Cedar Two\ntype: entity\nentity_type: organisation\nstatus: active\n"
            "exomem_id: 00000000-0000-4000-8000-000000000093\nupdated: 2026-07-15\n---\n\n"
            "# Cedar Two\n"
        ),
    )
    return _write_page(
        root,
        rel=ENTITY_PAGE,
        source=_entity_source(
            "# Harbour Co-op\n\n"
            "## Suppliers\n- Juniper One takes preorders.\n\n"
            "## Related\n- [[cedar two]]\n"
        ),
    )


def test_a_dry_run_fix_lists_every_item_its_plan_covers_and_writes_nothing(tmp_path: Path) -> None:
    page = _facet_and_link_vault(tmp_path)
    before = page.read_bytes()

    report = audit_fix.audit_fix(tmp_path, dry_run=True)

    assert report.plan_id
    assert page.read_bytes() == before
    listed = [fixed for fixed in report.fixed if fixed.path == ENTITY_PAGE]
    assert [fixed.category for fixed in listed] == ["broken_wikilink", "entity_facet_unaddressed"]
    assert "'Juniper One takes preorders.'" in listed[1].detail
    assert "- [suppliers] Juniper One takes preorders. ^" in listed[1].action


def test_the_local_apply_lands_the_link_fix_and_leaves_the_facet_item(tmp_path: Path) -> None:
    """Facet conversion waits for a reviewed plan; the page's other fixes do not wait with it."""
    page = _facet_and_link_vault(tmp_path)

    report = audit_fix.audit_fix(tmp_path)

    text = page.read_bytes().decode("utf-8")
    assert "\n- Juniper One takes preorders.\n" in text
    assert "[[cedar two]]" not in text
    assert [fixed.category for fixed in report.fixed if fixed.path == ENTITY_PAGE] == ["broken_wikilink"]


def test_the_reviewed_plan_converts_items_in_place(tmp_path: Path) -> None:
    page = _facet_audit_vault(tmp_path)

    preview = audit_fix.audit_fix(tmp_path, dry_run=True)
    assert preview.plan_id

    command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "maintain_memory")
    with request_scope(owner_principal(surface="cli")):
        start = maintenance_jobs.start_leaf(
            command,
            (tmp_path,),
            {
                "mode": "fix",
                "dry_run": False,
                "plan_id": preview.plan_id,
                "why": "convert facet claims to units",
            },
        )
        handle = start()
        deadline = time.monotonic() + 60
        while True:
            status = maintenance_jobs.job_status(tmp_path, handle["run_id"])
            if status["state"] != "running":
                break
            assert time.monotonic() < deadline, f"job still {status}"
            time.sleep(0.05)

    assert status["state"] == "completed", status
    text = page.read_bytes().decode("utf-8")
    # The prose item is now a compact unit under its heading's category, same text, new anchor.
    assert "- [suppliers] Juniper One takes preorders in November. ^" in text
    # Nested, link-only, relation and inline-field items are untouched.
    assert "\n  - Cedar Two ships on Mondays.\n" in text
    assert "\n- [[Cedar Two]], [[Winter catalog]]\n" in text
    assert "\n- supplies [[Cedar Two]]\n" in text
    assert "\n- rating:: high\n" in text
    assert "\n- [x] Call them back\n" in text
    # A later supersede can name the converted unit's anchor.
    assert _facet_findings(tmp_path) == []
