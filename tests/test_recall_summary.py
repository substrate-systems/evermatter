"""`user_summary`, `limits` and the compact/full recall projection (speak-plainly-to-agents)."""

from __future__ import annotations

import json

import pytest

from evermatter import recall_summary, vocabulary_delta

#: Every recall summary ends by naming the vault that answered (name-the-serving-vault): an unlabelled
#: personal install calls itself so. These cases check the sentence before that name.
VAULT = " (personal Evermatter)"

#: Known top-level keys a full reply carries under `diagnostics`.
TOP_LEVEL_DIAGNOSTICS = frozenset(
    {
        "budget",
        "current_state",
        "diagnostics",
        "generation",
        "initiator",
        "lag",
        "missing",
        "pointers",
        "recent_context",
        "request_budget",
        "roles",
        "served_context_evidence",
        "timings",
        "trigger",
        "units",
    }
)

#: Known item keys a full reply carries under `diagnostics.blocks.<name>.items`.
ITEM_DIAGNOSTICS = frozenset(
    {
        "activity",
        "anchor",
        "anchor_kind",
        "applicability",
        "carrier",
        "cited_by_state",
        "description_origin",
        "due_since",
        "evidence",
        "fingerprint",
        "generation",
        "lifecycle",
        "lifecycle_class",
        "links",
        "match",
        "origins",
        "path",
        "profile",
        "provenance",
        "reason",
        "role",
        "selection",
        "source_ref",
        "source_version",
        "status",
        "why",
    }
)


def _packet(**overrides):
    """A served maps packet with one lead and the machinery a real one carries."""
    packet = {
        "abstained": False,
        "generation": {"map_generation": "g1", "index_stale": False, "continuity_thread": "t"},
        "budget": {"limit_chars": 4000, "used_chars": 900, "serialized_chars": 900},
        "continuity": "tok",
        "notice": "Some recently saved pages are not yet in the search, graph and link rows.",
        "lag": None,
        "learning": {
            "kind": "learning_advisory",
            "review": "exomem://review/abc",
            "fingerprint": "fp1",
            "options": [{"family": "name", "call": {"tool": "edit_memory"}}],
        },
        "served_context_id": "sc-1",
        "served_context_evidence": {"rows": 3},
        "diagnostics": ["later_turns_unavailable"],
        "task_context": {
            "state": "ready",
            "generation": "tc1",
            "missing": [],
            "candidates": [
                {
                    "ref": "Knowledge Base/Notes/a.md",
                    "title": "Depot ledger",
                    "description": "ledger note",
                    "date": "2026-09-01",
                    "source_ref": "internal/a",
                    "source_version": 4,
                    "match": "lexical",
                }
            ],
            "methods": {"reset": False, "items": []},
        },
        "turn_slice": {
            "state": "ready",
            "description": "leads for this turn",
            "items": [
                {"ref": "Knowledge Base/Notes/b.md", "title": "Rosters", "match": "semantic", "evidence": ["turn"]}
            ],
        },
        "positions": {
            "state": "ready",
            "about": "recorded positions",
            "items": [{"ref": "Knowledge Base/Notes/c.md", "text": "position text", "source_version": 2}],
        },
        "map": {
            "description": "the map",
            "items": [{"ref": "Knowledge Base/Notes/m.md", "title": "Map row"}],
        },
        "skills": {"state": "ready", "generation": "s1", "items": []},
        "next_action": {"state": "task_read", "say": "Open Depot ledger.", "tool": "read_page"},
        "later_turns": "Look up later new questions.",
        "timings": {"total_ms": 12},
    }
    packet.update(overrides)
    return packet


