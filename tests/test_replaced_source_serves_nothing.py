"""A replaced Source supplies no words and no name to any reply: only its successor speaks.

A person asks to forget one thing. The page that holds it is append-only, so the assistant replaces it, as
the refusal of an edit tells it to. A reply that still quotes the old page has forgotten nothing.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from _vault_backend import backend_writer, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_vault_store_embeddings import install_encoder

from evermatter import (
    add,
    capabilities,
    commands,
    context_catalogue,
    context_views,
    delete_file,
    embeddings,
    episode_capture,
    epistemic_graph,
    evolution,
    find,
    find_corpus,
    find_types,
    freshness,
    get_page,
    lexstore,
    memory_refs,
    page_names,
    readiness,
    scene_frames,
    semantic_contract,
    source_corrections,
    upkeep,
    working_set,
    working_set_heat,
    working_set_index,
    working_set_runtime,
    working_set_state,
)
from evermatter import vault as vault_module

FORGOTTEN = "lantern choir"
SLUG = "lantern-choir"
KEPT = "marrow soup"
BODY = f"""Dinner that week was {KEPT}. Odile got into the county {FORGOTTEN}.

See [[Odile]].

## Observations

- [fact] Odile sings in the {FORGOTTEN}.
"""

Door = Callable[[Path, str], object]

#: Every reply that can name or quote a page. Recall has its own test: without a served index it abstains, so its
#: silence would prove nothing.
DOORS: dict[str, Door] = {
    "search": lambda v, _p: commands.op_find(v, query="Odile dinner", limit=10),
    "search, one result": lambda v, _p: commands.op_find(v, query=f"Odile {FORGOTTEN}", limit=1),
    "search for the thing itself": lambda v, _p: commands.op_find(v, query=FORGOTTEN, mode="keyword", limit=10),
    "search of the whole vault": lambda v, _p: commands.op_find(v, query="Odile dinner", scope="vault", limit=10),
    "search with context": lambda v, _p: commands.op_ask_memory(v, query="Odile dinner", deep=True),
    "newest pages": lambda v, _p: commands.op_find(v, query="", limit=20),
    "search for units": lambda v, _p: commands.op_find(v, query="Odile sings", limit=10, result_level="unit"),
    "search for one unit": lambda v, _p: commands.op_find(v, query="Odile sings", limit=1, result_level="unit"),
    "search for pages and units": lambda v, _p: commands.op_find(v, query="Odile sings", limit=10, result_level="mixed"),
    "search by category": lambda v, _p: commands.op_find(v, query="Odile sings", limit=10, categories=["fact"]),
    "openai search": lambda v, _p: commands.op_search(v, query="Odile dinner"),
    "related pages": lambda v, _p: commands.op_connect_memory(v, "context", query="Odile dinner"),
    "related pages by category": lambda v, _p: commands.op_connect_memory(v, "context", query="Odile sings", categories=["fact"]),
    "related pages of the page": lambda v, p: commands.op_connect_memory(v, "context", path=p),
    "related pages of the page by category": lambda v, p: commands.op_connect_memory(v, "context", path=p, categories=["fact"]),
    "link suggestions": lambda v, _p: commands.op_suggest_links(v, draft_title="Odile", draft_body="Odile and dinner"),
    "review list": lambda v, _p: commands.op_attention(v, categories=["unprocessed_source"], limit=50),
    "graph": lambda v, _p: commands.op_graph_context(v, query="Odile"),
    "graph of the page": lambda v, p: commands.op_graph_context(v, path=p),
    "links to a page": lambda v, _p: commands.op_list_inbound_links(v, target="Odile"),
    "audit": lambda v, _p: commands.op_audit(v, categories=["unprocessed_source"], detail="full"),
    "audit of every kind": lambda v, _p: commands.op_audit(v, detail="full"),
    "page read": lambda v, p: commands.op_get(v, p),
    "page read with history": lambda v, p: commands.op_get(v, p, include_history=True),
}
#: A path that the caller typed is not a leak where the reply echoes it.
ECHOES_THE_PATH = {door for door in DOORS if "of the page" in door or "page read" in door}


@pytest.fixture(autouse=True)
def owner(owner_scope):
    return owner_scope


def _names(reply: object, page: str) -> bool:
    text = json.dumps(reply, default=str, ensure_ascii=False).lower()
    return FORGOTTEN in text or SLUG in text.replace(page.lower(), "")


def _named_by(vault: Path, page: str) -> set[str]:
    """The doors whose reply quotes the page or names it."""
    named = set()
    for door, call in DOORS.items():
        reply = call(vault, page)
        if _names(reply, page) or (door not in ECHOES_THE_PATH and page.lower() in json.dumps(reply, default=str).lower()):
            named.add(door)
    return named


@dataclass(frozen=True)
class Saved:
    path: str
    text: str


def _save(vault: Path, schema, *, title: str, content: str) -> Saved:
    path = add.add(vault, schema, source_type="session", title=title, content=content).path
    return Saved(path, (vault / path).read_text(encoding="utf-8"))


def _replace(vault: Path, schema, old: Saved, *, content: str = f"Dinner that week was {KEPT}.\n") -> str:
    return add.add(
        vault, schema, source_type="session", title="Odile and dinner", content=content,
        correction={"supersedes": old.path, "expected_hash": vault_module.content_hash((vault / old.path).read_text(encoding="utf-8")),
                    "reason": "The person asked to forget part of it."},
    ).path


def test_a_replaced_source_is_named_by_no_reply(vault, source_schema, vault_backend):
    """Catches a reply that still reads the old page, and a filter that runs after the cut and so drops the successor."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    assert _named_by(vault, old.path) == set(DOORS), "control: a door that never names the page would prove nothing"

    new = _replace(vault, source_schema, old)
    prepare_vault(vault)
    with backend_writer(vault):
        assert _named_by(vault, old.path) == set()
        found = json.dumps(commands.op_find(vault, query="Odile dinner", limit=1), default=str, ensure_ascii=False)
    assert KEPT in found and new in found  # what was not forgotten is still found, even as the only result
    assert (vault / old.path).read_text(encoding="utf-8") == old.text  # the stored page is untouched


