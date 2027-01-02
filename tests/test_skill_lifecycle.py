"""A skill's invocation keys decide which routes offer it, and a skill is saved, kept and reverted through the tools.

The listing, the method selection and the MCP skills extension each read a skill's mode; a mistake in any one of them
either offers a skill its owner kept back or hides one the owner wants used. The write tests run the public tools
in process, as a connected agent calls them.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from test_context_catalogue import _write
from test_skills_context import (  # noqa: F401 - the fixture
    KB,
    _activate,
    _names,
    _refresh,
    skills_vault,
)

from evermatter import (
    memory_refs,
    recall_summary,
    server,
    skill_block,
    skills_context,
    skills_extension,
    vault_skills,
)
from evermatter import vault as vault_module
from evermatter.governance import principal
from evermatter.vault import parse_frontmatter

MANUAL = f"{KB}/Skills/deploy/SKILL.md"
QUIET = f"{KB}/Skills/house-style/SKILL.md"
OFF = f"{KB}/Skills/old-report/SKILL.md"


def _keyed(root: Path, rel: str, name: str, keys: str, body: str = "1. Do the work.\n") -> None:
    _write(root, rel, f"---\nname: {name}\ndescription: Use when {name} is asked for.\n{keys}---\n\n# {name}\n\n{body}")


@pytest.fixture
def keyed_vault(skills_vault):  # noqa: F811 - pytest passes the imported fixture
    _keyed(skills_vault, MANUAL, "deploy", "disable-model-invocation: true\n")
    _keyed(skills_vault, QUIET, "house-style", "user-invocable: false\nwhen_to_use: The person writes a report.\n")
    _keyed(skills_vault, OFF, "old-report", "disable-model-invocation: true\nuser-invocable: false\n", "1. The old steps.\n")
    _refresh(skills_vault)
    return skills_vault


def _listed(root: Path) -> dict[str, dict]:
    with principal.request_scope(principal.owner_principal(surface="library")):
        return {entry["frontmatter"]["name"]: entry for entry in skills_extension.list_skills(root, principal.owner_principal(surface="library"), None)["skills"]}


def _read(root: Path, rel: str) -> dict:
    from test_skill_block import _read as read

    return read(root, rel)


def _always(block: dict) -> list[str]:
    return [item["name"] for item in block.get("always", ())]


def test_a_marked_skill_comes_on_every_turn_also_to_a_caller_that_holds_the_list(keyed_vault):
    """A person says that something went wrong late in a conversation, when the list was sent long ago."""
    rel = f"{KB}/Skills/log-a-fault/SKILL.md"
    _keyed(keyed_vault, rel, "log-a-fault", "always-show: true\nuser-invocable: false\nwhen_to_use: A firing went wrong.\n")
    _refresh(keyed_vault)

    first = _activate(keyed_vault)
    later = _activate(keyed_vault, turn="And what is the capital of Peru?", continuity=first["continuity"])

    assert later["skills"]["state"] == "unchanged" and later["skills"]["items"] == []
    for packet in (first, later):
        assert [(item["name"], item["when"]) for item in packet["skills"]["always"]] == [("log-a-fault", "A firing went wrong.")]
        assert "without being asked" in packet["skills"]["always_advice"]
        assert "log-a-fault" not in _names(packet["skills"])
        assert recall_summary._compact_block("skills", packet["skills"])["always"] == packet["skills"]["always"]
    _keyed(keyed_vault, rel, "log-a-fault", "always-show: true\nuser-invocable: false\nwhen_to_use: A glaze ran.\n")
    _refresh(keyed_vault)
    assert _activate(keyed_vault, continuity=later["continuity"])["skills"]["state"] == "ready"
    block = _read(keyed_vault, rel)["skill"]
    assert block["mode"] == "always" and "`always-show: true`" in block["mode_change"]


def test_a_marked_skill_without_room_stands_first_in_the_list_and_the_reply_says_so(keyed_vault):
    long = "A firing went wrong, " + "and the kiln shows it, " * 30
    names = [f"zz-log-{subject}" for subject in ("bees", "choir", "kiln", "leaks")]
    for name in names:
        _keyed(keyed_vault, f"{KB}/Skills/{name}/SKILL.md", name, f"always-show: true\nwhen_to_use: {long}\n")
    _refresh(keyed_vault)

    block = _activate(keyed_vault)["skills"]

    shown = _always(block)
    assert shown == names[:len(shown)] and 0 < len(shown) < len(names)
    assert _names(block)[:len(names) - len(shown)] == names[len(shown):]
    assert "lists the others first" in block["always_advice"]
    assert vault_skills.chars({"items": block["always"]}) <= skills_context.ALWAYS_MAX_CHARS


@pytest.mark.parametrize("keys", [
    "always-show: false\n",
    "always-show: true\ndisable-model-invocation: true\n",
    "always-show: true\nstatus: archived\n",
])
def test_a_skill_that_is_switched_off_or_runs_only_by_name_is_not_always_shown(keyed_vault, keys):
    _keyed(keyed_vault, f"{KB}/Skills/log-a-fault/SKILL.md", "log-a-fault", keys)
    _refresh(keyed_vault)

    assert _always(_activate(keyed_vault)["skills"]) == []


def test_an_explicit_only_skill_is_left_out_of_the_listing_but_served_to_a_client_and_read_with_its_line(keyed_vault):
    """A skill the owner runs only by name must never be offered by recall, yet a client that enforces the key needs it."""
    assert "deploy" not in _names(_activate(keyed_vault)["skills"])
    assert _listed(keyed_vault)["deploy"]["frontmatter"]["disable-model-invocation"] is True

    read = _read(keyed_vault, MANUAL)

    # A read by name is how an explicit-only skill is used, so its text is served.
    assert "1. Do the work." in read["body"]
    assert read["skill"]["explicit_only"] == skill_block.EXPLICIT_ONLY
    assert read["skill"]["follow"] == skill_block.FOLLOW
    # An agent asked to change the mode sees the mode and the keys, so it never writes the mode into the description.
    assert read["skill"]["mode"] == "explicit-only"
    assert "`disable-model-invocation: true`" in read["skill"]["mode_change"]
    assert "set_fields" in read["skill"]["mode_change"]


def test_an_agent_only_skill_is_listed_with_its_when_to_use_counted_in_its_line(keyed_vault):
    """`user-invocable: false` hides a skill from the person's menu only; dropping it from the model's offer is a bug."""
    items = {item["name"]: item for item in _activate(keyed_vault)["skills"]["items"]}

    assert items["house-style"]["when"] == "The person writes a report."
    assert "(when: The person writes a report.)" in vault_skills.item_line(items["house-style"])
    assert "house-style" in _listed(keyed_vault)
    assert _read(keyed_vault, QUIET)["skill"]["mode"] == "agent-only"


def test_a_skill_switched_off_by_both_keys_is_offered_nowhere_and_a_read_leaves_its_text_out(keyed_vault):
    """A model that read a switched-off skill's text followed it when the person named the skill, whatever the block said."""
    assert "old-report" not in _names(_activate(keyed_vault)["skills"])
    assert "old-report" not in _listed(keyed_vault)

    read = _read(keyed_vault, OFF)

    assert read["skill"] == {
        "switched_off": skill_block.SWITCHED_OFF, "skills": [], "mode": "disabled", "mode_change": skill_block.MODE_CHANGE,
    }
    assert "The old steps." not in json.dumps(read)
    assert '"for_edit": true' in read["skill"]["switched_off"]


