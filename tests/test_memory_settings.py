"""The plain `memory_settings` tool: show, change, reset, the session guard and the moved door operations."""

from __future__ import annotations

import pytest

from evermatter import (
    commands,
    memory_settings,
    prominence_preferences,
    public_surface,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import RequestPrincipal, request_scope


@pytest.fixture
def vault(tmp_path, monkeypatch):
    from evermatter.init import init_vault

    vault = tmp_path / "cell"
    init_vault(vault)
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "machine.json"))
    for key in ("EVERMATTER_PROMINENCE", "EVERMATTER_SURFACE", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(key, raising=False)
    return vault


@pytest.fixture
def principal():
    return RequestPrincipal("principal:alice", surface="mcp")


@pytest.fixture(autouse=True)
def shown_guard():
    memory_settings._SHOWN.clear()
    yield
    memory_settings._SHOWN.clear()


def _command():
    found = next((c for c in commands.PRODUCT_COMMANDS if c.name == "memory_settings"), None)
    assert found is not None, "the agent surface needs the plain settings command"
    return found


def _invoke(vault, **kwargs):
    """Dispatch like the MCP seam: the implicit retry scope reaches writes only."""
    command = _command()
    implicit = (
        "test-session"
        if not commands.invocation_is_read_only(command, kwargs)
        else None
    )
    return writer_lease.invoke_command(
        command, vault, implicit_idempotency_scope=implicit, **kwargs
    )


def _setting(show, name):
    return next(item for item in show["settings"] if item["name"] == name)


def test_the_surface_lists_memory_settings_and_drops_the_five_operations():
    surface = public_surface.public_surface()
    assert "memory_settings" in surface.tools
    moved = {"settings.inspect", "settings.set", "settings.clear",
             "review.set_family", "review.set_envelope"}
    for door, operations in surface.doors.items():
        assert moved.isdisjoint(operations), (door, moved & set(operations))


def test_a_bare_call_shows_the_settings_and_the_state(principal, vault):
    with request_scope(principal):
        show = _invoke(vault)
    assert show["user_summary"]
    names = [item["name"] for item in show["settings"]]
    assert names == [
        "involvement", "notices", "saving_without_asking",
        "link_suggestions", "structure_suggestions", "time_zone",
    ]
    involvement = _setting(show, "involvement")
    assert involvement["value"] in memory_settings.INVOLVEMENT_MEANING
    assert involvement["meaning"] == memory_settings.INVOLVEMENT_MEANING[involvement["value"]]
    assert involvement["choices"] == memory_settings.INVOLVEMENT_MEANING
    assert involvement["applies"] in memory_settings.CONTEXTS
    assert _setting(show, "notices")["choices"] == memory_settings.NOTICE_MEANING
    saving = _setting(show, "saving_without_asking")
    assert saving["choices"] == memory_settings.SAVING_WITHOUT_ASKING_MEANING
    assert _setting(show, "link_suggestions")["choices"] == memory_settings.LINK_SUGGESTIONS_MEANING
    assert (
        _setting(show, "structure_suggestions")["choices"]
        == memory_settings.STRUCTURE_SUGGESTIONS_MEANING
    )
    assert isinstance(show["state"], list)
    serialized = str(show)
    assert "revision" not in serialized and "receipt" not in serialized


def test_an_involvement_change_applies_and_replies_with_the_show(principal, vault):
    with request_scope(principal):
        reply = _invoke(vault, change={"involvement": "light"})
    assert _setting(reply, "involvement")["value"] == "light"
    assert reply["replaced"]["involvement"] != "light"
    with request_scope(principal):
        assert prominence_preferences.inspect(vault)["stored"] == "light"


def test_a_notice_change_records_the_intentional_reason_and_the_why(principal, vault):
    import evermatter.review_state as review_state

    with request_scope(principal):
        reply = _invoke(vault, change={"notices": {"activation-naming": "quiet"}}, why="too noisy")
    assert _setting(reply, "notices")["value"]["activation-naming"] == "quiet"
    record = review_state.ReviewStateStore(vault).load()["dispositions"]["activation-naming"]
    assert record["disposition"] == "quiet"
    assert record["reason"] == "intentional"
    assert record["why"] == "intentional: too noisy"


def test_a_notice_change_to_an_unregistered_family_is_refused(principal, vault):
    with request_scope(principal):
        with pytest.raises(OpError) as error:
            _invoke(vault, change={"notices": {"no-such-family": "quiet"}})
    assert error.value.code == "INVALID_SETTINGS_ARGUMENTS"


def test_change_and_reset_together_are_refused(principal, vault):
    with request_scope(principal):
        with pytest.raises(OpError) as error:
            _invoke(vault, change={"involvement": "off"}, reset=["notices"])
    assert error.value.code == "INVALID_SETTINGS_ARGUMENTS"
    assert "separately" in error.value.message
    with request_scope(principal):
        assert prominence_preferences.inspect(vault)["stored"] is None


def test_an_empty_reset_with_a_why_is_the_show_refusal_not_the_reset_refusal(principal, vault):
    with request_scope(principal):
        with pytest.raises(OpError) as error:
            _invoke(vault, reset=[], why="x")
    assert error.value.code == "INVALID_SETTINGS_ARGUMENTS"
    assert "not a show" in error.value.message


def test_a_coding_client_is_told_what_the_nudge_hooks_read_and_a_chat_client_is_not(
    principal, vault, monkeypatch
):
    with request_scope(principal):
        coding = _invoke(vault, change={"involvement": "light"})
    assert "saved level" in coding["hook_cadence"]["reads"]
    monkeypatch.setenv("EVERMATTER_SURFACE", "claude-ai")
    with request_scope(principal):
        conversation = _invoke(vault, change={"involvement": "off"})
    assert "hook_cadence" not in conversation


def test_a_stale_change_is_refused_with_the_current_values_and_a_retry(principal, vault, monkeypatch):
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-a")
    with request_scope(principal):
        _invoke(vault)  # the show this session's guard records
        stored = prominence_preferences.inspect(vault)["revision"]
        prominence_preferences.set_preference(vault, "balanced", stored)
        with pytest.raises(OpError) as error:
            _invoke(vault, change={"involvement": "maximal"})
    assert error.value.code == "SETTINGS_STALE"
    assert "balanced" in error.value.message
    assert error.value.details["retry_call"] == {"change": {"involvement": "maximal"}}
    assert error.value.details["retry_same"] is True
    # Nothing changed, and the refusal's own show re-armed the guard.
    with request_scope(principal):
        assert prominence_preferences.inspect(vault)["stored"] == "balanced"
        reply = _invoke(vault, change={"involvement": "maximal"})
    assert _setting(reply, "involvement")["value"] == "maximal"


def test_a_show_after_a_change_inside_the_retry_window_runs_live(principal, vault, monkeypatch):
    """Show, change, show in one second: the second show reports the new value."""
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-r")
    with request_scope(principal):
        _invoke(vault)
        _invoke(vault, change={"involvement": "light"})
        second = _invoke(vault)
    assert _setting(second, "involvement")["value"] == "light"


def test_two_identical_shows_both_run_the_leaf(principal, vault, monkeypatch):
    """A show is a read: no implicit retry scope, so nothing replays the first reply."""
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-s")
    fingerprints = []
    real = memory_settings._fingerprint

    def counted(vault_root):
        fingerprints.append(real(vault_root))
        return fingerprints[-1]

    monkeypatch.setattr(memory_settings, "_fingerprint", counted)
    with request_scope(principal):
        _invoke(vault)
        _invoke(vault)
    assert len(fingerprints) == 2


def test_an_identical_change_inside_the_retry_window_applies_once(principal, vault, monkeypatch):
    """A change stays a write: its identical retry replays the stored terminal."""
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-t")
    writes = []
    real = prominence_preferences.set_preference

    def counted(*args, **kwargs):
        writes.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(prominence_preferences, "set_preference", counted)
    with request_scope(principal):
        first = _invoke(vault, change={"involvement": "light"})
        second = _invoke(vault, change={"involvement": "light"})
    assert len(writes) == 1
    assert second == {**first, "replayed": True}


def test_a_change_without_an_earlier_show_applies_and_reports_what_it_replaced(principal, vault, monkeypatch):
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-b")
    with request_scope(principal):
        prominence_preferences.set_preference(vault, "off", prominence_preferences.inspect(vault)["revision"])
        reply = _invoke(vault, change={"involvement": "light"})
    assert _setting(reply, "involvement")["value"] == "light"
    assert reply["replaced"]["involvement"] == "off"


def test_a_reset_returns_a_context_to_its_default(principal, vault, monkeypatch):
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-c")
    with request_scope(principal):
        revision = prominence_preferences.inspect(vault)["revision"]
        prominence_preferences.set_preference(vault, "light", revision)
        revision = prominence_preferences.inspect(vault)["revision"]
        prominence_preferences.set_preference(vault, "maximal", revision, context="coding")
        reply = _invoke(vault, reset=["involvement"], context="coding")
        contexts = prominence_preferences.inspect(vault)["contexts"]
    assert "coding" not in contexts
    assert _setting(reply, "involvement")["value"] == "light"
    assert reply["replaced"]["involvement"] == "maximal"


def test_saving_without_asking_change_and_reset(principal, vault):
    from evermatter import envelope

    with request_scope(principal):
        reply = _invoke(vault, change={"saving_without_asking": "advisory"})
    assert _setting(reply, "saving_without_asking")["value"] == "advisory"
    assert envelope.resolved()["classes"]["proactive_capture"]["disposition"] == "advisory"
    with request_scope(principal):
        reply = _invoke(vault, reset=["saving_without_asking"])
    assert _setting(reply, "saving_without_asking")["value"] != "advisory"
    with request_scope(principal):
        with pytest.raises(OpError):
            _invoke(vault, change={"saving_without_asking": "telepathic"})


ENVELOPE_SETTINGS = ("saving_without_asking", "link_suggestions", "structure_suggestions")


def test_each_envelope_setting_says_what_it_follows_and_a_reset_hands_it_back_to_involvement(principal, vault):
    with request_scope(principal):
        shown = _invoke(vault)
        overridden = _invoke(vault, change={"saving_without_asking": "advisory"})
        reset = _invoke(vault, reset=["saving_without_asking"])

    def follows(reply):
        return {name: _setting(reply, name)["follows"] for name in ENVELOPE_SETTINGS}

    assert follows(shown) == dict.fromkeys(ENVELOPE_SETTINGS, "involvement")
    assert follows(overridden) == {**follows(shown), "saving_without_asking": "your setting"}
    assert follows(reset) == follows(shown)


def test_each_involvement_choice_says_what_it_changes_for_the_settings_that_follow_it(principal, vault):
    from evermatter import prominence

    with request_scope(principal):
        shown = _invoke(vault)
        overridden = _invoke(vault, change={"link_suggestions": "off"})

    effects = _setting(shown, "involvement")["choice_effects"]
    assert set(effects) == set(memory_settings.INVOLVEMENT_MEANING)
    assert effects["maximal"]["summary"] == prominence.CONTRACTS["maximal"].summary
    assert effects["off"]["settings"]["link_suggestions"] == memory_settings.LINK_SUGGESTIONS_MEANING["off"]
    assert effects["light"]["settings"]["saving_without_asking"] == memory_settings.SAVING_WITHOUT_ASKING_MEANING["off"]
    assert effects["balanced"]["settings"]["saving_without_asking"] == memory_settings.SAVING_WITHOUT_ASKING_MEANING["silent"]
    # A setting the person set themselves does not move with the level, so the level does not claim it.
    assert "link_suggestions" not in _setting(overridden, "involvement")["choice_effects"]["off"]["settings"]


@pytest.mark.parametrize(
    "door,operation,arguments,retry_call",
    [
        ("inspect_memory", "settings.inspect", {}, {}),
        ("manage_memory", "settings.set",
         {"prominence": "light", "context": "coding"},
         {"change": {"involvement": "light"}, "context": "coding"}),
        ("manage_memory", "settings.clear",
         {"context": "coding"},
         {"reset": ["involvement"], "context": "coding"}),
        ("manage_memory", "review.set_family",
         {"ref": "exomem://review/family/activation-naming", "action": "quiet", "why": "x"},
         {"change": {"notices": {"activation-naming": "quiet"}}, "why": "x"}),
        ("manage_memory", "review.set_envelope",
         {"ref": "exomem://envelope/proactive_capture", "action": "advisory"},
         {"change": {"saving_without_asking": "advisory"}}),
        ("manage_memory", "review.set_envelope",
         {"ref": "exomem://envelope/proactive_capture", "action": "reset"},
         {"reset": ["saving_without_asking"]}),
        ("manage_memory", "review.set_envelope",
         {"ref": "exomem://envelope/link_acceptance", "action": "advisory"},
         {"change": {"link_suggestions": "advisory"}}),
        ("manage_memory", "review.set_envelope",
         {"ref": "exomem://envelope/structural_suggestions", "action": "reset"},
         {"reset": ["structure_suggestions"]}),
        # A class the tool does not carry retries as a bare memory_settings call.
        ("manage_memory", "review.set_envelope",
         {"ref": "exomem://envelope/disclosure", "action": "silent"},
         {}),
    ],
)
def test_a_moved_operation_refuses_with_a_memory_settings_retry(
    door, operation, arguments, retry_call, vault, principal
):
    surface = public_surface.public_surface()
    with request_scope(principal):
        with pytest.raises(OpError) as error:
            surface.resolve(
                door, {"operation": operation, "arguments": arguments},
                commands.PRODUCT_COMMANDS, strict=True, passthrough=frozenset(),
            )
    moved = error.value
    assert moved.code == "SETTINGS_OPERATION_MOVED"
    assert moved.command is not None and moved.command.name == "memory_settings"
    assert moved.details["retry_call"] == retry_call
    # The retry spells as a memory_settings call on this surface.
    from evermatter import agent_refusal, capabilities

    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="test", tier2_enabled=False,
        product_commands=("memory_settings",), tool_shape="public",
    )
    with capabilities.active_surface(descriptor):
        body = agent_refusal.reply(
            moved.as_public_dict(), moved, command="memory_settings",
            called=moved.arguments, parameters=(), write=door == "manage_memory",
            full=False, envelope={},
        )
    retry = body["error"]["retry"]
    assert retry["tool"] == "memory_settings"
    if retry_call:
        assert retry["arguments"] == retry_call


