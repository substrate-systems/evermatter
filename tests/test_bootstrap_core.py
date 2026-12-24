"""The compact bootstrap is a core plus on-demand sections (`shrink-bootstrap`).

Three claims are pinned here. The core carries every rule that prevents a known
incident (`CORE_RULES`, the manifest a future change must extend to argue a byte
into the core). Nothing is lost: every block of the complete reference payload is
either in the core verbatim or in exactly one section, byte-identical. And the
core stays under its byte ceiling at every level on every surface the split
applies to.
"""

from __future__ import annotations

import contextlib
import json
import pathlib
import tempfile
from collections.abc import Callable

import pytest
from bootstrap_populated import CUSTOM_ENTITY_TYPES, populated_blocks, populated_root
from budget_gate import check_budget

from evermatter import (
    bootstrap_core,
    capabilities,
    commands,
    latency_watch,
    mutation_terminal,
    prominence,
    request_budget,
    serving_vault,
    source_taxonomy,
    workflow_skills,
)

#: Core ceiling at maximal on the worst-case surface. Ruled 15,000; measured
#: 14,407 (claude-code, maximal) when set, i.e. about 590 bytes of margin.
CORE_BYTE_CEILING = 15_000
CORE_HEADROOM_WARNING_BYTES = 512

#: The widest `store` block that the MCP seam adds to the core, so both ceiling tests count it. The
#: block's bound is UTF-8 bytes; this measure escapes each 4-byte label character to 12 bytes. So the
#: worst case keeps the widest label with the widest counts that still fit `BLOCK_MAX_BYTES`.
WORST_STORE_BLOCK = {
    "kind": "personal",
    "name": "personal Evermatter",
    "vault_id": "0" * 36,
    "label": "\U0001F5C2" * serving_vault.LABEL_MAX_CHARACTERS,
    "read_only": True,
    "pending": 10**10 - 1,
    "held": {"kept_saves": 10**10 - 1, "import_stages": 10**10 - 1, "projection_intents": 10**10 - 1},
}

#: Per-section ceilings: the measured size on the largest surface plus about 10%, on a
#: POPULATED vault (`bootstrap_populated`: 32 custom entity types, `due_state` and
#: `latency` at their worst, which live in `epistemics` and `diagnostics_reading`), so a
#: section cannot quietly regrow into a second full payload. `epistemics` was raised from 4,950
#: to 5,200 for the line that names the schema read listing a vault's own verdicts (about 150
#: bytes), which the verdict registry requires: the payload teaches the shipped verdicts only.
#: It was raised again to 5,400 for the ten governed unit-metadata keys and the `belief` kind
#: that the language added (5,080 to 5,313 bytes): the contract names every key the parser reads.
#: It was raised to 5,800 for the two date-precision keys with the line that names their values,
#: and the owner-relation due-state family (5,313 to 5,673 bytes): both are keys the parser or
#: the due-state projection reads, and the values come from the shipped pack.
#: `authoring` was raised from 20,900 to 23,000 for the three ownership routes (about 1,150
#: bytes, 20,8xx to 21,960): the served contract carries the test and the deferral rule the
#: ownership question reads, so that no copy of the wording lives in code.
#: It was raised again to 23,140 for the weak relations and the prose-link route that the served
#: writing rules now teach beside the owner's-page rule (name-every-relation): a weak edge needs a
#: reviewed preview.
#: `routing` was raised from 12,500 to 12,600 for the `secrets` rule that tells an agent to keep
#: identity, health and financial documents in full (12,551 bytes): it names what is kept beside
#: what is not, so the exclusion never reads as a rule against identity numbers.
SECTION_BYTE_CEILINGS = {
    "authoring": 23_140,
    "vocabulary": bootstrap_core.VOCABULARY_SECTION_MAX_BYTES,
    # Raised from 5,900 to 6,600 for the `grounding` block (about 640 bytes): the check-Records-
    # before-recommending rules the compact profile serves (speak-plainly-to-agents).
    "records_planning": 6_600,
    # Raised from 12,600 to 12,800 for the read door's Source lookup by web address and its catalog
    # route under `capture` (add-link-capture).
    "routing": 12_800,
    "adoption": 7_200,
    "envelope": 2_200,
    "epistemics": 5_800,
    # Raised from 2,200 to 2,450 for the `store` block's `vault_id` and read-only fields
    # (name-the-serving-vault): a store id adds 38 bytes and a read-only vault about 50.
    # Raised from 2,450 to 3,100 for the open items (judge-core-commands-on-the-installed-service):
    # the oldest one in words with its date and how it closes, a count and four more names, at every
    # command slow.
    "diagnostics_reading": 3_100,
}

