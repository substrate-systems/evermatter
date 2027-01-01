"""The engine's side of a recall's leads, claims, skills, continuity, due rows and citations, held to Python's answers.

``PYTHONPATH=tests pytest -p conftest native/test_recall_work_parity.py`` runs it.
"""

from __future__ import annotations

import json
import re
import sys
import time
import uuid
from pathlib import Path, PurePosixPath

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

import test_recall_parity  # noqa: E402
import test_vector_search_parity  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    vault_root,  # noqa: F401
)
from test_recall_parity import (  # noqa: E402, F401
    LEDGER,
    compact,
    compiled_at,
    coordinator_url,
    engine_recall,
    ledger,
    packets,
    places,
    register,
    same_parts,
)
from test_working_set_carry import _ORDINARY_NOTES, _ORDINARY_PROSE  # noqa: E402

from evermatter import (  # noqa: E402
    bm25,
    collection_claims,
    context_task,
    due_state,
    extraction_parts,
    page_citations,
    read_engine_recall_work,
    recall_recording,
    record_governance,
    semantic_contract,
    source_corrections,
    working_set,
    working_set_index,
)
from evermatter.governance.principal import (  # noqa: E402
    library_scope,
    owner_principal,
    request_scope,
)

pytestmark = pytest.mark.timeout(550)

WORK = Path(__file__).resolve().parent / "read-engine/src/recall/work"


def vectors(name):
    return [json.loads(line) for line in (WORK / name).read_text(encoding="utf-8").splitlines()]


def test_the_engines_rankings_are_the_workers_own():
    """The engine's unit test ranks these documents and compares with this file. A stale file would let a lead stand in
    another place than in the worker."""
    for case in vectors("okapi_vectors.txt"):
        documents = {path: text.split() for path, text in case["documents"].items()}
        statistics = bm25.CorpusStatistics.of(documents)
        assert statistics.idf_floor == case["floor"], case["name"]
        ranked = statistics.score(documents, case["asked"], len(documents))
        assert [list(row) for row in ranked] == case["ranked"], case["name"]


def test_the_engines_routes_are_the_workers_own():
    """The engine's unit test routes these turns with the words on the first line. A stale file would let a turn lead with
    a collection that the worker leaves out."""
    words, *cases = vectors("routing_vectors.txt")
    assert words == read_engine_recall_work.claim_words()
    assert {case["route"] is None for case in cases} == {True, False}
    for case in cases:
        declared = {path: record_governance.declared_claims({"subjects": claims}) for path, _, claims in case["targets"]}
        targets = [
            collection_claims.RoutingTarget(collection=path, title=title, claims=declared[path], natural_key=())
            for path, title, _ in case["targets"] if declared[path]
        ]
        route = collection_claims.route_turn(working_set_index.terms_of(case["turn"]), targets)
        assert (route and route["collection"]) == case["route"], case["turn"]


def page(heading, body, **fields):
    """A page's text. A field's name and value stand as they are written in YAML."""
    header = {"type": "insight", "status": "active", "updated": "2026-09-01"} | fields
    lines = "\n".join(f"{name}: {value}" for name, value in header.items())
    return f"---\n{lines}\n---\n\n# {heading}\n\n{body}\n"


NOTES = "Knowledge Base/Notes/Insights"
RESEARCH = "Knowledge Base/Sources/Research"
SKILLS = "Knowledge Base/Skills"
#: What a turn about a lighthouse's lamp reaches: notes compiled from a Source, a method's unit, skills that are offered
#: or not, a note that another replaced, and more links than a lead lists.
LAMP = {
    f"{NOTES}/lantern-oil-mix.md": page(
        "Lantern oil mix",
        "## Summary\n\nTwo parts of rapeseed oil and one of paraffin burn without soot.\n\n## Observations\n\n"
        "- [technique] Warm the lantern oil before mixing the paraffin into it. ^warm\n"
        "- [finding] Cold paraffin clouds the lantern oil. ^cloud\n\n## Relations\n\n"
        "- supports [[Wick trimming]]\n- contradicts [[Whale oil rule]]\n- links_to [[Harbour beacon log]]\n",
        sources=f'["[[{RESEARCH}/paraffin-soot-trial]]"]',
    ),
    f"{NOTES}/wick-trimming.md": page(
        "Wick trimming",
        "## Summary\n\nA wick that is cut square burns level. See [[Lantern oil mix]] for `[[code]]` and the [[Beacon "
        "schedule|rota]].\n\n## Procedure: trim the lantern wick\n\nCut the wick square, then char it once.\n",
        summary="How a wick is cut.",
    ),
    f"{NOTES}/whale-oil-rule.md": page(
        "Whale oil rule", "## Summary\n\nWhale oil only in the lantern.\n", status="superseded",
        superseded_by='"[[Lantern oil mix]]"',
    ),
    f"{NOTES}/harbour-beacon-log.md": page(
        "Harbour beacon log",
        "The beacon was relit after the storm.\n\n" + "\n".join(
            f"- [[{name}]] was read with the beacon." for name in (
                "Lantern oil mix", "Wick trimming", "Beacon schedule", "Cargo Sled", "Marit Solheim",
                "Northern corridor", "Paraffin soot trial",
            )
        ),
    ),
    f"{NOTES}/beacon-schedule.md": page(
        "Beacon schedule", "## Summary\n\nWho lights the beacon on which night, and who trims the lantern wick.\n\n"
        "## Relations\n\n- derived_from [[Wick trimming]]\n- part_of [[Harbour beacon log]]\n",
        type="research-note",
    ),
    # A title that starts with a day is a text all the same.
    f"{NOTES}/lantern-count.md": page(
        "Lantern count", "Four lanterns hang in the shed, and one is lit.\n", title="2026-09-03 lantern shed count",
    ),
    f"{NOTES}/untyped-lantern.md": "# [[Lamp]] Lantern shelf\n\nThe spare lantern stands on the shelf.\n",
    f"{RESEARCH}/paraffin-soot-trial.md": page(
        "Paraffin soot trial",
        "Lantern oil mixes were burned with paraffin for an hour. Paraffin and lantern oil gave soot when cold.\n",
        type="source", source_type="research",
    ),
    f"{SKILLS}/lantern-care/SKILL.md": page(
        "Lantern care", "Open the lantern, trim the wick, fill the oil, polish the lens.\n", type="procedure",
        name="lantern-care", description="Use when a lantern smokes or its oil runs low.",
    ),
    f"{SKILLS}/lantern-drill/SKILL.md": page(
        "Lantern drill", "Light the lantern in the dark, with oil and wick laid out.\n", type="procedure",
        name="lantern-drill", description="Use for the lantern drill.", **{"disable-model-invocation": "true"},
    ),
    f"{SKILLS}/lantern-polish/SKILL.md": page(
        "Lantern polish", "Polish the lantern's lens with oil and chalk.\n", type="procedure", status="superseded",
        name="lantern-polish", description="Use to polish a lantern.",
    ),
}
SLED_TURN = "The Cargo Sled carries lantern oil to the harbour beacon; what limits its load?"
LAMP_TURNS = (
    "How do I mix the lantern oil so that the paraffin does not leave soot?",
    "lantern oil mix",
    "Who trims the wick of the lantern, and on which night is the beacon lit?",
    "which procedure trims a wick square",
    "harbour beacon log",
    SLED_TURN,
    "whale oil rule for the lantern",
    "Is there a spare lantern?",
    "lantern shed count of September",
    compiled_at("How do I mix the lantern oil so that the paraffin does not leave soot?", 1500),
    compiled_at("Who trims the wick of the lantern, and on which night is the beacon lit?", 800),
    compiled_at(SLED_TURN, 2600),
    # The agent's own line of what the turn is about finds pages beside it, and some that both find.
    {"turn": "What should be bought this week?", "conversation": {"focus": "Trimming the wick of a lantern"}},
    {"turn": "harbour beacon log", "conversation": {"focus": "Paraffin soot from cold lantern oil"}},
)


