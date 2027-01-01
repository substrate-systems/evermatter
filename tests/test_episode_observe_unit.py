"""Episode unit corrections reuse observation guards and same-batch witnesses."""

import datetime as dt
import re
from pathlib import Path

import pytest
from test_episode_workflow import _candidate, _note_leaf, _proposal, _record, _reviewed, _workflow
from test_observe_memory import PAGE, _page_hash, _page_source, _write_page

from evermatter import commands, compiled_history, curation, episode_workflow, semantic_index
from evermatter.governance.principal import owner_principal, request_scope


def test_episode_corrects_one_claim_without_replacing_its_parent(vault: Path, monkeypatch) -> None:
    tmp_path = vault
    monkeypatch.setenv(episode_workflow.ENABLE_ENV, "1")
    _write_page(
        tmp_path, source=_page_source("## Claim\n- category: rule\n- id: stable\n\nFirst wording.")
    )
    with request_scope(owner_principal(surface="mcp")):
        unit = semantic_index.current_parent_index_state(tmp_path, PAGE).document.units[0]
        _record(tmp_path)
        proposal = _proposal(
            "semantic_unit",
            [
                {
                    "leaf_key": "correct",
                    "effect_revision": 1,
                    "kind": "observe-unit",
                    "args": {
                        "path": PAGE,
                        "why": "The original source narrowed the rule.",
                        "observation": {
                            "unit_ref": unit.unit_ref,
                            "expected_fingerprint": unit.fingerprint,
                            "expected_hash": _page_hash(tmp_path / PAGE),
                            "kind": "claim",
                            "category": "rule",
                            "content": "The rule applies only to calibrated probes.",
                            "verdict": "qualified",
                        },
                    },
                }
            ],
            target=PAGE,
        )
        prepared = _workflow(tmp_path, action="prepare", candidate="correction", proposal=proposal)
        leaf = _candidate(prepared, "correction")["leaves"][0]
        plan = curation.CurationStore(tmp_path).load_plan(leaf["run_id"])
        with pytest.raises(curation.CurationError, match="INVALID_STEP_KIND"):
            curation.validate_forward_plan(
                {"version": 1, "title": plan["title"], "steps": plan["steps"]}
            )
        _workflow(
            tmp_path,
            action="disposition",
            candidate="correction",
            disposition="routed",
            reason="Correct the existing claim.",
        )
        resumed = _workflow(
            tmp_path, action="resume", input_revision=1, journal_digest=_reviewed(tmp_path)
        )
        assert _candidate(resumed, "correction")["leaves"][0]["outcome"] == "committed"
        current = commands.op_read_memory(
            tmp_path, path=PAGE, unit_ref=unit.unit_ref, include_history=True
        )
        assert current["unit"]["verdict"] == "qualified"
        assert current["revision_history"]["returned"] == 1
        replay = _workflow(
            tmp_path, action="resume", input_revision=1, journal_digest=_reviewed(tmp_path)
        )
        assert _candidate(replay, "correction")["leaves"][0]["outcome"] == "committed"
        assert compiled_history.read(tmp_path, path=PAGE)["returned"] == 1


def test_exact_correction_rejects_a_target_that_changed_after_the_agent_read_it(
    tmp_path: Path,
) -> None:
    _write_page(
        tmp_path,
        source=_page_source(
            "## Claim\n- category: rule\n- id: old\n\nThe probe uses the old interval.\n\n"
            "## Claim\n- category: rule\n- id: corrective\n\nThe probe uses the calibrated interval."
        ),
    )
    with request_scope(owner_principal(surface="mcp")):
        state = semantic_index.current_parent_index_state(tmp_path, PAGE)
        old, corrective = state.document.units
        with pytest.raises(ValueError, match="STALE_UNIT_TARGET"):
            commands.op_observe_memory(
                tmp_path,
                path=PAGE,
                operation="update",
                unit_ref=corrective.unit_ref,
                expected_fingerprint=corrective.fingerprint,
                expected_hash=_page_hash(tmp_path / PAGE),
                kind="claim",
                category="rule",
                content=corrective.content,
                relations=[{"kind": "contradicts", "target": "[[#old]]"}],
                target_fingerprints={old.unit_ref: "0" * 64},
            )
        result = commands.op_observe_memory(
            tmp_path,
            path=PAGE,
            operation="update",
            unit_ref=corrective.unit_ref,
            expected_fingerprint=corrective.fingerprint,
            expected_hash=_page_hash(tmp_path / PAGE),
            kind="claim",
            category="rule",
            content=corrective.content,
            relations=[{"kind": "contradicts", "target": "[[#old]]"}],
            target_fingerprints={old.unit_ref: old.fingerprint},
        )
        assert result["mutated"] is True