def test_a_page_that_links_to_a_replaced_source_shows_no_title_for_it(vault, source_schema, vault_backend):
    """Catches a read of another page that resolves its link and shows the title of the replaced page, which can
    hold the very fact, or that lists the replaced page among the pages that link to it."""
    title = f"Odile joins the {FORGOTTEN}"
    old = _save(vault, source_schema, title=title, content=BODY.replace("[[Odile]]", "[[week-plan]]"))
    target = old.path.removesuffix(".md")
    decided = f"Cook for two after [[{target}]]."
    note = "Knowledge Base/Notes/Insights/week-plan.md"
    (vault / note).parent.mkdir(parents=True, exist_ok=True)
    (vault / note).write_text(
        f"---\ntitle: Week plan\nexomem_id: 5b0c7e0e-6f3b-4e0e-9d43-1f0a6f3b7c21\ntype: insight\nsummary: Two eat after [[{target}]].\n---\n\n# Week plan\n\n"
        f"## Observations\n\n- [decision] {decided}\n", encoding="utf-8",
    )
    public = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public",
    )

    def replies() -> dict[str, object]:
        _seed(vault)
        # A read shows titles and inbound links only from memory, where a server holds them.
        find.shared_resolver(vault)
        vault_module.evict_inbound_index(vault)
        vault_module.find_inbound_wikilinks(vault, note)
        with capabilities.active_surface(public):
            found = commands.op_find(vault, query="cook for two", mode="keyword", limit=1)
            return {
                "page": commands.op_read_memory(vault, note, links=True, units=True),
                "brief": commands.op_read_memory(vault, note, brief=True),
                "search": page_names.name_released_reply(vault, {"hits": found if isinstance(found, list) else found["hits"]}),
            }

    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    before = replies()
    for name, reply in before.items():
        assert title in json.dumps(reply, default=str), f"control: {name} shows the title before the page is replaced"
    assert [row["path"] for row in before["page"]["links"]["inbound"]] == [old.path]

    _replace(vault, source_schema, old)
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    prepare_vault(vault)
    with backend_writer(vault):
        after = replies()
    for name, reply in after.items():
        assert FORGOTTEN not in json.dumps(reply, default=str), name
    page = after["page"]
    assert decided in page["body"] and [unit["text"] for unit in page["units"]] == [decided]
    assert page["links"] == {"inbound": [], "outbound": [target]}


@pytest.mark.parametrize("spelling", ["path", "short name"])
def test_the_history_of_a_page_does_not_follow_a_link_to_a_replaced_source(vault, source_schema, vault_backend, spelling):
    """Catches a chain that resolves its own link and lists the path and the title of the replaced page."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    target = old.path.removesuffix(".md")
    if spelling == "short name":
        target = target.rpartition("/")[2]
    note = "Knowledge Base/Notes/Insights/week-plan.md"
    (vault / note).parent.mkdir(parents=True, exist_ok=True)
    (vault / note).write_text(
        f'---\ntitle: Week plan\ntype: insight\nsuperseded_by: "[[{target}]]"\n---\n\n# Week plan\n\nCook marrow soup for two.\n',
        encoding="utf-8",
    )

    def history() -> str:
        return json.dumps(evolution.evolution_for_path(vault, path=note), default=str)

    assert old.path in history(), "control: the chain reaches the page before it is replaced"
    _replace(vault, source_schema, old)
    _seed(vault)
    prepare_vault(vault)
    with backend_writer(vault):
        after = history()
    assert note in after and old.path not in after and FORGOTTEN not in after


@pytest.mark.parametrize("spelling", ["path", "short name"])
def test_an_audit_finding_that_rests_on_a_replaced_source_goes(vault, source_schema, vault_backend, spelling):
    """Catches a finding on a page that still speaks, whose words name the replaced page that two notes share or
    that ends a chain."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    target = old.path.removesuffix(".md")
    if spelling == "short name":
        target = target.rpartition("/")[2]
    folder = "Knowledge Base/Notes/Insights"
    for name, field in {
        "root-a": f'sources: ["[[{target}]]"]', "root-b": f'sources: ["[[{target}]]"]',
        "root-n": 'sources: ["[[root-a]]", "[[root-b]]"]',
        "head-x": f'superseded_by: "[[{target}]]"', "head-y": 'supersedes: ["[[head-x]]"]',
    }.items():
        (vault / folder).mkdir(parents=True, exist_ok=True)
        (vault / folder / f"{name}.md").write_text(
            f"---\ntitle: {name}\ntype: insight\n{field}\n---\n\n# {name}\n\nWords.\n", encoding="utf-8")
    kinds = ["derivation_double_counting", "supersession_integrity"]

    def report() -> str:
        return json.dumps(commands.op_audit(vault, categories=kinds, detail="full"), default=str)

    before = report()
    assert old.path in before and all(kind in before for kind in kinds), "control: both findings name the page"
    _replace(vault, source_schema, old)
    _seed(vault)
    prepare_vault(vault)
    with backend_writer(vault):
        after = report()
    assert old.path not in after and "multi_headed_chain" not in after