def test_a_retried_settings_set_seeds_the_guard_with_its_revision(vault, principal, monkeypatch):
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-d")
    surface = public_surface.public_surface()
    revision = "a" * 64
    with request_scope(principal):
        with pytest.raises(OpError):
            surface.resolve(
                "manage_memory",
                {"operation": "settings.set",
                 "arguments": {"prominence": "light", "expected_revision": revision}},
                commands.PRODUCT_COMMANDS, strict=True, passthrough=frozenset(),
            )
    assert memory_settings.shown("session-d") == f"rev:{revision}"


def test_the_moved_refusal_changes_nothing(vault, principal):
    surface = public_surface.public_surface()
    with request_scope(principal):
        before = prominence_preferences.inspect(vault)["revision"]
        with pytest.raises(OpError):
            surface.resolve(
                "manage_memory",
                {"operation": "settings.set", "arguments": {"prominence": "off"}},
                commands.PRODUCT_COMMANDS, strict=True, passthrough=frozenset(),
            )
        assert prominence_preferences.inspect(vault)["revision"] == before


def test_a_notice_change_with_no_why_records_the_person_asked(principal, vault):
    import evermatter.review_state as review_state

    with request_scope(principal):
        _invoke(vault, change={"notices": {"activation-naming": "off"}})
    record = review_state.ReviewStateStore(vault).load()["dispositions"]["activation-naming"]
    assert record["disposition"] == "off"
    assert record["reason"] == "intentional"
    assert record["why"] == "intentional: the person asked"


