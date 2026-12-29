"""Domain ties: an agent ties a registry entry to the domains it belongs to.

The workflow under test is an agent saving ties through `schema_memory` and a reader asking
for a domain's register, through `schema.inspect` or `vocabulary_topics.registers`. Each
check names what only a real vault catches: a register that misses a parent's ties, a save
that refuses or hides an unknown topic, a tie that moves another registry's hash, a
continuation that pages another domain's list, a private tie that reaches a caller
outside its instance, and a relation menu that ranks a tie on the wrong page.
"""

from __future__ import annotations

import gc
import weakref
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_connector_boundary import SCOPE
from test_connector_boundary import configured_boundary as configured_boundary
from test_context_catalogue import KB, _write
from test_managed_collections_migration import coordinator_url as coordinator_url
from test_private_vocabulary_instances import bound_private_session as bound_private_session
from test_private_vocabulary_instances import private_instances as private_instances
from test_vault_store_migration import migrate_apply
from test_vault_store_migration import vault as store_menu_vault  # noqa: F401
from test_vault_store_served import commit, store_thread
from test_vocabulary_registries import _served

from evermatter import (
    commands,
    context_catalogue,
    note_types,
    project_keys,
    relation_barrier,
    relation_queue,
    relation_registry,
    semantic_contract,
    semantic_language_registry,
    topic_carriers,
    vocabulary_topics,
)
from evermatter.collection_store import runtime
from evermatter.governance import egress
from evermatter.governance.principal import library_scope, request_scope
from evermatter.vault_store import read as store_read
from evermatter.vault_store import write as store_write
from evermatter.vocabulary import instances, registry, registry_specs

RELATIONS = f"{KB}/_Schema/relation-registry.yaml"


def _world(vault: Path) -> None:
    """The domain `dentistry` under the shipped `health`, and the vault relation `x.prescribes`."""
    _write(
        vault,
        f"{KB}/_Schema/source-taxonomy.yaml",
        "schema_version: 1\ndomains:\n  dentistry: {label: Dentistry, parent: health}\n",
    )
    _write(
        vault,
        RELATIONS,
        "schema_version: 1\nextensions:\n"
        "  x.prescribes: {parent: relates_to, description: Orders a treatment for}\n",
    )


def _tie(registry_name: str, key: str, topics: list[str]) -> dict[str, Any]:
    return {
        "description": f"{key} belongs to {', '.join(topics)}",
        "attributes": {"registry": registry_name, "key": key, "topics": topics},
    }


def _save_tie(vault: Path, name: str, tie: dict[str, Any]) -> dict[str, Any]:
    with library_scope():
        current = commands.op_schema_memory(vault, subject="vocabulary-topics", operation="inspect")
        return commands.op_schema_memory(
            vault,
            subject="vocabulary-topics",
            operation="save",
            proposal={"upsert": {name: tie}},
            expected_hash=current["content_hash"],
            why="the agent's evidence for this entry comes from one domain",
        )


@pytest.fixture
def world(vault: Path) -> Path:
    _world(vault)
    return vault


def test_a_promotion_names_the_tie_as_its_next_step_and_a_tie_save_does_not(world: Path) -> None:
    """Agents that promoted a domain term skipped the tie while only a receipt line named it."""
    with library_scope():
        inspected = commands.op_schema_memory(world, "inspect", subject="relations")
        promoted = commands.op_schema_memory(
            world, "save-relations", subject="relations", expected_hash=inspected["content_hash"],
            why="A relation the health notes use.",
            proposal={"upsert": {"x.soothes": {"parent": "relates_to", "description": "Eases a symptom."}}},
        )
    tied = _save_tie(world, "soothes-health", _tie("relations", "x.soothes", ["health"]))
    with library_scope():
        inspected = commands.op_schema_memory(world, "inspect", subject="relations")
        renamed = commands.op_schema_memory(
            world, "save-relations", subject="relations", expected_hash=inspected["content_hash"],
            why="A clearer name for the same relation.",
            proposal={
                "upsert": {"x.calms": {"parent": "relates_to", "description": "Eases a symptom."}},
                "deprecate": {"x.soothes": "x.calms"},
            },
        )

    assert "'key': 'x.soothes'" in promoted["next_action"], promoted
    assert "subject='vocabulary-topics', operation='save'" in promoted["next_action"]
    assert "next_action" not in tied
    # The tie to `x.soothes` already reaches `x.calms` through the replacement.
    assert "next_action" not in renamed, renamed


