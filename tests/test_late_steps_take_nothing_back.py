"""Files that a change renamed keep their new names once the change stands, whatever a later step does.

A move and a rename of collection items rename files first and then write one batch: the links, the log and the
receipt. A step that stops after that batch leaves the renames in place, because the batch names the new paths.
"""

from __future__ import annotations

import pytest
from test_structured_file_migration import _seed_audited

from evermatter import context_catalogue, move_file, structured_files

NOTES = "Knowledge Base/Notes"


def stop_after_the_batch(monkeypatch, written):
    """The first step after a batch raises, once ``written`` finds that batch on disk."""
    usual = context_catalogue.fold_written_skills

    def stop_once(root, paths):
        usual(root, paths)
        if written():
            monkeypatch.setattr(context_catalogue, "fold_written_skills", usual)
            raise OSError("catalogue unavailable")

    monkeypatch.setattr(context_catalogue, "fold_written_skills", stop_once)


@pytest.mark.parametrize("name", ["survey.md", "survey.png"], ids=["page", "original"])
def test_a_moved_file_stays_with_the_links_that_were_written_for_it(vault, monkeypatch, name):
    old, new = f"{NOTES}/{name}", f"{NOTES}/harbour-{name}"
    held = b"# Survey\n" if name.endswith(".md") else b"\x89PNG\r\n\x1a\nsurvey"
    (vault / old).write_bytes(held)
    linking = vault / NOTES / "linking.md"
    linking.write_text(f"See [[{old.removesuffix('.md')}]].\n", encoding="utf-8")

    def written():
        return "harbour-survey" in linking.read_text(encoding="utf-8")

    stop_after_the_batch(monkeypatch, written)
    with pytest.raises(OSError, match="catalogue unavailable"):
        move_file.move_file(vault, old_path=old, new_path=new)

    assert written()
    assert (vault / new).is_file() and not (vault / old).exists()


def test_renamed_items_stay_with_their_receipt_and_a_repeat_reads_it(tmp_path, monkeypatch):
    manifest, first, second = _seed_audited(tmp_path)
    plan = structured_files.preview(tmp_path, manifest)
    wanted = {"plan_id": plan["plan_id"], "source_snapshot": plan["source_snapshot"], "why": "readable names"}
    receipts = tmp_path / "Knowledge Base" / "_Governance" / "structured-files"

    stop_after_the_batch(monkeypatch, lambda: receipts.is_dir() and any(receipts.rglob("*.json")))
    with pytest.raises(OSError, match="catalogue unavailable"):
        structured_files.apply(tmp_path, manifest, **wanted)

    renamed = [first.with_name("Improve onboarding.md"), second.with_name("Ship follow-up.md")]
    assert all(path.is_file() for path in renamed) and not (first.exists() or second.exists())
    assert structured_files.apply(tmp_path, manifest, **wanted)["outcome"] == "replayed"
    assert all(path.is_file() for path in renamed) and not (first.exists() or second.exists())