def test_an_audit_finding_keeps_the_pages_that_still_speak(vault, source_schema, vault_backend):
    """Catches a real defect between pages that speak that goes because a replaced page also belongs to it."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    target = old.path.removesuffix(".md")
    folder = "Knowledge Base/Notes/Insights"
    (vault / folder).mkdir(parents=True, exist_ok=True)
    for name, fields in {
        # Two notes supersede the Source itself.
        "fork-a": [f'supersedes: ["[[{target}]]"]'], "fork-b": [f'supersedes: ["[[{target}]]"]'],
        # Three cited pages share one ancestor, and the Source is one of the three.
        "root-c": ["tags: [choir-night]"], "root-a": ['sources: ["[[root-c]]"]', "tags: [choir-night]"],
        "root-b": ['sources: ["[[root-c]]"]', "tags: [Choir_Night]"],
        "root-n": [f'sources: ["[[root-a]]", "[[root-b]]", "[[{target}]]"]'],
    }.items():
        (vault / folder / f"{name}.md").write_text(
            "\n".join(["---", f"title: {name}", "type: insight", *fields, "---", "", f"# {name}", "", "Words.", ""]),
            encoding="utf-8")
    stored = vault / old.path
    text = stored.read_text(encoding="utf-8")
    text = re.sub(r"(?m)^(tags|sources):.*\n(?:[ -]+.*\n)*", "", text)
    stored.write_text(text.replace("---\n", '---\ntags: [Choir_Night]\nsources: ["[[root-c]]"]\n', 1), encoding="utf-8")
    old = type(old)(old.path, stored.read_text(encoding="utf-8"))
    kinds = ["derivation_double_counting", "supersession_integrity", "tag_inconsistency"]

    def report() -> dict[str, str]:
        found = commands.op_audit(vault, categories=kinds, detail="full")["findings"]
        return {kind: json.dumps([row for row in found if row["category"] == kind], default=str) for kind in kinds}

    before = report()
    assert all(old.path in rows for rows in before.values()), "control: each finding names the page"
    _replace(vault, source_schema, old)
    _seed(vault)
    prepare_vault(vault)
    with backend_writer(vault):
        after = report()
    assert not any(old.path in rows for rows in after.values())
    assert "2 current heads" in after["supersession_integrity"]
    assert "fork-a" in after["supersession_integrity"] and "fork-b" in after["supersession_integrity"]
    assert "2 of this page's cited sources" in after["derivation_double_counting"]
    assert "root-c" in after["derivation_double_counting"]
    assert "root-b" in after["tag_inconsistency"]


def test_a_title_that_both_pages_have_names_the_one_that_speaks(vault, source_schema):
    """Catches a refusal that lists the replaced page beside its successor, which as a rule keeps the title."""
    old = _save(vault, source_schema, title="Odile and dinner", content=BODY)
    new = _replace(vault, source_schema, old)
    assert page_names.resolve_page(vault, "Odile and dinner") == new
    assert commands.op_read_memory(vault, "Odile and dinner")["path"] == new


def test_a_replaced_page_that_did_not_change_is_read_once(vault, source_schema, monkeypatch):
    """Catches a request that reads every replaced page again, so that each thing forgotten makes all of them slower."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    _replace(vault, source_schema, old)
    assert source_corrections.silence(vault).covers(old.path)
    source_corrections._HELD_IDS.clear()
    read, get = [], find_corpus.CACHE.get
    monkeypatch.setattr(find_corpus.CACHE, "get", lambda path, root: read.append(path) or get(path, root))
    assert [source_corrections.silence(vault).covers(old.path) for _ in range(3)] == [True] * 3
    assert read == [vault / old.path]