def test_a_notice_change_keeps_an_existing_reason_code(principal, vault):
    import evermatter.review_state as review_state

    with request_scope(principal):
        _invoke(vault, change={"notices": {"activation-naming": "quiet"}}, why="handled: covered")
    record = review_state.ReviewStateStore(vault).load()["dispositions"]["activation-naming"]
    assert record["reason"] == "handled"
    assert record["why"] == "handled: covered"


def test_link_and_structure_suggestions_change_and_reset(principal, vault):
    from evermatter import envelope

    with request_scope(principal):
        reply = _invoke(
            vault,
            change={"link_suggestions": "advisory", "structure_suggestions": "off"},
        )
    assert _setting(reply, "link_suggestions")["value"] == "advisory"
    assert _setting(reply, "structure_suggestions")["value"] == "off"
    classes = envelope.resolved()["classes"]
    assert classes["link_acceptance"]["disposition"] == "advisory"
    assert classes["structural_suggestions"]["disposition"] == "off"
    with request_scope(principal):
        reply = _invoke(vault, reset=["link_suggestions", "structure_suggestions"])
    classes = envelope.resolved()["classes"]
    assert _setting(reply, "link_suggestions")["value"] == \
        classes["link_acceptance"]["disposition"]
    overrides = envelope.mode.read_config().get(envelope._CONFIG_KEY) or {}
    assert "link_acceptance" not in overrides
    assert "structural_suggestions" not in overrides
    with request_scope(principal):
        with pytest.raises(OpError) as error:
            _invoke(vault, change={"link_suggestions": "silent"})
    assert error.value.code == "INVALID_SETTINGS_ARGUMENTS"