#: Notes that differ in their number alone. The test's encoder does not know the numbers, and gives all one vector.
COPIES = {
    f"{NOTES}/lantern-order-{at}.md": page(
        f"Lantern order {at:05}", "The chandler was asked for oil, a wick and a square lens before the winter.\n",
    ) for at in range(400, 408)
}
COPY_TURN = "Was the chandler asked for oil, a wick and a square lens before the winter?"
#: Things that a turn can name, enough of them to say how near to a turn chance alone brings one.
STORES = {
    f"Knowledge Base/Systems/{name}.md": page(name, f"## Summary\n\n{lede}\n", type="note")
    for name, lede in {
        "Mixing bench": "How to mix lantern oil so that the paraffin does not leave soot.",
        **{f"{of} {kind}": f"{how} {kind} for {of.lower()}."
           for of in ("Tar", "Rope", "Sail", "Chain", "Barrel", "Cork", "Pitch")
           for how, kind in (("Dry", "shed"), ("High", "loft"), ("Open", "yard"), ("Cool", "cellar"),
                             ("Long", "bench"), ("Iron", "rack"), ("Narrow", "locker"), ("Wooden", "crate"))},
    }.items()
}
#: The encoder's size for the turns above. With fewer, chance alone brings a page near a turn.
WIDTH = 320


def words_of(pages, turns):
    """What the encoder knows of these texts: every word, and the number of each ordinary note."""
    asked = [turn if isinstance(turn, str) else f"{turn['turn']} {turn.get('conversation', {}).get('focus', '')}"
             for turn in turns]
    known = {word for text in (*pages.values(), *asked, _ORDINARY_PROSE) for word in re.findall("[A-Za-z]+", text)}
    return [*sorted(known - {*test_vector_search_parity.WORDS}), *(f"{at:05}" for at in range(_ORDINARY_NOTES))]


def install_knowing(tmp_path, monkeypatch, pages, turns):
    """Serve an encoder that knows the words of these texts, so that a page is near a turn that shares its words."""
    plain = test_vector_search_parity.tokenizer_json

    def fuller():
        spec = plain()
        spec["model"]["vocab"] += [(f"\u2581{word}", -2.0) for word in words_of(pages, turns)]
        return spec

    monkeypatch.setattr(test_vector_search_parity, "WIDTH", WIDTH)
    monkeypatch.setattr(test_vector_search_parity, "tokenizer_json", fuller)
    test_vector_search_parity.install_encoder(tmp_path / "model", monkeypatch)


@pytest.fixture
def after_indexing(monkeypatch):
    """Let a test bring the worker into the state of a running service, once the pages are indexed."""
    folded, steps = test_recall_parity.indexed, []

    def indexed(root):
        folded(root)
        for step in steps:
            step(root)

    monkeypatch.setattr(test_recall_parity, "indexed", indexed)
    return steps.append


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("meaning", [False, True], ids=["words", "vectors"])
def test_a_turn_leads_to_the_pages_that_the_worker_leads_it_to(
    vault_root, engine, tmp_path, monkeypatch, packets, meaning,  # noqa: F811
):
    """A lead that is missing, out of place or without its reason sends an agent to the wrong page, or to none."""
    pages, turns, near, named = LAMP | COPIES, (*LAMP_TURNS, COPY_TURN), [], []
    if meaning:
        pages |= STORES
        resident, signatures = working_set._resident_vector_paths, working_set.signature_evidence

        def watched(*args, **kwargs):
            paths, state = resident(*args, **kwargs)
            near.append(paths)
            return paths, state

        def banded(*args, **kwargs):
            found = signatures(*args, **kwargs)
            named.append(found[:2])
            return found

        monkeypatch.setattr(working_set, "_resident_vector_paths", watched)
        monkeypatch.setattr(working_set, "signature_evidence", banded)
        install_knowing(tmp_path, monkeypatch, pages, turns)
    # More copies of one text than the engine can try in every order. They are near to both of these turns.
    carried = dict.fromkeys((COPY_TURN, SLED_TURN), "vector_lane") if meaning else ()
    served = same_parts(vault_root, engine, tmp_path, packets, pages, turns, carried=carried, meaning=meaning)
    if meaning:
        # Pages lead by their vectors, the copies too.
        assert {path for paths in near for path in paths} & {*LAMP}, near
        assert max(len({*paths} & {*COPIES}) for paths in near) > 4, near
        # A thing leads by its vector too, and where no thing does, the copies that share the turn's words.
        assert {state for _, state in named} == {"ready"} and any(any(bands.values()) for bands, _ in named), named
        related = [[lead["title"] for lead in packet["turn_slice"]["items"] if lead["match"] == "related"] for packet in served]
        assert max(map(len, related)) > 1, related
    leads = [lead for packet in served for lead in packet["task_context"]["candidates"]]
    gaps = {gap["reason"] for packet in served for gap in packet["task_context"]["missing"]}
    # The turns reach what this test is about.
    assert {"links", "links_omitted", "name", "carrier"} <= {key for lead in leads for key in lead}
    assert {link["tier"] for lead in leads for link in lead.get("links", ())} >= {0, 1, 3}
    assert "budget" in gaps
    assert {tuple(lead["origins"]) for lead in leads} == {("turn",), ("focus",), ("turn", "focus")}


