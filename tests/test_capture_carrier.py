"""The live capture policy rides the activation packet.

Every case drives the real activation path under a real request scope. The saved preference and
the envelope override are set through the product's own writers, and the disposition is compared
with what bootstrap serves for the same caller.
"""

from __future__ import annotations

import asyncio

import pytest
from _public_call import public_call
from test_capture_scopes import HEALTH_ADVISORY, _withhold, write_domains
from test_connector_boundary import configured_boundary as configured_boundary

from evermatter import (
    capture_carrier,
    capture_scopes,
    command_surface,
    commands,
    envelope,
    prominence,
    recall_summary,
    serving_vault,
    source_taxonomy,
    working_set_runtime,
    writer_lease,
)
from evermatter.governance import principal
from evermatter.governance.principal import RequestPrincipal, request_scope
from evermatter.session_oauth import EvermatterSessionAccessToken

TURN = "what do we know about the tidal ledger?"
CALLER = RequestPrincipal("principal:person-a", surface="mcp")
DURABLE_SENTENCE = (
    "Durable includes what they say beside another request: plans, ideas they are only thinking of, "
    "dates, people, preferences, each no firmer than they said it."
)


@pytest.fixture
def served(vault, tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "machine.json"))
    for key in ("EVERMATTER_PROMINENCE", "EVERMATTER_SURFACE", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(key, raising=False)
    yield vault


def _invoke(name: str, vault, **kwargs):
    command = next(c for c in commands.PRODUCT_COMMANDS if c.name == name)
    return writer_lease.invoke_command(command, vault, **kwargs)


def _activate(vault, **kwargs) -> dict:
    return _invoke("activate_context", vault, turn=TURN, session="conversation-a", **kwargs)


def _bootstrap_disposition(vault) -> str:
    served = _invoke("bootstrap", vault, profile="compact")
    return served["engagement"]["envelope"]["classes"]["proactive_capture"]["disposition"]


def _bootstrap_link_acceptance(vault) -> str:
    served = _invoke("bootstrap", vault, profile="compact")
    return served["engagement"]["envelope"]["classes"]["link_acceptance"]["disposition"]


@pytest.mark.parametrize("disposition", envelope.RANGES["proactive_capture"])
def test_the_block_states_the_disposition_that_bootstrap_serves(served, disposition) -> None:
    envelope.set_disposition("proactive_capture", disposition)

    with request_scope(CALLER):
        block = _activate(served)["capture_policy"]
        bootstrapped = _bootstrap_disposition(served)

    assert block["disposition"] == bootstrapped == disposition
    assert block["say"].startswith(f"proactive_capture is {disposition}:")
    assert (disposition == "off") == ("Capture stable preferences" not in block["say"])


@pytest.mark.parametrize("link_acceptance", envelope.RANGES["link_acceptance"])
def test_the_block_states_the_link_acceptance_that_bootstrap_serves(served, link_acceptance) -> None:
    """A vault override of `link_acceptance` must not be read as the level's derived default."""
    envelope.set_disposition("link_acceptance", link_acceptance)

    with request_scope(CALLER):
        block = _activate(served)["capture_policy"]
        bootstrapped = _bootstrap_link_acceptance(served)

    assert block["link_acceptance"] == bootstrapped == link_acceptance
    assert f"link_acceptance is {link_acceptance}: " in block["say"]


def test_a_changed_link_acceptance_is_owed_again_to_a_holder_of_the_old_block(served) -> None:
    with request_scope(CALLER):
        first = _activate(served)
        held = _activate(served, continuity=first["continuity"])
        envelope.set_disposition("link_acceptance", "confirm-shortcut")
        changed = _activate(served, continuity=first["continuity"])

    assert first["capture_policy"]["link_acceptance"] == "advisory"
    assert "capture_policy" not in held
    assert changed["capture_policy"]["link_acceptance"] == "confirm-shortcut"


def test_the_quiet_block_states_no_link_acceptance(served) -> None:
    """Under `off` the block is the meaning alone, so it names no second class."""
    envelope.set_disposition("proactive_capture", "off")
    envelope.set_disposition("link_acceptance", "confirm-shortcut")

    with request_scope(CALLER):
        block = _activate(served)["capture_policy"]

    assert set(block) == {"disposition", "say"}
    assert "link_acceptance" not in block["say"]


@pytest.mark.parametrize("disposition", [d for d in envelope.RANGES["proactive_capture"] if d != "off"])
def test_every_carrying_block_serves_the_full_capture_rule_in_the_dict(served, disposition) -> None:
    """A client with no hook reads the dict itself: `say` is cut to the hook's cap, so the full rule rides its own key."""
    envelope.set_disposition("proactive_capture", disposition)

    with request_scope(CALLER):
        block = _activate(served)["capture_policy"]

    assert block["rules"].strip()
    assert block["rules"] not in block["say"]


def test_the_block_withholds_what_an_unreadable_preference_withholds(served, monkeypatch) -> None:
    from evermatter import prominence_preferences
    from evermatter.cli_ops import OpError

    def unreadable(*args, **kwargs):
        raise OpError("PREFERENCE_STATE_UNAVAILABLE", "preference state is unavailable")

    with request_scope(CALLER):
        monkeypatch.setattr(prominence_preferences, "inspect", unreadable)
        block = _activate(served)["capture_policy"]
        bootstrapped = _bootstrap_disposition(served)

    assert block["disposition"] == bootstrapped == "off"


def test_the_block_is_sent_once_and_sent_again_after_the_token_is_dropped(served) -> None:
    with request_scope(CALLER):
        first = _activate(served)
        held = _activate(served, continuity=first["continuity"])
        compacted = _activate(served)

    assert "capture_policy" in first
    assert "capture_policy" not in held
    assert compacted["capture_policy"] == first["capture_policy"]


@pytest.mark.parametrize("may_write", [True, False])
def test_a_sign_in_that_may_only_read_is_sent_no_rule_for_saving(served, monkeypatch, may_write) -> None:
    write_domains(served, **HEALTH_ADVISORY)
    token = EvermatterSessionAccessToken(token="synthetic", client_id="client-a", scopes=[])
    token._may_write = may_write
    monkeypatch.setattr(principal, "_verified_access_token", lambda: token)
    with request_scope(CALLER):
        packet = _activate(served)
        whole = capture_carrier.with_owed(packet, served, None, purpose=None)

    for reply in (packet, whole):
        assert ("capture_policy" in reply) is may_write
        assert ("capture_scopes" in reply) is may_write


@pytest.mark.parametrize("max_chars", [1500, 6000])
@pytest.mark.parametrize("may_write", [True, False])
def test_the_connector_reply_to_a_reader_names_no_rule_for_saving(served, monkeypatch, may_write, max_chars) -> None:
    write_domains(served, **HEALTH_ADVISORY)
    token = EvermatterSessionAccessToken(token="synthetic", client_id="client-a", scopes=[])
    token._may_write = may_write
    monkeypatch.setattr(principal, "_verified_access_token", lambda: token)
    monkeypatch.setattr(serving_vault, "_BOUND", [served.resolve()])
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    bound = command_surface.bind_vault(command.leaf, served, command=command)
    with request_scope(principal.owner_principal(surface="mcp")):
        reply = bound(turn=TURN, max_chars=max_chars)

    told = {*reply, *(reply.get("omitted") or ())}
    assert ("capture_policy" in told) is may_write
    assert ("capture_scopes" in told) is may_write


def test_a_saved_preference_reaches_the_next_turn_that_holds_a_token(served) -> None:
    with request_scope(CALLER):
        first = _activate(served)
        before = _invoke("configure_memory", served)
        _invoke(
            "configure_memory", served, action="set", prominence="light",
            expected_revision=before["revision"],
        )
        changed = _activate(served, continuity=first["continuity"])

    assert first["capture_policy"]["disposition"] == "silent"
    assert changed["capture_policy"]["disposition"] == "off"


def test_a_full_map_still_delivers_the_block_inside_limit_chars(served) -> None:
    # 2,000 -> 2,200 on 2026-11-09: the block grew by the correction rule; it still fits with the minimum map.
    # 2,200 -> 2,300 on 2026-11-17: the block carries the document-identity rule.
    # Allow for the durable sentence, which counts toward the map's budget.
    # The full capture rule rides under `rules` with its own bound, so it did not move this threshold.
    limit = 2470
    with request_scope(CALLER):
        packet = _activate(served, max_chars=limit)

    assert "capture_policy" in packet
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"] == limit


def test_a_request_too_small_for_the_block_is_not_starved_and_is_owed_it_later(served) -> None:
    with request_scope(CALLER):
        small = _activate(served, max_chars=800)
        later = _activate(served, continuity=small["continuity"])

    assert "capture_policy" not in small
    assert "capture_policy" in later


def test_an_attached_block_is_counted_in_the_packet_budget() -> None:
    block = {"disposition": "silent", "say": "x" * 100}
    packet = {"budget": {"limit_chars": 4000, "used_chars": 1000}}

    capture_carrier.for_packet(packet, capture_carrier.Policy(block, "d", False, capture_carrier.size(block)))

    assert packet["capture_policy"] == block
    assert packet["budget"]["used_chars"] == 1000 + capture_carrier.size(block)


def test_the_full_rule_is_attached_but_not_counted_in_the_packet_budget() -> None:
    """`rules` has its own bound: a longer rule text must not shrink the map that shares the request."""
    block = {"disposition": "silent", "say": "x" * 100, "rules": "y" * 5000}
    packet = {"budget": {"limit_chars": 4000, "used_chars": 1000}}

    capture_carrier.for_packet(packet, capture_carrier.Policy(block, "d", False, capture_carrier.size(block)))

    assert packet["capture_policy"] == block
    assert packet["budget"]["used_chars"] == 1000 + capture_carrier.size({"disposition": "silent", "say": "x" * 100})


def test_a_block_that_would_overflow_the_packet_is_left_off_and_uncounted() -> None:
    block = {"disposition": "silent", "say": "x" * 100}
    packet = {"budget": {"limit_chars": 1000, "used_chars": 990}}

    capture_carrier.for_packet(packet, capture_carrier.Policy(block, "d", False, capture_carrier.size(block)))

    assert "capture_policy" not in packet
    assert packet["budget"]["used_chars"] == 990


def test_stamping_a_token_keeps_what_the_token_already_says() -> None:
    """The digest joins the signed thread and refs; it does not replace or invalidate them."""
    token = working_set_runtime.encode_continuity(
        identity="index-a", roles_hash="r", conventions_hash="c", generation=3, refs=["a.md"], roles=["anchor"],
        minted_ns=10, thread="thread-a", thread_ns=5, salt="salt",
    )

    stamped = working_set_runtime.with_capture_policy(token, "digest-a")

    assert working_set_runtime.decode_continuity(stamped) == {
        **working_set_runtime.decode_continuity(token),
        "capture_policy": "digest-a",
    }
    assert working_set_runtime.decode_continuity(token).get("mac")


def test_stateless_http_sends_the_block_once_per_token_and_again_after_a_change(
    configured_boundary, served, monkeypatch
) -> None:
    """Over the shipped transport every request is a fresh session, so only the echoed token can say what was sent."""
    from starlette.testclient import TestClient
    from test_connector_boundary import ISSUER

    from evermatter import server, server_auth, state_migration
    from evermatter.auth_sessions import SessionIdentity

    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    for name, value in {
        "GITHUB_CLIENT_ID": "fixture-client",
        "GITHUB_CLIENT_SECRET": "fixture-secret",
        "EVERMATTER_GITHUB_USERNAME": "fixture-owner",
        "EVERMATTER_JWT_SIGNING_KEY": "temporary-boundary-signing-root",
        "EVERMATTER_UPLOAD_TOKEN": "temporary-boundary-transfer-secret",
        "EVERMATTER_VAULT_PATH": str(served),
    }.items():
        monkeypatch.setenv(name, value)
    authority = server_auth.build_session_authority(base_url=ISSUER)
    bearer, _record = asyncio.run(
        authority.issue(
            client_id="full", scopes=["exomem:read", "exomem:write"],
            identity=SessionIdentity(github_user_id=4242, github_login="fixture-owner"),
        )
    )
    state_migration.arm_connector_boundary_offline(
        served, authority=state_migration.assert_offline_migration_authority(source="capture carrier test")
    )

    def call(client, name: str, arguments: dict) -> dict:
        name, arguments = public_call(name, arguments)
        reply = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {bearer}", "Accept": "application/json",
                "mcp-protocol-version": "2025-06-18", "mcp-method": "tools/call", "mcp-name": name,
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": name, "arguments": arguments,
                "_meta": {"io.modelcontextprotocol/protocolVersion": "2025-06-18",
                          "io.modelcontextprotocol/clientCapabilities": {},
                          "io.modelcontextprotocol/clientInfo": {"name": "fixture", "version": "1"}},
            }},
        )
        result = reply.json()["result"]
        assert not result.get("isError"), reply.text[:500]
        return result["structuredContent"]

    with TestClient(server.build_server(require_auth=True).http_app(stateless_http=True, json_response=True)) as client:
        token, delivered = None, []
        for _ in range(4):
            packet = call(client, "recall_context", {"turn": TURN, **({"continuity": token} if token else {})})
            token = packet["continuity"]
            delivered.append("capture_policy" in packet)
        recovered = call(client, "recall_context", {"turn": TURN, "response_detail": "full"})["capture_policy"]
        call(client, "memory_settings", {"change": {"involvement": "light"}})
        changed = call(client, "recall_context", {"turn": TURN, "continuity": token})

    assert delivered == [True, False, False, False]
    assert recovered["rules"] == prominence.capture_policy(recovered["disposition"], recovered["link_acceptance"])["rules"]
    assert changed["capture_policy"]["disposition"] == "off"