# --- Writes through the public tools ---------------------------------------------------------


def _tool(mcp, name: str, args: dict) -> dict:
    result = asyncio.run(mcp.call_tool(name, args))
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    return json.loads(next(c.text for c in result.content if getattr(c, "text", None)))


@pytest.fixture
def mcp(vault: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.delenv("EVERMATTER_DISABLE_TIER2", raising=False)
    return server.build_server(require_auth=False)


SKILL = "Knowledge Base/Skills/tasting-notes/SKILL.md"
REFERENCE = "Knowledge Base/Skills/tasting-notes/references/scale.md"


def _create(mcp, path: str, content: str, frontmatter: dict | None = None) -> dict:
    arguments = {"path": path, "content": content}
    if frontmatter is not None:
        arguments["frontmatter"] = frontmatter
    return _tool(mcp, "manage_memory", {"operation": "files.create", "arguments": arguments})


def _frontmatter(root: Path, rel: str) -> dict:
    return parse_frontmatter((root / rel).read_text(encoding="utf-8"))[0]


def _identity(root: Path, rel: str) -> str | None:
    return memory_refs.read_identity(_frontmatter(root, rel)).id


def test_a_skill_page_and_a_plain_reference_in_its_folder_get_a_stable_id_when_created(vault, mcp):
    """Without an id a skill page records no history, so the first edit could never be reverted."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    _create(mcp, REFERENCE, "# Scale\n\n1 to 5.\n")

    assert _identity(vault, SKILL) and _identity(vault, REFERENCE)
    assert (vault / REFERENCE).read_text(encoding="utf-8").endswith("# Scale\n\n1 to 5.\n")


def test_a_wrong_invocation_key_is_refused_at_create_and_at_edit_naming_the_fix(vault, mcp):
    """A string "yes" reads as true to one YAML reader and as text to another, so the server and the client disagree."""
    refused = _create(mcp, SKILL, "1. Taste.\n", {
        "name": "tasting-notes", "description": "Use when the person tastes a coffee.", "disable-model-invocation": "yes",
    })
    assert not (vault / SKILL).exists(), refused
    assert "`disable-model-invocation` must be true or false" in json.dumps(refused)

    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    edited = _tool(mcp, "edit_note", {
        "note": SKILL, "action": "set_fields", "why": "Keep it for explicit use.", "fields": {"user-invocable": "no"},
    })
    assert "user-invocable" not in _frontmatter(vault, SKILL), edited
    assert "`user-invocable` must be true or false" in json.dumps(edited)


def test_a_write_to_a_skill_names_the_skill_in_its_receipt_not_the_file(vault, mcp):
    """Every skill file is `SKILL.md`, so a receipt titled by the file tells the person nothing about which skill changed."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})

    edited = _tool(mcp, "edit_note", {
        "note": SKILL, "action": "set_fields", "why": "Run it only by name.", "fields": {"disable-model-invocation": True},
    })

    assert edited["title"] == "tasting-notes", edited
    assert "tasting-notes" in edited["user_summary"] and "SKILL" not in edited["user_summary"]


def test_a_skill_page_without_an_id_gets_one_on_its_first_governed_edit(vault, mcp):
    """A skill written before ids were given, or copied in by hand, must still become revertable."""
    _write(vault, SKILL, "---\nname: tasting-notes\ndescription: Use when the person tastes a coffee.\n---\n\n1. Taste.\n")

    _tool(mcp, "edit_note", {
        "note": SKILL, "action": "replace_text", "why": "Add the roast.", "old_text": "1. Taste.", "new_text": "1. Taste the roast.",
    })

    assert _identity(vault, SKILL)
    assert "Taste the roast" in (vault / SKILL).read_text(encoding="utf-8")


def _history(mcp) -> list[dict]:
    return _tool(mcp, "read_page", {"page": SKILL, "part": "history"})["revision_history"]["revisions"]


def test_a_skill_whose_description_is_sent_as_a_field_is_told_where_it_goes(vault, mcp):
    """An agent that declared the skill type sent `description` and got no route, so it guessed twice more."""
    call = {"type": "skill", "title": "slate-tasting", "content": "Taste the slate."}
    for misplaced in ({"fields": {"description": "Use when tasting."}}, {"description": "Use when tasting."}):
        assert "To save a skill" in _tool(mcp, "create_note", {**call, **misplaced})["error"]["message"]
        note = _tool(mcp, "create_note", {**call, **misplaced, "type": "insight"})["error"]
        assert "To save a skill" not in str(note)


def test_reverting_to_a_revision_restores_the_earlier_description_and_body(vault, mcp):
    """An agent that broke a skill needs one call to put it back, not a hand-copied rewrite of the old text."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    _tool(mcp, "edit_note", {
        "note": SKILL, "action": "set_fields", "why": "Wider use.", "fields": {"description": "Use for any drink."},
    })
    _tool(mcp, "edit_note", {
        "note": SKILL, "action": "replace_text", "why": "Shorter.", "old_text": "1. Taste.", "new_text": "1. Drink.",
    })
    (first, *_rest) = sorted(_history(mcp), key=lambda revision: revision["at"])

    preview = _tool(mcp, "edit_note", {
        "note": SKILL, "action": "revert", "revision": first["version"], "why": "The wider use was wrong.", "preview": True,
    })
    assert _frontmatter(vault, SKILL)["description"] == "Use for any drink.", preview

    reverted = _tool(mcp, "edit_note", {
        "note": SKILL, "action": "revert", "revision": first["version"], "why": "The wider use was wrong.",
    })

    text = (vault / SKILL).read_text(encoding="utf-8")
    assert _frontmatter(vault, SKILL)["description"] == "Use when the person tastes a coffee.", reverted
    assert "1. Taste." in text and "1. Drink." not in text
    assert len(_history(mcp)) == 3


@pytest.mark.parametrize("folder", [True, False])
def test_a_deleted_skill_read_from_the_trash_says_so_and_leaves_its_text_out(vault, mcp, folder):
    """An agent asked for a deleted skill found its page in the trash, was told to run each step, and ran it."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    # A page deleted with its folder keeps its name in the trash; one deleted alone is stored under its whole path.
    target = {"path": SKILL.rpartition("/")[0], "recursive": True} if folder else {"path": SKILL}
    _tool(mcp, "manage_memory", {"operation": "files.delete", "arguments": {**target, "confirm": True}})
    (trashed,) = (vault / "Knowledge Base/_trash").rglob("*SKILL.md")
    page = trashed.relative_to(vault).as_posix()

    read = _tool(mcp, "read_page", {"page": page})
    assert read["skill"] == {"switched_off": skill_block.DELETED, "skills": [], "mode": "disabled"}
    assert "1. Taste." not in json.dumps(read)

    shown = _tool(mcp, "read_page", {"page": page, "options": {"for_edit": True}})
    assert "1. Taste." in shown["body"]
    assert shown["skill"]["switched_off"] == skill_block.DELETED_FOR_EDIT and "follow" not in shown["skill"]


def test_a_switched_off_skill_is_read_for_edit_only_on_request_and_still_edited_and_reverted(vault, mcp):
    """Leaving the text out must not cost the owner the edit and the revert that need it."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    for field, value in (("disable-model-invocation", True), ("user-invocable", False)):
        _tool(mcp, "edit_note", {"note": SKILL, "action": "set_fields", "why": "Switch it off.", "fields": {field: value}})

    plain = _tool(mcp, "read_page", {"page": SKILL})
    history = _tool(mcp, "read_page", {"page": SKILL, "part": "history"})
    assert "1. Taste." not in json.dumps(plain) and "1. Taste." not in json.dumps(history), (plain, history)
    assert plain["skill"]["switched_off"] == skill_block.SWITCHED_OFF

    for_edit = _tool(mcp, "read_page", {"page": SKILL, "options": {"for_edit": True}})
    assert "1. Taste." in for_edit["body"], for_edit
    assert for_edit["skill"]["switched_off"] == skill_block.SWITCHED_OFF_FOR_EDIT
    assert "follow" not in for_edit["skill"]

    edited = _tool(mcp, "edit_note", {
        "note": SKILL, "action": "replace_text", "why": "Shorter.", "old_text": "1. Taste.", "new_text": "1. Sip.",
    })
    assert "1. Sip." in (vault / SKILL).read_text(encoding="utf-8"), edited

    revisions = _tool(mcp, "read_page", {"page": SKILL, "part": "history", "options": {"for_edit": True}})
    # The revision of the text edit is the one whose prior page held the old step with the skill already off.
    (latest,) = [revision for revision in revisions["revision_history"]["revisions"]
                 if "1. Taste." in revision["prior"]["source"] and "user-invocable: false" in revision["prior"]["source"]]
    reverted = _tool(mcp, "edit_note", {
        "note": SKILL, "action": "revert", "revision": latest["version"], "why": "The old step was right.",
    })
    text = (vault / SKILL).read_text(encoding="utf-8")
    assert "1. Taste." in text and "1. Sip." not in text, reverted
    assert _frontmatter(vault, SKILL)["user-invocable"] is False


def test_create_note_with_the_skill_type_saves_a_skill_that_recall_lists_with_an_id(vault, mcp, monkeypatch):
    """Agents asked for a skill reach for create_note; a note saved instead is never offered, though they report it saved."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    saved = _tool(mcp, "create_note", {
        "title": "Tasting notes", "type": "skill", "content": "1. Taste.\n2. Score it from 1 to 5.\n",
        "fields": {"summary": "Use when the person tastes a coffee."}, "unlinked_reason": "A new method.",
    })

    frontmatter = _frontmatter(vault, SKILL)
    assert (frontmatter["name"], frontmatter["description"]) == ("tasting-notes", "Use when the person tastes a coffee.")
    assert _identity(vault, SKILL)
    assert (vault / SKILL).read_text(encoding="utf-8").endswith("1. Taste.\n2. Score it from 1 to 5.\n")
    assert saved["user_summary"].startswith("Created the skill tasting-notes; "), saved["user_summary"]
    assert "files.create" in saved["user_summary"]
    _refresh(vault)
    assert "tasting-notes" in _names(_activate(vault)["skills"])