def test_upkeep_offers_no_work_on_a_replaced_source_and_still_serves_the_owner(vault, source_schema):
    """Catches an upkeep item about the replaced page, and an owner whom the receipt turns into a caller that pages
    are withheld from."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    keep, withheld = upkeep._filters(vault)
    assert upkeep._visible(keep, old.path) and not withheld

    new = _replace(vault, source_schema, old)
    keep, withheld = upkeep._filters(vault)
    assert [upkeep._visible(keep, path) for path in (old.path, new)] == [False, True] and not withheld


def _seed(vault: Path) -> None:
    for scope in ("kb", "vault"):
        freshness.seed(vault, scope, [(str(p), freshness.stat_signature(p)) for p in find._corpus_walk(vault, scope)])


def _publish(vault: Path) -> None:
    _seed(vault)
    assert lexstore.get_store(vault).rebuild_atomic()


def _warm(vault: Path) -> None:
    """Recall abstains while its index warms, and an abstention would pass for silence."""
    _seed(vault)
    lexstore.ensure_fresh(vault)
    working_set_index.WorkingSetIndex(vault).rebuild()


def _recall(vault: Path) -> str:
    reply = commands.op_activate_context(vault, turn="How was dinner with Odile?")
    assert not reply.get("abstained"), reply.get("reason")
    return json.dumps(reply, default=str, ensure_ascii=False)


EPISODE = "ep-" + "0" * 32
#: Recall needs a served index and a save needs a writer, which the staged store of these tests has not.
FILE_MODE = pytest.mark.parametrize("vault_backend", ["file"], indirect=True)


def _recap(vault: Path, schema, *, subject: str, summary: str, decided: str) -> str:
    return commands.op_episode_memory(
        vault, schema, action="record", episode=EPISODE, subject=subject, summary=summary, worked_on=["dinner"], decided=[decided],
    )["source"]["path"]


@FILE_MODE
@pytest.mark.parametrize("held", [False, True], ids=["new process", "map held from before"])
def test_a_replaced_recap_leaves_recall_and_its_replacement_takes_its_place(vault, source_schema, vault_backend, held):
    """Catches the map's summary line of the old recap, also from a map built before the replacement, and a
    replacement filed outside the recap folder, with which the whole conversation leaves the recent work."""
    old = _recap(vault, source_schema, subject=f"Odile joins the {FORGOTTEN}", summary=f"Odile and the {FORGOTTEN}",
                 decided=f"Odile sings in the {FORGOTTEN}")
    text = (vault / old).read_text(encoding="utf-8")
    working_set_runtime.reset_caches_for_tests()
    _warm(vault)

    def due() -> str:
        return json.dumps(commands.op_audit(vault, categories=["uncompiled_episode"], detail="full"), default=str)

    assert old in _recall(vault) and old in due(), "control: both name the recap before it is replaced"

    new = _replace(vault, source_schema, Saved(old, text))
    if not held:
        working_set_runtime.reset_caches_for_tests()
        _warm(vault)
    after = _recall(vault)
    for reply in (after, due()):
        assert old not in reply and FORGOTTEN not in reply.lower() and SLUG not in reply
    if not held:
        assert new in after  # the conversation is still in the recent work
    assert (vault / old).read_text(encoding="utf-8") == text


@FILE_MODE
@pytest.mark.parametrize(("packet", "held"), [("maps", False), ("maps", True), ("anchors", False), ("anchors", True)],
                         ids=["map", "map held from before", "anchors", "anchors held from before"])
def test_recall_builds_no_state_and_no_proof_from_a_replaced_source(vault, vault_backend, monkeypatch, packet, held):
    """Catches the two reads of the pages that link to what a turn names: its state, which quotes the title of the
    newest of them, also in a map or a reply that is held from before the correction, and its proof, which lists the
    paths of those in the evidence folder and which a map does not carry."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", packet)
    sled = "Knowledge Base/Products/Cargo Sled.md"
    talks = "Knowledge Base/Evidence/Talks/audio"
    session, note = "Knowledge Base/Sources/Sessions/2026-06-09-sled-talk.md", "Knowledge Base/Notes/sled-care.md"
    recording, kept = f"{talks}/{SLUG}-evening.wav.md", f"{talks}/sled-morning.wav.md"
    frame = scene_frames.frames_dir_for(Path(recording).with_suffix("")).joinpath("frame-000001000.jpg.md").as_posix()
    ids = {page: str(uuid.uuid5(uuid.NAMESPACE_URL, page)) for page in (session, recording)}

    def page(rel: str, title: str, updated: str, fields: str = "type: source\n") -> None:
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        own = f"exomem_id: {ids[rel]}\n" if rel in ids else ""
        (vault / rel).write_text(
            f"---\ntitle: {title}\n{own}{fields}updated: {updated}\n---\n\n# {title}\n\nGrease the [[Cargo Sled]].\n",
            encoding="utf-8",
        )

    page(sled, "Cargo Sled", "2026-06-01", "type: note\n")
    page(note, "Sled care", "2026-06-02", "type: note\nstatus: active\n")
    page(kept, "Sled morning", "2026-06-03", "type: source\nmedia_type: audio\n")
    page(recording, f"Odile and the {FORGOTTEN}", "2026-06-08", "type: source\nmedia_type: audio\n")
    page(frame, f"The {FORGOTTEN} on the sled", "2026-06-07")
    page(session, f"Sled talk at the {FORGOTTEN}", "2026-06-09")

    def recall() -> tuple[dict, list[str], str]:
        reply = commands.op_activate_context(vault, turn="Where is the cargo sled right now, and what is the proof?")
        assert not reply.get("abstained"), reply.get("abstention")
        states = reply["current_state"] if packet == "anchors" else [
            item["state"] for item in reply["map"]["items"] if item.get("state")
        ]
        return reply, [state["path"] for state in states], json.dumps(reply, default=str, ensure_ascii=False)

    working_set_runtime.reset_caches_for_tests()
    _warm(vault)
    _, states, text = recall()
    assert session in states, "control: the newest page that links to the sled is its state"
    if packet == "anchors":
        assert recording in text and frame in text, "control: the proof lists the recording and its frame"

    receipts = source_corrections.receipt_root(vault)
    receipts.mkdir(parents=True, exist_ok=True)
    for replaced in (session, recording):
        (receipts / f"{ids[replaced]}.json").write_bytes(b"")  # The file name alone silences the page.
    if held:  # A managed vault serves the map it holds, and a background pass rebuilds it.
        monkeypatch.setattr(context_catalogue, "_managed", lambda: True)
    else:
        working_set_runtime.reset_caches_for_tests()
        _warm(vault)
    reply, states, text = recall()
    if held and packet == "maps":
        assert reply["map"]["stale"] is True, "control: the map is the one from before"
        working_set_runtime.join_builds(vault)
    assert not [name for name in (session, recording, frame, FORGOTTEN, SLUG) if name in text]
    assert kept in states  # The next one that speaks takes its place.
    if packet == "anchors":
        assert kept in text.partition('"pointers"')[2]


