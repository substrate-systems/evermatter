"""The id of a page that was merged opens the page it was merged into, and no write follows it.

OpenSpec merge-two-pages-in-one-call, task A.3, with page files and with the vault store. The merge itself has its
own module; here the `merged_from` entry stands on the kept page as the merge writes it.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from _vault_backend import backend_writer, page_bytes, write_page
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_derived_identifier_egress import (
    KB,
    NOTES,
    PRINCIPAL_AUDIENCE,
    _call,
    _filler,
    _materialize,
    _page,
    _principal,
)

from evermatter import audit, memory_refs, page_ids, page_lineage, reconcile, writer_lease
from evermatter.collection_store import connection
from evermatter.governance import egress
from evermatter.governance.principal import library_scope, request_scope
from evermatter.vault_store import mode

PEOPLE = f"{KB}/Entities/People"
KEPT = f"{PEOPLE}/Bryony Vale.md"
MERGED = f"{PEOPLE}/Bryony.md"
KEPT_ID = "7d8f1c52-0e63-4a1e-9b57-2f6f3f4f8a01"
MERGED_ID = "11111111-2222-4333-8444-555555555555"
UNKNOWN_ID = "99999999-2222-4333-8444-555555555555"
FORMS = {
    "reference": memory_refs.memory_ref,
    "bare id": str,
    "short id": lambda identity: page_ids.page_id(identity, "", "a" * 64),
}
SAID = "\u201cBryony\u201d is now part of \u201cBryony Vale\u201d."


def _kept(*, merged: bool = True) -> str:
    entry = page_lineage.MergedPage(MERGED_ID, "Bryony", MERGED, (), archived=f"{PEOPLE}/_archive/Bryony.md").as_entry()
    fields: dict[str, Any] = {"merged_from": [entry]} if merged else {}
    return _page("Bryony Vale", "She repairs clocks.", type="person", title="Bryony Vale", exomem_id=KEPT_ID, **fields)


def _vault(tmp_path: Path, files: dict[str, str] | None = None, *, scope: str = "Notes/Withheld/**") -> Path:
    vault = _materialize(tmp_path / "vault", {**_filler(), KEPT: _kept(), **(files or {})}, PRINCIPAL_AUDIENCE, scope)
    if not mode.store_mode_for_reads(vault):
        memory_refs.ReferenceIndex(vault).rebuild_all()
    return vault


def _named(answer: dict[str, Any]) -> tuple[Any, Any]:
    assert "__error__" not in answer, answer
    return answer.get("path"), answer.get("merged_page")


@pytest.mark.parametrize("form", FORMS)
def test_a_read_by_the_merged_id_opens_the_kept_page_and_says_so(tmp_path: Path, form: str) -> None:
    """An old reference that ends in "not found", or that shows another page without a word about it."""
    vault = _vault(tmp_path)

    assert _named(_call(vault, None, "read_memory", path=FORMS[form](MERGED_ID))) == (KEPT, SAID)
    assert _named(_call(vault, None, "read_memory", path=FORMS[form](KEPT_ID))) == (KEPT, None)


def test_a_read_by_the_merged_name_or_path_says_so_too(tmp_path: Path) -> None:
    """A page that answers for another name while the reader takes the two for different people."""
    vault = _vault(tmp_path)

    for name in ("Bryony", "bryony", MERGED, MERGED.removesuffix(".md")):
        assert _named(_call(vault, None, "read_memory", path=name)) == (KEPT, SAID), name
    assert _named(_call(vault, None, "read_memory", path="Bryony Vale")) == (KEPT, None)


@pytest.mark.parametrize("form", FORMS)
def test_a_write_by_the_merged_id_names_the_kept_page_and_changes_nothing(tmp_path: Path, form: str) -> None:
    """An edit that somebody meant for Bryony and that an undo then finds on the other page."""
    vault = _vault(tmp_path)
    before = page_bytes(vault, KEPT)

    answer = _call(
        vault, None, "edit_memory", path=FORMS[form](MERGED_ID), why="note the trade",
        operation={"kind": "patch_frontmatter", "field": "city", "value": "Hull"},
    )

    assert SAID in answer["message"] and memory_refs.memory_ref(KEPT_ID) in answer["message"], answer
    assert page_bytes(vault, KEPT) == before


@pytest.mark.parametrize("command", ["read_memory", "edit_memory"])
@pytest.mark.parametrize("form", FORMS)
def test_the_id_of_a_page_merged_into_a_hidden_page_answers_as_an_unknown_id(
    tmp_path: Path, form: str, command: str
) -> None:
    """A refusal that tells a caller that a page exists which it may not see, or how it is called."""
    vault = _vault(tmp_path, scope="Entities/**")
    options = {} if command == "read_memory" else {
        "why": "note the trade", "operation": {"kind": "patch_frontmatter", "field": "city", "value": "Hull"},
    }

    answers = [
        json.dumps(_call(vault, _principal(PRINCIPAL_AUDIENCE), command, path=FORMS[form](identity), **options))
        .replace(FORMS[form](identity), "<id>").replace(identity, "<id>")
        for identity in (MERGED_ID, UNKNOWN_ID)
    ]

    assert "__error__" in answers[0] and "Vale" not in answers[0]
    assert answers[0] == answers[1]


@pytest.mark.parametrize("form", FORMS)
def test_a_live_page_that_holds_the_id_wins(tmp_path: Path, form: str) -> None:
    """A copy of the merged page that somebody put back, whose own id opens the kept page instead."""
    back = f"{NOTES}/Bryony again.md"
    vault = _vault(tmp_path, {back: _page("Bryony again", "She is back.", type="insight", exomem_id=MERGED_ID)})

    assert _named(_call(vault, None, "read_memory", path=FORMS[form](MERGED_ID))) == (back, None)


def test_the_audit_names_a_page_that_lost_its_claims_and_reconcile_derives_it_again(
    tmp_path: Path, vault_backend: str,
) -> None:
    """An id that stays unknown for good because an older build derived the kept page, and no check that sees it."""
    vault = _vault(tmp_path)

    def found() -> list[str]:
        return [item.path for item in audit._check_reference_identity(vault) if item.detail == memory_refs.UNCLAIMED]

    with library_scope():
        assert found() == []
        if vault_backend == "store":
            with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle, handle.transaction() as tx:
                tx.execute("DELETE FROM prior_paths")
                tx.execute("UPDATE store_mode SET revision = revision + 1")
        else:
            with closing(sqlite3.connect(memory_refs.ReferenceIndex(vault).path)) as index, index:
                index.execute("DELETE FROM prior_paths")
        assert found() == [KEPT]
    assert "__error__" in _call(vault, None, "read_memory", path=memory_refs.memory_ref(MERGED_ID))

    with library_scope(), backend_writer(vault):
        assert reconcile.reconcile(vault).references_status == "refreshed"

    assert _named(_call(vault, None, "read_memory", path=memory_refs.memory_ref(MERGED_ID))) == (KEPT, SAID)
    with library_scope():
        assert found() == []


def test_a_claim_answers_before_its_page_is_derived(tmp_path: Path, vault_backend: str) -> None:
    """An id that reads as unknown between the commit of a merge and the next refresh of the index."""
    vault = _vault(tmp_path, {KEPT: _kept(merged=False)})
    assert "__error__" in _call(vault, None, "read_memory", path=memory_refs.memory_ref(MERGED_ID))

    write_page(vault, KEPT, _kept().encode())
    if vault_backend == "file":
        (vault / KEPT).write_text(_kept(), encoding="utf-8")
        memory_refs.ReferenceIndex(vault).refresh_paths([vault / KEPT])

    assert _named(_call(vault, None, "read_memory", path=memory_refs.memory_ref(MERGED_ID))) == (KEPT, SAID)


def test_a_batch_of_references_answers_as_each_reference_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A list that drops the merged page in silence, or a write that takes the kept page for the one it was given."""
    vault = _vault(tmp_path)
    merged, kept, unknown = map(memory_refs.memory_ref, (MERGED_ID, KEPT_ID, UNKNOWN_ID))

    def found(**options: Any) -> dict[str, str]:
        with library_scope():
            return egress.visible_memory_ref_paths(vault, [merged, kept, unknown], **options)

    assert found() == {kept: KEPT}
    assert found(stored=True) == {merged: KEPT, kept: KEPT}
    with library_scope():
        assert memory_refs.current_pages_read_only(vault, [merged, unknown]) == {
            merged: ("resolved", KEPT), unknown: ("absent", None),
        }
    monkeypatch.setattr(writer_lease, "invocation_reads", lambda: True)
    assert found() == {merged: KEPT, kept: KEPT}


def test_a_batch_leaves_out_a_page_merged_into_a_hidden_page(tmp_path: Path) -> None:
    """A list that opens for a restricted caller what a single read keeps closed."""
    vault = _vault(tmp_path, scope="Entities/**")

    with request_scope(_principal(PRINCIPAL_AUDIENCE)):
        assert egress.visible_memory_ref_paths(vault, [memory_refs.memory_ref(MERGED_ID)], stored=True) == {}


def test_a_short_id_of_a_page_that_had_no_id_opens_the_kept_page(tmp_path: Path) -> None:
    """The short id that a reply gave for a page without an id: it came from the path, not from the id."""
    vault = _vault(tmp_path)
    given = page_ids.page_id(None, MERGED, "a" * 64)

    assert _named(_call(vault, None, "read_memory", path=given)) == (KEPT, SAID)