def test_every_carrying_block_survives_the_hooks_cap_with_the_epistemic_sentence() -> None:
    """Above its cap the hook keeps only the block's lead sentence, so a longer sentence would silence every capture rule.

    The full rule renders after `say` within its own cap, so it can never take room from `say`.
    """
    from test_retrieve_nudge_working_set import hook

    carrying = [d for d in envelope.PROACTIVE_CAPTURE_MEANING if d != "off"]
    for disposition in carrying:
        for acceptance in envelope.LINK_ACCEPTANCE_MEANING:
            block = prominence.capture_policy(disposition, acceptance)
            rendered = hook._capture_policy_text(block)
            header, say = rendered.split("\n")
            rules = hook._capture_rules_text(block)

            assert prominence._EPISTEMIC_CAPTURE in rendered, (disposition, acceptance)
            assert say == block["say"], (disposition, acceptance)
            assert len(rendered) <= hook._CAPTURE_POLICY_MAX_CHARS, (disposition, acceptance)
            assert rules == block["rules"], (disposition, acceptance)
            assert len(block["rules"].encode()) <= hook._CAPTURE_RULES_MAX_CHARS, (disposition, acceptance)
            assert rendered.isascii() and rules.isascii(), (disposition, acceptance)


@pytest.mark.parametrize("disposition", envelope.RANGES["proactive_capture"])
@pytest.mark.parametrize("acceptance", envelope.RANGES["link_acceptance"])
def test_the_new_durable_sentence_rides_the_policy_without_reaching_the_hook(disposition, acceptance) -> None:
    from test_retrieve_nudge_working_set import hook

    block = prominence.capture_policy(disposition, acceptance)
    assert DURABLE_SENTENCE not in block["say"]
    if disposition == "off":
        assert set(block) == {"disposition", "say"}
        return

    assert block["durable"] == DURABLE_SENTENCE
    without_durable = {key: value for key, value in block.items() if key != "durable"}
    say = hook._capture_policy_text(block)
    rules = hook._capture_rules_text(block)
    assert say == hook._capture_policy_text(without_durable) == f"{hook._CAPTURE_POLICY_HEADER}\n{block['say']}"
    assert rules == hook._capture_rules_text(without_durable) == block["rules"]
    assert len(say) <= hook._CAPTURE_POLICY_MAX_CHARS
    assert len(rules) <= hook._CAPTURE_RULES_MAX_CHARS
    assert DURABLE_SENTENCE not in f"{say}\n{rules}"