#: One paragraph under one title in two pages has one vector. The first page says more, so the words of a turn find the
#: second one before it, and the nearness of each decides which of the two leads. Each lists a link, with which a page
#: that the turn slice serves is named again as a lead.
TWIN = "The brass bucket for the ash stands behind the stove, and is emptied before dawn."
TWINS = {
    f"{NOTES}/{path}.md": page("Ash bucket", f"{TWIN}\n\n{more}## Relations\n\n- links_to [[Wick trimming]]\n")
    for path, more in (("ash-bucket", "Gravel, nails and twine lie in a crate. " * 8 + "\n\n"), ("zinc/ash-bucket", ""))
}
TWIN_TURNS = tuple(f"Who emptied the brass bucket for the ash {when}?" for when in (
    "before dawn", "behind the stove", "on Monday", "after the storm", "at noon", "last winter", "with a shovel",
    "in the shed", "for the baker", "without gloves", "beside the pump", "during the thaw",
))


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_two_pages_with_one_text_lead_as_the_worker_ranks_them_or_the_turn_goes_back(
    vault_root, engine, tmp_path, monkeypatch, packets,  # noqa: F811
):
    """Catches an engine that ranks pages with one vector by their paths. The worker does not give one vector one score in
    each row, so there the second page can lead, and an agent would read the other one first."""
    pages, turns, back = LAMP | STORES | TWINS, (*TWIN_TURNS, "lantern oil mix", "harbour beacon log"), []

    def carried(refused):
        back.extend(refused)
        return dict.fromkeys(refused.keys() & {*TWIN_TURNS}, "vector_lane")

    install_knowing(tmp_path, monkeypatch, pages, turns)
    served = same_parts(vault_root, engine, tmp_path, packets, pages, turns, carried=carried, meaning=True)
    leads = [[lead["title"] for lead in packet["task_context"]["candidates"]] for packet in served[:len(TWIN_TURNS)]]
    both = sum(titles.count("Ash bucket") == 2 for titles in leads)
    assert both and back, (both, back, leads[0])


#: A lead with five typed relations, all that a lead lists. The first of their lines names one page more, and so does the
#: first paragraph that stands in for the bare second line.
YARD = {
    f"{NOTES}/rope-walk.md": page(
        "Rope walk",
        "## Summary\n\nTarred rope is laid in the long shed.\n\n## Relations\n\n"
        "- supports [[Hemp store]] after the [[Quarry gate]]\n- derived_from [[Yarn count]]\n- contradicts [[Wet lay]]\n"
        "- part_of [[Yard year]]\n- supports [[Bollard wear]]\n",
    ),
    f"{NOTES}/hemp-store.md": page("Hemp store", "Bales stand on battens.\n"),
    f"{NOTES}/quarry-gate.md": page("Quarry gate", "The hinge was greased twice.\n"),
    f"{NOTES}/yarn-count.md": page("Yarn count", "Counted by hand below the [[Loft hatch]].\n"),
    f"{NOTES}/loft-hatch.md": page("Loft hatch", "It opens to the north.\n"),
    f"{NOTES}/wet-lay.md": page("Wet lay", "Strands swell and part.\n"),
    f"{NOTES}/yard-year.md": page("Yard year", "Each season in one table.\n"),
    f"{NOTES}/bollard-wear.md": page("Bollard wear", "Grooves show where lines ran.\n"),
}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_each_page_that_the_reason_of_a_link_names_has_a_record(
    vault_root, engine, tmp_path, monkeypatch, packets,  # noqa: F811
):
    """The door decides the release of the pages that the engine records, and of no others. A title inside the reason of
    another page's link is no reference that the door could look for, so that page could leave although it is closed."""
    replies = []

    def recall(client, root, args):
        replies.append(engine_recall(client, root, args))
        return replies[-1]

    monkeypatch.setattr(test_recall_parity, "engine_recall", recall)
    served = same_parts(vault_root, engine, tmp_path, packets, LAMP | YARD, (
        "rope walk", "Where is tarred rope laid, in the long shed of the rope walk?",
    ))
    beside = {"Quarry gate": f"{NOTES}/quarry-gate.md", "Loft hatch": f"{NOTES}/loft-hatch.md"}
    for packet in served:
        assert places(packet, "Hemp store after the Quarry gate") and places(packet, "below the Loft hatch"), packet
        shown = [place for title in beside for place in places(packet, title)]
        assert all(place.endswith(".why") for place in shown), f"control: only reasons of links name these pages: {shown}"
    told = [reply for reply in replies if reply.status == "served"]
    assert told
    for reply in told:
        shown = {path for title, path in beside.items() if places(reply.reply, title)}
        assert shown <= {record["path"] for record in reply.records}, reply.records


#: The identity of a page: this engine leaves the units of a page without one to Python.
OWN_ID = "00000000-0000-4000-8000-{:012d}"