def test_a_reset_of_notices_removes_records_and_restores_shipped_defaults(principal, vault):
    import evermatter.review_state as review_state

    store = review_state.ReviewStateStore(vault)
    store.set_disposition("uncompiled_episode", "normal", why="intentional: raise it")
    store.set_disposition("activation-naming", "quiet", why="intentional: too noisy")
    with request_scope(principal):
        reply = _invoke(vault, reset=["notices"])
    payload = store.load()
    assert payload["dispositions"] == {}
    notices = _setting(reply, "notices")["value"]
    # The shipped default comes back rather than an explicit `normal` record;
    # a family at `normal` simply leaves the map.
    assert notices["uncompiled_episode"] == "off"
    assert "activation-naming" not in notices


def test_a_mixed_change_validates_everything_before_writing_anything(principal, vault):
    import evermatter.review_state as review_state

    with request_scope(principal):
        with pytest.raises(OpError) as error:
            _invoke(
                vault,
                change={"involvement": "light", "notices": {"no-such-family": "quiet"}},
            )
    assert error.value.code == "INVALID_SETTINGS_ARGUMENTS"
    with request_scope(principal):
        assert prominence_preferences.inspect(vault)["stored"] is None
    assert review_state.ReviewStateStore(vault).load()["dispositions"] == {}