def test_a_replaced_session_takes_no_place_in_the_recent_work(vault, source_schema):
    """Catches a count that is full of replaced sessions before the page that speaks gets its place."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    kept = "Knowledge Base/Notes/sled-care.md"
    (vault / kept).parent.mkdir(parents=True, exist_ok=True)
    (vault / kept).write_text("---\ntype: note\ntitle: Sled care\nstatus: active\n---\n\nGrease it.\n")
    now = time.time_ns()
    touched = working_set_heat.seed_events({old.path: now, kept: now - 3_600_000_000_000})
    profile = working_set_heat.build_profile(sorted(touched, key=lambda event: event.ts_ns))

    def recent() -> list[str]:
        return [entry["path"] for entry in working_set._recent_context(vault, rows=(), profile=profile, limit=1)]

    assert recent() == [old.path], "control: the session is the newest work"
    _replace(vault, source_schema, old)
    assert recent() == [kept]


@FILE_MODE
def test_a_session_that_left_the_vault_takes_no_place_in_the_recent_work(vault, source_schema, vault_backend):
    """Catches the recent work of a request that reads the index and the profile from before the file went away."""
    gone, kept = (
        _save(vault, source_schema, title=title, content=BODY).path for title in (f"Odile joins the {FORGOTTEN}", "Sled care")
    )
    now = time.time_ns()
    touched = working_set_heat.seed_events({gone: now, kept: now - 3_600_000_000_000})
    profile = working_set_heat.build_profile(sorted(touched, key=lambda event: event.ts_ns))

    def recent() -> list[str]:
        return [entry["path"] for entry in working_set._recent_context(vault, rows=(), profile=profile, limit=2)]

    assert recent() == [gone, kept], "control: both sessions are recent work"
    (vault / gone).unlink()
    assert recent() == [kept]


@FILE_MODE
def test_the_replacement_of_a_named_state_page_holds_the_state(vault, source_schema, vault_backend):
    """Catches a page whose state goes silent because the page that it names for it was replaced."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    hub = "Knowledge Base/Products/Cargo Sled.md"
    (vault / hub).parent.mkdir(parents=True, exist_ok=True)
    (vault / hub).write_text(
        f'---\ntype: note\ntitle: Cargo Sled\ncurrent_state_page: "[[{Path(old.path).stem}]]"\n---\n\nA sled.\n', encoding="utf-8",
    )
    anchor = SimpleNamespace(
        ref=hub, path=hub, kind="entity", title="Cargo Sled",
        neighbourhood=frozenset({old.path}), evidence=frozenset({"exact_alias"}),
    )

    def state(visible: Callable[[str], bool] | None = None) -> list[tuple[str, str]]:
        _publish(vault)
        found = working_set_state.current_state_for(
            vault, anchors=(anchor,), state_fields=("state",), date_fields=("as_of",), visible=visible)
        return [(entry["path"], entry["statement"]) for entry in found]

    assert state() == [(old.path, f"Odile sings in the {FORGOTTEN}.")], "control: the named page holds the state"
    new = _replace(vault, source_schema, old, content=f"## Observations\n\n- [fact] Dinner was {KEPT}.\n")
    assert state() == [(new, f"Dinner was {KEPT}.")]
    assert state(lambda path: path != new) == []


