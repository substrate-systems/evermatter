"""A domain the owner quieted changes what the assistant does in that subject, and nowhere else.

The domain rows are the owner's registry overlay, written the way the registry stores them; the
callers (capture sweep, records disposition, workflow contract) and the save reply are real code.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_governance_egress import write_rule, write_scope
from test_vocabulary_registries import _served as served_over_mcp
from test_workflow_contracts import _proposal, _write_contract

from evermatter import (
    capture_scopes,
    capture_sweep,
    envelope,
    project_keys,
    prominence,
    source_taxonomy,
)
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

HEALTH_ADVISORY = {"health": {"label": "Health", "proactive_capture": "advisory"}}


def write_domains(vault: Path, **rows: dict) -> None:
    """Replace the vault's domain overlay with `rows`, as the owner's registry file holds them."""
    path = source_taxonomy.registry_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"domains": rows}), encoding="utf-8")
    source_taxonomy.clear_cache()


@pytest.fixture
def served(vault, tmp_path, monkeypatch):
    """The fixture vault under the owner, with a vault-wide saving value of `silent` and no hooks or surface set."""
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "machine.json"))
    for key in ("EVERMATTER_PROMINENCE", "EVERMATTER_SURFACE", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(key, raising=False)
    envelope.set_disposition("proactive_capture", "silent")
    with request_scope(owner_principal()):
        yield vault


def test_a_child_domain_follows_its_parent_and_its_own_value_beats_the_parent(served) -> None:
    """A subdomain that ignores its parent saves a health sub-topic without asking; one that always follows loses a deliberate exception."""
    write_domains(
        served,
        **HEALTH_ADVISORY,
        therapy={"label": "Therapy", "parent": "health"},
        fitness={"label": "Fitness", "parent": "health", "proactive_capture": "silent"},
    )

    assert capture_scopes.value_for(served, ["therapy"]) == "advisory"
    assert capture_scopes.value_for(served, ["fitness"]) == "silent"


def test_the_lowest_value_across_a_pages_domains_wins(served) -> None:
    """A note about health and travel must not save freely because travel is unquieted."""
    write_domains(served, **HEALTH_ADVISORY, finance={"label": "Finance", "proactive_capture": "off"})

    assert capture_scopes.value_for(served, ["health", "travel"]) == "advisory"
    assert capture_scopes.value_for(served, ["health", "finance"]) == "off"
    assert capture_scopes.value_for(served, ["travel"]) == "silent"


def test_a_deprecated_key_takes_its_replacements_value(served) -> None:
    """A page still tagged with a retired spelling must stay as quiet as the domain that replaced it."""
    write_domains(
        served, **HEALTH_ADVISORY, wellness={"label": "Wellness", "status": "deprecated", "replaced_by": "health"}
    )

    assert capture_scopes.value_for(served, ["wellness"]) == "advisory"


def test_a_value_left_on_a_deprecated_entry_is_not_in_force(served) -> None:
    """Deprecating a domain must not leave its old restriction applying under a name the owner retired."""
    write_domains(
        served,
        legacy={"label": "Legacy", "status": "deprecated", "replaced_by": "travel", "proactive_capture": "off"},
    )

    assert capture_scopes.value_for(served, ["legacy"]) == "silent"
    (listed,) = capture_scopes.domain_values(served)
    assert (listed.key, listed.state, listed.replaced_by) == ("legacy", capture_scopes.DEPRECATED, "travel")
    assert capture_scopes.block(served) is None


def test_a_value_above_the_vault_wide_one_lowers_nothing(served) -> None:
    """A domain set to `silent` under a vault that asks first must not grant saving the vault withholds."""
    envelope.set_disposition("proactive_capture", "advisory")
    write_domains(served, travel={"label": "Travel", "proactive_capture": "silent"})

    assert capture_scopes.value_for(served, ["travel"]) == "advisory"
    (listed,) = capture_scopes.domain_values(served)
    assert listed.state == capture_scopes.RAISES
    assert capture_scopes.block(served) is None


def test_involvement_off_stops_every_domain_value(served, monkeypatch) -> None:
    """A person who switched Evermatter off must not hear about saving settings, nor get a different value from one."""
    write_domains(served, **HEALTH_ADVISORY)
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "off")
    envelope.set_disposition("proactive_capture", "silent")

    assert capture_scopes.value_for(served, ["health"]) == "silent"
    assert capture_scopes.block(served) is None


def test_a_page_takes_domains_from_its_topics_and_its_projects_declared_domains(served) -> None:
    """A note filed under a clinic project, with no topics, is still a health note: the project declares it."""
    write_domains(served, **HEALTH_ADVISORY)
    registry = served / project_keys.registry_relpath(served)
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        "projects:\n  clinic:\n    folder: Clinic\n    category: care\n    domain: health\n", encoding="utf-8"
    )

    assert capture_scopes.value_for_page(served, {"topics": ["health"]}) == "advisory"
    assert capture_scopes.value_for_page(served, {"project": "clinic"}) == "advisory"
    assert capture_scopes.value_for_page(served, {"topics": ["travel"]}) == "silent"


def test_a_registry_that_cannot_be_read_asks_first_instead_of_saving_freely(served, monkeypatch) -> None:
    """A failed read of the owner's values must not fall back to the vault-wide `silent` the owner may have lowered."""
    write_domains(served, **HEALTH_ADVISORY)

    def broken(*_args, **_kwargs):
        raise OSError("registry unreadable")

    monkeypatch.setattr(source_taxonomy, "load_taxonomy", broken)

    assert capture_scopes.value_for(served, ["travel"]) == "advisory"