def test_a_relation_registered_by_an_infer_save_carries_the_receipt_and_the_tie_step(world: Path) -> None:
    """The infer route committed a new relation with no receipt, so its agent was never offered the tie."""
    current = relation_registry.load_registry(world)
    extensions = {
        "x.prescribes": {"parent": "relates_to", "description": "Orders a treatment for"},
        "x.soothes": {"parent": "relates_to", "description": "Eases a symptom."},
    }

    with library_scope():
        saved = commands.op_schema_memory(
            world, operation="infer", subject="relations", save=True, expected_hash=current.extension_hash,
            proposal={"schema_version": 1, "extensions": extensions}, why="A relation the health notes use.",
        )

    assert [line.split(" (")[0] for line in saved["vocabulary_receipt"]] == ["relations: registered x.soothes"]
    assert "'key': 'x.soothes'" in saved["next_action"]
    assert "x.prescribes" not in saved["next_action"]


def test_a_kind_registered_by_a_categories_infer_save_carries_the_receipt_and_the_tie_step(world: Path) -> None:
    """The categories route registers keys in the kinds registry, which the save's own registry does not hold."""
    created = semantic_language_registry.save_registry(world, {"schema_version": 1, "categories": {}, "kinds": {}})
    arguments = {
        "operation": "infer", "subject": "categories", "save": True, "expected_hash": created["content_hash"],
        "proposal": {"schema_version": 1, "categories": {}, "kinds": {"protocol": {"description": "A fixed procedure"}}},
        "why": "A kind the clinical notes use.",
    }

    with library_scope():
        preview = commands.op_schema_memory(world, **arguments)
        saved = commands.op_schema_memory(world, **arguments, review=preview["review_token"])

    assert [line.split(" (")[0] for line in saved["vocabulary_receipt"]] == ["kinds: registered protocol"]
    assert "'registry': 'kinds'" in saved["next_action"] and "'key': 'protocol'" in saved["next_action"]


def test_a_child_domain_lists_its_parents_ties_marked_inherited(world: Path) -> None:
    """A register that read only the domain's own ties would leave `dentistry` empty."""
    _save_tie(world, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))

    with library_scope():
        shown = commands.op_schema_memory(
            world, subject="vocabulary-topics", operation="inspect", context={"domain": "dentistry"}
        )
        register = vocabulary_topics.registers(world, ["dentistry"])["dentistry"]

    assert [(row["attributes"]["key"], row["inherited"], row["via"]) for row in shown["entries"]] == [
        ("x.prescribes", True, "health")
    ]
    assert register.ties == (
        vocabulary_topics.Tie("relations", "x.prescribes", "health", "prescribes-health", True),
    )


def test_a_topic_that_names_no_domain_saves_and_tells_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A soft tie must not refuse the save, and a finding the default response drops is never read."""
    _vault, call = _served(tmp_path, monkeypatch)
    current = call("schema_memory", {"subject": "vocabulary-topics", "operation": "inspect"})

    saved = call("schema_memory", {
        "subject": "vocabulary-topics", "operation": "save",
        "proposal": {"upsert": {"supports-orthodontics": _tie("relations", "supports", ["orthodontics"])}},
        "expected_hash": current["content_hash"],
        "why": "support claims in this vault come from orthodontic sources",
    })
    after = call("schema_memory", {"subject": "vocabulary-topics", "operation": "inspect"})

    assert any(text.startswith("TIE_TOPIC_UNRESOLVED") for text in saved.get("warnings", [])), saved
    assert [row["key"] for row in after["entries"]] == ["supports-orthodontics"]


def test_a_tie_leaves_every_other_registry_hash_unchanged(world: Path) -> None:
    """A tie written onto its entry would move that registry's hash and re-parse the pages that bind it."""
    others = {name: spec for name, spec in registry_specs().items() if name != vocabulary_topics.NAME}

    def identities() -> dict[str, tuple[str, str]]:
        with library_scope():
            return {
                name: (snapshot.content_hash, snapshot.effective_digest)
                for name, spec in others.items()
                for snapshot in (registry.load(spec, world),)
            }

    before = identities()
    saved = _save_tie(world, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))

    assert saved["valid"] and saved["saved"] is not None, saved
    assert identities() == before