def test_an_identity_change_over_a_context_override_says_so(principal, vault, monkeypatch):
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-e")
    monkeypatch.setattr("evermatter.prominence._applied_context", lambda _v: "coding")
    with request_scope(principal):
        revision = prominence_preferences.inspect(vault)["revision"]
        prominence_preferences.set_preference(vault, "maximal", revision, context="coding")
        reply = _invoke(vault, change={"involvement": "light"})
    assert reply["note"] == (
        "Coding keeps its own setting, maximal; pass context to change it there."
    )


def test_a_non_involvement_change_is_stale_checked(principal, vault, monkeypatch):
    from evermatter import envelope

    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-f")
    with request_scope(principal):
        _invoke(vault)
        envelope.set_disposition("link_acceptance", "off")
        with pytest.raises(OpError) as error:
            _invoke(vault, change={"saving_without_asking": "advisory"})
    assert error.value.code == "SETTINGS_STALE"


def test_a_retried_settings_clear_seeds_the_guard_with_its_revision(vault, principal, monkeypatch):
    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-g")
    surface = public_surface.public_surface()
    revision = "b" * 64
    with request_scope(principal):
        with pytest.raises(OpError):
            surface.resolve(
                "manage_memory",
                {"operation": "settings.clear",
                 "arguments": {"expected_revision": revision}},
                commands.PRODUCT_COMMANDS, strict=True, passthrough=frozenset(),
            )
    assert memory_settings.shown("session-g") == f"rev:{revision}"


def test_the_shown_guard_is_bounded():
    for i in range(memory_settings._SHOWN_LIMIT + 20):
        memory_settings.note_shown(f"s-{i}", f"fp-{i}")
    assert len(memory_settings._SHOWN) == memory_settings._SHOWN_LIMIT
    assert "s-0" not in memory_settings._SHOWN
    assert "s-1030" in memory_settings._SHOWN


def test_time_zone_is_saved_for_the_owner_refused_when_unknown_and_removed_by_reset(principal, vault):
    """The agenda reads the owner's day in this zone: a bad name saved would silently shift every day."""
    from evermatter import time_zone_setting

    with request_scope(principal):
        shown = _invoke(vault)
        assert _setting(shown, "time_zone")["value"] is None
        assert time_zone_setting.current(vault).name is None
        with pytest.raises(OpError, match="Europe/Athens"):
            _invoke(vault, change={"time_zone": "Mars/Olympus"})
        assert time_zone_setting.current(vault).name is None
        reply = _invoke(vault, change={"time_zone": "Europe/Athens"})
        assert _setting(reply, "time_zone")["value"] == "Europe/Athens"
        assert time_zone_setting.current(vault).name == "Europe/Athens"
        reply = _invoke(vault, reset=["time_zone"])
        assert _setting(reply, "time_zone")["value"] is None
        assert time_zone_setting.current(vault) == time_zone_setting.Zone(None, "no time zone is set")


