"""A service captures, lists and erases Sources in a vault in store mode, through the same calls as in file mode."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import json
import time

import pytest
from test_capture_attempts import authored, reserve
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_source_removal_stays import close
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_served import call as served_call
from test_vault_store_served import commit, store_thread
from test_vault_store_write_path import store_rows

from evermatter import memory_refs, privacy_log, source_custody, writer_lease
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.vault_store import projector, removal_work, service_erasure, write


def enable_erasure(monkeypatch):
    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", '{"enabled_systems":["archive"]}')


@pytest.fixture
def erasable(monkeypatch):
    enable_erasure(monkeypatch)
    monkeypatch.setattr(privacy_log, "content_private_logging_enabled", lambda env=None: True)


@pytest.fixture
def service(vault, monkeypatch):
    build_indexes(vault)
    # A vault does not move to the store while its host enables erasure, so the host enables it after the move.
    assert migrate_apply(vault) == 0
    enable_erasure(monkeypatch)
    monkeypatch.setattr(privacy_log, "content_private_logging_enabled", lambda env=None: True)
    with store_thread(vault):
        yield vault


def body_of(root, path):
    ((body,),) = store_rows(root, f"SELECT body FROM store_pages WHERE path = '{path}'")
    return bytes(body).decode("utf-8")


def capture(root, **changes):
    def call(name, **arguments):
        return served_call(root, name, **arguments)

    args = {**authored(), **changes}
    ticket = reserve(call, args)
    result = call("capture_source", **args, capture_reservation=ticket)
    text = body_of(root, result["source"]["path"])
    return ticket, result, memory_refs.ref_from_markdown(text), vault_module.content_hash(text)


def test_a_capture_settles_with_its_reference_and_hash(service):
    ticket, result, reference, source_hash = capture(service)
    settled = served_call(service, "settle_source_capture", reservation=ticket)
    assert settled["past_outcome"] == "created" and settled["custody_state"] == "complete"
    assert reference in json.dumps(settled) and source_hash in json.dumps(settled)


def test_a_capture_enrols_in_erasure_custody(service):
    _, result, reference, source_hash = capture(service)
    manifest, _ = source_custody.read_manifest(service, reference)
    assert manifest is not None and manifest.allocated_hash == source_hash
    assert manifest.publication == "published"


def erase(root, reference, source_hash, *, operation="erase-one", **identity):
    return served_call(root, "erase_captured_source", operation_id=operation,
                       source_identity={**authored()["source_identity"], **identity},
                       expected_source_ref=reference, expected_source_hash=source_hash)


def clean(root):
    """The passes of the service's own worker, with the projector in between."""
    worker = removal_work.Worker(root)
    for _ in range(6):
        left = worker.run_pass(retry_now=True)
        projector.Projector(root).run_pass()
        if not left:
            return
        time.sleep(0.2)


def refused(root, *args, **kwargs):
    with pytest.raises(OpError) as error:
        erase(root, *args, **kwargs)
    return error.value.code


def held(root, path):
    return bool(store_rows(root, f"SELECT 1 FROM store_pages WHERE path = '{path}'"))


def test_erase_reports_progress_until_the_worker_has_cleared_every_place(service):
    _, result, reference, source_hash = capture(service)
    path = result["source"]["path"]
    first = erase(service, reference, source_hash)
    assert first["status"] == "pending" and first["settled"] is False and first["retry_after_ms"] > 0, first
    assert not held(service, path)
    clean(service)
    done = erase(service, reference, source_hash)
    assert done["status"] == "complete" and done["target_retired"] is True and done["settled"] is True, done
    assert {item["state"] for item in done["components"].values()} == {"acknowledged"}
    again = erase(service, reference, source_hash, operation="erase-two")
    assert again == done
    _, _, fresh, fresh_hash = capture(service)
    assert fresh != reference
    assert erase(service, reference, source_hash)["status"] == "complete"
    assert store_rows(service, "SELECT COUNT(*) FROM store_pages WHERE path LIKE '%original-survey%'") == [(1,)]


def test_the_answer_names_no_title_path_or_text(service):
    _, result, reference, source_hash = capture(service)
    answers = [erase(service, reference, source_hash)]
    clean(service)
    answers.append(erase(service, reference, source_hash))
    said = json.dumps(answers).casefold()
    assert "survey" not in said and "dawn" not in said


def test_complete_erasure_counts_kept_copies_without_naming_them(service):
    """Defect: erasure reported complete with a staged copy and supplied no evidence that one stayed."""
    _, result, reference, source_hash = capture(service)
    staged = service / "_Imports" / "Check later" / "staged.md"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(body_of(service, result["source"]["path"]).encode())

    early = erase(service, reference, source_hash)
    assert early["status"] == "pending" and early["copies_stay"] == {"staged": 1}
    clean(service)
    done = erase(service, reference, source_hash)
    assert done["status"] == "complete" and done["copies_stay"] == {"staged": 1}
    assert erase(service, reference, source_hash, operation="erase-two") == done
    assert "_Imports" not in json.dumps(done) and staged.exists()

    # Defect: with the Source's folder closed, the call answered complete and left out a copy that it knows about.
    close(service, "Sources")
    assert erase(service, reference, source_hash) == done
    close(service)

    staged.unlink()
    again = erase(service, reference, source_hash)
    assert again["status"] == "complete" and "copies_stay" not in again