def test_an_attached_policy_charges_durable_to_the_map_and_keeps_rules_separate() -> None:
    block = prominence.capture_policy("silent", "advisory")
    rules = block["rules"]
    assert "idea only thought of is saved attributed to its holder, with doubt" in rules
    # 1,635 -> 1,696 on 2026-12-27: the rule on what a person shows took 61 characters, and the idea takes none of its own.
    # -> 1,713 on 2027-01-01: main's own text has that length since its later rules. The idea still takes none of its own.
    assert len(rules) <= 1713
    without_durable = {key: value for key, value in block.items() if key != "durable"}
    without_rules = {key: value for key, value in block.items() if key != "rules"}
    size = capture_carrier.size(block)
    assert size == capture_carrier.size(without_rules) == capture_carrier.size(without_durable) + 169

    packet = {"budget": {"limit_chars": 4000, "used_chars": 1000}}
    policy = capture_carrier.owed(block, None, capture_carrier.PACKET_KEY, room=3000)
    assert policy.reserve == size
    capture_carrier.for_packet(packet, policy)
    assert packet["capture_policy"] == block
    assert packet["budget"]["used_chars"] == 1000 + size


@pytest.mark.parametrize("disposition", ("advisory", "silent"))
def test_a_carrying_block_serves_the_durable_sentence_and_the_structured_work_cue(disposition) -> None:
    """A hookless client reads both every turn: the sentence in `say`, the cue in the rule that follows it."""
    block = prominence.capture_policy(disposition, "advisory")

    assert prominence._CORRECTION_CAPTURE in block["say"]
    assert prominence._STRUCTURED_WORK_CAPTURE in block["rules"]
    assert prominence._STRUCTURED_WORK_CAPTURE not in block["say"]