class TestUserSummary:
    def test_leads(self):
        packet = _packet()
        recall_summary.attach(packet)
        assert packet["user_summary"] == (
            "Memory found 3 leads for this message, including Depot ledger, Rosters and Knowledge Base/Notes/c.md. "
            "Open one with read_page before relying on it." + VAULT
        )

    def test_one_lead(self):
        packet = _packet(positions={"state": "empty", "items": []}, turn_slice={"state": "empty", "items": []})
        recall_summary.attach(packet)
        assert packet["user_summary"].startswith("Memory found one lead for this message: Depot ledger.")

    def test_none(self):
        packet = _packet(
            task_context={"state": "empty", "candidates": [], "methods": {"items": []}},
            turn_slice={"state": "empty", "items": []},
            positions={"state": "empty", "items": []},
        )
        recall_summary.attach(packet)
        assert packet["user_summary"] == "Nothing in the part of memory that was searched matches this message." + VAULT
        assert "limits" not in packet

    def test_none_plus_incomplete(self):
        packet = _packet(
            task_context={"state": "empty", "candidates": [], "methods": {"items": []}},
            turn_slice={"state": "empty", "items": []},
            positions={"state": "empty", "items": []},
            generation={"index_stale": True},
        )
        recall_summary.attach(packet)
        assert packet["user_summary"] == (
            "Nothing in the part of memory that was searched matches this message. "
            "Memory could not search everything; see limits." + VAULT
        )
        assert packet["limits"] == ["Recent changes may be missing, or shown as they were before."]

    @pytest.mark.parametrize(
        ("reason", "expected"),
        [
            ("ambiguous", "Memory did not search yet: the message could mean more than one subject, and next_action lists the choices."),
            ("unresolved", "Memory did not search: it could not tell which stored subject this message is about."),
            ("unavailable", "Memory did not search: it could not be read right now."),
            ("disabled", "Memory did not search: recall is turned off for this memory."),
            ("withheld", "Memory did not search: this connection is not allowed to see that material."),
            ("odd_code", "Memory did not search this time."),
        ],
    )
    def test_abstained(self, reason, expected):
        packet = _packet(abstained=True, abstention={"reason": reason})
        recall_summary.attach(packet)
        assert packet["user_summary"] == expected + VAULT

    def test_empty_turn(self):
        packet = _packet(abstained=True, abstention={"reason": "unresolved"})
        recall_summary.attach(packet, empty_turn=True)
        assert packet["user_summary"] == "Memory did not search: the message was empty." + VAULT

    def test_index_warming_says_try_again_shortly(self):
        # `warming_cause` carries elapsed build seconds, not an ETA, so there is no timed sentence.
        packet = _packet(abstained=True, abstention={"reason": "index_warming", "diagnostics": {"state": "building", "seconds": 12.4}})
        recall_summary.attach(packet)
        assert packet["user_summary"] == "Memory did not search: it is still starting up; try again shortly." + VAULT
        packet = _packet(abstained=True, abstention={"reason": "index_warming"})
        recall_summary.attach(packet)
        assert packet["user_summary"] == "Memory did not search: it is still starting up; try again shortly." + VAULT

    def test_an_abstained_packet_whose_clock_refused_the_carry_says_it_ran_out_of_time(self):
        """An abstained packet's `budget` missing entry is the request clock, not the ceiling."""
        packet = _packet(
            abstained=True,
            abstention={"reason": "unresolved"},
            missing=[{"role": "anchors", "reason": "budget"}],
        )
        recall_summary.attach(packet)
        assert packet["limits"] == ["Memory ran out of time, so part of it was not searched."]
        assert packet["user_summary"] == "Memory did not search: it ran out of time." + VAULT

    def test_an_ambiguous_abstention_truncated_lane_lists_no_fit_limit(self):
        """`lane_truncated` capped the listed choices at MAX_ANCHORS, not the reply."""
        packet = _packet(
            abstained=True,
            abstention={"reason": "ambiguous"},
            missing=[{"role": "anchors", "reason": "lane_truncated"}],
        )
        recall_summary.attach(packet)
        assert "limits" not in packet
        assert (
            packet["user_summary"]
            == "Memory did not search yet: the message could mean more than one subject, and next_action lists the choices."
            + VAULT
        )

    def test_held_unchanged(self):
        packet = _packet(
            task_context={"state": "empty", "candidates": [], "methods": {"items": []}},
            turn_slice={"state": "empty", "items": []},
            positions={"state": "empty", "items": []},
            map={"unchanged": True, "description": "the map", "items": []},
        )
        recall_summary.attach(packet)
        assert packet["user_summary"] == "What you hold from your earlier recall in this conversation still applies." + VAULT