def test_a_replaced_source_uses_up_no_place_among_the_links_of_a_page(vault, source_schema, monkeypatch):
    """Catches a page with many links whose replaced neighbours keep out the ones that speak."""
    monkeypatch.setattr(working_set_index, "MAX_LINKS_PER_ANCHOR", 1)
    sled = "Knowledge Base/Products/Cargo Sled.md"
    (vault / sled).parent.mkdir(parents=True, exist_ok=True)
    (vault / sled).write_text("---\ntype: note\ntitle: Cargo Sled\n---\n\nA sled.\n", encoding="utf-8")
    talks = [
        _save(vault, source_schema, title=title, content="Grease the [[Cargo Sled]].\n")
        for title in ("Odile on sleds", "Sled care")
    ]

    def neighbour() -> str:
        index = working_set_index.WorkingSetIndex(vault)
        index.rebuild()
        (page,) = next(row.neighbourhood for row in index.anchors() if row.path == sled)
        return page

    first = neighbour()  # The walk decides which of the two gets the one place.
    held, other = sorted(talks, key=lambda talk: talk.path != first)
    assert held.path == first
    _replace(vault, source_schema, held, content="Nothing about that.\n")
    assert neighbour() == other.path


@FILE_MODE
def test_one_pass_over_the_held_maps_asks_once_which_pages_are_replaced(vault, source_schema, vault_backend, monkeypatch):
    """Catches a background pass that looks the replaced pages up again for each part of the map."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    working_set_runtime.reset_caches_for_tests()
    _warm(vault)
    _recall(vault)
    monkeypatch.setattr(context_catalogue, "_managed", lambda: True)
    _replace(vault, source_schema, old)
    monkeypatch.setattr(context_views, "_schedule_pass", lambda _root, **_cold: None)
    _recall(vault)  # Served from the held map, so the vault's next pass owes a new one.
    working_set_runtime.join_builds(vault)
    asked, ask = [], source_corrections.replaced_identities
    monkeypatch.setattr(source_corrections, "replaced_identities", lambda root: asked.append(root) or ask(root))
    published, refresh = [], context_views._refresh_owner_map
    monkeypatch.setattr(context_views, "_refresh_owner_map", lambda *call: published.append(refresh(*call)))
    context_views._owner_map_pass(vault.absolute())
    assert (published, len(asked)) == ([True], 1)


@FILE_MODE
def test_a_replaced_source_supplies_no_passage(vault, source_schema, monkeypatch):
    """Catches a passage search that ranks the old text and cuts to the limit before it asks which page speaks.

    `test_passage_evidence_store` has the same case on a served store.
    """
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("KB_MCP_DISABLE_EMBEDDINGS", raising=False)
    install_encoder(monkeypatch)
    old = commands.op_capture_source(
        vault, source_schema, title="Odile and dinner", source_kind="session",
        passages=[{"key": "week", "text": f"Odile sang in the {FORGOTTEN} before dinner."}],
    )["source"]["path"]
    text = (vault / old).read_text(encoding="utf-8")

    def found() -> list[tuple[str, str]]:
        reply = commands.op_ask_memory(vault, query=f"Odile {FORGOTTEN} dinner", result_level="passage", limit=1)
        return [(hit["path"], hit["passage_key"]) for hit in reply["hits"]]

    def index() -> None:
        embeddings.index_incremental(vault)
        _publish(vault)
        semantic_contract.warm_corpus_context(vault)

    index()
    assert found() == [(old, "week")], "control: the passage is found before it is replaced"
    new = commands.op_capture_source(
        vault, source_schema, title="Odile and dinner", source_kind="session",
        passages=[{"key": "kept", "text": f"Dinner was {KEPT}."}],
        correction={"supersedes": old, "expected_hash": vault_module.content_hash(text), "reason": "Asked to forget."},
    )["source"]["path"]
    index()
    assert found() == [(new, "kept")]


@FILE_MODE
def test_the_replacement_of_a_recap_is_that_conversations_recap(vault, source_schema):
    """Catches a next recap that rewrites the replaced page: the page would change, and the new words would be silent."""
    old = _recap(vault, source_schema, subject=f"Odile joins the {FORGOTTEN}", summary="Dinner", decided="Soup")
    text = (vault / old).read_text(encoding="utf-8")
    reply = add.add(
        vault, source_schema, source_type="letter", title="Odile and dinner", content=f"Dinner was {KEPT}.\n",
        correction={"supersedes": old, "expected_hash": vault_module.content_hash(text), "reason": "Asked to forget."},
    )
    new = reply.path
    assert Path(new).parent == Path(old).parent
    assert episode_capture.filename_parts(new)[0] == episode_capture.filename_parts(old)[0]
    assert any("filed as one" in warning for warning in reply.warnings), "the kind that the call named was not used, and it says so"

    assert _recap(vault, source_schema, subject="Dinner again", summary="More soup", decided="Bread") == new
    assert commands.op_get(vault, old)["path"] == new
    assert "Bread" in (vault / new).read_text(encoding="utf-8")
    assert (vault / old).read_text(encoding="utf-8") == text


FERRY = "harbour ferry"
#: Questions that the replaced page has no part in, over every reply that asks who the caller is or keeps a cache.
OTHER_QUESTIONS: dict[str, Callable[[Path], object]] = {
    "search": lambda v: commands.op_find(v, query=FERRY, mode="keyword", limit=10),
    "search for units": lambda v: commands.op_find(v, query="ferry leaves", limit=10, result_level="unit"),
    "search by category": lambda v: commands.op_find(v, query="ferry leaves", limit=10, categories=["decision"]),
    "search for pages and units": lambda v: commands.op_find(v, query="ferry leaves", mode="keyword", limit=10, result_level="mixed"),
    "search with context": lambda v: commands.op_ask_memory(v, query=FERRY, mode="keyword", deep=True),
    "related pages": lambda v: commands.op_connect_memory(v, "context", query=FERRY, categories=["decision"]),
    "graph": lambda v: commands.op_graph_context(v, query="ferry"),
    "links to a page": lambda v: commands.op_list_inbound_links(v, target="Harbour"),
    "link suggestions": lambda v: commands.op_suggest_links(v, draft_title="Ferry", draft_body="The harbour ferry"),
}


def _answers(vault: Path) -> dict[str, str]:
    return {name: json.dumps(_lasting(ask(vault)), default=str, sort_keys=True) for name, ask in OTHER_QUESTIONS.items()}


def _lasting(reply: object) -> object:
    """A reply without its measured times, which differ between two equal calls."""
    if isinstance(reply, dict):
        return {key: _lasting(value) for key, value in reply.items() if key != "timings" and not str(key).endswith("_ms")}
    return [_lasting(item) for item in reply] if isinstance(reply, list) else reply


def _receipt(vault: Path) -> Path:
    [receipt] = (vault_module.kb_root(vault) / "_Sources" / "corrections").glob("*.json")
    return receipt


def test_a_receipt_changes_no_other_answer_of_the_owner(vault, source_schema, vault_backend, monkeypatch):
    """Catches a silence built as an admission check: every reader of one takes its caller for a restricted one, so
    the owner loses the result cache and the evidence that only an unrestricted caller gets."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.setenv("EVERMATTER_FIND_CACHE_SIZE", "16")
    for number, words in enumerate(("leaves at nine", "leaves at noon", "stays in port")):
        _save(vault, source_schema, title=f"The {FERRY} {number}",
              content=f"The {FERRY} {words}.\n\nSee [[Harbour]].\n\n## Observations\n\n- [decision] The ferry {words}.\n")
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    _replace(vault, source_schema, old)
    _publish(vault)
    prepare_vault(vault)
    receipt = _receipt(vault)
    cached = []
    with backend_writer(vault):
        assert find.caller_admission(vault) is None, "the owner is asked no admission question"
        with_receipt = _answers(vault)
        for _call in range(2):
            timings = find_types.FindTimings()
            find.find(vault, query=f"{FERRY} leaves", mode="keyword", limit=10, timings=timings)
            cached.append(timings.cache["hit"])
        kept = receipt.read_bytes()
        receipt.unlink()
        without_receipt = _answers(vault)
        receipt.write_bytes(kept)
    assert all("ferry" in answer.lower() for answer in with_receipt.values()), "control: each question has an answer"
    assert with_receipt == without_receipt
    assert cached == [False, True]


