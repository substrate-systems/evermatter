"""The store can accept an ordinary save while it prepares a new heading interpretation."""

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest
from test_managed_collections_migration import coordinator_url as coordinator_url
from test_vault_store_migration import vault as vault
from test_vault_store_read_write import stored as stored
from test_vault_store_served import call, commit, store_thread

from evermatter import semantic_contract, semantic_units
from evermatter.cli_ops import OpError
from evermatter.vault_store import write


def test_a_store_save_can_finish_while_a_reviewed_kind_is_prepared(
    stored: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The next registry must neither occupy the mutation queue nor reach readers before it commits."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    semantic_contract.reset_corpus_context_cache()
    subject = "Knowledge Base/Notes/Launch journal.md"
    body = (
        b"---\ntitle: Launch journal\ntype: note\nstatus: draft\n---\n# Launch journal\n\n"
        b"## Background\n- id: purpose\n- category: finding\n\nThe boat needed a rope.\n"
    )
    entered, finish = Event(), Event()
    parse = semantic_units.parse_semantic_units

    def pause_prospective_page(*args, **kwargs):
        language = kwargs.get("language_registry")
        language = getattr(language, "registry", language)
        if kwargs.get("path") == subject and language is not None and language.resolve_heading("Background").resolved:
            entered.set()
            assert finish.wait(20), "the ordinary save did not finish during heading preparation"
        return parse(*args, **kwargs)

    def details(result: dict) -> dict:
        diagnostics = result.get("diagnostics", {})
        return {**result, **diagnostics, **diagnostics.get("leaf_result", {})}

    with store_thread(stored), ThreadPoolExecutor(max_workers=2) as requests:
        commit(stored, puts=(write.PagePut(subject, body),))
        # A store-write worker refuses saves while the corpus is cold, so warm it before the first save.
        # The warm itself can lose a race with a background build and refuse retryably, as a save would.
        for attempt in range(20):
            try:
                semantic_contract.warm_corpus_context(stored)
                break
            except OpError as warming:
                if warming.code != "MUTATION_WARMING" or attempt == 19:
                    raise
                time.sleep(warming.details["retry_after_ms"] / 1000)
        call(
            stored, "remember", title="A warm write", summary="The harbour log is present.",
            content="## Observations\n\n- [finding] The harbour log is present.", status="draft",
        )
        initial = call(stored, "schema_memory", operation="inspect", subject="kinds")["content_hash"]
        arguments = {
            "operation": "save", "subject": "kinds", "expected_hash": initial,
            "why": "Classify launch backgrounds", "response_detail": "full",
            "proposal": {"upsert": {"background": {"description": "The reason for a launch"}}},
        }
        preview = details(call(stored, "schema_memory", **arguments))
        monkeypatch.setattr(semantic_units, "parse_semantic_units", pause_prospective_page)
        changing_schema = requests.submit(call, stored, "schema_memory", **arguments, review=preview["review_token"])
        try:
            assert entered.wait(10), "the reviewed save did not prepare a new heading interpretation"
            overlapping = requests.submit(
                call, stored, "schema_memory", **arguments, review=preview["review_token"],
            )
            with pytest.raises(OpError) as busy:
                overlapping.result(timeout=5)
            assert busy.value.code == "MUTATION_BUSY"
            ordinary = requests.submit(
                call, stored, "remember", title="An independent write", summary="The tide came in.",
                content="## Observations\n\n- [finding] The tide came in.", status="draft",
            ).result(timeout=10)
            assert "notice" not in ordinary
            still_current = call(stored, "schema_memory", operation="inspect", subject="kinds")
            assert still_current["content_hash"] == initial
        finally:
            finish.set()
        published = details(changing_schema.result(timeout=20))
        assert published["saved"]["content_hash"] != initial
