"""A page that waits for its vector is found by its words, and the search says how many pages wait.

The vault is in store mode, its vectors come from the drain, and the encoder hashes words, so no model loads.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
import test_vault_store_embeddings as embedded
import test_vault_store_openings as opening
import test_vault_store_page_cut as page_cut
from test_managed_collections_migration import coordinator_url, loopback_coordinator  # noqa: F401
from test_vault_store_embeddings import ALPHA, catch_up, commit, note
from test_vault_store_page_cut import SECRET_TAG, store_vault
from test_vault_store_page_cut import note as page_note
from test_vault_store_readers import EXTERNAL

from evermatter import commands, embeddings, find, find_candidates
from evermatter.governance import policy
from evermatter.governance.principal import request_scope
from evermatter.ranking_config import DEFAULT_RANKING
from evermatter.retrieval_explain import RetrievalTrace
from evermatter.vault_store import read, vector_coverage, vectors

# The store-mode vault, its writer and the encoder are that suite's fixtures; a name here is how pytest finds them.
vault = embedded.vault
stored = embedded.stored
writer = embedded.writer
encoder = embedded.encoder
small_turns = opening.small_turns


@pytest.fixture
def only_openings(small_turns, monkeypatch):
    """A turn makes eight openings, and no full pass while others wait."""
    monkeypatch.setattr(vectors, "FULL_PASSES_SHARE", 0)


NOTES = "Knowledge Base/Notes"
CHATS = 30
#: The hits that a person reads first. An answer below them reads as "not found".
FIRST = 5


def chat(number: int) -> tuple[str, bytes]:
    """One of thirty chats of one subject: only its own number tells it from the others."""
    title = f"Workshop 31-{number:04d}"
    body = (
        f"---\ntitle: {title}\ntype: note\n---\n# {title}\n\n"
        f"We talked about workshop number 31-{number:04d} where the spare key hangs behind the paint shelf.\n"
    )
    return f"Knowledge Base/Notes/Chats/workshop-31-{number:04d}.md", body.encode()


def question(number: int) -> str:
    return f"where is the spare key of workshop number 31-{number:04d}"


def import_chats(root, writer_) -> dict[int, str]:
    """Save the chats after every other page has its vector, and say which file each one is."""
    catch_up(root)
    paths = {}
    for number in range(CHATS):
        rel, body = chat(number)
        paths[number] = rel
        commit(writer_, body, rel)
    return paths


def order(root, query: str, **options) -> list[str]:
    found = find.find(root, query=query, limit=15, graph=False, rerank=False, **options)
    return [hit.path for hit in found]


def test_no_chat_of_an_import_leaves_the_first_hits_while_vectors_are_made(stored, writer, encoder):
    """A page without a vector fell below every page that had one, so a person searched a part of the import."""
    paths = import_chats(stored, writer)
    encoded, worst = 0, {}
    for goal in (0, 4, 12, 19, CHATS):
        if goal > encoded:
            assert vectors.drain(stored, pages=goal - encoded, publication=1).embedded == goal - encoded
            encoded = goal
        ranks = []
        for number, rel in paths.items():
            found = order(stored, question(number))
            ranks.append(found.index(rel) + 1 if rel in found else 99)
        worst[encoded] = max(ranks)
        assert vector_coverage.by_meaning(stored, list(paths.values())) == {
            "ready": encoded, "waiting": CHATS - encoded, "total": CHATS,
        }
        reply = commands.op_ask_memory(stored, query=question(0), graph=False)
        assert (f"{CHATS - encoded} saved pages are still being indexed" in reply.get("notice", "")) == (encoded < CHATS)

    assert max(worst.values()) <= FIRST, f"the lowest rank of a chat, by how many have a vector: {worst}"


def explained(root, query: str, **options) -> tuple[list[str], dict[str, int]]:
    """The pages that a search finds, best first, and the vector rank that each one borrowed from its words."""
    trace = RetrievalTrace("hybrid", "page", False, False)
    found = order(root, query, retrieval_trace=trace, **options)
    borrowed = {}
    for path, evidence in trace.evidence_by_id.items():
        fusion = evidence["fusion"]
        if "vector_stand_in_rank" in fusion:
            borrowed[path] = fusion["vector_stand_in_rank"]
            assert borrowed[path] < evidence["lanes"].get("vector", {"rank": 999})["rank"], "the better rank counts"
        votes = [lane["rrf_contribution"] for lane in evidence["lanes"].values()]
        assert sum(votes) + fusion.get("vector_stand_in_contribution", 0) == pytest.approx(fusion["rrf_sum"], abs=2e-6)
    return found, borrowed


def test_only_a_page_that_waits_and_that_a_word_finds_takes_its_word_rank(stored, writer, encoder):
    """A rank for a page that has no vector for good would lift it over better matches for as long as it exists,
    and one for a page without a word match would invent a match."""
    query = "lantern oil"
    encoder.refuse = "spoiled"
    waits, silent, spoiled = (f"{NOTES}/{name}.md" for name in ("Waits", "Silent", "Spoiled"))
    commit(writer, note("Settled", "The lantern oil is in the shed."), f"{NOTES}/Settled.md")
    commit(writer, note("Spoiled", "The lantern oil is spoiled."), spoiled)
    catch_up(stored)
    assert set(explained(stored, query)[1]) == {spoiled}, "an attempt that failed is made again, so the page waits"
    for _ in range(vector_coverage.FAILED_ATTEMPTS):
        catch_up(stored)
    found, borrowed = explained(stored, query)
    assert spoiled in found and borrowed == {}
    assert vector_coverage.by_meaning(stored, [spoiled]) == {"ready": 0, "waiting": 0, "total": 1}

    commit(writer, note("Waits", "The lantern oil and a wick."), waits)
    commit(writer, note("Silent", "A page on something else."), silent)
    commit(writer, note("Index", "The index never gets a vector, so it does not wait."), f"{NOTES}/index.md")
    found, borrowed = explained(stored, query)
    assert set(borrowed) == {waits}
    assert vector_coverage.unready(stored) == vector_coverage.Unready(frozenset({waits, silent}), frozenset({spoiled}))

    # New bytes get a new attempt: the page waits again and is found by its new words.
    commit(writer, note("Spoiled", "The lantern oil is fresh."), spoiled)
    assert set(explained(stored, query)[1]) == {waits, spoiled}

    catch_up(stored)
    found, borrowed = explained(stored, query)
    assert {waits, spoiled} <= set(found) and borrowed == {}


def test_a_waiting_page_whose_word_votes_are_withheld_borrows_none(stored, writer, encoder):
    """Fusion withholds the word votes of a partial match in another script than the best meaning match. A borrowed
    rank would hand such a page the very vote that was taken from it."""
    catch_up(stored)
    partial, full = f"{NOTES}/Проверка.md", f"{NOTES}/Задержка.md"
    commit(writer, note("Проверка", "Повторная проверка ключей."), partial)
    commit(writer, note("Задержка", "Повторная задержка поставки."), full)

    assert explained(stored, "повторная задержка")[1] == {full: 1}


def test_a_video_whose_scene_waits_takes_the_rank_of_its_scene(stored, writer, encoder):
    """A word found in a scene is served as the video. The video's own vector is of another text, too far down the
    lane to count, so what the scene lacks is what the video lacked."""
    clip = "Knowledge Base/Evidence/Harbour/clip.mp4"
    scene = f"{clip}.frames/scene-001-t10000ms.jpg"
    commit(writer, b"---\ntitle: Clip\ntype: source\nmedia_type: video\n---\n# Clip\n\nA film of the pier.\n", f"{clip}.md")
    catch_up(stored)
    commit(writer, f"---\ntitle: Scene\ntype: source\nmedia_type: image\nparent_media: {clip}\nevidence_file: {scene}\n"
                   "frame_ts: 10.0\n---\n# Scene\n\nA lantern on the quay.\n".encode(), f"{scene}.md")

    narrow = replace(DEFAULT_RANKING, candidate_multiplier=0, candidate_floor=2)
    found, borrowed = explained(stored, "lantern quay", config=narrow)

    assert f"{clip}.md" in found and borrowed == {f"{clip}.md": 1}


def test_a_waiting_chat_is_found_in_other_words_by_its_opening_and_still_counts(
    stored, writer, encoder, monkeypatch, only_openings
):
    """Only the exact words of an imported chat found it until its full pass. Once its opening does, a search that no
    longer names the chat as waiting would read as complete, though most of its text is in no vector."""
    plain = embeddings.embed_texts
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts, **options: plain(
        [text.replace("waterlifter", "pump").replace("mend", "repair") for text in texts], **options))
    catch_up(stored)
    pages = opening.import_chats(writer, range(12))
    vectors.drain(stored)

    first = {rel: order(stored, f"mend waterlifter{number}")[:1] for number, rel in enumerate(pages)}
    assert {rel for rel, hit in first.items() if hit == [rel]} == opening.opened(stored) == set(pages[:8])
    reply = commands.op_ask_memory(stored, query="mend waterlifter3", graph=False)
    assert reply["notice"].startswith("12 saved pages are still being indexed")


def test_a_weak_opening_never_ranks_a_page_below_its_words(stored, writer, encoder, only_openings):
    """A chat that gets to its question late has an opening on another subject. That opening stood far down the lane by
    meaning and took the place away that the words of the chat had lent it."""
    opening.import_pages(writer, {f"{NOTES}/Shed {n}.md": note(f"Shed {n}", "A lantern hangs here.") for n in range(6)})
    catch_up(stored)
    late = "lantern oil wick " * 4
    pages = opening.import_pages(writer, {opening.path_of(n): opening.chat(n, late) for n in range(6)})
    found, borrowed = explained(stored, "lantern oil wick")
    assert borrowed.keys() == set(pages)

    vectors.drain(stored)
    opened = opening.opened(stored)
    now_found, now_borrowed = explained(stored, "lantern oil wick")
    assert len(opened) > 3
    assert {rel: now_borrowed.get(rel) for rel in opened} == {rel: borrowed[rel] for rel in opened}
    assert all(now_found.index(rel) <= found.index(rel) for rel in opened), (found, now_found)


def test_a_video_that_the_opening_of_a_scene_brought_in_keeps_the_rank_of_its_words(stored, writer, encoder, only_openings):
    """The video has its own vector, so it does not wait itself: the place that the scene's opening gave it counted
    alone, and the word match in that scene lent it nothing."""
    clip = "Knowledge Base/Evidence/Harbour/clip.mp4"
    opening.import_pages(writer, {f"{NOTES}/Shed {n}.md": note(f"Shed {n}", "A lantern hangs here.") for n in range(6)})
    commit(writer, b"---\ntitle: Clip\ntype: source\nmedia_type: video\n---\n# Clip\n\nA film of the pier.\n", f"{clip}.md")
    catch_up(stored)
    scenes = {}
    for n in range(6):
        scene = f"{clip}.frames/scene-{n:03d}-t{n}0000ms.jpg"
        text = f"A gull at the pier.\n\n{opening.FILLER}\n\nA lantern on the quay, a lantern, a quay."
        scenes[f"{scene}.md"] = (
            f"---\ntitle: Scene {n}\ntype: source\nmedia_type: image\nparent_media: {clip}\nevidence_file: {scene}\n"
            f"frame_ts: {n}0.0\n---\n# Scene {n}\n\n## Extracted text\n\n{text}\n").encode()
    opening.import_pages(writer, scenes)
    vectors.drain(stored)
    assert opening.opened(stored) & scenes.keys()

    found, borrowed = explained(stored, "gull lantern quay")
    assert f"{clip}.md" in found and borrowed == {f"{clip}.md": 1}


def test_before_the_first_pass_ends_the_words_count_and_no_number_is_given(stored, writer, encoder):
    """The sidecar then cannot name the pages that it never saw, so a count over it would read as complete."""
    # The newest saves get their vectors first, so the oldest of three still waits after two pages.
    for number in (1, 2, 3):
        rel, body = chat(number)
        commit(writer, body, rel)
    rel = chat(1)[0]
    assert vectors.drain(stored, pages=2, publication=1).more, "the first pass has only begun"

    assert vector_coverage.by_meaning(stored) is None
    assert vector_coverage.by_meaning(stored, [rel]) == {"ready": 0, "waiting": 1, "total": 1}
    assert explained(stored, question(1))[1][rel] == 1
    reply = commands.op_ask_memory(stored, query=question(1), graph=False)
    assert reply["notice"] == commands._SEARCH_NOTICE_WARMING


def test_a_caller_with_withheld_pages_learns_that_pages_wait_and_never_how_many(vault, encoder):
    """The number, or a notice about a page that the caller cannot see, would tell them that it exists."""
    released, withheld = f"{NOTES}/Quince 1.md", f"{NOTES}/Quince 2.md"
    store_vault(
        vault,
        {released: page_note("Quince 1", "Quince bramble by the gate."),
         f"{NOTES}/Quince 3.md": page_note("Quince 3", "Quince bramble by the wall.")},
        {withheld: page_note("Quince 2", "Quince bramble by the shed.", SECRET_TAG)},
    )
    catch_up(vault)

    def heard() -> str | None:
        return commands.op_ask_memory(vault, query="quince bramble", graph=False).get("notice")

    vectors.owe(vault, [withheld])
    assert heard() == "1 saved page is still being indexed and may be missing from these results, in whole or in part."
    with request_scope(EXTERNAL):
        assert heard() is None
    with request_scope(EXTERNAL), read.request_snapshot(vault):
        # The page cut decides, also where a caller of this function did not leave the page out before.
        assert find_candidates._waiting_pages(
            vault, {released, withheld}, set(), unchecked=False, pages_waiting_out=None) == frozenset()

    vectors.owe(vault, [released])
    assert heard() == "2 saved pages are still being indexed and may be missing from these results, in whole or in part."
    with request_scope(EXTERNAL):
        assert heard() == commands._SEARCH_NOTICE_RECENT


@pytest.mark.parametrize("ceiling", [1, 4])
def test_a_page_that_is_only_announced_waits_unheard(vault, encoder, monkeypatch, ceiling):
    """A rule may withhold a page and still announce that something is withheld. The caller then must not learn that
    this page was just saved: the reply is the same while it waits and after, and the waiting result is not cached."""
    withheld = f"{NOTES}/Quince 2.md"
    restrict = page_cut.restrict_external

    def announced(root, selector):
        restrict(root, selector)
        rule = policy.governance_root(root) / "rules" / "secret-external.yaml"
        rule.write_text(rule.read_text().replace("ceiling: 0", f"ceiling: {ceiling}"))

    monkeypatch.setattr(page_cut, "restrict_external", announced)
    store_vault(
        vault,
        {f"{NOTES}/Quince 1.md": page_note("Quince 1", "Quince bramble by the gate."),
         f"{NOTES}/Quince 3.md": page_note("Quince 3", "Quince bramble by the wall.")},
        {withheld: page_note("Quince 2", "Quince bramble by the shed.", SECRET_TAG)},
    )
    catch_up(vault)

    def heard(**options) -> dict:
        with request_scope(EXTERNAL):
            return commands.op_ask_memory(vault, query="quince bramble", graph=False, **options)

    settled = heard()
    assert "notice" not in settled
    vectors.owe(vault, [withheld])
    assert commands.op_ask_memory(vault, query="quince bramble", graph=False)["notice"].startswith("1 saved page")
    find._FIND_CACHE.clear()
    waiting = heard()
    assert "notice" not in waiting and waiting.keys() == settled.keys()
    assert not find._FIND_CACHE
    assert "pages_waiting" not in heard(explain=True)


def test_a_vault_in_file_mode_has_no_count_and_no_borrowed_rank(vault, encoder):
    """The files have no stamps there, so nothing says which page waits: a guess would be reported as a fact."""
    assert vector_coverage.unready(vault) is None
    assert vector_coverage.by_meaning(vault, [ALPHA]) is None