@pytest.mark.parametrize("call", [
    {"name": "tasting-notes", "description": "Use when the person tastes a coffee."},
    {"fields": {"name": "tasting-notes", "description": "Use when the person tastes a coffee."}},
], ids=["top-level", "fields"])
def test_create_note_given_a_skills_name_and_description_is_refused_naming_how_to_save_a_skill(vault, mcp, call):
    """An agent that sends the skill format's keys to the note writer meant a skill, and must learn the call that saves one."""
    refused = json.dumps(_tool(mcp, "create_note", {"title": "Tasting notes", "content": "1. Taste.\n", **call}))

    assert "files.create" in refused and "Skills/<name>/SKILL.md" in refused and "type='skill'" in refused, refused
    assert not (vault / SKILL).exists()


def test_a_note_sent_with_a_description_alone_is_not_steered_to_a_skill(vault, mcp):
    """`description` is a common slip for a note's summary; the skill route would turn that note into a followed skill."""
    refused = json.dumps(_tool(mcp, "create_note", {
        "title": "Tasting notes", "content": "1. Taste.\n", "description": "Notes from the coffee tasting.",
    }))

    assert "Skills/<name>/SKILL.md" not in refused and "type='skill'" not in refused, refused


def test_an_offered_skill_marks_its_explicit_only_link_and_leaves_out_its_disabled_one(keyed_vault):
    """An offered skill that links an explicit-only one would otherwise run it unasked, defeating the owner's key."""
    linking = f"{KB}/Skills/release/SKILL.md"
    _keyed(keyed_vault, linking, "release", "", f"1. Run [[{MANUAL[:-3]}]].\n2. Run [[{OFF[:-3]}]].\n")
    _refresh(keyed_vault)

    block = _read(keyed_vault, linking)["skill"]

    assert block["skills"] == [{"name": "deploy", "ref": block["skills"][0]["ref"], "mode": "explicit-only"}], block
    assert block["follow"].endswith(skill_block.LINKED_EXPLICIT_ONLY)