def test_a_time_zone_belongs_to_the_identity_that_set_it(vault):
    """A second identity that read the first one's zone would show its own agenda in the wrong day."""
    from evermatter import time_zone_setting

    with request_scope(RequestPrincipal("principal:alice", surface="mcp")):
        time_zone_setting.set_zone(vault, "America/New_York")
    with request_scope(RequestPrincipal("principal:bob", surface="mcp")):
        assert time_zone_setting.current(vault).name is None
    with request_scope(RequestPrincipal("principal:alice", surface="mcp")):
        assert time_zone_setting.current(vault).name == "America/New_York"


# --- A domain's saving value ---------------------------------------------------------------


@pytest.fixture
def owner():
    from evermatter.governance.principal import owner_principal

    return owner_principal()


def _domain_row(show, domain):
    return next((row for row in _setting(show, "saving_without_asking").get("domains", ()) if row["domain"] == domain), None)


def test_a_domain_change_is_kept_on_the_domain_entry_and_a_reset_removes_it(owner, vault):
    """The owner's per-domain value must reach the registry, leave the vault-wide setting alone, and be told back to the agent."""
    from evermatter import source_taxonomy
    from evermatter.vocabulary import registry

    with request_scope(owner):
        wide = _setting(_invoke(vault), "saving_without_asking")["value"]
        reply = _invoke(vault, change={"saving_without_asking": {"value": "advisory", "domain": "health"}})
        shown = _invoke(vault)
        entry = registry.load(source_taxonomy.DOMAIN_SPEC, vault).entries["health"]
        cleared = _invoke(vault, reset=["saving_without_asking"], domain="health")
        shown_after = _invoke(vault)
        after = registry.load(source_taxonomy.DOMAIN_SPEC, vault).entries["health"]

    assert "Saving without asking in health is now advisory" in reply["user_summary"]
    assert "It was unset" in reply["user_summary"], "the sentence names what the change replaced, so it can be undone"
    assert _setting(shown, "saving_without_asking")["value"] == wide
    assert _domain_row(shown, "health")["value"] == "advisory" and _domain_row(shown, "health")["in_force"] is True
    assert entry.attributes["proactive_capture"] == "advisory" and entry.label == "Health"
    assert "is now unset" in cleared["user_summary"] and "It was advisory" in cleared["user_summary"]
    assert _domain_row(shown_after, "health") is None
    assert not after.attributes.get("proactive_capture") and after.label == "Health"


@pytest.mark.parametrize(
    ("call", "code", "names"),
    [
        ({"change": {"saving_without_asking": {"value": "advisory", "domain": "helth"}}}, "UNKNOWN_DOMAIN", "health"),
        ({"change": {"saving_without_asking": {"value": "loud", "domain": "health"}}}, "INVALID_SETTINGS_ARGUMENTS", "off"),
        ({"change": {"saving_without_asking": "advisory"}, "domain": "health"}, "INVALID_SETTINGS_ARGUMENTS", "inside the change"),
        ({"reset": ["notices"], "domain": "health"}, "INVALID_SETTINGS_ARGUMENTS", "alone"),
    ],
    ids=["unknown-domain", "value-outside-the-range", "domain-beside-a-plain-change", "domain-beside-another-reset"],
)
def test_a_domain_change_that_cannot_apply_is_refused_with_what_to_change(owner, vault, call, code, names):
    """A refusal that does not name the closest domains or the right shape leaves the owner guessing at the call."""
    with request_scope(owner):
        with pytest.raises(OpError) as error:
            _invoke(vault, **call)
        shown = _invoke(vault)

    assert error.value.code == code and names in error.value.message
    assert _domain_row(shown, "health") is None