def test_a_continuation_pages_only_the_domain_it_came_from(world: Path) -> None:
    """A token that paged another domain's list would skip or repeat that list's ties."""
    _save_tie(world, "supports-health", _tie("relations", "supports", ["health"]))
    _save_tie(world, "prescribes-dentistry", _tie("relations", "x.prescribes", ["dentistry"]))

    def page(domain: str | None, continuation: str | None = None) -> dict[str, Any]:
        with library_scope():
            return commands.op_schema_memory(
                world, subject="vocabulary-topics", operation="inspect", limit=1,
                continuation=continuation, **({} if domain is None else {"context": {"domain": domain}}),
            )

    first = page("dentistry")
    second = page("dentistry", first["continuation"])

    assert [row["key"] for row in (*first["entries"], *second["entries"])] == [
        "prescribes-dentistry", "supports-health"
    ]
    for other in ("health", None):
        with pytest.raises(registry.RegistryError, match="INVALID_REGISTRY_CONTINUATION"):
            page(other, first["continuation"])


def test_a_continuation_is_stale_when_a_domain_loses_an_inherited_tie(world: Path) -> None:
    _save_tie(world, "a-inherited", _tie("relations", "supports", ["health"]))
    _save_tie(world, "b-direct", _tie("relations", "x.prescribes", ["dentistry"]))
    inspect = {"operation": "inspect", "subject": "vocabulary-topics", "limit": 1,
               "context": {"domain": "dentistry"}}
    with library_scope():
        first = commands.op_schema_memory(world, **inspect)
        assert first["entries"][0]["key"] == "a-inherited"

        path = world / KB / "_Schema/source-taxonomy.yaml"
        path.write_text(path.read_text(encoding="utf-8").replace("parent: health", "parent: food"), encoding="utf-8")

        with pytest.raises(registry.RegistryError, match="STALE_REGISTRY_CONTINUATION"):
            commands.op_schema_memory(world, **inspect, continuation=first["continuation"])
        assert commands.op_schema_memory(world, **inspect)["entries"][0]["key"] == "b-direct"


def test_ties_use_admitted_registers_instead_of_generic_bootstrap_announcements(world: Path) -> None:
    from evermatter.vocabulary import bootstrap

    assert _save_tie(world, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))["valid"]

    with library_scope():
        assert "vocabulary-topics" not in bootstrap.block(world, inspect_route="schema_memory")
        assert [tie.key for tie in vocabulary_topics.registers(world, ["health"])["health"].ties] == ["x.prescribes"]


def test_a_path_policy_applies_to_tie_authoring_and_registry_bytes(world: Path) -> None:
    from test_governance_egress import write_rule, write_scope

    from evermatter.governance import connector_boundary
    from evermatter.governance.principal import RequestPrincipal

    assert _save_tie(world, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))["valid"]
    owner = RequestPrincipal(audience_id="owner", surface="cli")
    overlay = vocabulary_topics.registry_path(world).relative_to(world).as_posix()
    write_scope(world, paths="_Schema/relation-registry.yaml", name="Controlled relations")
    write_rule(world, ceiling=0, audience="owner")

    with request_scope(owner):
        result = commands.op_schema_memory(world, "inspect", subject=vocabulary_topics.NAME)
        assert result["content_hash"] is None and result["entries"] == []
        assert not egress.content_permits(world, overlay, owner)
        with pytest.raises(ValueError, match="WRITE_REFUSED"):
            connector_boundary.require_write(world, overlay, content=b"schema_version: 1\n")


def test_a_write_door_refuses_the_folder_that_holds_the_tie_table(world: Path) -> None:
    """Moving or trashing that folder would carry the registry's bytes past its own door."""
    from evermatter.governance import connector_boundary

    assert _save_tie(world, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))["valid"]
    folder = vocabulary_topics.registry_path(world).parent.relative_to(world).as_posix()

    with pytest.raises(ValueError, match="use the vocabulary registry") as refused:
        connector_boundary.require_target(world, folder)

    # A "read the page again and resend" answer could never pass here; the agent is sent to the schema tool.
    from evermatter.cli_ops import error_dict, remediation_for

    answer = error_dict(refused.value)
    assert answer["committed"] is False
    assert answer["remediation"] != remediation_for("WRITE_REFUSED")
    assert f'subject "{vocabulary_topics.SPEC.name}"' in answer["remediation"]