def test_the_sweep_withholds_an_advisory_for_an_off_domain_and_keeps_it_elsewhere(served) -> None:
    """A page about a domain the owner set to `off` must not raise a capture advisory; an unquieted page still does."""
    write_domains(served, finance={"label": "Finance", "proactive_capture": "off"})
    quiet = SimpleNamespace(frontmatter={"topics": ["finance"]})
    open_ = SimpleNamespace(frontmatter={"topics": ["travel"]})

    assert capture_sweep._proactive_capture_permitted(served, quiet) is False
    assert capture_sweep._proactive_capture_permitted(served, open_) is True


def test_a_referent_prompt_never_offers_more_than_the_page_domain_allowed(served) -> None:
    """A replayed receipt must keep the page's ask-first guidance even when the vault-wide value is higher."""
    assert capture_sweep.referents_guidance() == capture_sweep.REFERENTS_GUIDANCE
    assert "offer the save in one line and stop" in capture_sweep.referents_guidance("advisory")
    assert capture_sweep.referents_guidance("off") is None


def test_the_workflow_ceiling_withholds_proactive_capture_only_for_a_lowered_domain(served) -> None:
    """A contract in a quieted domain must not tell the agent to file proactively; one elsewhere keeps its permission."""
    write_domains(served, **HEALTH_ADVISORY)
    granted = prominence.effective_capture({"durable_intent": "proactive", "observed_outcomes": "proactive"}, "maximal")

    quiet = capture_scopes.cap_effective_capture(served, {"domain": ("known", "health")}, granted)
    open_ = capture_scopes.cap_effective_capture(served, {"domain": ("known", "travel")}, granted)

    assert all(not rule["proactive_permitted"] and rule["proactive_requires"] == [] for rule in quiet.values())
    assert all(rule["explicit_user_request_permitted"] for rule in quiet.values())
    assert open_ == granted


def test_the_activation_block_names_each_lowered_domain_and_keeps_to_its_bound(served) -> None:
    """Forty quieted domains must not crowd the policy out of a hook's context; the block says what it left out."""
    write_domains(
        served,
        **{f"subject-{n:02d}": {"label": f"Subject number {n:02d}", "proactive_capture": "advisory"} for n in range(40)},
    )

    say = capture_scopes.block(served)["say"]

    assert len(say) <= capture_scopes.BLOCK_MAX_CHARS
    assert say.startswith("Subject number 00: ask first. ")
    assert re.search(r"\d+ more not shown: call memory_settings\.$", say)


def _withhold(vault: Path, relative: Path) -> RequestPrincipal:
    """Hide one registry file from an external reader, and return that reader."""
    write_scope(vault, paths=relative.as_posix())
    write_rule(vault, ceiling=0)
    return RequestPrincipal(audience_id="external", surface="mcp")