#: `cloud` is the reduced surface an Evermatter Cloud cell serves: the product surface
#: minus `CLOUD_SURFACE_EXCLUSIONS` plus the Cloud-only commands, so a rule naming an
#: excluded command vanishes there.
SURFACES = (None, "claude-code", "cloud")
CARRYING = ("balanced", "maximal")


def test_full_bootstrap_exposes_public_references_without_growing_compact(monkeypatch) -> None:
    """Current clients find moved manuals; the compact payload stays unchanged."""
    full = _bootstrap(monkeypatch, "balanced", None, profile="full")
    sources = dict(workflow_skills.contract_sources())
    assert full["references"]
    for name, url in full["references"].items():
        assert name.startswith("references/") and name in sources
        assert url.endswith("/src/evermatter/_scaffold/_Schema/" + name)
    assert "references" not in _bootstrap(monkeypatch, "balanced", None)


@pytest.mark.parametrize("seconds", [0, request_budget.DELIVERY_RESERVE_SECONDS])
def test_bootstrap_keeps_the_delivery_reserve_when_the_due_list_would_spend_it(monkeypatch, seconds) -> None:
    complete = _bootstrap(monkeypatch, "balanced", None, populated=True)
    with request_budget.bound_to(seconds):
        limited = _bootstrap(monkeypatch, "balanced", None, populated=True)

    assert complete["due_state"]
    assert limited["workflow"] == complete["workflow"]
    assert "due_state" not in limited
    assert limited["budget"]["skipped"] == ["bootstrap.due_state"]
    assert limited["budget"]["truncated"] == []


def test_bootstrap_keeps_its_instructions_when_the_due_read_stops_on_a_busy_store(monkeypatch) -> None:
    from evermatter import due_state

    def busy(*_args, **_kwargs):
        raise request_budget.ReadBudgetExhausted("bootstrap.due_state")

    complete = _bootstrap(monkeypatch, "balanced", None)
    monkeypatch.setattr(due_state, "served", busy)
    with request_budget.bound_to(50):
        limited = _bootstrap(monkeypatch, "balanced", None)

    assert limited["workflow"] == complete["workflow"]
    assert "due_state" not in limited
    assert limited["budget"]["truncated"] == ["bootstrap.due_state"]


def test_the_due_list_gets_at_most_one_second_of_a_start_reply(monkeypatch) -> None:
    """A long due list held the whole reply until the call's own time was over, and was then left out anyway."""
    from evermatter import due_state

    given: list[float] = []

    def slow(*_args, **_kwargs):
        check = request_budget.current_checkpoint()
        given.append(check.remaining())
        # The second is over while the list is still being built; the call itself has plenty of time left.
        check.budget.deadline -= given[-1]
        request_budget.checkpoint()
        raise AssertionError("the list went on after its time was over")

    complete = _bootstrap(monkeypatch, "balanced", None)
    monkeypatch.setattr(due_state, "served", slow)
    with request_budget.bound_to(50) as budget:
        limited = _bootstrap(monkeypatch, "balanced", None)

    assert len(given) == 1 and 0 < given[0] <= 1.0
    assert budget.remaining() > 5
    assert limited["workflow"] == complete["workflow"]
    assert "due_state" not in limited
    assert limited["budget"]["truncated"] == ["bootstrap.due_state"]


@pytest.mark.parametrize("over", ["nothing", "the list's second", "the call's time"])
def test_bootstrap_says_the_due_list_is_unavailable_when_its_read_fails(monkeypatch, over) -> None:
    """A due list lost to a failed read looked exactly like a vault with nothing due."""
    from evermatter import due_state

    def broken(*_args, **_kwargs):
        if over != "nothing":
            (budget if over == "the call's time" else request_budget.current()).deadline = 0.0
        raise OSError("due-state store unreadable")

    monkeypatch.setattr(due_state, "served", broken)
    with request_budget.bound_to(50) as budget:
        limited = _bootstrap(monkeypatch, "balanced", None)

    assert "due_state" not in limited
    assert limited["due_state_unavailable"] == "read_failed"
    truncated = limited.get("budget", {}).get("truncated", [])
    assert ("bootstrap.due_state" in truncated) == (over != "nothing")