def test_an_unreadable_tie_table_names_no_tied_key_to_a_caller_without_registry_access(world: Path) -> None:
    """A refusal that copied the parse finding would name `x.prescribes`, which this caller may not read."""
    import yaml
    from test_governance_egress import write_rule, write_scope

    from evermatter.governance.principal import RequestPrincipal

    assert _save_tie(world, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))["valid"]
    overlay = vocabulary_topics.registry_path(world)
    document = yaml.safe_load(overlay.read_text(encoding="utf-8"))
    document["entries"]["again-health"] = document["entries"]["prescribes-health"]
    overlay.write_text(yaml.safe_dump(document), encoding="utf-8")
    write_scope(world, paths="_Schema/relation-registry.yaml", name="Controlled relations")
    write_rule(world, ceiling=0, audience="owner")

    with request_scope(RequestPrincipal(audience_id="owner", surface="cli")):
        with pytest.raises(ValueError, match="REGISTRY_UNAVAILABLE") as refused:
            commands.op_schema_memory(world, "inspect", subject=vocabulary_topics.NAME)

    assert "x.prescribes" not in str(refused.value) and "health" not in str(refused.value)


def test_a_direct_alias_cannot_read_the_tie_table(world: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_governance_egress import write_rule, write_scope

    from evermatter import get_page
    from evermatter.governance.principal import RequestPrincipal

    assert _save_tie(world, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))["valid"]
    overlay = vocabulary_topics.registry_path(world)
    alias = overlay.parent.parent / "shared-note.md"
    try:
        alias.symlink_to(overlay)
    except OSError:
        pytest.skip("symlinks unavailable")
    write_scope(world, paths="_Schema/relation-registry.yaml", name="Controlled relations")
    write_rule(world, ceiling=0, audience="owner")

    original_read = get_page.reserved_paths.read_generic_bytes

    def no_tie_table_read(root, rel, **kwargs):
        assert root / rel != overlay, "the generic reader opened the withheld table"
        return original_read(root, rel, **kwargs)

    monkeypatch.setattr(get_page.reserved_paths, "read_generic_bytes", no_tie_table_read)
    with request_scope(RequestPrincipal(audience_id="owner", surface="cli")):
        with pytest.raises(get_page.GetError) as refused:
            get_page.prepare_page_read(world, path=alias.relative_to(world).as_posix())
    assert refused.value.code == "NOT_FOUND"


@pytest.mark.parametrize("bound_private_session", ["v1"], indirect=True)
def test_a_verified_owner_can_create_an_absent_tie_registry(bound_private_session, vault: Path) -> None:
    from evermatter.vocabulary import instances
    from evermatter.vocabulary_authority import VocabularyAuthority

    assert VocabularyAuthority(vault).runtime_status().mode == "v1"
    owner, _custody = bound_private_session
    with request_scope(owner):
        selected = instances.select(vault, vocabulary_topics.SPEC, SCOPE, authoring=True)
        assert not selected.overlay(vault).exists()
        current = commands.op_schema_memory(vault, "inspect", subject=vocabulary_topics.NAME, registry_scope=SCOPE)
        assert current.get("available", True) and current["content_hash"] is not None, current
        saved = commands.op_schema_memory(
            vault, "save", subject=vocabulary_topics.NAME, registry_scope=SCOPE,
            expected_hash=current["content_hash"], why="Group a shipped relation with its domain",
            proposal={"upsert": {"mentions-health": _tie("relations", "mentions", ["health"])}},
        )
        assert saved.get("saved") is not None, saved
        register = vocabulary_topics.registers(vault, ["health"], scope=SCOPE)["health"]
        assert [tie.key for tie in register.ties] == ["mentions"]


def test_a_hidden_topic_cannot_change_visible_register_availability(world: Path) -> None:
    from test_governance_egress import write_rule, write_scope

    from evermatter.governance.principal import RequestPrincipal

    saved = _save_tie(world, "prescribes-dentistry", _tie("relations", "x.prescribes", ["dentistry"]))
    assert saved["valid"]
    write_scope(world, paths="_Schema/source-taxonomy.yaml", name="Controlled taxonomy")
    write_rule(world, ceiling=0, audience="owner")
    _write(world, RELATIONS, "extensions: [")

    with request_scope(RequestPrincipal(audience_id="owner", surface="cli")):
        register = vocabulary_topics.registers(world, ["health"])["health"]
        assert register.available and not register.ties


def test_a_tie_with_one_hidden_topic_still_ranks_its_readable_domain_for_a_limited_caller(world: Path) -> None:
    """A tie dropped whole for one hidden topic left the readable domain's register and menu without it."""
    from test_governance_egress import write_rule, write_scope

    from evermatter.governance.principal import RequestPrincipal

    assert _save_tie(world, "prescribes-both", _tie("relations", "x.prescribes", ["health", "dentistry"]))["valid"]
    write_scope(world, paths="_Schema/source-taxonomy.yaml", name="Controlled taxonomy")
    write_rule(world, ceiling=0, audience="owner")

    with request_scope(RequestPrincipal(audience_id="owner", surface="cli")):
        register = vocabulary_topics.registers(world, ["health"])["health"]
        inspected = commands.op_schema_memory(world, "inspect", subject=vocabulary_topics.NAME)

    assert [tie.key for tie in register.ties] == ["x.prescribes"]
    assert inspected.get("entries", []) == []
    assert "dentistry" not in str(inspected)


