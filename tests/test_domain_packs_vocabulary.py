"""A pack's vocabulary part: it adds keys the vault lacks, skips identical ones, and holds back a differing one."""

from __future__ import annotations

import copy

import pytest
import yaml
from domain_pack_support import edited, files_of, in_store, settled, write_folder  # noqa: F401
from test_collection_store_service import service as service  # noqa: F401
from test_domain_packs_install import RELATIONS_ONLY

from evermatter import vocabulary
from evermatter.cli_ops import OpError
from evermatter.domain_packs import install as pack_install
from evermatter.domain_packs import plan as pack_plan
from evermatter.domain_packs import record as pack_record
from evermatter.domain_packs import upgrade as pack_upgrade
from evermatter.governance.principal import library_scope
from evermatter.save_answer import BUSY_CODE
from evermatter.vocabulary import registry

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
    entry = pack_record.read(service.root, "reading-list").entry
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


@pytest.mark.parametrize("upgrading", [False, True])
@library_scope()
def test_resume_adds_only_the_keys_the_owner_confirmed(vault, tmp_path, monkeypatch, upgrading):
    def source(name, pack_id, version, *keys):
        header = RELATIONS_ONLY.replace(b"id: relations-only", f"id: {pack_id}".encode()).replace(b"1.0.0", version.encode())
        entry = yaml.safe_load(files_of("v1")["vocabulary/relations.yaml"])["upsert"][NEW_KEY]
        return write_folder(tmp_path, {"pack.yaml": header, "vocabulary/relations.yaml": yaml.safe_dump(
            {"upsert": {key: copy.deepcopy(entry) for key in keys}}).encode()}, name)

    seed = source("seed", "seed", "1.0.0", NEW_KEY)
    pack_install.install(vault, seed, plan_id=pack_plan.preview(vault, seed, surface="local")["plan_id"], surface="local")
    run, run_type = pack_install.install, pack_install._Run
    if upgrading:
        initial = source("initial", "notes", "1.0.0", "vault.existing_note")
        pack_install.install(vault, initial, plan_id=pack_plan.preview(vault, initial, surface="local")["plan_id"], surface="local")
        run, run_type = pack_upgrade.upgrade, pack_upgrade._UpgradeRun
    confirmed_key = "vault.additional_note"
    candidate = source("candidate", "notes", "2.0.0", NEW_KEY, confirmed_key)
    shown = pack_plan.preview(vault, candidate, surface="local")
    assert relations_part(shown)["adds"] == [confirmed_key]

    def pause(_run):
        raise OpError(BUSY_CODE, "interrupted before writing vocabulary")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(run_type, "vocabulary", pause)
        assert run(vault, candidate, plan_id=shown["plan_id"], surface="local")["paused"]

    spec = vocabulary.registry_spec("relations")
    overlay = spec.overlay(vault)
    current = yaml.safe_load(overlay.read_bytes())
    spec.adapter.remove(current, NEW_KEY)
    overlay.write_text(spec.adapter.render(current))
    assert NEW_KEY not in registry.load(spec, vault).entries

    run(vault, candidate, plan_id=shown["plan_id"], surface="local")

    entries = registry.load(spec, vault).entries
    keys = pack_record.read(vault, "notes").installed().parts["relations"].keys
    assert confirmed_key in entries and confirmed_key in keys
    assert NEW_KEY not in entries and NEW_KEY not in keys

    # Neither a previously matching key nor a pack addition is new just because the owner removed it.
    current = yaml.safe_load(overlay.read_bytes())
    spec.adapter.remove(current, confirmed_key)
    overlay.write_text(spec.adapter.render(current))
    new_key = "vault.further_note"
    next_version = source("next", "notes", "3.0.0", NEW_KEY, confirmed_key, new_key)
    previewed = pack_plan.preview(vault, next_version, surface="local")
    assert relations_part(previewed)["adds"] == [new_key]
    assert set(relations_part(previewed)["left_deleted"]) == {NEW_KEY, confirmed_key}
    pack_upgrade.upgrade(vault, next_version, plan_id=previewed["plan_id"], surface="local")
    entries = registry.load(spec, vault).entries
    assert new_key in entries and NEW_KEY not in entries and confirmed_key not in entries