def test_a_skill_previewed_through_create_note_names_its_page_and_then_commits(vault, mcp):
    """A client that previews every write must see where the skill goes and then save it, not only a direct call."""
    call = {
        "title": "Tasting notes", "type": "skill", "content": "1. Taste.\n",
        "fields": {"summary": "Use when the person tastes a coffee."}, "unlinked_reason": "A new method.",
    }
    preview = _tool(mcp, "create_note", {**call, "preview": True})
    assert not (vault / SKILL).exists(), preview
    assert SKILL in json.dumps(preview)

    saved = _tool(mcp, "create_note", call)

    assert _frontmatter(vault, SKILL)["description"] == "Use when the person tastes a coffee.", saved
    assert _identity(vault, SKILL)


def test_a_skill_without_a_summary_is_refused_for_the_summary_alone(vault, mcp):
    """An agent told to drop tags it never sent retries blind; the refusal must name the one thing that is missing."""
    refused = json.dumps(_tool(mcp, "create_note", {"title": "meeting-recap", "type": "skill", "content": "1. List the decisions.\n"}))

    assert "fields.summary" in refused and "tags" not in refused, refused
    assert not (vault / f"{KB}/Skills/meeting-recap/SKILL.md").exists()


@pytest.mark.parametrize("status", ["switched-off-for-now", False, ["archived"]])
def test_an_unregistered_status_on_a_skill_is_refused_naming_the_labels_that_switch_it(vault, mcp, status):
    """An unknown or non-text status reads as live, so an agent that writes one reports the skill off while it is served."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    on, off = vault_skills.status_labels()

    refused = json.dumps(_tool(mcp, "edit_note", {
        "note": SKILL, "action": "set_fields", "why": "Switch it off.", "fields": {"status": status},
    }))

    assert "status" not in _frontmatter(vault, SKILL), refused
    assert f"`status: {off}`" in refused and f"`status: {on}`" in refused, refused
    assert f"`status: {off}`" in skill_block.MODE_CHANGE and f"`status: {on}`" in skill_block.MODE_CHANGE


def test_the_registered_off_status_switches_a_skill_off_and_a_read_says_so(vault, mcp):
    """The label the refusal and the read name must itself switch the skill off, or the agent is sent in a circle."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    _on, off = vault_skills.status_labels()

    edited = _tool(mcp, "edit_note", {
        "note": SKILL, "action": "set_fields", "why": "Switch it off.", "fields": {"status": off},
    })

    assert _frontmatter(vault, SKILL)["status"] == off, edited
    block = _read(vault, SKILL)["skill"]
    assert block["mode"] == "disabled" and block["switched_off"] == skill_block.SWITCHED_OFF, block