def test_a_hand_edited_public_tie_to_a_private_key_shows_the_key_to_no_limited_caller(
    private_instances: Any, vault: Path,
) -> None:
    """A dangling tie listed with its raw key would name a private relation that the registry door refuses to tie."""
    import yaml

    from evermatter.vocabulary import instances

    owner, limited = private_instances("full"), private_instances("limited")
    with request_scope(owner):
        current = commands.op_schema_memory(vault, "inspect", subject="relations", registry_scope=SCOPE)
        assert commands.op_schema_memory(
            vault, "save", subject="relations", registry_scope=SCOPE, expected_hash=current["content_hash"],
            proposal={"upsert": {"vault.prescribes": {"parent": "supports", "description": "Orders a care plan for"}}},
            why="a synthetic private relation",
        )["valid"]
    public_overlay = instances.select(vault, vocabulary_topics.SPEC).overlay(vault)
    public_overlay.parent.mkdir(parents=True, exist_ok=True)
    public_overlay.write_text(yaml.safe_dump({"schema_version": 1, "entries": {
        "prescribes-hand": _tie("relations", "vault.prescribes", ["health"]),
        "supports-mixed": _tie("relations", "supports", ["health", "harbour-medicine"]),
    }}), encoding="utf-8")

    with request_scope(limited):
        inspected = commands.op_schema_memory(vault, "inspect", subject=vocabulary_topics.NAME)
        register = vocabulary_topics.registers(vault, ["health"])["health"]

    assert inspected["entries"] == []
    assert "vault.prescribes" not in str(inspected["findings"])
    # The tie still ranks `supports` through the topic this caller can read.
    assert [tie.key for tie in register.ties] == ["supports"]


