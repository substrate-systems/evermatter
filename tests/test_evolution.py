"""Unit tests for the thinking-evolution view (`evolution`).

Torch-free: builds a tmp vault with two supersession chains + a standalone note, plus a
`log.md` carrying the recorded transition reasons, and exercises `evolution()` directly.
Dates are deliberately out of pointer order to prove ordering follows the supersession
spine, not `updated:`.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import access, commands, evolution
from evermatter import find as find_module

# --- chain 1: widget-cache  A -> B -> C  (A's date is LATER than C's, on purpose) ---

A = """\
---
type: insight
status: superseded
exomem_id: 11111111-1111-4111-8111-111111111111
superseded_by: "[[Knowledge Base/Notes/Insights/widget-cache-v2]]"
updated: 2026-09-01
---
# Widget cache (v1)

We do not cache widget reads; every request hits the store.

## Claim
No caching keeps it simple and correct.
"""

B = """\
---
type: insight
status: superseded
superseded_by: "[[Knowledge Base/Notes/Insights/widget-cache-v3]]"
supersedes: "[[Knowledge Base/Notes/Insights/widget-cache]]"
updated: 2026-03-01
---
# Widget cache (v2)

We cache widget reads with a 60s TTL after the latency spike.

## Claim
A short TTL cuts p99 latency without much staleness.
"""

C = """\
---
type: insight
status: active
supersedes: "[[Knowledge Base/Notes/Insights/widget-cache-v2]]"
updated: 2026-03-15
---
# Widget cache (v3)

We cache widget reads with an LRU keyed by tenant; TTL was too blunt.

## Claim
LRU beats TTL on our measured hit-rate.
"""

# standalone widget note — matches the query but was never superseded
D = """\
---
type: insight
status: active
updated: 2026-02-20
---
# Widget metrics

Track widget read latency p50/p99.
"""

# --- chain 2: widget-rollout  E -> F ---

E = """\
---
type: insight
status: superseded
superseded_by: "[[Knowledge Base/Notes/Insights/widget-rollout-v2]]"
updated: 2026-02-15
---
# Widget rollout (v1)

Big-bang rollout of the widget service.
"""

F = """\
---
type: insight
status: active
supersedes: "[[Knowledge Base/Notes/Insights/widget-rollout]]"
updated: 2026-02-16
---
# Widget rollout (v2)

Phased rollout of the widget service, 5% at a time.
"""

# log.md — supersession reasons recorded under the NEW page (replace's contract)
LOG = """\
# Activity log

## [2026-04-01] edit | Notes/Insights/widget-cache-v3
Tidied prose; notes that v3 supersedes the TTL approach. No claim change.

## [2026-03-15] replace | Notes/Insights/widget-cache-v3
Supersedes `Notes/Insights/widget-cache-v2` via exomem. LRU beat TTL on the measured hit-rate.

## [2026-03-01] replace | Notes/Insights/widget-cache-v2
Supersedes `Notes/Insights/widget-cache` via exomem. Switched to a TTL after the latency spike.