def test_a_hookless_client_learns_how_to_save_a_stated_commitment() -> None:
    """The capture rules tell a client where to file a commitment, including one without a date."""
    from test_retrieve_nudge_working_set import hook

    block = prominence.capture_policy("silent", "advisory")

    assert "Planning" in block["rules"]
    assert "without a date" in block["rules"]
    assert "plans.create" in block["rules"]
    assert "in waiting" in block["rules"]
    # An extension keeps the time to act before the new last day; the same move of both dates would lose it.
    assert "date as long before it as the text says" in block["rules"]
    # Past the installed hook's bound the whole rule would be omitted, the route with it.
    assert hook._capture_rules_text(block) == block["rules"]


def test_a_quiet_block_carries_no_instruction_to_save_or_create() -> None:
    """Under `off` neither the durable sentence nor the cue is served, so nothing tells the agent to write unasked."""
    block = prominence.capture_policy("off", "advisory")

    assert set(block) == {"disposition", "say"}
    assert prominence._CORRECTION_CAPTURE not in block["say"]


def test_a_longer_rule_from_a_newer_server_fits_beside_say() -> None:
    """Leave room for a service update before a client updates its hook."""
    from test_retrieve_nudge_working_set import hook

    block = prominence.capture_policy("silent", "confirm-shortcut")
    longer = {**block, "rules": block["rules"] + " More guidance." * 36}

    assert hook._capture_rules_text(longer) == longer["rules"]
    assert hook._capture_policy_text(longer) == f"{hook._CAPTURE_POLICY_HEADER}\n{block['say']}"