def test_a_refused_delete_names_the_replaced_source_that_still_links(vault, source_schema):
    """Catches a refusal that names no reason. The way out, `expected_dead_inbound`, needs the path too."""
    target = "Knowledge Base/Notes/Insights/odile-sings.md"  # A note: a Source is refused before anything reads its links.
    (vault / target).parent.mkdir(parents=True, exist_ok=True)
    (vault / target).write_text("---\ntitle: Odile sings\ntype: insight\n---\n\n# Odile sings\n\nShe sings.\n", encoding="utf-8")
    link = f"[[{target.removesuffix('.md')}]]"
    old = _save(vault, source_schema, title="Odile and dinner", content=f"Dinner with {link}.\n")
    _replace(vault, source_schema, old)
    with pytest.raises(delete_file.DeleteFileError) as refused:
        delete_file.delete_file(vault, path=target, confirm=True)
    assert refused.value.code == "INBOUND_LINKS"
    assert old.path in refused.value.reason


def test_a_reader_who_may_not_read_the_successor_gets_neither_page(vault, source_schema, vault_backend, monkeypatch):
    """Catches a reply that falls back to the old page for a caller from whom the successor is withheld."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    new = _replace(vault, source_schema, old)
    prepare_vault(vault)
    with backend_writer(vault):
        hits = find.find(vault, query="Odile dinner", mode="keyword", limit=10, admit_path=lambda path: path != new)
        monkeypatch.setattr(source_corrections, "_authorizer", lambda _root: lambda path: path != new)
        with pytest.raises(ValueError, match="NOT_FOUND"):
            commands.op_get(vault, old.path)
        with pytest.raises(get_page.GetError) as withheld:
            commands.op_provenance_report(vault, path=old.path)
        with pytest.raises(get_page.GetError) as missing:
            commands.op_provenance_report(vault, path=f"{old.path}-missing")
    assert withheld.value.code == missing.value.code
    assert withheld.value.reason == missing.value.reason.replace("-missing", "")
    assert not {hit.path for hit in hits} & {old.path, new}


@FILE_MODE
@pytest.mark.parametrize("damage", [b"", b"{not json", b'{"version": 99}'])
def test_a_receipt_that_cannot_be_read_still_silences_its_source(vault, source_schema, damage):
    """Catches a silence that parses the receipt and lets the old page speak again when that fails."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    _replace(vault, source_schema, old)
    _receipt(vault).write_bytes(damage)
    unread = {door: call for door, call in DOORS.items() if door not in ECHOES_THE_PATH}
    assert not {door for door, call in unread.items() if _names(call(vault, old.path), old.path)}