def test_cross_page_target_drift_aborts_the_correction_and_its_history(
    tmp_path: Path, monkeypatch
) -> None:
    from evermatter import semantic_writes

    target_path = "Knowledge Base/Notes/Insights/probe-source.md"
    target = _write_page(
        tmp_path,
        rel=target_path,
        source=_page_source(
            "## Claim\n- category: rule\n- id: old\n\nThe original interval."
        ).replace("00000000-0000-4000-8000-000000000081", "00000000-0000-4000-8000-000000000084"),
    )
    page = _write_page(
        tmp_path,
        source=_page_source("## Claim\n- category: rule\n- id: corrective\n\nA revised interval."),
    )
    before = page.read_bytes()
    with request_scope(owner_principal(surface="mcp")):
        old = semantic_index.current_parent_index_state(tmp_path, target_path).document.units[0]
        correction = semantic_index.current_parent_index_state(tmp_path, PAGE).document.units[0]
        commit = semantic_writes.commit_existing

        def drift(root, **kwargs):
            target.write_text(
                target.read_text().replace("The original interval.", "A newly measured interval.")
            )
            return commit(root, **kwargs)

        monkeypatch.setattr(semantic_writes, "commit_existing", drift)
        with pytest.raises(ValueError, match="STALE_SEMANTIC_WRITE"):
            commands.op_observe_memory(
                tmp_path,
                path=PAGE,
                operation="update",
                unit_ref=correction.unit_ref,
                expected_fingerprint=correction.fingerprint,
                expected_hash=_page_hash(page),
                kind="claim",
                category="rule",
                content=correction.content,
                relations=[{"kind": "contradicts", "target": f"[[{target_path}#old]]"}],
                target_fingerprints={old.unit_ref: old.fingerprint},
            )
        assert page.read_bytes() == before
        assert compiled_history.read(tmp_path, path=PAGE)["returned"] == 0


@pytest.mark.parametrize("sealed", [False, True], ids=["refused when prepared", "sealed by an older version"])
def test_an_episode_correction_that_changes_nothing_ends_definitely_and_the_rest_goes_on(vault, monkeypatch, sealed):
    """Defect: the leaf stayed uncertain for good and `resume` said `blocked`, before any later candidate ran."""
    monkeypatch.setenv(episode_workflow.ENABLE_ENV, "1")
    if sealed:
        monkeypatch.setattr(curation, "_require_change", lambda *_: None)
    # The write also dates the page, so in file mode only a page of today stays as it is.
    source = _page_source("## Claim\n- category: rule\n- id: stable\n\nFirst wording.")
    _write_page(vault, source=re.sub(r"(?m)^updated: .*$", f"updated: {dt.date.today()}", source))
    with request_scope(owner_principal(surface="mcp")):
        unit = semantic_index.current_parent_index_state(vault, PAGE).document.units[0]
        _record(vault)
        leaf = {
            "leaf_key": "correct", "effect_revision": 1, "kind": "observe-unit",
            "args": {"path": PAGE, "why": "Say the same again.", "observation": {
                "unit_ref": unit.unit_ref, "expected_fingerprint": unit.fingerprint,
                "expected_hash": _page_hash(vault / PAGE), "kind": "claim", "category": "rule",
                "content": "First wording."}},
        }
        proposal = _proposal("semantic_unit", [leaf], target=PAGE)
        if not sealed:
            with pytest.raises(ValueError, match="CURATION_NOTHING_TO_CHANGE") as refused:
                _workflow(vault, action="prepare", candidate="correction", proposal=proposal)
            for part in ("'correct'", PAGE, "Nothing of this candidate was saved", "Leave this leaf out"):
                assert part in str(refused.value), refused.value
            return
        _workflow(vault, action="prepare", candidate="correction", proposal=proposal)
        _workflow(vault, action="prepare", candidate="note", proposal=_proposal(
            "focused_note", [_note_leaf("kiln-log", "The kiln holds its heat.")], title="Kiln log"))
        for key in ("correction", "note"):
            _workflow(vault, action="disposition", candidate=key, disposition="routed", reason="Say it.")
        resumed = _workflow(vault, action="resume", input_revision=1, journal_digest=_reviewed(vault))
        assert resumed["blocked"] == [] and resumed["status"] == "stale", resumed
        [unchanged] = resumed["stale"]
        assert (unchanged["code"], unchanged["path"], unchanged["outcome"]) == (
            "CURATION_NOTHING_TO_CHANGE", PAGE, "proven_uncommitted")
        assert _candidate(resumed, "correction")["leaves"][0]["outcome"] == "proven_uncommitted"
        assert _candidate(resumed, "note")["leaves"][0]["outcome"] == "committed"
        # A later pass says the same, and a corrected leaf takes the place of the unchanged one.
        again = _workflow(vault, action="resume", input_revision=1, journal_digest=_reviewed(vault))
        assert again["blocked"] == [] and [item["code"] for item in again["stale"]] == ["CURATION_NOTHING_TO_CHANGE"]
        leaf["effect_revision"] = 2
        leaf["args"]["observation"]["content"] = "Second wording."
        _workflow(vault, action="prepare", candidate="correction", proposal=proposal)
        _workflow(vault, action="disposition", candidate="correction", disposition="routed", reason="Say it.")
        done = _workflow(vault, action="resume", input_revision=1, journal_digest=_reviewed(vault))
        assert _candidate(done, "correction")["leaves"][0]["outcome"] == "committed", done