#: Units that hold their link in a row: with text, without, over two lines with a name for the block, under a second heading,
#: in a page that links the lead, and twice to one page.
GLASS = {
    f"{NOTES}/kiln-roster.md": page(
        "Kiln roster",
        "The kiln roster names who fires the glass kiln.\n\n"
        "## Finding\n- relations: supports: [[Annealing shelf]]\n\nFires only after the shelf is swept,\nas the founder asked.\n\n"
        "Not this second paragraph.\n\n"
        "## Risk\n- relations: relates_to: [[Annealing shelf]]\n\nSaid of another thing.\n\n"
        "## Claim\n- id: sand\n- relations: relates_to: [[Sand merchant]]\n- as_of: 2026-04-01\n\n"
        "Framework contract for [[Sand merchant|sand]], renewed each spring. ^terms\n\n"
        "## Constraint\n- relations: relates_to: [[Empty crate]]\n\n### Detail\n\nUnder a second heading.\n",
        evermatter_id=OWN_ID.format(1),
    ),
    f"{NOTES}/annealing-shelf.md": page("Annealing shelf", "The shelf cools slowly."),
    f"{NOTES}/sand-merchant.md": page("Sand merchant", "A quarry in the north."),
    f"{NOTES}/empty-crate.md": page("Empty crate", "It held the old moulds."),
    f"{NOTES}/apprentice-book.md": page(
        "Apprentice book", "## Finding\n- relations: supports: [[Kiln roster]]\n\nSecond cousin of the firer.\n",
        evermatter_id=OWN_ID.format(2),
    ),
}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_reason_of_a_units_link_is_the_units_own_text(vault_root, engine, tmp_path, packets):  # noqa: F811
    """A unit's row only names the link, so both engines quote what the unit says, or else the other page's lede."""
    served = same_parts(vault_root, engine, tmp_path, packets, GLASS, (
        "kiln roster", "Who fires the glass kiln by the kiln roster?",
    ))
    for packet in served:
        for words in (
            "Fires only after the shelf is swept, as the founder asked.", "renewed each spring.", "Second cousin of the firer.",
        ):
            assert places(packet, words), (words, packet)
        assert not [place for place in places(packet, "relations:") if place.endswith(".why")], packet


def logbook(*claims):
    """A page whose claims refine the statements of another page: an id, the statement, and the words."""
    return {f"{NOTES}/logbook.md": page("Logbook", "\n".join(
        f"## Claim\n- id: {own}\n- relations: refines: [[Kestrel printing press#{of}]]\n\n{words}\n" for own, of, words in claims
    ))}


PRESS = {
    f"{NOTES}/a17.md": page(
        "Kestrel printing press",
        "## Claim\n- id: m12\n\nThe studio's small proofing machine is on the oak bench.\n\n"
        "## Claim\n- id: m47\n\nIts pressure controls are set for cloth.\n",
    ),
    f"{NOTES}/studio-lights.md": page("Studio lights", "The lamps warm up slowly."),
}
SEAT = ("p73", "m12", "The oak bench is at the back, just beside the east window.")
TRIAL = ("p06", "m47", "The old advice to use grey assumed smooth stock. The blue pad kept the impression even on linen.")


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("claims", [
    (SEAT, TRIAL), (TRIAL, SEAT), ((SEAT[0], "m47", SEAT[2]), (TRIAL[0], "m12", TRIAL[2])),
], ids=["as-written", "reversed", "swapped"])
def test_two_statements_that_link_one_page_both_keep_their_reason(vault_root, engine, tmp_path, packets, claims):  # noqa: F811
    """Catches a second relation between two pages that is dropped, and a statement that is quoted for another's relation."""
    served = same_parts(vault_root, engine, tmp_path, packets, PRESS | logbook(*claims), (
        "Kestrel printing press settings for rough textiles?", "Kestrel printing press location?",
    ))
    for packet in served:
        for own, of, words in claims:
            assert places(packet, f"[{own}\u2192{of}] {words[:12]}"), (own, packet)


#: A page that a message names by its title or its other name, a page with a rule that links it, one with a position that
#: it links, one that shares a common word, and one with a title in a script that only some of this engine's words read.
POTTERY = {
    f"{NOTES}/pottery.md": page(
        "Pottery firing schedule", "The pottery fires on weekdays. See [[Slow cooling]].",
        aliases='["Clay shed"]', evermatter_id=OWN_ID.format(1),
    ),
    f"{NOTES}/slow-cooling.md": page(
        "Slow cooling", "- [preference] I prefer a slow cool for celadon (2026-03-02) ^slow-cool", evermatter_id=OWN_ID.format(2),
    ),
    f"{NOTES}/resting-times.md": page(
        "Blue glaze rest times",
        "What needs rest before the blue glaze. Part of [[Pottery firing schedule]].\n\n"
        "- [constraint] Bisque ware rests a full day before the blue glaze (2026-03-01) ^rest",
        evermatter_id=OWN_ID.format(3),
    ),
    f"{NOTES}/glaze-cafe.md": page("\u0393\u03bb\u03ac\u03c3\u03bf café", "Serves soup at noon."),
    f"{NOTES}/dry-stone-walls.md": page("Dry stone walls", "A dry wall stands without mortar.", aliases="[2026-01-02, Cairn]"),
}


