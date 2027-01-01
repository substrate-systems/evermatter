"""Frozen verifier: the pin registry, the sensing instrument's admission, and queue enrichment.

The admission rule as tests. An instrument runs only under a pinned weights digest,
a known label map and a green fixture set; anything else refuses with a named cause.
The audit labels a review-queue entry only from current ledger readings.

Torch-free by construction: every test injects a fake model, so the suite
runs on a box with no cross-encoder weights and no `nli` extra installed.
"""

from __future__ import annotations

import dataclasses
import hashlib
import sys
import types
from pathlib import Path

import pytest

from evermatter import audit as audit_module
from evermatter import claims, model_cache, sensing, sensing_nli

# ---------------- pin registry + admission (repository artifact) ----------------

_FAKE_MODEL = "exomem-test/frozen-pair-fixture"
_FAKE_REVISION = "rev0"
_FAKE_ARTIFACTS = ("config.json", "model.safetensors")


@pytest.fixture(autouse=True)
def _reset_verifier_state():
    claims.reset_verifier_cache()
    sensing_nli._ADMITTED.clear()
    sensing_nli._LOADED.clear()
    yield
    claims.reset_verifier_cache()
    sensing_nli._ADMITTED.clear()
    sensing_nli._LOADED.clear()


def _snapshots(tmp_path: Path) -> Path:
    return tmp_path / "hub" / model_cache.snapshot_dirname(_FAKE_MODEL) / "snapshots"


def _plant_weights(tmp_path: Path, monkeypatch) -> str:
    """Plant a resident snapshot in a throwaway hub cache; return its true digest."""
    snapshot = _snapshots(tmp_path) / _FAKE_REVISION
    snapshot.mkdir(parents=True)
    (snapshot / "config.json").write_text('{"architectures": ["X"]}', encoding="utf-8")
    (snapshot / "model.safetensors").write_bytes(b"not-real-weights-but-stable-bytes")
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    # An independent statement of the reviewed name+bytes manifest digest.
    digest = hashlib.sha256()
    for relative in _FAKE_ARTIFACTS:
        digest.update(relative.encode("utf-8") + b"\0" + (snapshot / relative).read_bytes() + b"\0")
    return digest.hexdigest()


def _use_pin(monkeypatch, digest: str) -> claims.VerifierPin:
    """Pin the fake model at `digest`, with the runtime packages reported as installed."""
    pin = claims.VerifierPin(
        model_name=_FAKE_MODEL,
        model_revision=_FAKE_REVISION,
        artifact_files=_FAKE_ARTIFACTS,
        weights_sha256=digest,
    )
    monkeypatch.setattr(claims, "VERIFIER_PINS", (pin,))
    monkeypatch.setattr(sensing_nli, "runtime_version", lambda: "test")
    return pin


def _use_library(monkeypatch, model) -> list[tuple[str, dict]]:
    """Stand in for the model library; returns the calls its constructor received."""
    calls: list[tuple[str, dict]] = []

    def construct(name: str, **kwargs):
        calls.append((name, kwargs))
        if isinstance(model, Exception):
            raise model
        return model

    library = types.ModuleType("sentence_transformers")
    library.CrossEncoder = construct
    monkeypatch.setitem(sys.modules, "sentence_transformers", library)
    monkeypatch.setitem(
        sys.modules, "torch", types.SimpleNamespace(set_num_threads=lambda _count: None)
    )
    return calls


def test_production_registry_pins_the_reviewed_multilingual_checkpoint() -> None:
    assert claims.VERIFIER_PINS == (
        claims.VerifierPin(
            model_name="MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7",
            model_revision="b5113eb38ab63efdd7f280f8c144ea8b13f978ce",
            artifact_files=(
                "config.json",
                "model.safetensors",
                "special_tokens_map.json",
                "spm.model",
                "tokenizer.json",
                "tokenizer_config.json",
            ),
            weights_sha256="b1dbf445f78e823534f864406b773a5a6b46d04dd32b558588c29e3195349d22",
        ),
    )