class TestLimits:
    def test_out_of_time(self):
        packet = _packet(request_budget={"applied": True, "seconds": 6.0})
        recall_summary.attach(packet)
        assert packet["limits"] == ["Memory ran out of time, so part of it was not searched."]

    def test_no_page_leads_do_not_displace_a_query_for_the_missing_rows(self):
        query = {"state": "records_query", "tool": "query_records", "args": {"collection": "Depot stock"}}
        packet = _packet(
            task_context={}, turn_slice={}, positions={}, request_budget={"applied": True, "seconds": 6.0},
            next_action=dict(query, say="Query the rest of the stock."),
        )
        recall_summary.attach(packet)
        assert "search_memory" in packet["user_summary"]
        assert packet["next_action"]["tool"] == "query_records"
        assert packet["next_action"]["args"] == query["args"]

    @pytest.mark.parametrize("stage_list", ["skipped", "truncated"])
    def test_vocabulary_notice_cut_alone_does_not_limit_search(self, stage_list):
        baseline = _packet()
        recall_summary.attach(baseline)
        budget = {"applied": True, stage_list: [vocabulary_delta.STAGE]}
        packet = _packet(request_budget=budget)
        recall_summary.attach(packet)
        assert "limits" not in packet
        assert packet["user_summary"] == baseline["user_summary"]

        budget[stage_list].append("working_set.lexical")
        recall_summary.attach(packet)
        assert packet["limits"] == ["Memory ran out of time, so part of it was not searched."]

    def test_did_not_fit(self):
        packet = _packet(missing=[{"role": "anchors", "reason": "lane_truncated"}])
        recall_summary.attach(packet)
        assert packet["limits"] == [
            "More leads matched than this reply could hold; ask again with a larger max_chars, or use search_memory."
        ]
        # On a served packet `budget` is the character or pointer ceiling, not the clock.
        packet = _packet(task_context={"state": "ready", "missing": [{"role": "task_context", "reason": "budget"}], "candidates": [], "methods": {"items": []}})
        recall_summary.attach(packet)
        assert packet["limits"] == [
            "More leads matched than this reply could hold; ask again with a larger max_chars, or use search_memory."
        ]

    def test_did_not_fit_loses_to_out_of_time(self):
        packet = _packet(
            request_budget={"applied": True},
            missing=[{"role": "anchors", "reason": "lane_truncated"}],
        )
        recall_summary.attach(packet)
        assert packet["limits"] == ["Memory ran out of time, so part of it was not searched."]

    def test_task_lookup_reasons_fire_their_limits(self):
        """`task_lookup_budget` is the request clock; the others map to their causes."""
        packet = _packet(missing=[{"role": "task_context", "reason": "task_lookup_budget"}])
        recall_summary.attach(packet)
        assert packet["limits"] == ["Memory ran out of time, so part of it was not searched."]

        packet = _packet(missing=[{"role": "task_context", "reason": "task_candidates_truncated"}])
        recall_summary.attach(packet)
        assert packet["limits"] == [
            "More leads matched than this reply could hold; ask again with a larger max_chars, or use search_memory."
        ]

        packet = _packet(missing=[{"role": "task_context", "reason": "task_lookup_unavailable"}])
        recall_summary.attach(packet)
        assert packet["limits"] == ["Part of memory could not be read this time (the leads for this message)."]

    def test_unavailable_block(self):
        packet = _packet(domain_profiles={"state": "unavailable"})
        recall_summary.attach(packet)
        assert packet["limits"] == ["Part of memory could not be read this time (topic profiles)."]

    def test_unavailable_via_lane_failed(self):
        packet = _packet(missing=[{"role": "task_context", "reason": "lane_failed"}])
        recall_summary.attach(packet)
        assert packet["limits"] == ["Part of memory could not be read this time."]

    def test_stale(self):
        packet = _packet(generation={"index_stale": True})
        recall_summary.attach(packet)
        assert packet["limits"] == ["Recent changes may be missing, or shown as they were before."]

    def test_collections_reached(self):
        packet = _packet(
            skills={
                "state": "ready",
                "turn_items": [{"kind": "collection", "name": "Purchases", "ref": "c1"}],
            }
        )
        recall_summary.attach(packet)
        assert packet["limits"] == [
            "Records were not searched. Purchases may hold rows for this; read them with query_records before relying on this answer."
        ]

    def test_a_collection_the_records_block_served_is_not_called_unsearched(self):
        """The failure this catches: "Records were not searched" beside an entry that shows the collection's rows."""
        packet = _packet(
            skills={
                "state": "ready",
                "turn_items": [
                    {"kind": "collection", "name": "Depot stock", "ref": "c1"},
                    {"kind": "collection", "name": "Purchases", "ref": "c2"},
                ],
            },
            records={
                "state": "ready",
                "entries": [
                    {"collection": {"title": "Depot stock", "ref": "c1"}, "state": "ready"},
                    {"collection": {"title": "Purchases", "ref": "c2"}, "state": "header"},
                ],
                "omitted": 0,
            },
        )
        recall_summary.attach(packet)
        assert packet["limits"] == [
            "Records were not searched. Purchases may hold rows for this; read them with query_records before relying on this answer."
        ]

    def test_collections_unavailable(self):
        packet = _packet(skills={"state": "unavailable", "items": []})
        recall_summary.attach(packet)
        assert packet["limits"] == [
            "The list of Records collections could not be loaded; query_records lists them."
        ]

    def test_planning_lead_points_to_the_planning_tool(self):
        packet = {"turn_slice": {"items": [{
            "kind": "collection", "collection_profile": "planning", "title": "Campsite bookings", "ref": "c1",
            "collection_read_tool": "query_plan_items",
        }]}}
        recall_summary.attach(packet)
        compact = recall_summary.project(packet)
        assert compact["turn_slice"]["items"][0]["collection_profile"] == "planning"
        assert any("Campsite bookings" in limit and "query_plan_items" in limit for limit in compact["limits"])
        assert all("query_records" not in limit for limit in compact["limits"])
        assert "read_page" not in compact["user_summary"]

    def test_incomplete_records(self):
        packet = _packet(
            missing=[{"role": "map", "reason": "lane_truncated"}],
            skills={"state": "ready", "items": [], "names": {"collection": ["Purchases"]}},
        )
        recall_summary.attach(packet)
        assert packet["limits"][-1] == (
            "Recall serves only the newest rows of the Records collections it reaches, and this recall was incomplete: "
            "check query_records before saying what the person has, bought or planned."
        )

    def test_a_collection_served_whole_is_not_called_partly_read(self):
        """The agent that was told otherwise re-read every page about rows it already held."""
        whole = {"state": "ready", "collection": {"title": "Purchases", "ref": "c1"}, "truncated": False, "rows": []}
        cases = {
            "whole": ([whole], True),
            "cut": ([whole, {**whole, "collection": {"title": "Loans", "ref": "c2"}, "truncated": True}], False),
            "values left out": ([{**whole, "left_out": {"rows": 0, "fields": 2}}], False),
        }
        for name, (entries, says_whole) in cases.items():
            packet = _packet(
                missing=[{"role": "map", "reason": "lane_truncated"}],
                skills={"state": "ready", "items": [], "names": {"collection": ["Purchases"]}},
                records={"state": "ready", "entries": entries},
            )
            recall_summary.attach(packet)
            last = packet["limits"][-1]
            assert ("every row of Purchases" in last) is says_whole, name
            assert "query_records" in last, name

    def test_cap_keeps_a_records_sentence(self):
        packet = _packet(
            request_budget={"applied": True},
            missing=[{"role": "a", "reason": "lane_failed"}],
            domain_profiles={"state": "unavailable"},
            generation={"index_stale": True},
            skills={
                "state": "ready",
                "turn_items": [{"kind": "collection", "name": "Purchases"}],
            },
        )
        recall_summary.attach(packet)
        assert len(packet["limits"]) == 4
        assert packet["limits"][-1].startswith("Records were not searched.")

    def test_cap_keeps_that_recent_changes_may_be_missing(self):
        """Four other causes took its place, and a compact reply drops the marks in `generation` and on the map."""
        older = {
            "request_budget": {"applied": True},
            "missing": [{"role": "a", "reason": "lane_failed"}],
            "standing_rules": {"state": "unavailable", "reason": "disabled"},
            "domain_profiles": {"state": "ready", "selection": "none"},
            "generation": {"index_stale": True},
        }
        alone, routed = _packet(**older), _packet(**older, skills={"state": "unavailable", "turn_items": [
            {"kind": "collection", "name": "Purchases"},
        ]})
        for packet in (alone, routed):
            recall_summary.attach(packet)
        assert alone["limits"] == [
            "Memory ran out of time, so part of it was not searched.",
            "Part of memory could not be read this time.",
            "Rules in force were not checked: that check is turned off on this server.",
            "Recent changes may be missing, or shown as they were before.",
        ]
        assert routed["limits"][1:] == [
            "The list of Records collections could not be loaded; query_records lists them.",
            "Recent changes may be missing, or shown as they were before.",
            "Records were not searched. Purchases may hold rows for this; read them with query_records before relying on this answer.",
        ]

    def test_store_pages_withheld_say_pages_kept_in_records(self):
        packet = _packet(generation={"collection_store": "unavailable"})
        recall_summary.attach(packet)
        assert packet["limits"] == [
            "Part of memory could not be read this time (pages kept in Records)."
        ]

    def test_the_incident_packet(self):
        """The incident's shape: deadline skipped stages, positions unavailable,
        task_context partial on its ceiling, the store's pages withheld, and the
        inventory collection a bare name in skills.names."""
        packet = _packet(
            request_budget={"applied": True, "seconds": 5.0, "skipped": ["working_set.relevant_due"]},
            positions={"state": "unavailable", "items": []},
            task_context={
                "state": "ready",
                "missing": [{"role": "task_context", "reason": "budget"}],
                "candidates": [{"title": "A lead", "ref": "p1"}],
                "methods": {"items": []},
            },
            generation={"collection_store": "unavailable", "index_stale": True},
            skills={"state": "ready", "items": [], "names": {"collection": ["Purchases"]}},
        )
        recall_summary.attach(packet)
        assert packet["limits"] == [
            "Memory ran out of time, so part of it was not searched.",
            "Part of memory could not be read this time (recorded positions and pages kept in Records).",
            "Recent changes may be missing, or shown as they were before.",
            "Recall serves only the newest rows of the Records collections it reaches, and this recall was incomplete: check query_records before saying what the person has, bought or planned.",
        ]
        assert packet["user_summary"] == (
            "Memory found 2 leads for this message, including A lead and Rosters. "
            "Open one with read_page before relying on it. "
            "Memory could not search everything; see limits." + VAULT
        )


