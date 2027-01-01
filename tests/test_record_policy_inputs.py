"""A fenced record write checks the same configuration against changing row facts."""

import json
from collections import Counter
from dataclasses import replace
from functools import wraps
from uuid import uuid4

import pytest
from test_collection_store_writer import CID
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import FOLLOW_UP, HEALTH, fenced_recorder, settle_lineage
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import restrict_external
from test_vault_store_write_path import served  # noqa: F401

from evermatter import access, layout, relation_registry, sensitivity_classes, state_migration, state_paths
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import connector_boundary, lifecycle, policy
from evermatter.governance.principal import request_scope
from evermatter.vocabulary import contract, registry


@pytest.fixture
def recorder(served, writer, tmp_path, monkeypatch):  # noqa: F811
    restrict_external(served, HEALTH)
    who = fenced_recorder(served, tmp_path, monkeypatch)
    settle_lineage(served, writer)
    return who


def append(store, who):
    with request_scope(who):
        return store.append_record(CID, item={"title": "Harbour follow-up"}, item_key=FOLLOW_UP, why="capture")


def test_repeated_publication_checks_do_no_more_configuration_work(writer, recorder, monkeypatch):  # noqa: F811
    reads = Counter()

    def count(module, name):
        original = getattr(module, name)

        @wraps(original)
        def watch(*args, **kwargs):
            reads[name] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, watch)

    count(policy, "_signature")
    count(access, "_policy_signature")
    count(lifecycle, "_tombstone_generation")
    count(layout, "_fingerprint")
    count(state_paths, "_compute_vault_state_dir")
    count(connector_boundary, "_current_snapshot")
    count(connector_boundary, "_read_requirement")
    count(contract, "admission_refusal")
    count(registry, "_load_selected")
    check = CollectionWriter._recheck_publication
    repeated = []

    def check_again(self, cid):
        check(self, cid)
        before = reads.copy()
        check(self, cid)
        repeated.append(reads - before)

    monkeypatch.setattr(CollectionWriter, "_recheck_publication", check_again)
    assert append(writer, recorder)["outcome"] == "committed"
    assert repeated and not any(repeated), repeated
    # Each registry goes through its own admission at first use and once more before commit.
    assert reads["admission_refusal"] == 2 * len((relation_registry.SPEC, sensitivity_classes.SPEC))


@pytest.mark.parametrize("change", [
    "rule", "access", "grant", "requirement", "manifest", "tombstones", "placement", "admission",
    relation_registry.SPEC.name, sensitivity_classes.SPEC.name,
])
def test_moved_input_rolls_back_after_the_last_row_check(
    served, writer, recorder, tmp_path, monkeypatch, change,  # noqa: F811
):
    cache = writer.handle.release_cache
    prepare = cache.prepare

    def change_input():
        prepare()
        assert writer.connection.execute("SELECT 1 FROM items WHERE item_key=?", (FOLLOW_UP,)).fetchone()
        if change == "rule":
            (policy.governance_root(served) / "rules" / "granted.yaml").write_text("invalid")
        elif change == "access":
            access.access_config_path(served).write_text("excluded: [Records/**]\n")
        elif change == "grant":
            host = tmp_path / "host-boundary.json"
            document = json.loads(host.read_text())
            document["clients"][0].pop("writable_scope_ids")
            host.write_text(json.dumps(document))
        elif change == "requirement":
            (served / connector_boundary.requirement_relative_path()).write_text("{}")
        elif change == "manifest":
            state_migration._manifest_path(state_paths.vault_state_dir(served)).touch()
        elif change == "tombstones":
            markers = lifecycle._tombstone_root(served)
            markers.mkdir(exist_ok=True)
            (markers / "unverified.json").write_text("{}")
        elif change == "placement":
            monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "elsewhere"))
        elif change == "admission":
            monkeypatch.setattr(contract, "admission_refusal", lambda *args, **kwargs: {"available": False})
        else:
            # A served registry reads the canonical revision. Editing its projection cannot change it.
            load = registry._load_selected

            def changed(spec, *args, **kwargs):
                result = load(spec, *args, **kwargs)
                return replace(result, content_hash="changed") if spec.name == change else result

            monkeypatch.setattr(registry, "_load_selected", changed)

    monkeypatch.setattr(cache, "prepare", change_input)
    with pytest.raises(OpError) as refused:
        append(writer, recorder)
    assert refused.value.code == connection.BASIS_MOVED
    assert refused.value.details["committed"] is False
    assert not writer.connection.execute("SELECT 1 FROM items WHERE item_key=?", (FOLLOW_UP,)).fetchall()


def test_fenced_link_edit_withholds_an_existing_citer_before_the_next_tick(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    from granted_writer import grant_writer
    from test_collection_store_summary import sqlite_text
    from test_collection_store_writer import manifest_text
    from test_sensitivity_lineage import CLINIC, LABELLED, OPEN, OWNER, SUMMARY, note
    from test_vault_store_readers import EXTERNAL
    from test_vault_store_scope_sets import commit

    from evermatter import structured_collections
    from evermatter.collection_store import capability
    from evermatter.governance import egress
    from evermatter.governance.principal import OWNER_AUDIENCE
    from evermatter.vault_store import read

    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    cid = str(uuid4())
    manifest = sqlite_text(manifest_text()).replace(CID, cid).replace("title: Work", "title: References").replace(
        "    count: {type: integer}", "    about: {type: link, relation: cites}")
    with request_scope(OWNER):
        writer.create_collection("Knowledge Base/Records/References/_collection.md", manifest, why="start", scaffold=False)
        first = writer.append_record(cid, item_key=FOLLOW_UP, item={"title": "Appointment"}, why="plan")
    ref = structured_collections.record_ref(cid, FOLLOW_UP)
    commit(writer, {
        CLINIC: LABELLED,
        SUMMARY: note(f'title: Visit Summary\ntype: note\nsources: ["{ref}"]\n'),
        OPEN: note("title: Harbour Walk\ntype: note\n"),
    })
    restrict_external(served, HEALTH)
    client = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Records/**"],
                          capture_paths=["Knowledge Base/Records/Inbox"], assign_public_vocabulary=True)
    settle_lineage(served, writer)

    def withheld():
        with request_scope(client(EXTERNAL.audience_id)), read.request_snapshot(served):
            levels = egress.path_levels(served, egress.release_basis(served), [CLINIC, SUMMARY, OPEN])
        return {path for path, level in levels.items() if level < egress.RELEASE_FLOOR}

    assert withheld() == {CLINIC}
    with request_scope(client(OWNER_AUDIENCE)):
        changed = writer.update_record(
            cid, item_key=FOLLOW_UP, changes={"about": f"[[{CLINIC.removesuffix('.md')}]]"},
            expected_container_hash=first["after_container_hash"], expected_item_version=first["after_item_hash"],
            why="link",
        )
    assert changed["outcome"] == "committed"
    assert withheld() == {CLINIC, SUMMARY}
    settle_lineage(served, writer)
    assert withheld() == {CLINIC, SUMMARY}