def test_extra_cache_files_and_revisions_do_not_change_the_pinned_digest(
    tmp_path, monkeypatch
) -> None:
    digest = _plant_weights(tmp_path, monkeypatch)
    pin = _use_pin(monkeypatch, digest)
    root = _snapshots(tmp_path)
    (root / _FAKE_REVISION / "README.md").write_text("unlisted", encoding="utf-8")
    second = root / "rev1"
    second.mkdir()
    (second / "model.safetensors").write_bytes(b"another revision")

    assert claims._hash_resident_snapshot(pin) == (digest, str(root / _FAKE_REVISION))


def test_weights_are_hashed_once_per_process_and_cached(tmp_path, monkeypatch) -> None:
    pin = _use_pin(monkeypatch, _plant_weights(tmp_path, monkeypatch))
    calls: list[Path] = []
    real = claims._artifact_manifest_digest

    def counting(root, files):
        calls.append(root)
        return real(root, files)

    monkeypatch.setattr(claims, "_artifact_manifest_digest", counting)
    for _ in range(3):
        claims._resolve_weights(pin)
    assert len(calls) == 1


def test_no_environment_value_supplies_a_model(monkeypatch) -> None:
    """Pin selection reads the repository registry and nothing else."""
    monkeypatch.setenv("EVERMATTER_CLAIM_NLI_MODEL", "someone/else")
    assert claims._active_pin() == claims.VERIFIER_PINS[0]
    code = claims._active_pin.__code__
    assert not {"environ", "environb", "getenv"} & set(code.co_names)


def test_an_empty_registry_refuses(monkeypatch) -> None:
    monkeypatch.setattr(claims, "VERIFIER_PINS", ())
    with pytest.raises(sensing_nli.Refused) as refusal:
        sensing_nli.admit()
    assert refusal.value.reason == "no-pin"


def test_a_wrong_digest_or_a_missing_artifact_refuses_before_the_model_is_built(
    tmp_path, monkeypatch
) -> None:
    digest = _plant_weights(tmp_path, monkeypatch)
    calls = _use_library(monkeypatch, RuntimeError("must not be built"))
    _use_pin(monkeypatch, "0" * 64)
    with pytest.raises(sensing_nli.Refused) as refusal:
        sensing_nli.admit()
    assert refusal.value.reason == "digest-mismatch"

    claims.reset_verifier_cache()
    _use_pin(monkeypatch, digest)
    (_snapshots(tmp_path) / _FAKE_REVISION / "model.safetensors").unlink()
    with pytest.raises(sensing_nli.Refused) as refusal:
        sensing_nli.admit()
    assert refusal.value.reason == "weights-missing"
    assert "model.safetensors" in refusal.value.detail
    assert calls == []


def test_only_the_exact_hashed_snapshot_is_loaded_and_a_failure_never_retries_the_hub(
    tmp_path, monkeypatch
) -> None:
    _use_pin(monkeypatch, _plant_weights(tmp_path, monkeypatch))
    calls = _use_library(monkeypatch, RuntimeError("the offline load failed"))
    with pytest.raises(sensing_nli.Refused) as refusal:
        sensing_nli.admit()
    assert refusal.value.reason == "dependency-missing"
    assert calls == [
        (str(_snapshots(tmp_path) / _FAKE_REVISION), {"device": "cpu", "local_files_only": True})
    ]


def test_one_red_fixture_refuses_the_instrument(tmp_path, monkeypatch) -> None:
    """A model that answers every pair as neutral misses the other labels' fixtures."""
    _use_pin(monkeypatch, _plant_weights(tmp_path, monkeypatch))
    neutral = types.SimpleNamespace(
        predict=lambda batch, **_options: [[0.0, 9.0, 0.0] for _pair in batch]
    )
    _use_library(monkeypatch, neutral)
    with pytest.raises(sensing_nli.Refused) as refusal:
        sensing_nli.admit()
    assert refusal.value.reason == "fixtures-failed"


def test_non_finite_output_is_never_a_reading() -> None:
    model = types.SimpleNamespace(
        predict=lambda batch, **_options: [[float("nan"), 0.0, 0.0] for _pair in batch]
    )
    with pytest.raises(ValueError, match="non-finite"):
        sensing_nli.NliInstrument(None, model).judge([("one claim", "another claim")])


# ---------------- queue enrichment ----------------