class TestProjection:
    def test_compact_drops_machinery(self):
        packet = _packet()
        recall_summary.attach(packet)
        compact = recall_summary.project(packet)
        for key in ("generation", "budget", "served_context_evidence", "diagnostics", "timings"):
            assert key not in compact
        assert compact["task_context"]["candidates"][0] == {
            "ref": "Knowledge Base/Notes/a.md",
            "title": "Depot ledger",
            "description": "ledger note",
            "date": "2026-09-01",
        }
        assert "state" not in compact["task_context"]
        for key in (
            "user_summary", "next_action", "continuity", "served_context_id", "abstained", "later_turns"
        ):
            assert key in compact

    def test_full_carries_dropped_under_diagnostics(self):
        packet = _packet()
        recall_summary.attach(packet)
        full = recall_summary.project(packet, "full")
        diagnostics = full["diagnostics"]
        assert diagnostics["generation"] == packet["generation"]
        assert diagnostics["budget"] == packet["budget"]
        assert diagnostics["served_context_evidence"] == packet["served_context_evidence"]
        assert diagnostics["notes"] == ["later_turns_unavailable"]
        assert diagnostics["blocks"]["task_context"]["fields"]["state"] == "ready"
        item_diag = diagnostics["blocks"]["task_context"]["items"]["candidates"][0]
        assert item_diag == {"source_ref": "internal/a", "source_version": 4, "match": "lexical"}
        # The kept face matches compact.
        compact = recall_summary.project(packet)
        for key in compact:
            assert full[key] == compact[key]

    def test_empty_unavailable_unchanged_blocks_leave_compact(self):
        packet = _packet(
            positions={"state": "unavailable", "items": []},
            stance={"state": "empty", "items": []},
            map={"unchanged": True, "description": "m", "items": []},
        )
        compact = recall_summary.project(packet)
        assert "positions" not in compact and "stance" not in compact and "map" not in compact
        full = recall_summary.project(packet, "full")
        assert full["diagnostics"]["blocks"]["positions"]["fields"]["state"] == "unavailable"

    def test_methods_reset_leads_next_action(self):
        packet = _packet()
        packet["task_context"]["methods"] = {
            "reset": True,
            "advice": "Discard the skills, collections and approaches you hold.",
            "items": [{"ref": "r", "title": "M", "approval": "approved", "contract": "do it this way", "source_ref": "s"}],
        }
        compact = recall_summary.project(packet)
        assert compact["next_action"]["say"].startswith(
            "Discard the skills, collections and approaches you hold."
        )
        assert "Open Depot ledger." in compact["next_action"]["say"]
        method = compact["task_context"]["methods"]["items"][0]
        assert method["approval"] == "approved" and method["contract"] == "do it this way"
        assert "source_ref" not in method
        assert "reset" not in compact["task_context"]["methods"]

    def test_every_top_level_key_is_classified(self):
        packet = _packet()
        recall_summary.attach(packet)
        for key in packet:
            assert key in recall_summary.TOP_LEVEL_KEEP or key in TOP_LEVEL_DIAGNOSTICS, key
        full = recall_summary.project(packet, "full")
        for key in packet:
            if key == "diagnostics":
                continue
            assert key in full or key in full["diagnostics"] or key in full["diagnostics"].get("blocks", {}), key

    def test_every_kept_block_item_key_is_classified(self):
        packet = _packet(
            relevant_due_refs=[{"id": "d1", "category": "purchase", "ref": "exomem://review/d1", "fingerprint": "f", "due_since": "2026-09-01", "anchor": "a"}],
            ambiguity=[{"title": "Work", "ref": "project:work", "anchor_kind": "project", "match": "fuzzy"}],
            anchors=[{"title": "Personal", "ref": "project:personal", "lifecycle_class": "live", "path": "p"}],
            related=[{"title": "Old", "ref": "exomem://memory/x", "description": "d", "provenance": "p"}],
        )
        recall_summary.attach(packet)
        recall_summary.project(packet)
        item_keeps = dict.fromkeys(recall_summary._BLOCK_ITEM_LISTS, recall_summary.ITEM_KEEP)
        item_keeps["relevant_due_refs"] = recall_summary.DUE_ITEM_KEEP
        item_keeps["methods"] = recall_summary.METHOD_ITEM_KEEP
        for block_name, list_keys in recall_summary._BLOCK_ITEM_LISTS.items():
            block = packet.get(block_name)
            if not isinstance(block, dict):
                continue
            for key in list_keys:
                for item in block.get(key) or []:
                    for item_key in item:
                        assert (
                            item_key in item_keeps[block_name]
                            or item_key in ITEM_DIAGNOSTICS
                        ), f"{block_name}.{key}: {item_key}"
        for item in packet.get("relevant_due_refs") or []:
            for item_key in item:
                assert item_key in recall_summary.DUE_ITEM_KEEP or item_key in ITEM_DIAGNOSTICS
        for block_name in recall_summary._TOP_LEVEL_ITEM_LISTS:
            for item in packet.get(block_name) or []:
                for item_key in item:
                    assert (
                        item_key in recall_summary.ITEM_KEEP
                        or item_key in ITEM_DIAGNOSTICS
                    ), f"{block_name}: {item_key}"