# --- The switch reaches every read an agent acts on ------------------------------------------------


def _brief(vault: Path, mcp, page: str) -> dict:
    """A brief read once the graph holds the page: a brief of a page the graph has not built is only warming."""
    from evermatter import epistemic_graph, graph_sync

    graph_sync.drain_active_rebuilds(timeout=60.0)
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    return _tool(mcp, "read_page", {"page": page, "part": "brief"})


def test_a_brief_and_a_frontmatter_read_of_a_skill_name_its_mode_and_the_switch(vault, mcp):
    """An agent asked to switch a skill off read its brief and its frontmatter, saw no switch, and changed nothing."""
    created = _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    ref = memory_refs.memory_ref(_identity(vault, SKILL))

    brief = _brief(vault, mcp, ref)
    head = _tool(mcp, "read_page", {"page": ref, "options": {"frontmatter_only": True}})

    for read in (brief, head):
        assert read["skill"] == {"mode": "default", "mode_change": skill_block.MODE_CHANGE}, (created, read)
    assert brief["state"] == "ready" and brief["seed"]["path"] == SKILL, brief


def test_a_brief_of_a_switched_off_skill_says_so_and_carries_no_text(vault, mcp):
    """The brief must not become the way round the rule that a switched-off skill's text is left out."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    _tool(mcp, "edit_note", {
        "note": SKILL, "action": "set_fields", "why": "Switch it off.", "fields": {"status": vault_skills.status_labels()[1]},
    })

    brief = _brief(vault, mcp, SKILL)

    assert brief["skill"]["mode"] == "disabled" and brief["skill"]["switched_off"] == skill_block.SWITCHED_OFF, brief
    assert brief["skill"]["mode_change"] == skill_block.MODE_CHANGE
    assert "1. Taste." not in json.dumps(brief)


def test_a_quarantine_or_revoke_of_a_skill_says_approval_leaves_its_mode_and_names_the_switch(vault, mcp):
    """"Nothing changed" alone sent the agent looking for another off switch instead of the one the skill has."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    ref = memory_refs.memory_ref(_identity(vault, SKILL))

    for action in ("quarantine", "revoke"):
        answer = _tool(mcp, "manage_memory", {"operation": f"procedures.{action}", "arguments": {"ref": ref}})

        assert "does not switch a skill on or off: its mode is still default" in answer["outcome"], answer
        assert answer["skill"]["mode_change"] == skill_block.MODE_CHANGE