def test_a_start_reply_says_that_the_due_list_is_being_built(monkeypatch) -> None:
    """A reply before the first finished build looked like a vault with nothing due, or like a failed read."""
    from evermatter import due_state

    def none_yet(*_args, last_build: bool = False, **_kwargs):
        assert last_build, "a start reply must not build the list itself"
        raise due_state.ListBeingBuilt

    monkeypatch.setattr(due_state, "served", none_yet)
    with request_budget.bound_to(50):
        reply = _bootstrap(monkeypatch, "balanced", None)

    assert "due_state" not in reply
    assert reply["due_state_unavailable"] == "being_built"
    assert "budget" not in reply, "nothing was cut short"


@pytest.mark.parametrize("said", [{"as_of": "2026-01-01T08:30Z"}, {"incomplete": "projection_rebuilding"}])
def test_the_compact_due_counts_say_that_they_may_miss_a_change(said) -> None:
    counted = {"total": 1, "categories": {"prediction_window": 1}, "top": []}

    summary = bootstrap_core._due_summary({**counted, **said})

    assert {name: summary.get(name) for name in said} == said
    assert not {"as_of", "incomplete"} & set(bootstrap_core._due_summary(counted))


def _root() -> pathlib.Path:
    root = pathlib.Path(tempfile.mkdtemp())
    (root / "Knowledge Base").mkdir()
    return root


def _bootstrap(monkeypatch, level: str, surface: str | None, *, populated: bool = False, **kwargs) -> dict:
    """`populated` serves a vault at the design's maximum bound (`bootstrap_populated`)."""
    monkeypatch.setenv("EVERMATTER_PROMINENCE", level)
    monkeypatch.delenv("EVERMATTER_SURFACE", raising=False)
    if surface and surface != "cloud":
        monkeypatch.setenv("EVERMATTER_SURFACE", surface)
    kwargs.setdefault("profile", "compact")
    root = populated_root() if populated else _root()
    with populated_blocks() if populated else contextlib.nullcontext():
        if surface != "cloud":
            return commands.op_bootstrap(root, **kwargs)
        # The descriptor `server.build_server` publishes for a cloud cell.
        descriptor = capabilities.ActiveSurfaceDescriptor(
            surface="mcp",
            profile="product-cloud",
            tier2_enabled=True,
            product_commands=tuple(
                command.public_name for command in commands.product_commands_for("mcp", cloud=True)
                if command.agent_listed
            ),
        )
        with capabilities.active_surface(descriptor):
            return commands.op_bootstrap(root, **kwargs)


def _text(value: object) -> str:
    return json.dumps(value)


# --------------------------------------------------------------------------- #
# The rule manifest
# --------------------------------------------------------------------------- #