def reasons(packet):
    """The reason of every part that has one."""
    task = packet.get("task_context") or {}
    parts = [*(packet.get("turn_slice") or {}).get("items", ()), *task.get("candidates", ())]
    parts += [link for item in task.get("candidates", ()) for link in item.get("links") or ()]
    for block in ("standing_rules", "positions"):
        parts += (packet.get(block) or {}).get("items", ())
    return [part["because"] for part in parts if "because" in part]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_reasons_of_the_parts_are_python_s(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Catches a reason that only one engine gives, a page that is called named because it shares a word, and a name that
    the engine misses."""
    served = same_parts(vault_root, engine, tmp_path, packets, POTTERY, (
        "What does the pottery firing schedule need before the blue glaze?",
        "Which rest times does the blue glaze need?",
        "Does the clay shed's pottery fire on weekdays?",
        "how long does the blue glaze need to dry?",
        "When does the cafe serve soup?",
        {"turn": "What rests first?", "conversation": {"focus": "blue glaze in the pottery firing schedule"}},
    ))
    told = [reasons(packet) for packet in served]
    named = {"reason": "named", "of": "pottery firing schedule"}
    belongs = {"reason": "belongs", "of": f"evermatter://memory/{OWN_ID.format(1)}"}
    assert named in told[0], told[0]
    for block in ("standing_rules", "positions"):
        assert [item["because"] for item in served[0][block]["items"]] == [belongs], (block, served[0][block])
    assert {"reason": "words", "of": ["rest", "blue", "glaze"]} in told[1], told[1]
    assert {"reason": "named", "of": "clay shed's"} in told[2], told[2]
    assert {"reason": "words", "of": ["dry"]} in told[3], told[3]
    assert named in told[5], told[5]


TALKS = "Evidence/Talks/audio"


def talk(name, line, kind="audio", status="active"):
    """The page of a recording, with one timed line of its transcript."""
    return (
        f'---\ntype: source\ntitle: "Evidence: {name}"\nstatus: {status}\nsource_type: unclassified\nmedia_type: {kind}\n'
        f"evidence_file: Knowledge Base/{TALKS}/{name}\nextracted_by: faster-whisper:large-v3+timed+diarized\n---\n\n"
        f"# Evidence: {name}\n\n## Extracted text\n\n[0:05] [Speaker A]: {line}\n"
    )


#: What was said in recordings that no page cites, of which one is out of date, and in three that one page cites each.
SAID = {
    "gulls": "Gulls nested under the northern gutter and nobody chased them away.",
    "ferry": "Ferry tickets went up twice before anyone complained loudly.",
    "anchor": "Anchor chains rusted because salted puddles stayed on deck.",
    "divers": "Divers found copper nails beneath the sunken jetty.",
    "pilots": "Pilots lashed spare oars inside our chartroom doorway.",
}
SPOKEN = {
    f"Knowledge Base/{TALKS}/gulls.wav.md": talk("gulls.wav", SAID["gulls"]),
    f"Knowledge Base/{TALKS}/ferry.wav.md": talk("ferry.wav", SAID["ferry"], status="superseded"),
    f"Knowledge Base/{TALKS}/anchor.wav.md": talk("anchor.wav", SAID["anchor"]),
    f"Knowledge Base/{TALKS}/divers.mp4.md": talk("divers.mp4", SAID["divers"], kind="video"),
    f"Knowledge Base/{TALKS}/pilots.wav.md": talk("pilots.wav", SAID["pilots"]),
    f"{NOTES}/anchor-chains.md": page(
        "Anchor chains", "Double seams hold in a gale.\n", sources=f'["[[{TALKS}/anchor.wav]]"]',
    ),
    f"{NOTES}/varnish-drying.md": page(
        "Varnish drying", "Thin coats harden overnight.\n", sources=f'["[[{TALKS}/divers.mp4]]"]',
    ),
    # An Entity carries a recording's line as a note does.
    "Knowledge Base/Entities/People/orla-finch.md": page(
        "Orla Finch", "Keeps tower keys on Sundays.\n", type="entity", entity_type="person",
        sources=f'["[[{TALKS}/pilots.wav]]"]',
    ),
}
#: An Entity that leads for the turn about the chandler, and lists a recording as its Source. As many pages as may
#: lead are nearer to that turn than the recording is, so the recording comes with the Entity or not at all.
LENSES = f"Knowledge Base/{TALKS}/lenses.wav.md"
LED = {
    LENSES: talk("lenses.wav", "Asked for oil, the chandler sold a square lens before our winter began."),
    "Knowledge Base/Entities/People/wren-tallow.md": page(
        "Wren Tallow",
        # The first paragraph shares no word with the turn, or the slice of the turn would serve the Entity.
        "Rows out at dusk.\n\n## Log\n\nThe chandler was asked for oil, a wick and a square lens before the winter.\n",
        type="entity", entity_type="person", sources=f'["[[{TALKS}/lenses.wav]]"]',
    ),
    **{f"{NOTES}/chandler-{thing}.md": page(
        f"Chandler {thing}", f"The chandler was asked for oil, a wick, a square lens and a {thing} before the winter.\n",
    ) for thing in ("bucket", "funnel", "sieve", "ladle", "kettle", "broom", "basket", "jug", "crate", "candle", "rope")},
}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_recording_is_reported_as_the_worker_reports_it(
    vault_root, engine, tmp_path, monkeypatch, packets,  # noqa: F811
):
    """The engine has no passages. Unless it refuses, a line that only a recording holds is lost and nobody is told."""
    outcomes = {
        SAID["gulls"]: "not_cited",
        # A page's status hides no recording.
        SAID["ferry"]: "not_cited",
        # The turn names the page that cites the recording, so another block of the reply serves that page.
        SAID["anchor"]: "left_out",
        "lantern oil mix": "none_qualified",
        SAID["divers"]: "brought_in",
        SAID["pilots"]: "brought_in",
    }
    pages, choose, near = LAMP | STORES | SPOKEN, recall_recording.choose, set()

    def watched(*args, reading, **kwargs):
        near.update(path for path, *_ in (reading.outside if reading else ()))
        return choose(*args, reading=reading, **kwargs)

    monkeypatch.setattr(recall_recording, "choose", watched)
    install_knowing(tmp_path, monkeypatch, pages, outcomes)
    carried = tuple(turn for turn, outcome in outcomes.items() if outcome == "brought_in")
    served = same_parts(vault_root, engine, tmp_path, packets, pages, tuple(outcomes), carried=carried, meaning=True)
    told = [packet["task_context"].get("cited_recording", {}).get("outcome") for packet in served]
    assert dict(zip(outcomes, told, strict=True)) == outcomes
    # Each recording is near its turn, so none of them is passed over for its score alone.
    assert near >= {path for path in SPOKEN if TALKS in path}, near


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_recording_comes_with_the_entity_that_leads_as_the_worker_brings_it(
    vault_root, engine, tmp_path, monkeypatch, packets,  # noqa: F811
):
    """Catches an engine that looks for the recordings of the notes that lead, and not of an Entity: the line is lost, and
    nobody is told. This vault stands alone, because each word of a page changes what the test's encoder finds near."""
    pages, choose, nearer = LAMP | STORES | LED, recall_recording.choose, [0]

    def watched(*args, reading, **kwargs):
        if reading:
            nearer.extend(
                sum(score > best for score in reading.ranked.values())
                for best, *_ in reading.best_rows({LENSES}).values()
            )
        return choose(*args, reading=reading, **kwargs)

    monkeypatch.setattr(recall_recording, "choose", watched)
    install_knowing(tmp_path, monkeypatch, pages, (COPY_TURN,))
    [packet] = same_parts(
        vault_root, engine, tmp_path, packets, pages, (COPY_TURN,), carried=(COPY_TURN,), meaning=True,
    )
    assert packet["task_context"]["cited_recording"]["outcome"] == "attached"
    # As many pages as may lead are nearer to the turn, so the recording does not lead by itself.
    assert max(nearer) >= context_task.MAX_CANDIDATES, nearer


EPISODES = "Knowledge Base/Sources/Episodes"


def revision(hour, title, body, **fields):
    """One revision of a session's recap: its path and its text."""
    name = f"2026-03-02-lantern-lens-order-ep0123456789ab-20260302t{hour:02d}0000000000-{hour:08x}"
    return f"{EPISODES}/{name}.md", page(
        title, body, type="source", source_type="episode", captured=f"2026-03-02T{hour:02d}:00:00Z",
        episode="ep-0123456789ab0123456789ab01234567", client="codex", **fields,
    )


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_replaced_source_appears_nowhere_in_a_recall(vault_root, engine, tmp_path, packets):  # noqa: F811
    """A person replaces a Source to take words back. A recall that names the old one, its part, or a link to it gives
    them back."""
    old = f"{RESEARCH}/paraffin-soot-trial.md"
    part = f"{extraction_parts.folder_for(PurePosixPath(old))}/part-002.md"
    # Of the recaps of one conversation the newest leads, so the older one leads only when the newest is silent.
    kept, kept_text = revision(1, "Lantern glass quotes", "Two quotes for the lantern glass are open.\n")
    recap, recap_text = revision(2, "Lantern glass bill", "The lantern glass is paid, so no quote is open.\n")
    replaced = {name: str(uuid.uuid5(uuid.NAMESPACE_URL, name)) for name in (old, recap)}
    for identity in replaced.values():
        receipt = source_corrections.receipt_root(vault_root) / f"{identity}.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text("{}", encoding="utf-8")

    def identified(name, text):
        return text.replace("---\n", f"---\nevermatter_id: {replaced[name]}\n", 1)

    served = same_parts(vault_root, engine, tmp_path, packets, LAMP | {
        old: identified(old, LAMP[old]),
        part: page("Paraffin soot trial, second hour", "Lantern oil with paraffin gave soot again.", type="source",
                   source_type="research"),
        kept: kept_text, recap: identified(recap, recap_text),
    }, (*LAMP_TURNS, "Paraffin soot trial", "Which quotes for the lantern glass are open?"))
    told = compact(served)
    assert kept in told, "a source that speaks is shown"
    assert not [name for name in (*replaced, *replaced.values(), part, "second hour", "glass bill") if name in told]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("meaning", [False, True], ids=["words", "vectors"])
def test_a_lead_is_the_newest_state_or_names_it(
    vault_root, engine, tmp_path, monkeypatch, packets, meaning,  # noqa: F811
):
    """An agent that is led to an old revision, or to a replaced note without a word about it, reports a state that no
    longer holds."""
    first, second, last = (
        revision(1, "Lantern lens order", "The lantern lens order is pending. Two glass quotes are open.\n"),
        revision(2, "Lantern lens order", "The lantern lens order is pending. One glass quote is open.\n",
                 status="superseded"),
        revision(3, "Lens fitted", "It was fitted, and nothing remains.\n"),
    )
    replaced, rule = {"status": "superseded"}, f"{NOTES}/whale-oil-rule.md"
    pages = LAMP | dict((first, second, last)) | {
        # Replaced twice, so the page at the end of the chain speaks. A link names a page by its file, never by its title.
        rule: LAMP[rule].replace("[[Lantern oil mix]]", f"[[{NOTES}/lantern-oil-mix]]"),
        f"{NOTES}/tallow-rule.md": page(
            "Tallow rule", "Only tallow for the lantern.\n", superseded_by='"[[whale-oil-rule]]"', **replaced,
        ),
        f"{NOTES}/tar-rule.md": page("Tar rule", "Only tar for the beacon.\n", **replaced),
        f"{NOTES}/peat-rule.md": page("Peat rule", "Only peat for the stove.\n", superseded_by='"[[Lost page]]"', **replaced),
        # A chain that comes back to its start has no current page, and so has one that ends at a replaced page.
        f"{NOTES}/coal-rule.md": page("Coal rule", "Only coal for the forge.\n", superseded_by='"[[coke-rule]]"', **replaced),
        f"{NOTES}/coke-rule.md": page("Coke rule", "Only coke for the kiln.\n", superseded_by='"[[coal-rule]]"', **replaced),
        f"{NOTES}/wax-rule.md": page("Wax rule", "Only wax for the candle.\n", superseded_by='"[[tar-rule]]"', **replaced),
    }
    turns = (
        "What is the state of the lantern lens order?",
        "Which glass quotes are open for the lens order?",
        "whale oil rule for the lantern",
        "tallow rule for the lantern",
        "tar rule for the beacon",
        "peat rule for the stove",
        "coal rule for the forge",
        "wax rule for the candle",
        {"turn": "tallow rule for the lantern", "max_chars": 1200},
        {"turn": "What should be bought this week?", "conversation": {"focus": "The pending lantern lens order"}},
    )
    if meaning:
        install_knowing(tmp_path, monkeypatch, pages, turns)
    served = same_parts(vault_root, engine, tmp_path, packets, pages, turns, meaning=meaning, files=True)
    leads = [lead for packet in served for lead in packet["task_context"]["candidates"]]
    led = {lead["source_ref"] for lead in leads}
    assert last[0] in led and not led & {first[0], second[0]}
    marked = {lead["title"]: lead.get("successor_ref") for lead in leads if lead.get("current") is False and "title" in lead}
    marks = [[lead.get(name) for name in ("title", "current", "successor_ref", "reason")] for lead in leads]
    assert marked["Tallow rule"] == marked["Whale oil rule"] is not None, marks
    assert {marked[f"{name} rule"] for name in ("Tar", "Peat", "Coal", "Wax")} == {None}


#: The names of files that the owner keeps beside the managed folder. Each is the name of a page too, and a recall for
#: the turn tells something by that name.
OWN_FILES = {
    "Quarry gate": "Where is tarred rope laid, in the long shed of the rope walk?",
    "whale-oil-rule": "tallow rule for the lantern",
    "willow-basket": "green willow splits",
}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("beside", [False, True], ids=["pages", "pages_and_files"])
def test_a_name_that_a_file_outside_of_the_store_has_is_left_to_python(
    vault_root, engine, tmp_path, packets, beside,  # noqa: F811
):
    """A page is named in the reason of a link, as the successor of a replaced page, and as the note that was made of a
    recap. When a file of the owner's own has that name too, Python takes the link for ambiguous. An engine that asks the
    store alone gives another reason, names a successor, and puts the note before its recap."""
    if beside:
        for name in OWN_FILES:
            file = vault_root / f"Workshop/{name}.md"
            file.parent.mkdir(exist_ok=True)
            file.write_text(page("A plan of my own", "Of my own.", type="insight"), encoding="utf-8")
    rule, trial = f"{NOTES}/whale-oil-rule.md", f"{EPISODES}/2026-03-02-willow-trial-ep0123456789ab-20260302t100000000000-01234567.md"
    pages = LAMP | YARD | {
        rule: LAMP[rule].replace("[[Lantern oil mix]]", f"[[{NOTES}/lantern-oil-mix]]"),
        f"{NOTES}/tallow-rule.md": page(
            "Tallow rule", "Only tallow for the lantern.\n", status="superseded", superseded_by='"[[whale-oil-rule]]"',
        ),
        trial: page(
            "Willow trial", "Green willow splits, green willow splits.\n", type="source", source_type="episode",
            captured="2026-03-02T10:00:00Z", episode="ep-0123456789ab0123456789ab01234567", client="codex",
            ingested_into='["[[willow-basket]]"]',
        ),
        # Words that many pages hold tell of none of them, so the notes stay in the list of leads.
        **{f"{NOTES}/{name.lower().replace(' ', '-')}.md": page(
            name, "Green willow splits when it is bent at once.\n", sources=f'["[[{trial[:-3]}]]"]',
        ) for name in ("Willow basket", "Willow crate", "Willow fence", "Willow gate", "Willow hurdle")},
    }
    turns = tuple(OWN_FILES.values())
    carried = dict.fromkeys(turns, "page_unported") if beside else ()
    walk, tallow, willow = same_parts(vault_root, engine, tmp_path, packets, pages, turns, carried=carried, files=True)
    assert bool(places(walk, "after the Quarry gate")) is not beside, walk["task_context"]
    [replaced] = [lead for lead in tallow["task_context"]["candidates"] if lead.get("title") == "Tallow rule"]
    assert ("successor_ref" in replaced) is not beside, replaced
    leads = [lead["title"] for lead in willow["task_context"]["candidates"]]
    assert (leads.index("Willow basket") < leads.index("Willow trial")) is not beside, (leads, willow.get("turn_slice"))


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_turn_leads_to_the_collection_whose_claims_it_covers(
    vault_root, engine, tmp_path, packets, register,  # noqa: F811
):
    """A collection that is not named keeps its rows from the agent, and one that is named wrongly sends it to other rows."""
    register(f"{LEDGER}/_collection.md", ledger(
        "Beacon ledger", "claims:\n  terms: [beacon fuel, night watch]\n  tags: [lighthouse]\n", "a1",
        description="Each night with its keeper and the fuel that the beacon burned.", aliases="[Night rota]",
    ))
    register(f"{LEDGER} spare/_collection.md", ledger(
        "Spare ledger", "claims:\n  terms: [spare wicks]\n  tags: [night watch]\n", "a2",
    ))
    served = same_parts(vault_root, engine, tmp_path, packets, LAMP, (
        "How much beacon fuel did the night watch burn?",
        "Did the lighthouse burn beacon fuel on the first night?",
        "Which spare wicks went to the night watch?",
        "What did the watch say?",
        "Beacon ledger",
        # A property of someone names a collection by its other name alone.
        "is Marit's night rota late",
        "does Marit's beacon ledger night close",
        # A focus claims a collection as the turn does, and an earlier message claims none.
        {"turn": "What did it burn?", "conversation": {"focus": "beacon fuel of the night watch"}},
        {"turn": "What did it burn?", "conversation": {"recent": [
            {"role": "user", "text": "How much beacon fuel did the night watch burn?"},
        ]}},
    ))
    named = {lead.get("title") for packet in served for lead in packet["task_context"]["candidates"]}
    assert "Beacon ledger" in named


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_listing_offers_the_skills_and_collections_that_the_worker_offers(
    vault_root, engine, tmp_path, packets, register,  # noqa: F811
):
    """A skill that no listing names is never followed, and one that its owner withheld must not be offered."""
    long = "Use when the {} of the lamp needs care" + ", and then again" * 16
    many = {
        f"{SKILLS}/lamp-part-{at:02}/SKILL.md": page(
            f"Lamp part {at}", f"Clean part {at} of the lamp.\n", type="procedure", name=f"lamp-part-{at:02}",
            description=long.format(f"part {at}"), **({"topics": "[ops]"} if at % 7 == 0 else {}),
            **({"when_to_use": "Before the \u00e4lvsborg lamp is lit"} if at % 5 == 0 else {}),
        )
        for at in range(48)
    }
    register(f"{LEDGER}/_collection.md", ledger("Beacon ledger", "", "a1", description="Each night. With its keeper."))
    served = same_parts(vault_root, engine, tmp_path, packets, LAMP | many, (
        "How is part 45 of the lamp cleaned?",
        "What are the Cargo Sled constraints?",
        {"turn": "Is there a spare lantern?", "native_skills": ["lantern-care", " lamp-part-03 ", ""]},
    ))
    listings = [packet["skills"] for packet in served]
    # What each listing offers: with a line, with a line for this turn, or by name alone.
    shown = [
        {item["name"] for item in [*listing["items"], *listing.get("turn_items", ())]}
        | {name for names in listing.get("names", {}).values() for name in names}
        for listing in listings
    ]
    offered = set().union(*shown)
    assert {"lantern-care", "Beacon ledger"} <= offered and not offered & {"lantern-drill", "lantern-polish"}
    # The agent said that it has this one.
    assert "lantern-care" not in shown[-1]
    assert all(any(key in listing for listing in listings) for key in ("names", "turn_items"))


#: Pages that a turn finds alone, so that its packet has room for their rows.
ALONE = {
    f"{NOTES}/sextant-repair.md": page("Sextant repair", "The mirror was silvered again.\n"),
    f"{NOTES}/barometer-glass.md": page("Barometer glass", "The tube was filled anew.\n"),
}
#: The pages that the rows cite, with their ids.
CITED = {
    path: f"5d3c1f0a-7b1e-4c57-9f3b-0000000000b{at}" for at, path in enumerate((
        *ALONE, *(f"{NOTES}/{name}.md" for name in ("lantern-oil-mix", "wick-trimming", "harbour-beacon-log")),
    ))
}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_lead_shows_the_rows_that_cite_its_page(
    vault_root, engine, tmp_path, monkeypatch, packets, register, after_indexing,  # noqa: F811
):
    """A citation that is lost or counted twice tells the agent that nothing, or too much, was logged about a page."""

    def publish_pages(root):
        """The worker finds a cited page in the corpus that a service keeps built. It never builds one for a recall,
        and says until then that it could not look. The engine finds the page in the store, and counts at once."""
        def cited():
            with request_scope(owner_principal(surface="mcp")), library_scope():
                return page_citations.for_hits([most], root)[most]

        while (before := cited()) == {"cited_by_state": "warming"}:  # the store still indexes the rows' links
            time.sleep(0.1)
        semantic_contract.build_corpus_context(root)
        after = cited()
        assert before in ({"cited_by_state": "unavailable"}, after) and after["cited_by_count"] == 6, (before, after)

    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    after_indexing(publish_pages)
    manifest = ledger("Beacon ledger", "", "a1").replace(
        "    fuel: {type: number}\n",
        "    fuel: {type: number}\n    burned: {type: link, relation: cites}\n    read: {type: array, items: {type: link}}\n",
    )
    most, *others = (f"evermatter://memory/{identity}" for identity in CITED.values())
    register(f"{LEDGER}/_collection.md", manifest, [
        {"night": f"2026-09-{day:02}", "keeper": "Marit", "burned": most, "read": [*others, most] if day % 2 else []}
        for day in range(1, 5)
    ])
    pages = LAMP | ALONE
    pages |= {path: pages[path].replace("---\n", f"---\nexomem_id: {identity}\n", 1) for path, identity in CITED.items()}
    asked = ("Who trims the wick of the lantern, and on which night is the beacon lit?", "How is a lantern wick cut?")
    [collection] = re.findall("^exomem_id: (.+)$", manifest, flags=re.M)
    # Without a published corpus Python says for each lead that it could not look, so that recall is Python's.
    alone = "How is lantern oil mixed without a corpus?"

    def recall(client, root, args):
        if args["turn"] == alone:
            semantic_contract.evict_corpus_context(root)
        reply = engine_recall(client, root, args)
        if reply.served:
            counts = [lead for lead in reply.reply["turn_slice"]["items"] if lead.get("cited_by_count")]
            decided = [record for record in reply.records if record["unit"] == collection]
            assert len(decided) >= len(counts), (args, "each count leaves with a record of the collection that it counts")
        return reply

    monkeypatch.setattr(test_recall_parity, "engine_recall", recall)
    served = same_parts(vault_root, engine, tmp_path, packets, pages, (
        # A whole recall has little room left for the rows that cite a lead.
        *({"turn": turn, "max_chars": 12_000}
          for turn in ("sextant repair", "barometer glass", "lantern oil mix", "harbour beacon log")), asked[0],
        *(compiled_at(turn, room) for turn in asked for room in range(800, 2400, 80)), alone,
    ), carried={alone: "citations"})
    cited = [lead for packet in served for lead in packet["turn_slice"]["items"]]
    told = {(lead.get("cited_by_count"), len(lead.get("cited_by", ()))) for lead in cited}
    assert {(0, 0), (2, 2), (6, 3)} <= told, told
    # Where little room is left, a lead has its count alone, and where less is left, not even that.
    assert {(2, 0), (None, 0)} <= told, (told, [packet.get("budget") for packet in served])
    assert not any("cited_by_state" in lead for lead in cited)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("apart", [False, True], ids=["of_a_lead", "of_a_page_that_nothing_names"])
def test_a_page_that_is_served_brings_what_keeps_going_wrong_with_it(
    vault_root, engine, tmp_path, packets, register, monkeypatch, apart,  # noqa: F811
):
    """An agent that is not told of the earlier tries starts the same one again."""

    def group(name, title, count, last, collection="Knowledge Base/Records/Other/_collection.md", **fields):
        path = f"{NOTES}/{name}.md"
        return {
            "path": path, "ref": path, "title": title, "open_count": count, "first_open": "2026-08-30", "last_open": last,
            "latest_rows": [{"key": "a", "path": path, "outcome": "f\u00e4iled"}], "latest_settled": None,
            "collection": collection, "match_project": (), **fields,
        }

    path = f"{LEDGER}/_collection.md"
    register(path, ledger("Beacon ledger", "claims:\n  terms: [beacon fuel, night watch]\n", "a1"))
    groups = [
        group("lantern-oil-mix", "Lantern oil mix", 3, "2026-09-02"),
        group("wick-trimming", "It's a \"wick\"", 4, None, regressed=True, latest_settled="2026-08-31"),
        group("beacon-schedule", "", 4, "2026-09-04"),
        group("never-served", "Never served", 9, "2026-09-05"),
        group("not-served-either", "The ledger's own", 1, "2026-08-30", collection=path),
    ]
    unnamed = ["not-served-either"]
    if apart:
        # A group is told as well when its collection leads. Python compares names alone, so a note stands here for the
        # collection: one that the turn's words reach is in the turn slice, and a page of the slice brings no group.
        leads = {"spare-tin": "lantern-oil-mix", "blunt-knife": "wick-trimming", "torn-rota": "beacon-schedule"}
        groups = [group(name, "", 4, "2026-09-04", collection=f"{NOTES}/{lead}.md") for name, lead in leads.items()]
        unnamed = [*leads]
    monkeypatch.setattr(due_state, "recurrence_view", lambda _root, _sees=None, payload=None: groups)
    pages = LAMP | {
        f"{NOTES}/{name}.md": page(name.replace("-", " ").capitalize(), "Nobody looked at it since.\n") for name in unnamed
    }
    served = same_parts(vault_root, engine, tmp_path, packets, pages, (
        "lantern oil mix",
        "How much beacon fuel did the night watch burn?",
        "What are the Cargo Sled constraints?",
        *(compiled_at("Who trims the wick of the lantern, and on which night is the beacon lit?", most)
          for most in (900, 1200, 1500, 6000)),
    ))
    blocks = [packet.get("recurrence") for packet in served]
    if not apart:
        assert None in blocks and any(block and len(block["items"]) == 2 for block in blocks)
        assert any(block and (block["overflow_refs"] or block["omitted"]) for block in blocks)
        return
    # `same_parts` asks whether the door knows each page that a reply names. It knows these only from the engine's record of
    # the group, as long as nothing else in the reply names them.
    told = [(item["ref"], json.dumps({**packet, "recurrence": None}))
            for packet, block in zip(served, blocks, strict=True) if block for item in block["items"]]
    assert told, [(packet["budget"], [lead["source_ref"] for lead in packet["task_context"]["candidates"]]) for packet in served]
    assert {ref for ref, _ in told} <= {f"{NOTES}/{name}.md" for name in unnamed}
    assert any(ref not in rest for ref, rest in told), [ref for ref, _ in told]
