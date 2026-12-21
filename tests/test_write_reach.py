"""A save reports the reach of the actual written unit and offers a usable profile preview."""

from __future__ import annotations

import pytest
from test_context_catalogue import _built, _page, _write
from test_domain_profiles import _set_budgets
from test_governance_egress import _external, _reset_caches
from test_profile_write_guard import _public
from test_stance_context import stance_vault as stance_vault
from test_working_set_withheld_twins import _withhold

from evermatter import commands, context_catalogue, semantic_index, server
from evermatter.governance import egress, principal
from evermatter.writer_lease import invoke_command

PROFILE = "Knowledge Base/Notes/Profiles/operator.md"
STANCE = "Knowledge Base/Notes/Insights/global.md"


def _profile(root, *, topics=""):
    _write(root, PROFILE, f"---\ntype: profile\nstatus: active\n{topics}---\n\n# Operator\n\n"
           "- [decision] Log changes before the first shift. ^log\n")
    _built(root).close()


@pytest.mark.parametrize("existing", [False, True])
def test_public_save_offers_a_preview_of_the_right_global_profile(stance_vault, monkeypatch, existing):
    if existing:
        _profile(stance_vault)
    note = _page(stance_vault, "kiln-repairs", body="- [finding] The kiln is below target temperature. ^low\n")
    _built(stance_vault).close()
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stance_vault))
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    mcp = server.build_server(require_auth=False)

    categories = ["finding", "decision"]
    text = "Log the kiln temperature each shift."
    saved = _public(mcp, "add_observation", note=note, category=categories, text=text)
    (reach,) = saved["reach"]
    assert reach["state"] == "when_relevant" and "meant this line for every turn" in reach["say"]
    assert "profile preview" in saved["next_action"]
    call = reach["call"]
    assert call["tool"] == ("add_observation" if existing else "create_note")
    if existing:
        assert call["args"]["note"] == PROFILE
    preview = _public(mcp, call["tool"], **call["args"])
    proof = preview["semantic"]["review_token"] if existing else preview["review_token"]
    assert proof and "reach" not in preview

    commit_args = {**call["args"], "preview": False, "review": proof}
    if not existing:
        commit_args["unlinked_reason"] = "The profile records a standalone operating rule."
        # A newly written page can be absent before the catalogue records it as pending.
        monkeypatch.setattr(context_catalogue.ContextCatalogue, "profile_ids", lambda _self: [])
        monkeypatch.setattr(context_catalogue.ContextCatalogue, "pending", lambda _self, _paths=None: {})
    copied = _public(mcp, call["tool"], **commit_args)
    assert "error" not in copied, copied
    (copied_reach,) = copied["reach"]
    assert copied_reach["state"] == ("every_turn" if existing else "unknown")
    # A line that the stance already serves, or whose reach is unknown, offers no preview to check.
    assert "profile preview" not in str(copied.get("next_action") or "")
    (profile_path,) = (stance_vault / PROFILE).parent.glob("*.md")
    profile = semantic_index.current_parent_index_state(stance_vault, profile_path)
    (unit,) = [unit for unit in profile.document.units if unit.content == text]
    assert list(unit.category_keys) == categories


@pytest.mark.parametrize(
    ("limit", "forced_pending", "expected"),
    [(800, False, "every_turn"), (1, False, "over_bound"), (800, True, "unknown")],
)
def test_a_save_on_a_stance_page_uses_what_the_stance_can_serve(stance_vault, monkeypatch, limit, forced_pending, expected):
    _set_budgets(stance_vault, stance_max_chars=limit)
    if forced_pending:
        monkeypatch.setattr(context_catalogue.ContextCatalogue, "pending", lambda _self, _paths=None: {STANCE: "pending"})
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "observe_memory")
    saved = invoke_command(command, stance_vault, path=STANCE, operation="add", category="decision",
                           content="Record the reading after each shift.", response_detail="compact")
    (reach,) = saved["reach"]
    assert reach["state"] == expected and "call" not in reach
    if expected == "every_turn":
        assert "A later line can push it out" in reach["say"]


def test_a_domain_profile_line_can_offer_to_create_the_global_profile(stance_vault):
    _profile(stance_vault, topics="topics: [harbour]\n")
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "observe_memory")
    args = {"path": PROFILE, "category": "decision", "content": "Count the life jackets at the start of the shift."}
    preview = commands.op_observe_memory(stance_vault, operation="validate", **args)
    saved = invoke_command(command, stance_vault, operation="add", **args, response_detail="compact",
                           transition_token=preview["semantic"]["transition_token"])
    (reach,) = saved["reach"]
    assert reach["state"] == "when_relevant" and reach["call"]["tool"] == "remember"
    assert reach["call"]["args"]["note_type"] == "profile"


def test_egress_removes_a_profile_call_the_writer_cannot_use(stance_vault):
    _profile(stance_vault)
    note = _page(stance_vault, "ordinary", body="- [finding] A baffle reduces the draft. ^baffle\n")
    _built(stance_vault).close()
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "observe_memory")
    saved = invoke_command(command, stance_vault, path=note, operation="add", category="decision",
                           content="Carry a spare baffle.", response_detail="compact")
    assert saved["reach"][0]["call"]["args"]["path"] == PROFILE
    _withhold(stance_vault, PROFILE, ceiling=0)
    _reset_caches()
    with principal.request_scope(_external()):
        (reach,) = egress.postfilter("observe_memory", saved, stance_vault)["reach"]
    assert reach["state"] == "when_relevant" and "call" not in reach
    assert PROFILE not in str(reach)