## [2026-02-16] replace | Notes/Insights/widget-rollout-v2
Supersedes `Notes/Insights/widget-rollout` via exomem. Phased rollout replaced big-bang.
"""

INS = "Knowledge Base/Notes/Insights"
A_P, B_P, C_P = f"{INS}/widget-cache.md", f"{INS}/widget-cache-v2.md", f"{INS}/widget-cache-v3.md"
D_P = f"{INS}/widget-metrics.md"
E_P, F_P = f"{INS}/widget-rollout.md", f"{INS}/widget-rollout-v2.md"


def _write(vault: Path, rel: str, body: str) -> None:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")


@pytest.fixture
def chains(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    _write(vault, A_P, A)
    _write(vault, B_P, B)
    _write(vault, C_P, C)
    _write(vault, D_P, D)
    _write(vault, E_P, E)
    _write(vault, F_P, F)
    _write(vault, "Knowledge Base/log.md", LOG)
    find_module.clear_cache()
    return vault


def _timeline_for(result: dict, head: str) -> dict:
    return next(t for t in result["timelines"] if t["chain_id"] == head)


def test_chain_is_one_ordered_timeline(chains: Path) -> None:
    result = evolution.evolution(chains, query="widget cache")
    tl = _timeline_for(result, C_P)
    # Ordered by the supersession spine A -> B -> C, NOT by date (A's date is latest).
    assert [v["path"] for v in tl["versions"]] == [A_P, B_P, C_P]
    assert tl["span"]["n_versions"] == 3


def test_transitions_carry_recorded_reasons_head_is_null(chains: Path) -> None:
    tl = _timeline_for(evolution.evolution(chains, query="widget cache"), C_P)
    a, b, c = tl["versions"]
    assert "TTL after the latency spike" in a["transition"]["reason"]   # A -> B reason (from B's log)
    assert "LRU beat TTL" in b["transition"]["reason"]                  # B -> C reason (from C's log)
    # The `replace` op is picked, NOT the newer `edit` entry that merely mentions "supersede".
    assert "Tidied prose" not in b["transition"]["reason"]
    assert c["transition"] is None                                      # active head


def test_versions_carry_structural_claims(chains: Path) -> None:
    tl = _timeline_for(evolution.evolution(chains, query="widget cache"), C_P)
    head = tl["versions"][-1]
    assert head["claims"]["lede"].startswith("We cache widget reads with an LRU")
    assert any("Claim:" in s for s in head["claims"]["sections"])
    assert "Claim" in head["claims"]["outline"]


def test_standalone_note_is_excluded(chains: Path) -> None:
    result = evolution.evolution(chains, query="widget")
    all_paths = {v["path"] for t in result["timelines"] for v in t["versions"]}
    assert D_P not in all_paths  # never superseded → no evolution to show


def test_separate_chains_each_get_a_timeline(chains: Path) -> None:
    result = evolution.evolution(chains, query="widget")
    heads = {t["chain_id"] for t in result["timelines"]}
    assert C_P in heads and F_P in heads  # both chains surfaced
    assert len(result["timelines"]) == 2


def test_hits_on_same_chain_dedup(chains: Path) -> None:
    # "cache" matches A, B, and C — all one chain → exactly one timeline.
    result = evolution.evolution(chains, query="widget cache")
    cache_timelines = [t for t in result["timelines"] if t["chain_id"] == C_P]
    assert len(cache_timelines) == 1


def test_chains_cap_reports_truncation(chains: Path) -> None:
    result = evolution.evolution(chains, query="widget", limit=1)
    assert len(result["timelines"]) == 1
    assert any("chain" in t.lower() for t in result["truncation"])


def test_no_supersession_match_is_empty(chains: Path) -> None:
    result = evolution.evolution(chains, query="nonexistent-topic-zzz")
    assert result["timelines"] == []


def test_deterministic_on_rerun(chains: Path) -> None:
    assert evolution.evolution(chains, query="widget") == evolution.evolution(
        chains, query="widget"
    )


def test_path_specific_evolution_uses_only_selected_pointer_chain(chains: Path) -> None:
    result = evolution.evolution_for_path(chains, path=C_P)

    assert result["target_path"] == C_P
    assert len(result["timelines"]) == 1
    timeline = result["timelines"][0]
    assert timeline["chain_id"] == C_P
    assert [version["path"] for version in timeline["versions"]] == [A_P, B_P, C_P]
    assert F_P not in {version["path"] for version in timeline["versions"]}


def test_path_specific_evolution_single_version_is_honestly_empty(chains: Path) -> None:
    result = evolution.evolution_for_path(chains, path=D_P)

    assert result == {"target_path": D_P, "timelines": [], "truncation": []}


def test_path_specific_evolution_reports_version_cap(chains: Path) -> None:
    result = evolution.evolution_for_path(chains, path=C_P, max_versions=2)

    timeline = result["timelines"][0]
    assert [version["path"] for version in timeline["versions"]] == [B_P, C_P]
    assert timeline["span"]["n_versions"] == 3
    assert result["truncation"] == [
        f"timeline {C_P} capped at 2 versions (1 older not shown; raise max_versions)"
    ]


def test_review_memory_evolution_uses_requested_path_as_anchor(chains: Path) -> None:
    oldest = commands.op_review_memory(
        chains, mode="evolution", path=A_P, query="widget cache"
    )
    newest = commands.op_review_memory(
        chains, mode="evolution", path=C_P, query="widget cache"
    )

    oldest_timeline = oldest["timelines"][0]
    newest_timeline = newest["timelines"][0]
    assert oldest_timeline["topic_anchor"] == A_P
    assert newest_timeline["topic_anchor"] == C_P
    assert oldest_timeline["chain_id"] == newest_timeline["chain_id"] == C_P
    assert [version["path"] for version in oldest_timeline["versions"]] == [A_P, B_P, C_P]
    assert [version["path"] for version in newest_timeline["versions"]] == [A_P, B_P, C_P]


def test_review_memory_evolution_resolves_memory_ref_to_requested_path(chains: Path) -> None:
    result = commands.op_review_memory(
        chains,
        mode="evolution",
        path="exomem://memory/11111111-1111-4111-8111-111111111111",
    )

    assert result["target_path"] == A_P
    assert result["timelines"][0]["topic_anchor"] == A_P


def test_review_memory_evolution_path_route_returns_path_envelope(chains: Path) -> None:
    result = commands.op_review_memory(chains, mode="evolution", path=A_P)

    assert set(result) == {"target_path", "timelines", "truncation"}
    assert result["target_path"] == A_P


def test_review_memory_evolution_topic_route_uses_find_hit(chains: Path) -> None:
    result = commands.op_review_memory(chains, mode="evolution", query="widget cache", limit=1)
    direct = evolution.evolution(chains, query="widget cache", limit=1)

    assert result == direct
    assert result["timelines"][0]["topic_anchor"] == C_P


@pytest.mark.parametrize("asked", [
    {"query": "widget cache"}, {"path": C_P, "query": "widget cache"},
], ids=["topic", "path"])
def test_a_version_that_the_access_rules_exclude_is_none_for_the_owner_either(chains: Path, asked: dict) -> None:
    """Catches the title, the claims and the logged reason of an excluded page, reached through the chain of a page that
    is not excluded. The chain ends before it, so the older version behind it is left out as well."""
    def told() -> str:
        return json.dumps(commands.op_review_memory(chains, mode="evolution", **asked))

    hidden = ("widget-cache-v2", "Widget cache (v2)", "A short TTL cuts", "Switched to a TTL")
    assert all(word in told() for word in hidden)
    rules = f"excluded:\n  - {B_P.removeprefix('Knowledge Base/')}\n"
    _write(chains, f"Knowledge Base/{access.ACCESS_FILENAME}", rules)

    found = told()

    assert [word for word in hidden if word in found] == []
    assert not any(C_P == timeline["chain_id"] for timeline in json.loads(found)["timelines"])


def test_review_memory_evolution_rejects_an_unresolvable_path(chains: Path) -> None:
    with pytest.raises(ValueError, match="NOT_FOUND: file does not exist"):
        commands.op_review_memory(
            chains,
            mode="evolution",
            path="Knowledge Base/Notes/Insights/missing.md",
            query="widget cache",
        )


# --- one note that replaced several ---

G_P, H_P, I_P, J_P = (f"{INS}/{name}.md" for name in ("queue-size", "queue-first", "queue-order", "queue-policy"))


def _versioned(title: str, *, by: str | None = None, of: tuple[str, ...] = (), extra: str = "") -> str:
    """One note of a chain, with the links that name its newer and its older notes."""
    link = "[[{}]]".format
    older = [link(path.removesuffix(".md")) for path in of]
    links = (f"status: superseded\nsuperseded_by:\n  - {json.dumps(link(by.removesuffix('.md')))}\n" if by else "status: active\n")
    if older:
        links += f"supersedes: {json.dumps(older[0] if len(older) == 1 else older)}\n"
    return f"---\ntype: insight\n{links}{extra}updated: 2026-05-01\n---\n# {title}\n\nThe queue rule, as {title} states it.\n"


def _reason(newer: str, older: str, day: str, why: str) -> str:
    newer, older = newer.removesuffix(".md"), older.removesuffix(".md")
    return f"## [{day}] replace | {newer.removeprefix('Knowledge Base/')}\n\n> Supersedes `{older}` via evermatter. {why}\n\n"


def _log_moves(vault: Path, *moves: tuple[str, str]) -> None:
    """Put the entry that `files.move` writes for each move on top of the log, the last move first."""
    log = vault / "Knowledge Base/log.md"
    entries = "".join(
        f"## [2026-05-04] move_file | {new.removesuffix('.md').removeprefix('Knowledge Base/')}\n\n"
        f"> Moved {old!r} → {new!r} via evermatter Tier 2. wikilinks_updated=0 across 0 file(s).\n\n"
        for old, new in reversed(moves)
    )
    log.write_text(log.read_text().replace("# Activity log\n\n", f"# Activity log\n\n{entries}"))


@pytest.fixture
def joined(tmp_path: Path) -> Path:
    """The policy replaced the size note and, later, the order note; the order note had replaced a first one."""
    vault = tmp_path / "vault"
    _write(vault, G_P, _versioned("Queue size", by=J_P))
    _write(vault, H_P, _versioned("First order", by=I_P))
    _write(vault, I_P, _versioned("Queue order", by=J_P, of=(H_P,)))
    _write(vault, J_P, _versioned("Queue policy", of=(G_P, I_P)))
    _write(vault, "Knowledge Base/log.md", "# Activity log\n\n"
           + _reason(J_P, I_P, "2026-05-03", "The order moved into the policy.")
           + _reason(J_P, G_P, "2026-05-02", "The size moved into the policy.")
           + _reason(I_P, H_P, "2026-05-01", "Newest first starved old work."))
    find_module.clear_cache()
    return vault


def _versions(vault: Path, path: str) -> list[dict]:
    find_module.clear_cache()
    [timeline] = commands.op_review_memory(vault, mode="evolution", path=path)["timelines"]
    return timeline["versions"]


def _told(version: dict) -> tuple[str, str | None, str | None]:
    """The version's path, the last sentence of its reason, and the path of the note that replaced it."""
    transition = version["transition"] or {}
    reason = transition.get("reason")
    return (version["path"], reason and reason.partition("via evermatter. ")[2],
            (transition.get("replaced_by") or {}).get("path"))