#: Two pages whose claims are a fixture pair.
_PAGE_A = "Knowledge Base/Notes/Insights/ttl-reduces.md"
_PAGE_B = "Knowledge Base/Notes/Insights/ttl-increases.md"


def _contradiction_fixture() -> sensing.RelationFixture:
    return next(
        pair
        for pair in sensing.RELATION_FIXTURES["relation-v1-multilingual"]
        if pair.expected == "contradicts"
    )


def _wire_claim_texts(monkeypatch, texts: dict[str, str]) -> None:
    monkeypatch.setattr(claims,"extract_claim_for_page",lambda page, vault_root: texts.get(page.rel_path))


def _proximity_finding(
    a: str = _PAGE_A,
    b: str = _PAGE_B,
    *,
    signal_version: str = "aaaaaaaaaaaaaaaa",
    cosine: float = 0.86,
    priority: float = 0.91,
) -> audit_module.AuditFinding:
    return audit_module.AuditFinding(
        category="corpus_contradictions",
        severity="info",
        path=a,
        detail=(
            f"Active conclusion overlaps active conclusion {b!r} (cosine {cosine}) "
            "— close enough to restate, refine, or contradict. Do they conflict?"
        ),
        proposed_fix="Surfaced for REVIEW only — a proximity measurement.",
        paths=[a, b],
        meta={
            "signal_version": signal_version,
            "cosine": cosine,
            "priority": priority,
            "dormancy": 0.5,
            "same_family": False,
            "provenance": "proximity",
        },
    )


def _asserted_finding(a: str = _PAGE_A, b: str = _PAGE_B) -> audit_module.AuditFinding:
    return audit_module.AuditFinding(
        category="corpus_contradictions",
        severity="info",
        path=a,
        detail=f"Authored `contradicts` edge with {b!r} — you asserted these conflict.",
        proposed_fix="Surfaced for REVIEW only.",
        paths=[a, b],
        meta={
            "signal_version": "bbbbbbbbbbbbbbbb",
            "provenance": "asserted",
            "relation_type": "contradicts",
        },
    )


def _omitted_summary() -> audit_module.AuditFinding:
    return audit_module.AuditFinding(
        category="corpus_contradictions",
        severity="info",
        path="Knowledge Base",
        detail="7 more lower-priority/same-family contradiction pair(s) not shown.",
        proposed_fix="Work the surfaced pairs first.",
    )


def _enrichable(tmp_path, monkeypatch) -> None:
    """Seed one current ledger reading for the fixture pair."""
    import sensing_fixture as sf

    from evermatter import sensing_ledger

    fixture = _contradiction_fixture()
    identity = dataclasses.replace(sf.STUB, weights_sha256="d" * 64)
    sf.enable(monkeypatch, identity)
    _wire_claim_texts(monkeypatch, {_PAGE_A: fixture.text_a, _PAGE_B: fixture.text_b})
    texts = (fixture.text_a, fixture.text_b)
    inputs = tuple(
        sensing.InputSlot(path, path, slot, "page-claim-v1", sensing.text_sha256(text))
        for path, slot, text in zip((_PAGE_A, _PAGE_B), ("a", "b"), texts, strict=True)
    )
    request = sensing.SenseRequest(sensing.PAIR_RELATION, 2, inputs, texts)
    reading = sensing.make_request_reading(
        request,
        identity,
        vectors={"ab": sf.CONTRA, "ba": sf.CONTRA},
        abstain_reason=None,
        sensed_at="2026-01-01T00:00:00Z",
    )
    ledger = sensing_ledger.Ledger(tmp_path)
    conn = ledger.connect()
    ledger.append(conn, [reading])
    conn.close()


def _enrich(vault, findings):
    from types import SimpleNamespace

    eligible = {
        path: SimpleNamespace(rel_path=path) for finding in findings for path in finding.paths or []
    }
    audit_module._enrich_contradiction_polarity(vault, findings, eligible)


# ---- the ledger is the only enrichment channel ----


