"""A second recap of an episode, saved before the first one's file is written, rewrites the same page.

In a store-mode vault a save commits the page, and the file follows. A recap that looked for the episode's page on the
disk alone missed it and wrote a second page: both were live, and the earlier text stayed one of them for good.
"""

from __future__ import annotations

import pytest
import test_store_mode_skill_fold as store
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixtures' dependency
)
from test_store_mode_skill_fold import stored  # noqa: F401 - the store-mode vault
from test_vault_store_migration import vault  # noqa: F401 - the store fixtures' dependency
from test_vault_store_read_write import stored_body, writer  # noqa: F401 - the store's writer

from evermatter import episode_coverage, schema
from evermatter.governance import principal
from evermatter.writer_lease import invoke_command

EARLIER, NEWEST = "The quay plan waits for the surveyor", "The quay plan is approved and work starts on Monday"


def test_a_second_recap_before_the_first_ones_file_is_written_rewrites_the_same_page(stored, writer) -> None:  # noqa: F811
    def save(summary: str) -> dict:
        with store._store_thread(stored, writer), principal.request_scope(store.OWNER):
            return invoke_command(
                store._command("episode_memory"), stored, schema.load_source_schema(stored), action="record",
                episode="ep-" + "ab" * 16, subject="Quay plan", summary=summary, worked_on=["Read the plan once more."],
            )

    first = save(EARLIER)
    assert not (stored / first["path"]).exists(), "the file is not written yet"
    second = save(NEWEST)

    assert (second["path"], second["source"]["ref"]) == (first["path"], first["source"]["ref"])
    folder = episode_coverage.folder(stored)
    names = [name for name in episode_coverage.file_names(stored, folder) if "quay-plan" in name]
    texts = [str(stored_body(stored, f"{folder.relative_to(stored).as_posix()}/{name}")) for name in names]
    assert len(texts) == 1 and NEWEST in texts[0] and EARLIER not in texts[0]
    assert episode_coverage.revision_paths(stored, [first["path"]]) == {first["path"]}


def test_a_vault_of_files_without_a_recap_folder_says_so(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        episode_coverage.file_names(tmp_path, tmp_path / "Knowledge Base/Sources/Episodes")