def test_skills_names_shape_built_through_skills_context():
    """`names` is a kind-keyed Mapping, as skills_context._fit_names writes it; pinned by building one."""
    from evermatter import skills_context

    candidates = [
        skills_context._Candidate(
            item={"kind": "collection", "name": "Purchases", "ref": "r1", "summary": ""},
            path="Knowledge Base/Records/Purchases/_collection.md",
            topics=(),
        ),
        skills_context._Candidate(
            item={"kind": "skill", "name": "Wardrobe", "ref": "r2", "summary": ""},
            path="Skills/wardrobe/SKILL.md",
            topics=(),
        ),
    ]
    names, _ = skills_context._fit_names(candidates, 500)

    packet = _packet(
        missing=[{"role": "map", "reason": "lane_truncated"}],
        skills={"state": "ready", "items": [], "names": names},
    )
    recall_summary.attach(packet)
    assert packet["limits"][-1].startswith("Recall serves only the newest rows")


def test_unavailable_limit_dedupes_block_words():
    packet = _packet(
        task_context={"state": "unavailable", "candidates": [], "methods": {"items": []}},
        turn_slice={"state": "unavailable", "items": []},
    )
    recall_summary.attach(packet)
    assert packet["limits"] == ["Part of memory could not be read this time (the leads for this message)."]