def test_a_block_from_a_server_that_sends_no_rule_text_renders_say_alone() -> None:
    """A hook updated before its server must keep rendering the block it was sent."""
    from test_retrieve_nudge_working_set import hook

    block = prominence.capture_policy("silent", "confirm-shortcut")
    older = {key: value for key, value in block.items() if key != "rules"}

    assert hook._capture_rules_text(older) == ""
    assert hook._capture_policy_text(older) == f"{hook._CAPTURE_POLICY_HEADER}\n{block['say']}"


@pytest.mark.parametrize("disposition", ("advisory", "silent"))
def test_a_carrying_block_names_the_relation_adoption_and_delivery_routes(disposition) -> None:
    """The round-3 miss: each of these routes was reachable but nothing at the point of decision named it."""
    say = prominence.capture_policy(disposition, "confirm-shortcut")["say"]

    assert "relation queue" in say
    assert "Keep the exact bytes of every generated file you hand the user" in say
    assert "Reported delivery or posting: a dated Record" in say
    assert "dated Record" in say


def test_every_disposition_the_envelope_allows_has_a_meaning() -> None:
    """A new range value without a sentence would silently disable the carrier, which never raises."""
    assert set(envelope.PROACTIVE_CAPTURE_MEANING) == set(envelope.RANGES["proactive_capture"])