def test_another_hash_or_identity_removes_nothing(service):
    _, result, reference, source_hash = capture(service)
    assert refused(service, reference, "0" * 64) == "SOURCE_ERASURE_STALE"
    assert refused(service, reference, source_hash, operation="two", record_id="other") == "SOURCE_ERASURE_TARGET_MISMATCH"
    assert held(service, result["source"]["path"])


REVIEW = "Knowledge Base/Notes/Tide review.md"


def note(text):
    return f"---\ntitle: Tide review\ntype: note\n---\n# Tide review\n\n{text}\n".encode()


def put(root, path, body):
    """A governed save of one page, as another writer sends it."""
    commit(root, puts=(write.PagePut(path, body),))


def test_a_page_that_links_to_the_capture_keeps_it(service):
    _, result, reference, source_hash = capture(service)
    path = result["source"]["path"]
    put(service, REVIEW, note(f"It quotes [[{path[:-3]}]]."))
    assert refused(service, reference, source_hash) == "SOURCE_ERASURE_DEPENDENT"
    assert held(service, path)
    put(service, REVIEW, note("It quotes nothing."))
    assert erase(service, reference, source_hash)["status"] == "pending"


def test_a_link_that_is_saved_between_the_check_and_the_commit_keeps_it(service, monkeypatch):
    _, result, reference, source_hash = capture(service)
    path = result["source"]["path"]
    put(service, REVIEW, note(f"It quotes [[{path[:-3]}]]."))
    # The call holds the boundary, so the first look misses the page here instead of a save arriving after it.
    looks, real = [], service_erasure._linking

    def late(conn, pages):
        looks.append(conn)
        return set() if len(looks) == 1 else real(conn, pages)

    monkeypatch.setattr(service_erasure, "_linking", late)
    assert refused(service, reference, source_hash) == "SOURCE_ERASURE_DEPENDENT"
    assert len(looks) == 2 and looks[0] is not looks[1]
    assert held(service, path) and not service_erasure.removed(service, reference)


def test_a_capture_that_links_to_another_page_can_go(service):
    put(service, REVIEW, note("A review."))
    _, _, reference, source_hash = capture(service, content=f"The survey answers [[{REVIEW[:-3]}]].")
    projector.Projector(service).run_pass()
    assert erase(service, reference, source_hash)["status"] == "pending"
    assert held(service, REVIEW)


def test_a_stop_after_the_commit_is_picked_up_by_the_next_call(service, monkeypatch):
    _, result, reference, source_hash = capture(service)
    with monkeypatch.context() as stopping:
        stopping.setattr(source_custody, "retire", lambda *_args: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            erase(service, reference, source_hash)
    assert not held(service, result["source"]["path"])
    # The cutoff is the marker, so the cleanup goes on also after the host stopped admitting new erasures.
    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", '{"enabled_systems":[]}')
    assert erase(service, reference, source_hash)["status"] == "pending"
    clean(service)
    assert erase(service, reference, source_hash)["status"] == "complete"


def test_a_cutoff_from_file_mode_without_its_page_is_never_complete(service):
    """An erasure that began on files, with its page gone before the vault moved, proves nothing about the rest."""
    _, result, reference, source_hash = capture(service)
    commit(service, deletes=(write.PageDelete(result["source"]["path"]),))
    answer = erase(service, reference, source_hash)
    assert answer["status"] == "unknown" and answer["failure"] == {"code": "custody_missing"}


def test_the_policy_read_and_the_operation_agree(service, monkeypatch):
    def enabled():
        return served_call(service, "inspect_capture_erasure_policy", system="archive")["enabled"]

    _, result, reference, source_hash = capture(service)
    assert enabled() is True
    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", '{"enabled_systems":[]}')
    assert enabled() is False
    assert refused(service, reference, source_hash) == "SOURCE_ERASURE_DISABLED"
    assert held(service, result["source"]["path"])


def test_an_earlier_copy_in_the_trash_goes_with_the_capture(service):
    _, result, reference, source_hash = capture(service)
    path = result["source"]["path"]
    copy = "Knowledge Base/_trash/2026-01-03/survey.md"
    put(service, copy, body_of(service, path).encode())
    assert erase(service, reference, source_hash)["status"] == "pending"
    assert not held(service, path) and not held(service, copy)


def test_a_correction_of_the_capture_keeps_it(service):
    _, result, reference, source_hash = capture(service)
    corrected = "Knowledge Base/Sources/Sessions/survey-corrected.md"
    put(service, corrected, (f"---\ntitle: Survey corrected\ntype: source\nexomem_id: {memory_refs.new_id()}\n"
                             f"supersedes: {reference}\n---\n# Survey corrected\n").encode())
    assert refused(service, reference, source_hash) == "SOURCE_ERASURE_DEPENDENT"
    assert held(service, result["source"]["path"]) and held(service, corrected)


def test_a_capture_from_before_the_move_to_the_store_can_go(vault, erasable, monkeypatch):
    def on_files(name, **arguments):
        return served_call(vault, name, **arguments)

    args = authored()
    result = on_files("capture_source", **args, capture_reservation=reserve(on_files, args))
    text = (vault / result["source"]["path"]).read_text(encoding="utf-8")
    reference, source_hash = memory_refs.ref_from_markdown(text), vault_module.content_hash(text)
    writer_lease.hand_back_after_command()
    build_indexes(vault)
    monkeypatch.delenv("EVERMATTER_SOURCE_ERASURE_POLICY")
    assert migrate_apply(vault) == 0
    enable_erasure(monkeypatch)
    with store_thread(vault):
        assert erase(vault, reference, source_hash)["status"] == "pending"
        clean(vault)
        assert erase(vault, reference, source_hash)["status"] == "complete"