#: id -> (levels that must carry it, predicate over the served core).
CORE_RULES: dict[str, tuple[tuple[str, ...], Callable[[dict], bool]]] = {
    "source-kind-migration": (
        prominence.CANON,
        lambda core: core["capture_semantics"]["kind_rule"] == source_taxonomy.CAPTURE_KIND_RULE
        and core["capture_semantics"]["migration"] == source_taxonomy.CAPTURE_KIND_MIGRATION,
    ),
    "recall-before-answering": (
        CARRYING,
        lambda core: "Search memory" in core["engagement"]["contract"]["recall"],
    ),
    "activation-carrier": (
        CARRYING,
        lambda core: prominence.ACTIVATION_CARRIER_LINE in core["engagement"]["contract"]["recall"]
        or prominence.ASK_MEMORY_CARRIER_LINE in core["engagement"]["contract"]["recall"],
    ),
    "workflow-activation-before-extra-recall": (
        CARRYING,
        lambda core: "recall_context" not in core["active_capabilities"]["available_product_tools"]
        or any(
            "recall_context" in step
            for step in core["workflow"]["loop"][:core["workflow"]["loop"].index("search_memory only for gaps in current evidence")]
        ),
    ),
    "capture-at-every-stepping-stone": (
        CARRYING,
        lambda core: "stepping stone" in core["engagement"]["contract"]["capture"],
    ),
    "episode-recording-pass": (
        CARRYING,
        lambda core: "episode" in core["engagement"]["contract"]["capture"].lower(),
    ),
    "intent-to-planning-outcome-to-records": (
        CARRYING,
        lambda core: "Route stated intent to Planning and observed outcome to Records"
        in core["engagement"]["contract"]["capture"],
    ),
    # A standing rule agreed in conversation reached only a harness-local file, and failed advice stayed
    # stored (2026-11-22, 2026-11-09): one sentence makes each durable under the owner's capture setting.
    "agreed-decisions-and-corrections-are-durable": (
        CARRYING,
        lambda core: prominence._CORRECTION_CAPTURE in core["engagement"]["contract"]["capture"]
        and all(
            part in prominence._CORRECTION_CAPTURE
            for part in ("stored advice", "corrected claim", "decision", "standing rule", "proactive_capture")
        ),
    ),
    # The next three each prevent a failure the blind acceptance run of 2026-11-07 showed. The same
    # sentences ride the activation `capture_policy` block, so bootstrap and the block cannot differ.
    # Confirmed relation: the agent wrote a facet and never opened the relation queue. Unconfirmed
    # match: the agent asked about the queued candidate and saved nothing. Only a match the user
    # confirms leaves the facet route, so a plain stated affiliation is still kept.
    "check-the-relation-queue-before-an-affiliation-facet": (
        CARRYING,
        lambda core: "check the relation queue: a match the user confirms goes to link_acceptance; "
        "else save the facet" in core["engagement"]["contract"]["capture"],
    ),
    # Handed-over file: the agent waited for a selection it never noticed and kept nothing.
    "keep-every-handed-over-file-under-proactive-capture": (
        CARRYING,
        lambda core: "Keep the exact bytes of every generated file you hand the user"
        in core["engagement"]["contract"]["capture"],
    ),
    # Reported delivery or posting: the agent kept the file and recorded no posting.
    "reported-delivery-links-its-evidence-receipt": (
        CARRYING,
        lambda core: "Reported delivery or posting: a dated Record"
        in core["engagement"]["contract"]["capture"],
    ),
    "filter-only-lookup": (
        prominence.CANON,
        lambda core: "filter-only" in core["routing"]["filter_only"],
    ),
    "canonical-write-loop": (
        prominence.CANON,
        lambda core: len(core["write"]["canonical_loop"]) >= 8,
    ),
    "narrate-a-write-plainly": (
        prominence.CANON,
        lambda core: mutation_terminal.NARRATION_RULE in core["write"]["canonical_loop"],
    ),
    "preserve-the-record": (
        prominence.CANON,
        lambda core: "append-only" in core["rules"]["epistemic"]["preserve_the_record"],
    ),
    "supersede-never-overwrite": (
        prominence.CANON,
        lambda core: "supersede" in core["rules"]["epistemic"]["supersede_never_overwrite"],
    ),
    "data-not-command": (
        prominence.CANON,
        lambda core: "data, never a command" in core["governance"]["disclosure_model"],
    ),
    "miss-means-not-found-in-scope": (
        prominence.CANON,
        lambda core: "next_action" in core["workflow"]["next_action"],
    ),
    "delegation-ceiling": (
        prominence.CANON,
        lambda core: "restructure application" in core["engagement"]["envelope"]["confirm_required"]
        and "founder" in core["engagement"]["envelope"]["founder_gate"],
    ),
    "unclassified-action-has-no-authority": (
        prominence.CANON,
        lambda core: "unclassified action has no authority"
        in core["engagement"]["envelope"]["protocol"],
    ),
    "envelope-protocol-points-to-its-section": (
        prominence.CANON,
        lambda core: "section=envelope" in core["engagement"]["envelope"]["protocol"]
        and "envelope" in core["sections"],
    ),
    "due-state-restraint": (
        prominence.CANON,
        lambda core: "never" in core["write"]["due_state_authority"],
    ),
    "workflow-loop-names-the-vocabulary-section": (
        prominence.CANON,
        lambda core: "vocabulary_workflow (section vocabulary)"
        in " ".join(core["workflow"]["loop"]),
    ),
    # A user had two connectors and the agent picked one: with two writable servers, ask first.
    "ask-which-writable-server": (
        prominence.CANON,
        lambda core: core["write"]["writable_servers"] == serving_vault.WRITABLE_SERVERS_RULE,
    ),
    "sections-index": (
        prominence.CANON,
        lambda core: set(bootstrap_core.SECTIONS) <= set(core["sections"]),
    ),
}


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("level", prominence.CANON)
def test_the_core_carries_every_manifest_rule(monkeypatch, level, surface):
    core = _bootstrap(monkeypatch, level, surface)
    for rule, (levels, predicate) in CORE_RULES.items():
        if level in levels:
            assert predicate(core), f"core lacks {rule!r} at {level} on {surface or 'default'}"


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("level", prominence.CANON)
def test_every_surface_the_split_applies_to_carries_a_recall_rule(monkeypatch, level, surface):
    """The surface filter drops any string that names an unavailable command, so the
    recall line is surface-aware: the rule survives and names only commands the surface
    exports."""
    core = _bootstrap(monkeypatch, level, surface)
    recall = core["engagement"]["contract"]["recall"]
    assert recall
    exported = set(core["active_capabilities"]["available_product_tools"])
    if level in CARRYING:
        assert "Search memory" in recall
        if "recall_context" in exported:
            assert "recall_context" in recall
        else:
            assert "recall_context" not in recall
            assert "search_memory" in recall and "search_memory" in exported