def test_the_save_line_names_a_domain_only_as_far_as_the_callers_view_admits(served) -> None:
    """A reader who may not open the domain registry must not learn from a save reply which subject the owner quieted."""
    write_domains(served, **HEALTH_ADVISORY)
    page = {"topics": ["health"]}
    hidden_from = _withhold(served, source_taxonomy.registry_path(served).relative_to(served))

    named = capture_scopes.diagnostic(served, page)
    with request_scope(hidden_from):
        neutral = capture_scopes.diagnostic(served, page)

    assert named["domains"] == ["health"] and "health" in named["say"].lower()
    assert neutral["domains"] == [] and "health" not in neutral["say"].lower()
    assert neutral["value"] == "advisory"


def test_a_project_declared_domain_is_named_only_to_a_caller_who_may_read_the_project_registry(served) -> None:
    """A project's declared domain comes from a second registry: reading the first must not name it."""
    write_domains(served, **HEALTH_ADVISORY)
    registry = served / project_keys.registry_relpath(served)
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        "projects:\n  clinic:\n    folder: Clinic\n    category: care\n    domain: health\n", encoding="utf-8"
    )
    reader = _withhold(served, registry.relative_to(served))

    with request_scope(reader):
        by_project = capture_scopes.diagnostic(served, {"project": "clinic"})
        by_topic = capture_scopes.diagnostic(served, {"topics": ["health"]})

    assert by_project["domains"] == []
    assert by_topic["domains"] == ["health"]


def test_a_page_in_no_lowered_domain_has_no_save_line(served) -> None:
    """Every save reply would carry a line about a setting that did nothing, if an unrelated page got one."""
    write_domains(served, **HEALTH_ADVISORY)

    assert capture_scopes.diagnostic(served, {"topics": ["travel"]}) is None


def test_an_agents_vocabulary_save_cannot_set_a_domains_saving_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent that lowers or raises a domain on its own would change the owner's saving setting unasked."""
    vault, call = served_over_mcp(tmp_path, monkeypatch)
    current = call("schema_memory", {"subject": "domains", "operation": "inspect"})
    proposal = {"upsert": {"health": {"attributes": {"proactive_capture": "silent"}}}}
    arguments = {"subject": "domains", "proposal": proposal}

    proposed = call("schema_memory", {**arguments, "operation": "propose"})
    saved = call("schema_memory", {
        **arguments, "operation": "save", "expected_hash": current["content_hash"], "why": "Let health save freely.",
    })

    for refused in (proposed, saved):
        assert "OWNER_SETTING_ONLY" in str(refused) and "memory_settings" in str(refused)
    assert capture_scopes.domain_values(vault) == ()


def test_a_workflow_contract_resolved_in_a_lowered_domain_withholds_proactive_capture(served) -> None:
    """A contract that says 'capture proactively' must not tell the agent so in a subject the owner asked it to ask first about."""
    from evermatter import commands

    _write_contract(served, _proposal(), "software-delivery.md")
    context = {"project": "example-project", "domain": "software", "activity": "implementation"}

    def resolved() -> dict:
        reply = commands.op_schema_memory(served, subject="workflow-contracts", operation="resolve", context=context)
        assert reply["resolved"], reply
        return reply["effective_capture"]

    before = resolved()
    write_domains(served, software={"label": "Software", "proactive_capture": "advisory"})
    after = resolved()

    assert any(rule["proactive_permitted"] for rule in before.values()), "the contract grants proactive capture first"
    assert all(not rule["proactive_permitted"] and rule["proactive_requires"] == [] for rule in after.values())
    assert all(after[kind]["explicit_user_request_permitted"] == rule["explicit_user_request_permitted"] for kind, rule in before.items())


def test_a_page_in_many_lowered_domains_names_a_few_and_counts_the_rest(served) -> None:
    """The line rides every save reply, so a page tagged with many quieted subjects must not grow it without bound."""
    keys = [f"subject-{n}" for n in range(7)]
    write_domains(served, **{key: {"label": key, "proactive_capture": "advisory"} for key in keys})

    line = capture_scopes.diagnostic(served, {"topics": keys})

    assert len(line["domains"]) == capture_scopes.MAX_NAMED_DOMAINS
    assert "and 2 more" in line["say"] and len(line["say"]) < 400
