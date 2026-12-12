"""Where a pack may come from: a zip in the vault for every caller, a local path only for the owner's shell."""

from __future__ import annotations

import base64

import pytest
from domain_pack_support import files_of, write_folder, zipped

from evermatter import preserve
from evermatter.domain_packs import format as pack_format
from evermatter.domain_packs import source
from evermatter.domain_packs.errors import PackError


def test_a_remote_caller_that_names_a_host_path_is_refused_and_sent_to_the_upload_flow(vault, tmp_path):
    folder = write_folder(tmp_path, files_of("v1"))

    with pytest.raises(PackError) as refusal:
        source.open_source(vault, folder, surface=source.REMOTE)

    assert refusal.value.code == "PACK_SOURCE_NOT_ALLOWED"
    assert "upload flow" in refusal.value.fix and "{zip:" in refusal.value.fix


def test_a_pack_folder_inside_managed_knowledge_is_refused_because_its_skill_would_be_live(vault):
    inside = vault / "Knowledge Base" / "Drafts" / "reading-list"
    for relative, content in files_of("v1").items():
        (inside / relative).parent.mkdir(parents=True, exist_ok=True)
        (inside / relative).write_bytes(content)

    with pytest.raises(PackError) as refusal:
        source.open_source(vault, {"path": str(inside)}, surface=source.LOCAL)

    assert refusal.value.code == "PACK_SOURCE_IN_KNOWLEDGE"
    assert "zip" in refusal.value.fix


def test_a_zip_stored_through_the_upload_flow_keeps_its_own_bytes_and_reads_as_the_pack(vault):
    data = zipped(files_of("v1"))
    stored = preserve.preserve(vault, scope="packs", category="domain", filename="reading-list.zip",
                               content_base64=base64.b64encode(data).decode())

    opened = source.open_source(vault, {"zip": stored.path}, surface=source.REMOTE)

    assert (vault / stored.path).read_bytes() == data
    assert opened.zip_bytes == data and opened.pack.id == "reading-list"


def test_a_folder_read_by_the_owners_shell_is_kept_as_a_zip_that_reads_back_to_the_same_pack(vault, tmp_path):
    opened = source.open_source(vault, write_folder(tmp_path, files_of("v1")), surface=source.LOCAL)

    assert pack_format.read_zip(opened.zip_bytes).digest == opened.pack.digest