def test_a_proactive_meaning_is_one_sentence_so_the_hooks_fallback_keeps_all_of_it() -> None:
    """An over-cap block is cut at its first ". "; a longer meaning would be cut with it."""
    for meaning in envelope.PROACTIVE_CAPTURE_MEANING.values():
        assert ". " not in meaning


def test_the_lowered_domains_ride_activation_once_per_change_under_their_own_digest(served) -> None:
    """A holder must hear about a new quiet subject, but a policy change must not resend a list it already holds."""
    write_domains(served, **HEALTH_ADVISORY, finance={"label": "Finance", "proactive_capture": "off"})

    with request_scope(CALLER):
        first = _activate(served)
        held = _activate(served, continuity=first["continuity"])
        envelope.set_disposition("link_acceptance", "confirm-shortcut")
        policy_only = _activate(served, continuity=first["continuity"])
        write_domains(served, health={"label": "Health", "proactive_capture": "off"})
        changed = _activate(served, continuity=first["continuity"])
        write_domains(served)
        cleared = _activate(served, continuity=changed["continuity"])

    assert first["capture_scopes"] == {"say": f"{capture_scopes.BLOCK_LEAD} finance: save only when asked. health: ask first."}
    # The agent reads the MCP reply, which keeps only listed keys: on 2026-12-18 real-model runs never saw the list.
    assert recall_summary.project(first)["capture_scopes"] == first["capture_scopes"]
    assert "capture_scopes" not in held
    assert "capture_policy" in policy_only and "capture_scopes" not in policy_only
    assert changed["capture_scopes"] == {"say": f"{capture_scopes.BLOCK_LEAD} health: save only when asked."}
    assert cleared["capture_scopes"] == capture_carrier.SCOPES_CLEARED


def test_a_holder_of_the_list_is_told_when_the_registry_cannot_be_read_never_that_it_cleared(served) -> None:
    """A broken overlay must not tell a conversation that holds the owner's list that no domain is lowered any more."""
    write_domains(served, **HEALTH_ADVISORY)

    with request_scope(CALLER):
        first = _activate(served)
        source_taxonomy.registry_path(served).write_text("domains: [unclosed\n", encoding="utf-8")
        source_taxonomy.clear_cache()
        broken = _activate(served, continuity=first["continuity"])

    assert broken["capture_scopes"] == {"say": capture_scopes.UNREADABLE_BLOCK}


def test_a_caller_who_may_not_read_the_domain_registry_is_not_told_which_domains_are_lowered(served) -> None:
    """The list names the owner's quiet subjects, so it goes only to a caller whose view admits the domain registry."""
    write_domains(served, **HEALTH_ADVISORY)
    reader = _withhold(served, source_taxonomy.registry_path(served).relative_to(served))

    with request_scope(reader):
        withheld = _activate(served)
    with request_scope(CALLER):
        open_ = _activate(served)

    assert "capture_scopes" not in withheld
    assert open_["capture_scopes"] == {"say": f"{capture_scopes.BLOCK_LEAD} health: ask first."}