def _found(mcp, types: list[str]) -> list[str]:
    """The refs of the pages a search for the skill's body text finds under a type filter."""
    return [hit["ref"] for hit in _tool(mcp, "search_memory", {"query": "taste", "types": types})["result"]["hits"]]


def test_a_search_for_the_skill_type_finds_a_skill_page_that_declares_no_type(vault, mcp):
    """An agent finds a skill by this filter before changing it; a SKILL.md page carries no `type`, so it found nothing."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})

    skill = memory_refs.memory_ref(_identity(vault, SKILL))

    assert _found(mcp, ["skill"]) == [skill]
    assert _found(mcp, ["procedure"]) == []


def test_a_search_for_the_skill_type_finds_a_skill_saved_by_create_note(vault, mcp):
    _tool(mcp, "create_note", {
        "title": "Tasting notes", "type": "skill", "content": "1. Taste.\n2. Score it from 1 to 5.\n",
        "fields": {"summary": "Use when the person tastes a coffee."}, "unlinked_reason": "A new method.",
    })

    assert _found(mcp, ["skill"]) == [memory_refs.memory_ref(_identity(vault, SKILL))]


def test_a_skill_page_is_titled_and_found_by_its_name_and_listed_as_a_skill(vault, mcp):
    """Every skill page is a `SKILL.md`, so a search listed each one titled "SKILL" with no type and an agent asking
    which skills it has did not recognise the skill it had found."""
    _create(mcp, SKILL, "1. Taste.\n", {"name": "tasting-notes", "description": "Use when the person tastes a coffee."})
    ref = memory_refs.memory_ref(_identity(vault, SKILL))

    hits = _tool(mcp, "search_memory", {"query": "", "types": ["skill"], "limit": 50})["result"]["hits"]
    by_title = _tool(mcp, "read_page", {"page": "tasting-notes"})

    assert [(hit["ref"], hit["title"], hit["type"]) for hit in hits] == [(ref, "tasting-notes", "skill")]
    assert _tool(mcp, "read_page", {"page": SKILL})["title"] == "tasting-notes"
    assert by_title["path"] == SKILL, by_title
    assert vault_module.normalize_wikilink("tasting-notes", vault)[0] == SKILL.removesuffix(".md")