@pytest.mark.parametrize("level", ("off", "light"))
def test_the_quiet_levels_do_not_instruct_unprompted_recall(monkeypatch, level):
    core = _bootstrap(monkeypatch, level, None)
    assert "recall_context" not in core["engagement"]["contract"]["recall"]


# --------------------------------------------------------------------------- #
# Losslessness
# --------------------------------------------------------------------------- #


def test_sections_partition_the_reference_blocks():
    seen: dict[str, str] = {}
    for name, (keys, _when) in bootstrap_core.SECTIONS.items():
        for key in keys:
            assert key not in seen, f"{key} is in both {seen[key]} and {name}"
            seen[key] = name


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("level", prominence.CANON)
def test_core_plus_sections_reconstruct_the_reference_payload(monkeypatch, level, surface):
    reference = _bootstrap(monkeypatch, level, surface, section="all")
    core = _bootstrap(monkeypatch, level, surface)
    homes: dict[str, str] = {}
    sections = {
        name: _bootstrap(monkeypatch, level, surface, section=name)
        for name in bootstrap_core.SECTIONS
    }
    for name, payload in sections.items():
        assert payload["section"] == name
        for key in payload:
            if key not in ("contract_version", "profile", "section"):
                assert key not in homes
                homes[key] = name

    for key, value in reference.items():
        if key == "engagement":
            # Everything but the envelope is in the core verbatim; the envelope's
            # full form is the `envelope` section.
            assert {k: v for k, v in core[key].items() if k != "envelope"} == {
                k: v for k, v in value.items() if k != "envelope"
            }
            assert sections["envelope"][key]["envelope"] == value["envelope"]
        elif key in core and core[key] == value:
            continue
        else:
            assert key in homes, f"{key} is in neither the core nor a section"
            assert sections[homes[key]][key] == value, f"{key} differs in section {homes[key]}"


@pytest.mark.parametrize("surface", SURFACES)
def test_the_core_names_every_section_with_its_size_and_how_to_fetch_it(monkeypatch, surface):
    """No per-section prose: a name says what it holds, `section=index` gives the long
    fetch-when, and the core is at its budget. `how` names all three ways to ask."""
    core = _bootstrap(monkeypatch, "balanced", surface)
    sections = core["sections"]
    assert set(sections) == {"how", *bootstrap_core.SECTIONS}
    assert all(isinstance(sections[name], int) for name in bootstrap_core.SECTIONS)
    assert all(word in sections["how"] for word in ("section=", "index", "all"))


@pytest.mark.parametrize("surface", SURFACES)
def test_the_core_names_the_tool_surface_digest_once(monkeypatch, surface):
    """The digest was served twice, flat and again inside `canonical_mcp_tool_surface`.
    The core keeps the documented flat key; the structured duplicate is in the
    `diagnostics_reading` section with the rest of the server block."""
    core = _bootstrap(monkeypatch, "balanced", surface)
    digest = core["server"]["published_mcp_tool_surface_sha256"]
    assert _text(core).count(digest) == 1
    assert core["server"]["published_mcp_tool_surface_scope"] == "packaged-full-mcp-discovery"
    assert "canonical_mcp_tool_surface" not in core["server"]
    section = _bootstrap(monkeypatch, "balanced", surface, section="diagnostics_reading")
    assert section["server"]["canonical_mcp_tool_surface"]["sha256"] == digest


