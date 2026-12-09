"""A pack's vocabulary part: it adds keys the vault lacks, skips identical ones, and holds back a differing one."""

from __future__ import annotations

from domain_pack_support import edited, files_of, in_store, settled, write_folder  # noqa: F401
from test_collection_store_service import service as service  # noqa: F401

from evermatter.domain_packs import install as pack_install
from evermatter.domain_packs import plan as pack_plan
from evermatter.domain_packs import record as pack_record

NEW_KEY = "vault.reading_note"


def preview(service, source, resolutions=None):  # noqa: F811
    return in_store(service, lambda: pack_plan.preview(service.root, source, resolutions, surface="local"))


def installed_reading_list(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    in_store(service, lambda: pack_install.install(service.root, source, None, preview(service, source)["plan_id"], surface="local"))
    return source


def relations_part(result: dict) -> dict:
    return next(item for item in result["parts"] if item["part"] == "relations")


def test_install_adds_the_key_the_vault_lacks_and_records_it_with_its_hash(service, tmp_path):  # noqa: F811
    source = write_folder(tmp_path, files_of("v1"))
    before = preview(service, source)

    installed_reading_list(service, tmp_path)

    assert relations_part(before)["action"] == "create" and relations_part(before)["adds"] == [NEW_KEY]
    entry = pack_record.read(service.root).pack("reading-list")
    assert list(entry.parts["relations"].keys) == [NEW_KEY] and entry.parts["relations"].keys[NEW_KEY]


def test_a_key_the_vault_holds_identically_is_present_and_a_differing_key_is_a_collision_that_only_skip_resolves(service, tmp_path):  # noqa: F811
    installed_reading_list(service, tmp_path)
    # A second pack with its own id, so the first pack's install does not make the preview a resolve of the installed version.
    other = edited(files_of("v1"), "pack.yaml", "id: reading-list", "id: other-list")
    same = preview(service, write_folder(tmp_path, other, "same"))
    changed = write_folder(tmp_path, edited(other, "vocabulary/relations.yaml", "parent: supports", "parent: refutes"), "changed")

    differing = preview(service, changed)

    assert relations_part(same)["action"] == "present" and relations_part(same)["present"] == [NEW_KEY]
    assert relations_part(differing)["action"] == "collision" and relations_part(differing)["collides"] == [NEW_KEY]
    need = next(item for item in differing["needs"] if item["part"] == "relations")
    assert "skip" in need["fix"] and "map" not in need["fix"]
    assert relations_part(preview(service, changed, {"relations": {"skip": True}}))["action"] == "skip"