def test_compact_keeps_the_refs_next_action_points_at():
    packet = _packet(
        ambiguity=[{"title": "Work", "ref": "project:work", "anchor_kind": "project", "match": "fuzzy"}],
        anchors=[{"title": "Personal", "ref": "project:personal", "lifecycle_class": "live", "path": "p"}],
        related=[{"title": "Old note", "ref": "exomem://memory/x", "description": "d", "provenance": "p"}],
        next_action={"state": "ambiguous", "say": "These candidates need a choice.", "tool": "activate_context"},
    )
    recall_summary.attach(packet)
    compact = recall_summary.project(packet)

    assert compact["ambiguity"] == [{"title": "Work", "ref": "project:work"}]
    assert compact["anchors"] == [{"title": "Personal", "ref": "project:personal"}]
    assert compact["related"] == [{"title": "Old note", "ref": "exomem://memory/x", "description": "d"}]
    full = recall_summary.project(packet, "full")
    assert full["diagnostics"]["blocks"]["anchors"]["items"]["items"][0] == {
        "lifecycle_class": "live", "path": "p"
    }
    assert recall_summary.expand(full)["anchors"] == packet["anchors"]


def test_classification_pins_ambiguity_anchors_related_and_recent_context():
    packet = _packet(
        ambiguity=[{"title": "a", "ref": "r"}],
        anchors=[{"title": "b", "ref": "r2"}],
        related=[{"title": "c", "ref": "r3"}],
        recent_context=[{"title": "d", "text": "t"}],
    )
    recall_summary.attach(packet)
    for key in packet:
        assert key in recall_summary.TOP_LEVEL_KEEP or key in TOP_LEVEL_DIAGNOSTICS, key
    compact = recall_summary.project(packet)
    assert "ambiguity" in compact and "anchors" in compact and "related" in compact
    assert "recent_context" not in compact