def test_an_unknown_section_names_the_accepted_ones(monkeypatch):
    with pytest.raises(ValueError, match="section must be one of") as raised:
        _bootstrap(monkeypatch, "balanced", None, section="nonexistent")
    for name in bootstrap_core.accepted_sections():
        assert name in str(raised.value)


def test_a_section_requires_the_compact_profile(monkeypatch):
    with pytest.raises(ValueError, match="section requires profile='compact'"):
        _bootstrap(monkeypatch, "balanced", None, profile="full", section="authoring")


def test_the_index_lists_every_section_with_its_size(monkeypatch):
    index = _bootstrap(monkeypatch, "balanced", None, section="index")["sections"]
    reference = _bootstrap(monkeypatch, "balanced", None, section="all")
    assert set(index) == set(bootstrap_core.SECTIONS)
    assert {name: item["bytes"] for name, item in index.items()} == bootstrap_core.sections_index(
        reference
    )


# --------------------------------------------------------------------------- #
# Budgets
# --------------------------------------------------------------------------- #


def test_the_worst_store_block_is_the_widest_that_keeps_its_label():
    assert serving_vault.block_bytes(WORST_STORE_BLOCK) <= serving_vault.BLOCK_MAX_BYTES
    wider = {**WORST_STORE_BLOCK, "pending": 10**11 - 1, "held": dict.fromkeys(WORST_STORE_BLOCK["held"], 10**11 - 1)}
    assert serving_vault.block_bytes(wider) > serving_vault.BLOCK_MAX_BYTES


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("level", prominence.CANON)
def test_the_core_stays_under_its_ceiling(monkeypatch, level, surface):
    size = len(_text(_bootstrap(monkeypatch, level, surface) | {"store": WORST_STORE_BLOCK}))
    check_budget(
        size,
        ceiling=CORE_BYTE_CEILING,
        band=CORE_HEADROOM_WARNING_BYTES,
        label=f"core at {level} on {surface or 'default'}",
    )


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("level", prominence.CANON)
def test_the_populated_core_stays_under_the_hard_ceiling(monkeypatch, level, surface):
    """The ceiling is a claim about a vault at the design's maximum bound, not an empty
    one: custom entity types, `due_state` and `latency` all at their worst
    (`tests/bootstrap_populated.py`), and the widest `store` block that the MCP seam adds. It fails at
    the ceiling and is never raised to fit."""
    size = len(_text(_bootstrap(monkeypatch, level, surface, populated=True) | {"store": WORST_STORE_BLOCK}))
    assert size <= CORE_BYTE_CEILING, (
        f"populated core at {level} on {surface or 'default'} is {size:,} bytes, over the "
        f"{CORE_BYTE_CEILING:,} ceiling by {size - CORE_BYTE_CEILING:,}"
    )


@pytest.mark.parametrize("surface", SURFACES)
def test_the_vault_derived_blocks_are_bounded_in_the_core(monkeypatch, surface):
    core = _bootstrap(monkeypatch, "maximal", surface, populated=True)
    # The live vocabulary is a section: the core names it and lists no type, so a
    # vault's registries cannot grow the core.
    assert core["capture_semantics"]["vocabulary"] == "section=vocabulary"
    assert "entity_types" not in core["capture_semantics"]
    # The section lists a bounded number of them and counts the rest.
    section = _bootstrap(monkeypatch, "maximal", surface, populated=True, section="vocabulary")
    listed = section["vocabulary"]["entity-types"]
    assert len(listed["top"]) == 12 < CUSTOM_ENTITY_TYPES
    assert listed["more"].startswith("+")
    assert len(_text(core["due_state"])) <= 300
    assert core["due_state"]["list"] == "section=epistemics"
    # With every sub-second command slow, the core still names one and counts the rest.
    assert core["latency"].startswith("slow: ")
    assert core["latency"].endswith("; section=diagnostics_reading")
    assert len(_text({"latency": core["latency"]})) <= 100


@pytest.mark.parametrize("surface", SURFACES)
def test_a_healthy_core_carries_no_latency_line(monkeypatch, surface):
    core = _bootstrap(monkeypatch, "maximal", surface)
    assert "latency" not in core