def test_a_current_reading_labels_the_entry_with_its_digest_and_label_map(
    tmp_path, monkeypatch
) -> None:
    _enrichable(tmp_path, monkeypatch)
    findings = [_proximity_finding()]

    _enrich(tmp_path, findings)

    meta = findings[0].meta
    assert meta["polarity"] == "contradict"
    assert meta["polarity_method"] == "nli"
    assert meta["polarity_model_digest"] == "d" * 64
    assert meta["polarity_label_map_version"] == "relation-v1"
    assert meta["polarity_signal_version"] == meta["signal_version"]
    assert 0.0 <= meta["polarity_score"] <= 1.0
    assert "CONTRADICT" in findings[0].detail


def test_the_retired_claim_switches_label_nothing(tmp_path, monkeypatch) -> None:
    """With sensing off, the old variables leave the finding exactly as it was."""
    fixture = _contradiction_fixture()
    _wire_claim_texts(monkeypatch, {_PAGE_A: fixture.text_a, _PAGE_B: fixture.text_b})
    monkeypatch.setenv("EVERMATTER_CLAIM_LEVEL", "1")
    monkeypatch.setenv("EVERMATTER_CLAIM_POLARITY_NLI", "1")
    monkeypatch.setenv("EVERMATTER_SENSING", "off")
    findings = [_proximity_finding()]
    before = dict(findings[0].meta)

    _enrich(tmp_path, findings)

    assert findings[0].meta == before
    assert not any(key.startswith("polarity") for key in findings[0].meta)
    assert "Claim-level check" not in findings[0].detail


def test_sensing_gate_off_enriches_nothing(tmp_path, monkeypatch) -> None:
    _enrichable(tmp_path, monkeypatch)
    monkeypatch.setenv("EVERMATTER_SENSING", "off")
    findings = [_proximity_finding()]
    before = dict(findings[0].meta)

    _enrich(tmp_path, findings)

    assert findings[0].meta == before


def test_enrichment_never_loads_a_model(tmp_path, monkeypatch) -> None:
    _enrichable(tmp_path, monkeypatch)
    loads: list[str] = []
    monkeypatch.setattr(sensing_nli, "admit", lambda *_args: loads.append("admit"))
    findings = [_proximity_finding(signal_version=f"sig{index:013d}") for index in range(3)]

    _enrich(tmp_path, findings)

    assert loads == []
    assert all(finding.meta["polarity"] == "contradict" for finding in findings)


def test_one_raising_pair_leaves_that_entry_unenriched_and_the_pass_completes(
    tmp_path, monkeypatch
) -> None:
    fixture = _contradiction_fixture()
    _enrichable(tmp_path, monkeypatch)
    from evermatter import sensing_ledger

    lookup = sensing_ledger.lookup_current

    def unavailable(vault, request, active, label_map_version):
        if request.inputs[0].path.endswith("boom.md"):
            raise RuntimeError("ledger read unavailable")
        return lookup(vault, request, active, label_map_version)

    monkeypatch.setattr(sensing_ledger, "lookup_current", unavailable)
    _wire_claim_texts(
        monkeypatch,
        {
            _PAGE_A: fixture.text_a,
            _PAGE_B: fixture.text_b,
            "Knowledge Base/Notes/Insights/boom.md": "boom",
        },
    )
    good = _proximity_finding()
    bad = _proximity_finding(a="Knowledge Base/Notes/Insights/boom.md", b=_PAGE_B)

    _enrich(tmp_path, [bad, good])

    assert "polarity" not in bad.meta
    assert good.meta["polarity"] == "contradict"


# ---- 3.3 staleness binding ----


def test_a_stale_label_is_dropped_not_served() -> None:
    finding = _proximity_finding(signal_version="1111111111111111")
    label = {
        "label": "contradict",
        "score": 0.9,
        "method": "nli",
        "model_digest": "d" * 64,
        "label_map_version": "v2",
        "signal_version": "2222222222222222",
    }
    before = dict(finding.meta)

    assert audit_module._attach_polarity_label(finding, label) is False
    assert finding.meta == before
    assert "Claim-level check" not in finding.detail


def test_a_current_label_is_attached() -> None:
    finding = _proximity_finding(signal_version="1111111111111111")
    label = {
        "label": "refine",
        "score": 0.7,
        "method": "nli",
        "model_digest": "d" * 64,
        "label_map_version": "v2",
        "signal_version": "1111111111111111",
    }

    assert audit_module._attach_polarity_label(finding, label) is True
    assert finding.meta["polarity"] == "refine"
    assert finding.meta["polarity_signal_version"] == "1111111111111111"