def test_the_show_says_which_values_are_not_in_force_and_why(owner, vault):
    """A value the owner can see but that does nothing must say why, or they think the subject is protected."""
    from test_capture_scopes import write_domains

    from evermatter import envelope

    envelope.set_disposition("proactive_capture", "advisory")
    write_domains(
        vault,
        travel={"label": "Travel", "proactive_capture": "silent"},
        finance={"label": "Finance", "proactive_capture": "off"},
        budgeting={"label": "Budgeting", "parent": "finance", "proactive_capture": "advisory"},
        legacy={"label": "Legacy", "status": "deprecated", "replaced_by": "finance", "proactive_capture": "off"},
        **{"z" * 45: {"label": "Hand edited", "proactive_capture": "off"}},
    )

    with request_scope(owner):
        shown = _invoke(vault)

    assert _domain_row(shown, "travel")["in_force"] is False and "above the vault-wide value" in _domain_row(shown, "travel")["note"]
    assert _domain_row(shown, "budgeting")["in_force"] is False and "finance has a lower value" in _domain_row(shown, "budgeting")["note"]
    assert _domain_row(shown, "legacy")["in_force"] is True and "passes to finance" in _domain_row(shown, "legacy")["note"]
    stranded = _domain_row(shown, "z" * 45)
    assert stranded["in_force"] is False and "no registered domain" in stranded["note"] and "reset saving_without_asking" in stranded["note"]


@pytest.mark.parametrize(
    ("domain", "value", "code", "names"),
    [
        ("legacy", "off", "DOMAIN_DEPRECATED", "finance"),
        ("old-spelling", "off", "DOMAIN_DEPRECATED", "finance"),
        ("travel", "silent", "INVALID_SETTINGS_ARGUMENTS", "vault-wide saving value is advisory"),
    ],
    ids=["deprecated-with-a-value", "deprecated-without-one", "above-the-vault-wide-value"],
)
def test_a_value_that_would_do_nothing_or_sit_on_a_retired_domain_is_refused_at_validation(owner, vault, domain, value, code, names):
    """A change that the show would then mark as not in force must be refused up front, naming where the value belongs."""
    from test_capture_scopes import write_domains

    from evermatter import envelope

    envelope.set_disposition("proactive_capture", "advisory")
    write_domains(
        vault,
        legacy={"label": "Legacy", "status": "deprecated", "replaced_by": "finance", "proactive_capture": "off"},
        **{"old-spelling": {"label": "Old spelling", "status": "deprecated", "replaced_by": "finance"}},
        travel={"label": "Travel"},
    )

    with request_scope(owner):
        with pytest.raises(OpError) as error:
            _invoke(vault, change={"saving_without_asking": {"value": value, "domain": domain}})

    assert error.value.code == code and names in error.value.message


def test_a_value_on_a_deprecated_domain_can_be_reset(owner, vault):
    """A deprecated domain keeps its value in force, so the owner must be able to clear it, not only see it."""
    from test_capture_scopes import write_domains

    from evermatter import capture_scopes

    write_domains(
        vault,
        legacy={"label": "Legacy", "status": "deprecated", "replaced_by": "finance", "proactive_capture": "off"},
        finance={"label": "Finance"},
    )

    with request_scope(owner):
        reply = _invoke(vault, reset=["saving_without_asking"], domain="legacy")

    assert "is now unset" in reply["user_summary"]
    assert capture_scopes.domain_values(vault, with_unresolved=True) == ()


def test_a_value_on_a_key_the_registry_no_longer_resolves_can_be_reset(owner, vault):
    """A stranded value that the view lists but that no tool call can remove leaves the owner with a setting they cannot clear."""
    from test_capture_scopes import write_domains

    from evermatter import capture_scopes

    stranded = "z" * 45
    write_domains(vault, **{stranded: {"label": "Hand edited", "proactive_capture": "off"}}, travel={"label": "Travel"})

    with request_scope(owner):
        reply = _invoke(vault, reset=["saving_without_asking"], domain=stranded)
        shown = _invoke(vault)

    assert "is now unset" in reply["user_summary"] and "It was off" in reply["user_summary"]
    assert _domain_row(shown, stranded) is None
    assert capture_scopes.domain_values(vault, with_unresolved=True) == ()


def test_a_domain_value_changed_elsewhere_makes_a_later_change_stale(owner, vault, monkeypatch):
    """A change decided on an old view must not overwrite a domain value the owner set from another session since."""
    from test_capture_scopes import write_domains

    monkeypatch.setattr("evermatter.command_surface.mcp_session_id", lambda: "session-domain")
    with request_scope(owner):
        _invoke(vault)
        write_domains(vault, health={"label": "Health", "proactive_capture": "off"})
        with pytest.raises(OpError) as error:
            _invoke(vault, change={"saving_without_asking": {"value": "advisory", "domain": "health"}})

    assert error.value.code == "SETTINGS_STALE" and "health is off" in error.value.message