def test_the_compact_reply_keeps_the_upkeep_item_and_the_call_that_opens_it():
    """The hook shows the item on other clients; a chatbot reads only this reply."""
    shown = {
        "id": "7f3a", "label": "Page may be out of date",
        "subject": {"ref": "evermatter://memory/kiln", "title": "Kiln log"},
        "why": "3 independent sources added facts that link here after it was last updated",
        "context_route": {"tool": "inspect_memory", "args": {"ref": "evermatter://review/upkeep/one"}},
    }
    machinery = {
        "ref": "evermatter://review/upkeep/one", "dispose": {"tool": "decide_review_item", "args": {}}, "family": "hydration", "fingerprint": "f", "evidence": [], "evidence_count": 3,
        "disposition": {"state": "open"}, "route": {"tool": "edit_memory", "args": {}}, "permission": "p",
    }
    packet = _packet(upkeep={"items": [shown | machinery]})
    recall_summary.attach(packet)

    assert recall_summary.project(packet)["upkeep"] == {"items": [shown]}
    full = recall_summary.project(packet, "full")
    assert full["diagnostics"]["blocks"]["upkeep"]["items"]["items"] == [machinery]
    assert recall_summary.expand(full)["upkeep"] == packet["upkeep"]


@pytest.mark.parametrize("status", ["failed", "late"])
def test_the_compact_reply_keeps_the_health_of_the_upkeep_worker(status):
    block = {"status": status, "since": "2026-09-01T10:00:00Z"}
    assert recall_summary.project(_packet(upkeep=block))["upkeep"] == block


def test_the_compact_reply_keeps_the_records_blocks():
    """The compact reply drops a top-level key no list names, so an unlisted block never reaches an MCP agent."""
    block = {"state": "ready", "entries": [], "omitted": 0}
    packet = _packet(records=block, subject_records=block)
    recall_summary.attach(packet)
    compact = recall_summary.project(packet)
    assert compact["records"] == block and compact["subject_records"] == block


def test_the_compact_reply_keeps_the_agenda_with_its_unchecked_states():
    """A dropped agenda, or one stripped of its warming collections, would read as an empty day."""
    block = {"available": True, "day": "2026-12-11 in Europe/Athens", "counts": {"today": 0},
             "unchecked": {"warming": ["Visits"]}}
    packet = _packet(agenda=block)
    recall_summary.attach(packet)
    compact = recall_summary.project(packet)
    assert compact["agenda"] == block
    assert "Agenda for 2026-12-11 in Europe/Athens" in compact["user_summary"]
    assert "warming Visits" in compact["user_summary"]


def test_limits_do_not_call_a_plan_unread_when_the_agenda_read_it():
    """Limits that call a plan unread beside its agenda items, or drop the route to its undated items, mislead the agent."""
    lead = {"kind": "collection", "collection_profile": "planning", "title": "Campsite bookings", "ref": "c1",
            "collection_read_tool": "query_plan_items"}
    unread = {"turn_slice": {"items": [lead]}}
    recall_summary.attach(unread)
    assert any("Campsite bookings" in limit for limit in unread["limits"])

    covered = {"turn_slice": {"items": [lead]}, "agenda": {"available": True, "counts": {}, "plans": ["Campsite bookings"]}}
    recall_summary.attach(covered)
    assert not any("Planning items were not read" in limit for limit in covered.get("limits", []))
    # The agenda lists only dated and waiting items, so the route to the plan's other items stays.
    assert any("only the dated and waiting items of Campsite bookings" in limit and "query_plan_items" in limit
               for limit in covered["limits"])

    # A count has no membership, so an agent must check the named plan directly.
    floor = {"turn_slice": {"items": [lead]}, "agenda": {"counts": {"today": 1}, "plans": 1}}
    recall_summary.attach(floor)
    assert any("Agenda coverage for Campsite bookings is unclear" in limit and "query_plan_items" in limit
               for limit in floor["limits"])

    # A warming collection does not identify which of the reached collections contributed to the count.
    second = {**lead, "title": "Garden jobs", "ref": "c2"}
    partly = {"turn_slice": {"items": [lead, second]},
              "agenda": {"counts": {"today": 1}, "plans": 1, "unchecked": {"warming": 1}}}
    recall_summary.attach(partly)
    assert any("Agenda coverage for Campsite bookings and Garden jobs is unclear" in limit for limit in partly["limits"])