def test_a_neutral_label_never_renders_or_implies_unrelatedness() -> None:
    finding = _proximity_finding(signal_version="1111111111111111")
    label = {
        "label": "neutral",
        "score": 0.8,
        "method": "nli",
        "model_digest": "d" * 64,
        "label_map_version": "v2",
        "signal_version": "1111111111111111",
    }

    assert audit_module._attach_polarity_label(finding, label) is True
    assert finding.meta["polarity"] == "neutral"
    assert "likely NEUTRAL" in finding.detail
    assert "unrelated" not in finding.detail.lower()


# ---- 3.4 asserted pairs ----


def test_asserted_pairs_carry_no_model_polarity_label(tmp_path, monkeypatch) -> None:
    """The author's assertion outranks a model's guess."""
    _enrichable(tmp_path, monkeypatch)
    asserted = _asserted_finding()
    before = dict(asserted.meta)

    _enrich(tmp_path, [asserted])

    assert asserted.meta == before
    assert asserted.meta["provenance"] == "asserted"
    assert "Claim-level check" not in asserted.detail


def test_enrichment_touches_no_competing_alternatives_stance_key(tmp_path, monkeypatch) -> None:
    """The reader-recorded pair stance is a triage disposition under its own
    contract; enrichment writes only into the polarity namespace."""
    _enrichable(tmp_path, monkeypatch)
    finding = _proximity_finding()
    finding.meta["stance"] = "competing"
    before = dict(finding.meta)

    _enrich(tmp_path, [finding])

    added = set(finding.meta) - set(before)
    assert added == {
        "polarity",
        "polarity_score",
        "polarity_method",
        "polarity_model_digest",
        "polarity_label_map_version",
        "polarity_signal_version",
        "polarity_reading",
    }
    assert finding.meta["stance"] == "competing"


# ---- 3.2 invariance pins ----


def test_labelling_changes_no_signal_version_provenance_order_or_cap(tmp_path, monkeypatch) -> None:
    _enrichable(tmp_path, monkeypatch)
    findings = [
        _proximity_finding(signal_version="sig0000000000001", priority=0.95),
        _proximity_finding(signal_version="sig0000000000002", priority=0.80),
        _asserted_finding(),
        _omitted_summary(),
    ]
    before = [
        (
            finding.path,
            tuple(finding.paths or ()),
            (finding.meta or {}).get("signal_version"),
            (finding.meta or {}).get("provenance"),
            (finding.meta or {}).get("priority"),
            finding.proposed_fix,
        )
        for finding in findings
    ]
    omitted_detail = findings[-1].detail

    _enrich(tmp_path, findings)

    after = [
        (
            finding.path,
            tuple(finding.paths or ()),
            (finding.meta or {}).get("signal_version"),
            (finding.meta or {}).get("provenance"),
            (finding.meta or {}).get("priority"),
            finding.proposed_fix,
        )
        for finding in findings
    ]
    assert after == before                       # order, identity, ranking, provenance
    assert findings[-1].detail == omitted_detail  # cap and omitted-count accounting
    assert len(findings) == 4                     # nothing added, nothing dropped
    # And the labels really did arrive, so the pins above are not vacuous.
    assert findings[0].meta["polarity"] == "contradict"
    assert findings[1].meta["polarity"] == "contradict"


def test_a_dismissed_entry_stays_dismissed_when_a_label_arrives(tmp_path, monkeypatch) -> None:
    """A triage decision binds to the entry's fingerprint, which is composed from
    the signal version the label may not change."""
    from evermatter import review_state

    _enrichable(tmp_path, monkeypatch)
    finding = _proximity_finding()

    def fingerprint_of(entry):
        meta = entry.meta or {}
        return review_state.fingerprint(
            target_ref=entry.path,
            categories=[entry.category],
            reasons=[
                {
                    "category": entry.category,
                    "meta": {"signal_version": meta.get("signal_version")},
                }
            ],
            related_refs=list(entry.paths or []),
        )

    before = fingerprint_of(finding)
    _enrich(tmp_path, [finding])

    assert finding.meta["polarity"] == "contradict"
    assert fingerprint_of(finding) == before