@pytest.mark.parametrize("asked", [G_P, H_P, I_P, J_P])
def test_a_timeline_holds_every_note_that_one_note_replaced(joined: Path, asked: str) -> None:
    """Catches a timeline that follows only the first link of `supersedes`, and one that gives each older note the
    reason recorded last."""
    versions = _versions(joined, asked)

    assert [_told(version) for version in versions] == [
        (G_P, "The size moved into the policy.", J_P),
        (H_P, "Newest first starved old work.", I_P),
        (I_P, "The order moved into the policy.", J_P),
        (J_P, None, None),
    ]
    assert versions[0]["transition"]["replaced_by"] == {"path": J_P, "title": "Queue policy"}


def test_a_replaced_note_that_moved_keeps_its_own_reason(joined: Path) -> None:
    moved = f"{INS}/queue-length.md"
    (joined / G_P).unlink()
    _write(joined, moved, _versioned("Queue size", by=J_P, extra=f"moved_from:\n  - path: {json.dumps(G_P)}\n"))
    _write(joined, J_P, _versioned("Queue policy", of=(moved, I_P)))
    _log_moves(joined, (G_P, moved))

    assert _told(_versions(joined, J_P)[0]) == (moved, "The size moved into the policy.", J_P)


def test_a_newer_note_that_moved_keeps_the_reason_of_each_note_it_replaced(
    joined: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The log keeps the entries under the path that the note had; the log is read once, not once for each older note."""
    moved = f"{INS}/queue-rules.md"
    (joined / J_P).unlink()
    _write(joined, moved, _versioned("Queue policy", of=(G_P, I_P), extra=f"moved_from:\n  - path: {json.dumps(J_P)}\n"))
    _write(joined, G_P, _versioned("Queue size", by=moved))
    _write(joined, I_P, _versioned("Queue order", by=moved, of=(H_P,)))
    _log_moves(joined, (J_P, moved))
    read, asked = evolution.vault_module.read_log, []
    monkeypatch.setattr(evolution.vault_module, "read_log", lambda root: asked.append(root) or read(root))

    assert [_told(version) for version in _versions(joined, moved)] == [
        (G_P, "The size moved into the policy.", moved),
        (H_P, "Newest first starved old work.", I_P),
        (I_P, "The order moved into the policy.", moved),
        (moved, None, None),
    ]
    assert len(asked) == 1


@pytest.mark.parametrize(("own_reason", "restored"), [(True, "stays"), (False, "stays"), (True, "moved"), (True, "deleted")])
def test_a_replacement_that_was_undone_lends_no_reason_to_the_one_that_stands(
    joined: Path, own_reason: bool, restored: str,
) -> None:
    """The size note was replaced by mistake and restored, so its entry stays on top of the log. The reason of the pair
    that stands shows also after the restored note was moved or deleted."""
    moved = f"{INS}/queue-length.md"
    _write(joined, G_P, _versioned("Queue size"))
    _write(joined, J_P, _versioned("Queue policy", of=(I_P,)))
    _write(joined, "Knowledge Base/log.md", "# Activity log\n\n"
           + _reason(J_P, G_P, "2026-05-03", "The size moved into the policy.")
           + (_reason(J_P, I_P, "2026-05-02", "The order moved into the policy.") if own_reason else ""))
    if restored != "stays":
        (joined / G_P).unlink()
    if restored == "moved":
        _write(joined, moved, _versioned("Queue size", extra=f"moved_from:\n  - path: {json.dumps(G_P)}\n"))
        _log_moves(joined, (G_P, moved))

    transition = next(version for version in _versions(joined, J_P) if version["path"] == I_P)["transition"]

    assert ("The order moved into the policy." in (transition["reason"] or "")) is own_reason
    assert "size" not in (transition["reason"] or "")


def test_the_only_older_note_shows_the_newest_reason_wherever_a_person_moved_it(joined: Path) -> None:
    """The size note was moved by hand, so no entry names the path it has now. Catches a page that shows no reason, and
    one that shows the reason of an older entry."""
    moved = f"{INS}/queue-length.md"
    (joined / G_P).unlink()
    _write(joined, moved, _versioned("Queue size", by=J_P))
    _write(joined, J_P, _versioned("Queue policy", of=(moved,)))
    _write(joined, "Knowledge Base/log.md", "# Activity log\n\n"
           + _reason(J_P, G_P, "2026-05-03", "The size moved into the policy.")
           + _reason(J_P, f"{INS}/queue-depth.md", "2026-05-02", "The depth moved into the policy."))

    assert _told(_versions(joined, J_P)[0]) == (moved, "The size moved into the policy.", J_P)


def test_notes_that_moved_away_and_back_keep_their_reasons(joined: Path) -> None:
    """Catches a walk that stops at the path between the two moves, because the page's current path is no former one."""
    away = {path: path.replace("/queue-", "/archive-") for path in (G_P, J_P)}
    lineage = {path: f"moved_from:\n  - path: {json.dumps(path)}\n  - path: {json.dumps(away[path])}\n" for path in away}
    _write(joined, G_P, _versioned("Queue size", by=J_P, extra=lineage[G_P]))
    _write(joined, J_P, _versioned("Queue policy", of=(G_P, I_P), extra=lineage[J_P]))
    _log_moves(joined, *((path, away[path]) for path in away), *((away[path], path) for path in away))

    assert [_told(version)[1] for version in _versions(joined, J_P)] == [
        "The size moved into the policy.", "Newest first starved old work.", "The order moved into the policy.", None]


@pytest.mark.parametrize("other_pair", ["stays", "moved-out-again"])
def test_a_path_that_another_note_took_over_lends_no_reason(joined: Path, other_pair: str) -> None:
    """Both notes moved, and two other notes took over their former paths, with a reason of their own."""
    older, newer = f"{INS}/queue-length.md", f"{INS}/queue-rules.md"
    came_from = "moved_from:\n  - path: {}\n".format
    _write(joined, older, _versioned("Queue size", by=newer, extra=came_from(json.dumps(G_P))))
    _write(joined, newer, _versioned("Queue policy", of=(older, I_P), extra=came_from(json.dumps(J_P))))
    _write(joined, I_P, _versioned("Queue order", by=newer, of=(H_P,)))
    _write(joined, G_P, _versioned("Printer queue", by=J_P))
    _write(joined, J_P, _versioned("Printer policy", of=(G_P,)))
    log = joined / "Knowledge Base/log.md"
    log.write_text("# Activity log\n\n")
    _log_moves(joined, (G_P, older), (J_P, newer))
    log.write_text(log.read_text().replace(
        "# Activity log\n\n", "# Activity log\n\n" + _reason(J_P, G_P, "2026-05-05", "The printer was sold.")))
    old_printer, printer = G_P, J_P
    if other_pair == "moved-out-again":
        old_printer, printer = f"{INS}/printer-queue.md", f"{INS}/printer-policy.md"
        (joined / G_P).unlink()
        (joined / J_P).unlink()
        _write(joined, old_printer, _versioned("Printer queue", by=printer, extra=came_from(json.dumps(G_P))))
        _write(joined, printer, _versioned("Printer policy", of=(old_printer,), extra=came_from(json.dumps(J_P))))
        _log_moves(joined, (G_P, old_printer), (J_P, printer))

    assert _told(_versions(joined, newer)[0]) == (older, None, newer)
    assert _told(_versions(joined, printer)[0]) == (old_printer, "The printer was sold.", printer)


@pytest.mark.parametrize("hits", [(J_P, G_P), (G_P, J_P)], ids=["newest-first", "oldest-first"])
def test_the_order_of_the_hits_hides_no_timeline(joined: Path, hits: tuple[str, ...]) -> None:
    """The newest note does not list the one it replaced, so only the older one leads to the timeline."""
    _write(joined, J_P, _versioned("Queue policy"))
    find_module.clear_cache()

    [timeline] = evolution.build_timelines(joined, [SimpleNamespace(path=path) for path in hits])["timelines"]

    assert [version["path"] for version in timeline["versions"]] == [G_P, J_P]


def test_a_replaced_note_without_a_record_of_its_own_shows_no_reason(joined: Path) -> None:
    _write(joined, "Knowledge Base/log.md", "# Activity log\n\n"
           + _reason(J_P, I_P, "2026-05-03", f"It joins `{G_P.removesuffix('.md')}` in the policy."))

    first = _versions(joined, J_P)[0]

    assert first["transition"] == {"reason": None, "date": None, "replaced_by": {"path": J_P, "title": "Queue policy"}}


def test_links_that_run_in_a_loop_end(joined: Path) -> None:
    _write(joined, G_P, _versioned("Queue size", of=(I_P,)))
    _write(joined, I_P, _versioned("Queue order", of=(G_P,)))

    assert sorted(version["path"] for version in _versions(joined, G_P)) == [I_P, G_P]


def test_the_note_that_replaced_a_version_is_not_named_when_it_is_withheld(joined: Path) -> None:
    """The caller may see the first note and the one that replaced it, but not the policy."""
    built = evolution.build_timelines(joined, [SimpleNamespace(path=H_P)], keep=lambda path: path != J_P)
    [timeline] = built["timelines"]

    assert [(version["path"], (version["transition"] or {}).get("replaced_by")) for version in timeline["versions"]] == [
        (H_P, {"path": I_P, "title": "Queue order"}), (I_P, None),
    ]
    assert "olicy" not in json.dumps(timeline)