@FILE_MODE
def test_a_source_that_no_index_can_place_is_still_silent(vault, source_schema, monkeypatch):
    """Catches "could not look" taken for "nothing replaced": while the id index and its sidecar are both behind, a
    running service cannot say which page a receipt means, and the old page spoke again."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    _replace(vault, source_schema, old)
    _warm(vault)
    _publish(vault)
    monkeypatch.setattr(source_corrections, "_SILENCE", {})
    with monkeypatch.context() as behind:
        behind.setattr(memory_refs, "owners_by_id_without_walk", lambda *_args, **_kwargs: None)
        behind.setattr(memory_refs, "recorded_owner_paths", lambda *_args, **_kwargs: ())
        behind.setattr(readiness, "runtime_managed", lambda: True)
        unplaced = source_corrections.silence(vault).unplaced
    assert len(unplaced) == 1, "control: nothing can place the page"
    monkeypatch.setattr(source_corrections, "_owners", lambda _root, identities: ({}, identities))
    assert _named_by(vault, old.path) == set()


@FILE_MODE
def test_a_page_is_checked_once_for_each_request_while_its_source_has_no_place(vault, source_schema, monkeypatch):
    """Catches a graph query that reads the id of one page again for every row that names it."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    _replace(vault, source_schema, old)
    monkeypatch.setattr(source_corrections, "_owners", lambda _root, identities: ({}, identities))
    looked, look = [], source_corrections._identity_at
    monkeypatch.setattr(source_corrections, "_identity_at", lambda root, path: looked.append(path) or look(root, path))
    for request in (1, 2):
        with source_corrections.one_request():
            assert [source_corrections.silence(vault).covers(old.path) for _row in range(3)] == [True] * 3
        assert looked == [old.path] * request


@FILE_MODE
@pytest.mark.parametrize("fault, says, never_says", [
    ("damaged", "the receipt cannot be read", "neither"),
    ("gone", "neither the corrected Source nor its replacement", "receipt"),
])
def test_the_audit_reports_a_correction_that_leads_nowhere(vault, source_schema, fault, says, never_says):
    """Catches a corrected Source that leads to no page while nobody is told, a finding that calls a replacement
    silent which still answers, and one that asks the owner to restore what they removed together with the Source."""
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=BODY)
    new = _replace(vault, source_schema, old)

    def reported() -> list[dict]:
        reply = commands.op_audit(vault, categories=["source_correction_unanswered"], detail="full")
        assert not _names(reply, "")
        return reply["findings"]

    assert reported() == [], "control: a correction whose replacement answers is no finding"
    receipt = _receipt(vault)
    if fault == "damaged":
        receipt.write_bytes(b"{not json")
    else:
        (vault / new).unlink()
    [finding] = reported()
    assert finding["path"] == receipt.relative_to(vault).as_posix()
    assert says in finding["detail"] and never_says not in finding["detail"]
    if fault == "gone":
        assert "unless its owner had it removed for good" in finding["proposed_fix"]
    assert (new in json.dumps(commands.op_find(vault, query="Odile dinner", limit=10), default=str)) == (fault == "damaged")
    (vault / old.path).unlink()
    assert reported() == []


@FILE_MODE
def test_saving_the_forgotten_words_again_is_a_new_source(vault, source_schema):
    """Catches a save that answers "already kept" with the replaced page, which no reply shows any more."""
    first = commands.op_capture_source(vault, source_schema, title="Odile", content=BODY, source_kind="session")["source"]
    old = Saved(first["path"], (vault / first["path"]).read_text(encoding="utf-8"))
    _publish(vault)
    again = commands.op_capture_source(vault, source_schema, title="Odile", content=BODY, source_kind="session")["source"]
    assert again["path"] == old.path, "control: the same words are kept once"
    _replace(vault, source_schema, old)
    _publish(vault)
    later = commands.op_capture_source(vault, source_schema, title="Odile", content=BODY, source_kind="session")["source"]
    assert later["path"] != old.path and later.get("capture_outcome") != "reused"