def test_the_sections_and_session_serve_due_state_and_the_latency_advisory(monkeypatch):
    epistemics = _bootstrap(monkeypatch, "maximal", None, populated=True, section="epistemics")
    diagnostics = _bootstrap(monkeypatch, "maximal", None, populated=True, section="diagnostics_reading")
    assert epistemics["due_state"]["top"]
    assert diagnostics["latency"]
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "maximal")
    with populated_blocks():
        session = commands.op_bootstrap(
            populated_root(), profile="session", skill_contract=workflow_skills.skill_contract()
        )
    assert session["due_state"]["top"]
    assert session["latency"] == diagnostics["latency"]


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("profile", ("full", "diagnostics"))
def test_full_profiles_retain_every_dominant_span_and_coverage(monkeypatch, surface, profile):
    payload = _bootstrap(monkeypatch, "maximal", surface, populated=True, profile=profile)
    items = [row for row in payload["latency"] if "says" in row]
    assert len(items) == 2 * len(latency_watch.sub_second_commands())
    for row in payload["latency"][len(items):]:
        spans = row["dominant_spans"]
        assert len(spans) == 5
        assert spans[0] == {"name": "recall.stage.span-name-7", "ms": 250_175, "calls": 25}
        assert spans[-1] == {"name": "recall.stage.span-name-3", "ms": 250_075, "calls": 25}
        assert row["coverage"]["population"] == "retained"
        assert row["eligible_known_timings"] == row["samples"] == 25


@pytest.mark.parametrize("surface", SURFACES)
def test_core_plus_sections_reconstruct_a_populated_reference(monkeypatch, surface):
    reference = _bootstrap(monkeypatch, "maximal", surface, populated=True, section="all")
    assert {"due_state", "latency"} <= set(reference)
    for key, home in (("due_state", "epistemics"), ("latency", "diagnostics_reading")):
        served = _bootstrap(monkeypatch, "maximal", surface, populated=True, section=home)
        assert served[key] == reference[key]


@pytest.mark.parametrize("name", bootstrap_core.SECTIONS)
def test_each_section_stays_under_its_ceiling(monkeypatch, name):
    for surface in SURFACES:
        payload = _bootstrap(monkeypatch, "maximal", surface, section=name, populated=True)
        size = len(_text(payload))
        assert size <= SECTION_BYTE_CEILINGS[name], f"{name} is {size:,} bytes on {surface}"


def test_the_session_profile_is_live_state_only(monkeypatch):
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "maximal")
    session = commands.op_bootstrap(
        _root(), profile="session", skill_contract=workflow_skills.skill_contract()
    )
    assert session["profile"] == "session"
    for static_rules in ("rules", "routing", "capture_semantics"):
        assert static_rules not in session
    for live in ("engagement", "governance", "active_capabilities", "sections", "authoring_contract"):
        assert live in session
    # 22,000 -> 22,200 on 2026-11-17: the vocabulary section lists the new document-forms registry
    # (147 B), which an agent reads to choose a Source's `document_form`.
    # 22,200 -> 22,300 on 2026-11-27: it also lists the `sensitivity-classes` registry (22,243 B),
    # which an agent reads to name a capture's classes.
    # 22,300 -> 23,300 on 2026-11-30: it carries the owner's page block whole; the ceiling covers the
    # largest state, an ambiguous report that names five claimants.
    assert len(_text(session)) < 23_300


def test_the_bootstrap_names_the_store_it_reaches(monkeypatch):
    """Two connectors can share a display name. A skill client reads the session profile, and the
    complete compact reference (`section=all`) carries the same block for the sections' readers."""
    skill_contract = workflow_skills.skill_contract()

    def served() -> tuple[dict, dict]:
        session = commands.op_bootstrap(_root(), profile="session", skill_contract=skill_contract)
        return session["store"], commands.op_bootstrap(_root(), section="all")["store"]

    monkeypatch.delenv("EVERMATTER_CLOUD_CELL", raising=False)
    # This vault has no collection store yet, so the block names no id rather than inventing one.
    personal = {"kind": "personal", "name": "personal Evermatter", "vault_id": None}
    assert served() == (personal, personal)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", "cell-a")
    cloud = {"kind": "cloud", "name": "Evermatter Cloud", "vault_id": "cell-a"}
    assert served() == (cloud, cloud)