def test_limits_keep_the_query_route_when_the_agenda_names_no_read_plan():
    """A packet with no plan identities cannot claim which of the reached plans it read."""
    lead = {"kind": "collection", "collection_profile": "planning", "title": "Campsite bookings", "ref": "c1",
            "collection_read_tool": "query_plan_items"}
    warming = {"turn_slice": {"items": [lead]},
               "agenda": {"available": True, "counts": {"today": 0},
                          "unchecked": {"warming": ["Campsite bookings (indexing its dates after an upgrade or restore)"]}}}
    recall_summary.attach(warming)
    assert any("Agenda coverage for Campsite bookings is unclear" in limit and "query_plan_items" in limit
               for limit in warming["limits"])
    assert not any("only the dated and waiting items" in limit for limit in warming["limits"])


def test_a_recall_that_abstained_still_says_what_the_day_holds():
    """An agent repeating only "memory did not search" would tell the person nothing about a day the agenda read."""
    packet = _packet(abstained=True, abstention={"reason": "unresolved"},
                     agenda={"available": True, "counts": {"today": 2, "overdue": 1}})
    recall_summary.attach(packet)
    assert packet["user_summary"].startswith("Memory did not search")
    assert "2 today" in packet["user_summary"] and "1 overdue" in packet["user_summary"]


def test_expand_round_trips_scalar_and_none_blocks():
    packet = _packet(positions=None, stance="paused")
    recall_summary.attach(packet)
    full = recall_summary.project(packet, "full")

    assert "positions" not in full
    assert full["diagnostics"]["blocks"]["positions"]["scalar"] is None
    assert recall_summary.expand(full)["positions"] is None


def test_compact_keeps_the_real_packet_keys_notice_learning_and_abstention_reason():
    packet = _packet(
        abstained=True,
        abstention={"reason": "index_warming", "diagnostics": {"state": "building", "seconds": 3}},
    )
    recall_summary.attach(packet)
    compact = recall_summary.project(packet)
    assert compact["notice"] == packet["notice"]
    assert compact["learning"] == packet["learning"]
    # `abstention` is reduced to its agent-facing part; producer diagnostics stay in `full`.
    assert compact["abstention"] == {"reason": "index_warming"}
    assert "lag" not in compact
    full = recall_summary.project(packet, "full")
    assert full["abstention"] == packet["abstention"]
    assert full["diagnostics"]["lag"] is None


def test_compact_drops_an_abstention_with_no_reason():
    packet = _packet(abstained=True, abstention={"state": "building"})
    recall_summary.attach(packet)
    compact = recall_summary.project(packet)
    assert "abstention" not in compact
    full = recall_summary.project(packet, "full")
    assert full["abstention"] == packet["abstention"]


def test_a_store_lag_fires_the_stale_limit():
    packet = _packet(lag={"store_revision": 3, "registry_revision": 1})
    recall_summary.attach(packet)
    assert "Recent changes may be missing, or shown as they were before." in packet["limits"]
    assert packet["user_summary"].endswith("Memory could not search everything; see limits." + VAULT)


def test_plural_leads_with_no_title_name_or_ref_do_not_raise():
    packet = _packet()
    packet["task_context"]["candidates"] = [{}, {}]
    packet["turn_slice"] = {"items": []}
    packet["positions"] = {"items": []}
    recall_summary.attach(packet)
    assert packet["user_summary"].startswith("Memory found 2 leads for this message")


def test_expand_restores_the_next_action_say_a_methods_reset_prepended():
    packet = _packet()
    packet["task_context"]["methods"] = {"reset": True, "advice": "Discard what you hold.", "items": []}
    packet["next_action"] = {"say": "Open Depot ledger."}
    full = recall_summary.project(packet, "full")
    assert full["diagnostics"]["blocks"]["next_action"]["fields"]["say"] == "Open Depot ledger."
    expanded = recall_summary.expand(full)
    assert expanded["next_action"]["say"] == "Open Depot ledger."


def test_a_lead_keeps_its_trimmed_links_and_expand_restores_them_whole():
    """The compact reply trims each link to what an agent reads; tooling that expands a full reply gets the rest back."""
    link = {
        "relation": "links_to", "direction": "inbound", "origin": "wikilink", "tier": 3,
        "target_ref": "exomem://memory/y", "title": "Stable", "why": "links_to (inbound): The dog lives at the stable.",
    }
    packet = _packet()
    packet["task_context"]["candidates"][0].update(links=[link], links_omitted=2)
    recall_summary.attach(packet)

    lead = recall_summary.project(packet)["task_context"]["candidates"][0]
    assert lead["links"] == [{key: link[key] for key in ("target_ref", "title", "why")}]
    assert lead["links_omitted"] == 2
    full = recall_summary.project(packet, "full")
    assert "The dog lives at the stable." not in json.dumps(full["diagnostics"])
    assert recall_summary.expand(full)["task_context"]["candidates"][0]["links"] == [link]