def test_a_register_with_a_dangling_tie_never_asks_for_raw_registry_access(
    world: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A register that asked for raw access on each maps turn would pay the whole registry authority for a tie it drops."""
    from evermatter.vocabulary import contract

    assert _save_tie(world, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))["valid"]
    assert _save_tie(world, "gone-health", _tie("relations", "x.gone", ["health"]))["valid"]

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a register asked for raw registry access")

    monkeypatch.setattr(contract, "raw_registry_refusal", refuse)

    assert [tie.key for tie in vocabulary_topics.registers(world, ["health"])["health"].ties] == ["x.prescribes"]


def test_a_private_tie_reaches_no_surface_of_a_caller_outside_its_instance(
    private_instances: Any, vault: Path,
) -> None:
    """A tie table shared by every instance would show a private tie in its bytes, history,
    promotion rows, bootstrap lines and hashes to a caller who cannot read the private relation."""
    from evermatter import promotions
    from evermatter.vocabulary import bootstrap, contract, instances

    owner, limited = private_instances("full"), private_instances("limited")
    tie_name, relation, domain = "prescribes-harbour", "vault.prescribes", "harbour-medicine"

    def save(subject: str, upsert: dict[str, Any], scope: str | None = None) -> dict[str, Any]:
        selector = {} if scope is None else {"registry_scope": scope}
        with request_scope(owner):
            current = commands.op_schema_memory(vault, "inspect", subject=subject, **selector)
            return commands.op_schema_memory(
                vault, "save", subject=subject, proposal={"upsert": upsert},
                expected_hash=current["content_hash"], why="a synthetic private register", **selector,
            )

    def surfaces() -> dict[str, Any]:
        with request_scope(limited):
            inspected = commands.op_schema_memory(vault, "inspect", subject=vocabulary_topics.NAME)
            return {
                "inspect": {name: inspected[name] for name in (
                    "content_hash", "effective_digest", "entries", "total", "findings"
                )},
                "domain": commands.op_schema_memory(
                    vault, "inspect", subject=vocabulary_topics.NAME, context={"domain": "health"}
                )["entries"],
                "history": commands.op_schema_memory(vault, "history", subject=vocabulary_topics.NAME),
                "bootstrap": bootstrap.block(vault, inspect_route="schema_memory"),
                "promotions": promotions.served_rows(vault, principal=limited),
                "register": vocabulary_topics.registers(vault, ["health"]),
            }

    assert save(vocabulary_topics.NAME, {"supports-health": _tie("relations", "supports", ["health"])})["valid"]
    public_overlay = instances.select(vault, vocabulary_topics.SPEC).overlay(vault)
    public_bytes = public_overlay.read_bytes()
    before = surfaces()
    assert before["inspect"]["content_hash"] is None
    assert before["inspect"]["effective_digest"] is None
    assert [entry["key"] for entry in before["inspect"]["entries"]] == ["supports-health"]
    with request_scope(limited):
        proposed = commands.op_schema_memory(vault, "propose", subject=vocabulary_topics.NAME,
                                             proposal={"upsert": {"supports-health": {"description": "Shared wording"}}})
    assert proposed == {"subject": vocabulary_topics.NAME, "available": False, "reason": "audience_restricted"}
    assert save("relations", {relation: {"parent": "supports", "description": "Orders a care plan for"}},
                SCOPE)["valid"]
    assert save("domains", {domain: {"label": "Harbour medicine", "parent": "health"}}, SCOPE)["valid"]
    tie = {tie_name: _tie("relations", relation, [domain, "health"])}
    with request_scope(owner):
        promoted = len(promotions.served_rows(vault))

    refused = save(vocabulary_topics.NAME, tie)
    saved = save(vocabulary_topics.NAME, tie, SCOPE)

    assert not refused["valid"] and "TIE_PRIVATE_NAME" in {row["code"] for row in refused["findings"]}
    assert public_overlay.read_bytes() == public_bytes
    assert saved["valid"], saved
    with request_scope(owner):
        assert [t.key for t in vocabulary_topics.registers(vault, [domain], scope=SCOPE)[domain].ties] == [relation]
        assert len(promotions.served_rows(vault)) == promoted + 1
    assert surfaces() == before
    private = instances.select(vault, vocabulary_topics.SPEC, SCOPE)
    with request_scope(limited):
        assert not egress.content_permits(vault, public_overlay.relative_to(vault).as_posix(), limited)
        assert egress.release_level_for_path_only(
            vault, private.overlay(vault).relative_to(vault).as_posix()
        ) < egress.LEVEL_FULL
        assert contract.history_refusal(vault, private)["available"] is False
        assert commands.op_schema_memory(
            vault, "inspect", subject=vocabulary_topics.NAME, registry_scope=SCOPE
        )["available"] is False
        assert vocabulary_topics.registers(vault, [domain], scope=SCOPE)[domain].ties == ()
    with request_scope(owner):
        current = commands.op_schema_memory(vault, "inspect", subject=vocabulary_topics.NAME, registry_scope=SCOPE)
        removed = commands.op_schema_memory(
            vault, "save", subject=vocabulary_topics.NAME, registry_scope=SCOPE,
            proposal={"remove": [tie_name]}, expected_hash=current["content_hash"], why="retire the tie",
        )
        assert removed["valid"] and not vocabulary_topics.registers(vault, [domain], scope=SCOPE)[domain].ties


WORKS = f"{KB}/Entities/Organizations/quay-works"
PEOPLE = f"{KB}/Entities/People"
#: A folder a carrier may map: below the person type's folder, which itself groups by type.
CLINIC = "Entities/People/Clinic"


def _menu_world(vault: Path) -> None:
    """Two vault relations from a person to an organization, `x.prescribes` tied to `health`, a
    project carrier that maps the project key `smile-ops` to `dentistry`, and a folder carrier
    that maps the clinic folder to `health`."""
    endpoints = "endpoints: {subject: [entity:person], object: [entity:organization]}"
    _write(
        vault,
        RELATIONS,
        "schema_version: 1\nextensions:\n"
        f"  x.prescribes: {{parent: affiliated_with, description: Orders a treatment for, {endpoints}}}\n"
        f"  x.treats: {{parent: affiliated_with, description: Gives care to, {endpoints}}}\n",
    )
    _write(
        vault,
        f"{KB}/_Schema/topic-carriers.yaml",
        "schema_version: 1\nentries:\n  smile-ops:\n    description: project smile-ops\n"
        "    attributes: {kind: project, match: smile-ops, topics: [dentistry], "
        "origin: {dentistry: inferred}, rejected: []}\n"
        f"  clinic-health:\n    description: folder {CLINIC}\n"
        f"    attributes: {{kind: folder, match: {CLINIC}, topics: [health], "
        "origin: {health: inferred}, rejected: []}\n",
    )
    assert _save_tie(vault, "prescribes-health", _tie("relations", "x.prescribes", ["health"]))["valid"]
    assert _save_tie(vault, "mentions-health", _tie("relations", "mentions", ["health"]))["valid"]
    carriers = topic_carriers.load(vault)
    assert [carrier.key for carrier in carriers.of_kind(topic_carriers.KIND_PROJECT)] == ["smile-ops"]
    assert [carrier.key for carrier in carriers.of_kind(topic_carriers.KIND_FOLDER)] == ["clinic-health"]


def _menu(vault: Path, frontmatter: str, relation: str = "relates_to", folder: str = PEOPLE) -> list[str] | None:
    """The relation keys the barrier offers when Cy Dock, a person in `folder` whose frontmatter
    adds `frontmatter`, writes `relation` to Quay Works, in a vault where Ana Quay already
    `x.treats` Quay Works; None when the write passes the barrier."""
    with library_scope():
        relations = relation_registry.load_registry(vault)

        def entity(path: str, title: str, kind: str, extra: str = "", body: str = "") -> Any:
            source = (
                f"---\ntitle: {title}\ntype: entity\nentity_type: {kind}\nstatus: active\n{extra}---\n\n"
                f"## Observations\n\n- [fact] {title} exists.\n{body}"
            )
            return semantic_contract.build_page_state(
                vault, f"{path}.md", source, relation_registry=relations,
                language_registry=semantic_language_registry.core_registry(), review_fingerprint="review-v1",
            )

        def corpus(*states: Any) -> Any:
            return semantic_contract.SemanticCorpusContext.from_states(
                vault, states, registry=relations,
                identity_census=semantic_contract.StableIdentityCensus(
                    tuple(semantic_contract.StableIdentityEntry(state.path, None) for state in states)
                ),
            )

        works = entity(WORKS, "Quay Works", "organization")
        ana = entity(f"{PEOPLE}/ana-quay", "Ana Quay", "person",
                     body=f"\n## Relations\n\n- x.treats [[{WORKS}]]\n")
        cy = entity(f"{folder}/cy-dock", "Cy Dock", "person", frontmatter,
                    f"\n## Relations\n\n- {relation} [[{WORKS}]]\n")
        verdict = relation_barrier.evaluate(
            cy, corpus(cy, ana, works), prior=None, prior_corpus=corpus(ana, works), operation="create"
        )
    refusal = verdict.refusal
    assert refusal is None or isinstance(refusal, relation_barrier.Refusal)
    return None if refusal is None else [option["key"] for option in refusal.options]


@pytest.mark.parametrize("frontmatter", ["topics: [dentistry]\n", "project: smile-ops\n"], ids=["topics", "project"])
def test_a_relation_tied_to_a_parent_domain_leads_the_menu_on_a_dentistry_page(world: Path, frontmatter: str) -> None:
    """A tie read only from the page's own domain would leave `x.treats` first: the tie names the parent `health`."""
    _menu_world(world)

    assert _menu(world, frontmatter)[:2] == ["x.prescribes", "x.treats"]


def test_a_tie_leaves_the_menu_order_of_a_page_outside_its_domain_alone(world: Path) -> None:
    """A tie that ranked every page, or any page with a domain, would put `x.prescribes` first here."""
    _menu_world(world)

    assert _menu(world, "topics: [finance]\n")[:2] == ["x.treats", "x.prescribes"]
    assert _menu(world, "topics: [finance]\n", "x.prescribes") is None


def test_a_folder_carrier_leaves_the_menu_order_of_a_page_with_no_domain_alone(world: Path) -> None:
    """A menu that read folder carriers as page domains would put the tied `x.prescribes` first here."""
    _menu_world(world)
    clinic = topic_carriers.fold_folder(CLINIC)
    # The carrier is one a save admits, and it reaches the page as the context catalogue files it.
    assert topic_carriers.protection(topic_carriers.protected_folders(world), clinic) is None
    assert context_catalogue.folder_reaches(clinic, f"{KB}/{CLINIC}/cy-dock.md")

    assert _menu(world, "", folder=f"{KB}/{CLINIC}")[:2] == ["x.treats", "x.prescribes"]


@pytest.mark.parametrize("bound", [False, True], ids=["owner-reader", "store-thread"])
def test_domain_ties_add_no_store_statement_to_the_relation_menu(
    store_menu_vault: Path, bound: bool,  # noqa: F811
) -> None:
    """Use the same registry read for cold, warm and already-held menu inputs."""
    root = store_menu_vault
    with library_scope():
        _world(root)
        _menu_world(root)
        project_path = project_keys.registry_relpath()
        project_registry = "projects:\n  declared-clinic: {folder: Clinic, domain: dentistry}\n"
        _write(root, project_path, project_registry)
        assert migrate_apply(root) == 0
        topicless = SimpleNamespace(rel_path=f"{KB}/Notes/topicless.md", frontmatter={})
        explicit = SimpleNamespace(rel_path=f"{KB}/Notes/explicit.md", frontmatter={"topics": ["dentistry"]})
        project = SimpleNamespace(rel_path=f"{KB}/Notes/project.md", frontmatter={"project": "smile-ops"})
        declared = SimpleNamespace(rel_path=f"{KB}/Notes/declared.md", page_type="entity",
                                   frontmatter={"entity_type": "person", "project": "declared-clinic"})
        target = SimpleNamespace(rel_path=f"{KB}/Notes/target.md", page_type="entity",
                                 frontmatter={"entity_type": "organization"})
        candidate = {"relation_type": relation_registry.generic_relation_key()}

        def observe(work, *, held: bool = False) -> int:
            statements = []
            with store_read.request_snapshot(root), store_read.snapshot(root) as snapshot:
                if held:
                    tuple(snapshot.page_sources())
                snapshot.connection.set_trace_callback(statements.append)
                try:
                    work()
                finally:
                    snapshot.connection.set_trace_callback(None)
            # Count reads, without pinning the shape or the names in the batched SQL.
            return sum(statement.lstrip().upper().startswith(("SELECT ", "WITH ")) for statement in statements)

        def relation_only() -> None:
            # The existing ranked menu reads both kinds of registry and the endpoint note type.
            found = relation_registry.load_admitted(root)
            assert found is not None and "x.prescribes" in found.extensions
            assert semantic_contract.entity_type_registry(root).resolve("person") is not None
            assert note_types.Basis(root).resolve("entity").note_type is not None

        def relation_and_ties() -> None:
            menu = relation_queue.RelationFit(root)
            options = [option["key"] for option in menu.options(candidate, source_page=declared, target_page=target)]
            assert options.index("x.prescribes") < options.index("x.treats")
            assert "x.prescribes" in menu.registry(topicless).extensions
            assert not menu.ties(topicless)
            project_ties = menu.ties(project)
            assert {"x.prescribes", "mentions"} <= project_ties
            assert project_ties == menu.ties(explicit)
            assert project_ties == menu.ties(declared)

        with store_thread(root) if bound else nullcontext():
            def measure(work, *, held: bool = False) -> int:
                if bound:
                    server = runtime._SERVERS[root.resolve()]
                    return server.call(lambda: observe(work, held=held), read_only=True, wake_maintenance=False)
                return observe(work, held=held)

            registry.invalidate(root)
            cold_baseline, warm_baseline = measure(relation_only), measure(relation_only)
            registry.invalidate(root)
            assert measure(relation_and_ties) <= cold_baseline
            assert measure(relation_and_ties) <= warm_baseline
            assert measure(relation_and_ties, held=True) == 0
            if bound:
                # The next request must see a store commit even when the previous project map was warm.
                changed = project_registry.replace("dentistry", "finance").encode()
                commit(root, puts=(store_write.PagePut(project_path, changed),))

                def read_changed_project() -> None:
                    menu = relation_queue.RelationFit(root)
                    options = menu.options(candidate, source_page=declared, target_page=target)
                    assert {"x.prescribes", "x.treats"} <= {option["key"] for option in options}
                    assert not menu.ties(declared)
                    assert {"x.prescribes", "mentions"} <= menu.ties(project)

                mixed_baseline = measure(relation_only)
                # After a commit, the first schema path a request names checks the vault's layout record:
                # one point read that the registry-only baseline does not make.
                assert measure(read_changed_project) <= mixed_baseline + 1


def test_a_refused_page_scope_does_not_keep_its_selection(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a kept refusal whose traceback holds the selection, and one that a second read answers differently."""
    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise registry.RegistryError("REGISTRY_UNAVAILABLE: invented")

    monkeypatch.setattr(instances, "page_scope", refuse)
    gc.disable()
    try:
        selection = vocabulary_topics.PageTieSelection(vault, "relation-types")
        for _ in range(2):
            with pytest.raises(registry.RegistryError, match="REGISTRY_UNAVAILABLE: invented"):
                selection.scope("Knowledge Base/Notes/Insights/invented.md", {})
        left = weakref.ref(selection)
        del selection
        assert left() is None
    finally:
        gc.enable()
