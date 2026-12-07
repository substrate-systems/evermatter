"""Unit tests for the branching logic of benchmarks/speech_languages/run.py's `decide`.

These cover the protocol's branching points only: the Student-t interval at n=1 and s=0,
Wilson bounds, window truth on a hand-built case, the amendment-12 50% exclusion, the
per-case and interval check verdicts, chain differences and the simplest-passing verdict.
The end-to-end proof is `decide` on the development runs (see the packet's proof plan).
"""

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"))

import run  # noqa: E402


def test_t_interval_single_case_is_the_point_without_bounds():
    iv = run.t_interval([0.03])
    assert iv == {"n": 1, "mean": 0.03, "lo": None, "hi": None, "method": "t"}


def test_t_interval_zero_spread_gives_the_point():
    iv = run.t_interval([0.02, 0.02, 0.02])
    assert iv["lo"] == iv["hi"] == iv["mean"] == 0.02


def test_t_interval_brackets_the_mean():
    iv = run.t_interval([0.0, 0.01, 0.02, 0.03])
    assert iv["n"] == 4 and iv["lo"] < iv["mean"] < iv["hi"]
    assert iv["mean"] == 0.015
    # t(0.975, 3) = 3.182; s^2 = 0.0005/3, s/sqrt(4) = 0.006455 -> half = 0.02054
    assert abs(iv["hi"] - (0.015 + 3.182 * (0.0005 / 3) ** 0.5 / 2)) < 1e-6


def test_case_interval_switches_at_20_cases():
    assert run.case_interval([0.01] * 19)["method"] == "t"
    assert run.case_interval([0.01] * 20)["method"] == "bootstrap"


def test_wilson_bounds_known_value():
    # Wilson 95% for 3/10: centre ≈ 0.30 with bounds about [0.107, 0.607]
    w = run.wilson_interval(3, 10)
    assert w["k"] == 3 and w["n"] == 10
    assert 0.10 < w["lo"] < 0.30 < w["hi"] < 0.62
    assert run.wilson_interval(0, 0)["lo"] is None


def _case(case_id, category, regions):
    case = types.SimpleNamespace(case_id=case_id, category=category)
    case.truth = {"regions": regions, "duration_seconds": 60.0}
    return case


def _speech(language, start, end):
    return {"kind": "speech", "language": language, "start": start, "end": end,
            "config": "f", "text": "x" * int(10 * (end - start))}


def _window(intervals, detected="en", chosen=None, probability=0.9, **kw):
    return {"kind": "chunk", "round": 0, "index": 0, "intervals": intervals,
            "detected": detected, "probability": probability,
            "chosen": chosen if chosen is not None else detected,
            "chosen_probability": probability, "held_back": False, "confirmed": False,
            "routed": False, "dropped": False, "slices": None, "n_segments": 1, **kw}


def test_window_truth_pure_mixed_thin_none():
    regions = [_speech("en", 0, 20), _speech("fr", 20, 40), _speech("de", 40, 40.5)]
    # pure: the window's VAD intervals hold one truth language
    cls, lang = run.window_class(run.window_truth_seconds(regions, [[0, 10]]))
    assert (cls, lang) == ("pure", "en")
    # mixed: >= 2.0 s of each of two languages
    cls, _ = run.window_class(run.window_truth_seconds(regions, [[10, 30]]))
    assert cls == "mixed"
    # thin: a second language is present but only one reaches the 2.0 s depth
    cls, lang = run.window_class(run.window_truth_seconds(regions, [[10, 19], [40, 40.4]]))
    assert (cls, lang) == ("thin", "en")
    # none: the window's intervals hold no truth speech
    cls, lang = run.window_class(run.window_truth_seconds(regions, [[55, 59]]))
    assert (cls, lang) == ("none", None)


def test_arm_window_stats_counts_and_precision():
    case = _case("c-mono", "monolingual", [_speech("en", 0, 60)])
    records = {"c-mono": {"status": "ok", "windows": [
        _window([[0, 10]], detected="en"),                       # pure, detected = truth
        _window([[10, 20]], detected="fr"),                      # pure, a false switch
        _window([[20, 30]], detected="en", held_back=True, chosen="en",
                chosen_probability=0.2),                         # held back: flag is wrong (en == truth)
        _window([[30, 40]], detected="en", chosen="fr", chosen_probability=0.2),
        # below-threshold flag, decoded fr on pure en -> wrong decode, correct flag
    ]}}
    stats = run.arm_window_stats(records, [case], language_threshold=0.5)
    assert stats["classes"]["pure"] == 4
    assert stats["false_switches"]["detected"]["all"] == {"n": 4, "k": 1, "rate": 0.25}
    assert stats["false_switches"]["chosen"]["all"] == {"n": 4, "k": 2, "rate": 0.5}
    assert stats["held_back"] == 1
    assert stats["language_uncertain"]["held_back"]["n"] == 1
    assert stats["language_uncertain"]["held_back"]["k"] == 0  # decoded the truth language
    assert stats["language_uncertain"]["below_threshold"]["n"] == 2
    assert stats["language_uncertain"]["below_threshold"]["k"] == 1


def test_language_mixed_flag_precision():
    case = _case("c-mix", "sustained", [_speech("en", 0, 20), _speech("fr", 20, 40)])
    records = {"c-mix": {"status": "ok", "windows": [
        _window([[0, 15]], slices=[["en", 0.95], ["fr", 0.93]]),   # flagged, truth pure en -> wrong flag
        _window([[10, 35]], slices=[["en", 0.95], ["fr", 0.91]]),  # flagged, truth mixed -> correct
        _window([[35, 40]], slices=[["fr", 0.95]]),                # not flagged (one slice over T)
        _window([[50, 55]], slices=[["en", 0.95], ["de", 0.95]]),  # flagged, no truth -> not evaluable
    ]}}
    stats = run.arm_window_stats(records, [case], slice_probability=0.9)
    lm = stats["language_mixed"]
    assert lm["flagged"] == 3 and lm["not_evaluable_no_truth"] == 1
    assert lm["precision"]["n"] == 2 and lm["precision"]["k"] == 1
    assert lm["recall"] == 1.0


def test_per_case_verdict_50_percent_exclusion():
    """Amendment 12: a monolong case whose baseline's wrong-language share tops 50% is excluded."""
    x = {cid: {"status": "ok", "metrics": {"wrong_language_share": w}} for cid, w in
         {"m-a": 0.20, "m-b": 0.10, "m-c": 0.05}.items()}
    a0 = {cid: {"status": "ok", "metrics": {"wrong_language_share": w}} for cid, w in
          {"m-a": 0.75, "m-b": 0.10, "m-c": 0.02}.items()}
    out = run._per_case_verdict(x, a0, ["m-a", "m-b", "m-c"], "wrong_language_share", 0.01,
                                exclude=lambda b: b["metrics"]["wrong_language_share"] > 0.5)
    assert out["excluded"] == ["m-a"]
    # m-b passes at the margin (0.10 <= 0.10 + 0.01); m-c fails (0.05 > 0.02 + 0.01)
    assert out["failed"] == ["m-c"]
    assert out["verdict"] == "fail" and out["n"] == 2


def test_per_case_verdict_exact_boundary_passes():
    x = {"c": {"status": "ok", "metrics": {"cer": 0.05}}}
    a0 = {"c": {"status": "ok", "metrics": {"cer": 0.04}}}
    out = run._per_case_verdict(x, a0, ["c"], "cer", 0.01)
    assert out["verdict"] == "pass" and out["n"] == 1


def test_interval_verdict_bounds():
    ok = run._interval_verdict([0.001] * 5, 0.01)
    assert ok["verdict"] == "pass" and ok["interval"]["method"] == "t"
    bad = run._interval_verdict([0.05] * 5, 0.01)
    assert bad["verdict"] == "fail"
    one = run._interval_verdict([0.005], 0.01)  # n=1: the measured difference is the point
    assert one["verdict"] == "pass"
    none = run._interval_verdict([], 0.01)
    assert none["verdict"] == "unavailable"


def test_chain_differences():
    def seg(t):
        return [{"start": 0.0, "end": 1.0, "text": t, "language": "en"}]
    a = {"c1": {"status": "ok", "segments": seg("same")}, "c2": {"status": "ok", "segments": seg("same")}}
    b = {"c1": {"status": "ok", "segments": seg("same")}, "c2": {"status": "ok", "segments": seg("different")}}
    assert run.chain_differences(a, b) == ["c2"]
    assert run.chain_differences(a, {"c1": a["c1"], "c2": a["c2"]}) == []
    assert run.chain_differences(a, {"c1": a["c1"]}) == ["c2"]  # a missing case is a difference


def _shard(path, *case_ids):
    records = {cid: {"status": "ok"} for cid in case_ids}
    return (Path(path), {"record": "run", "arm": "X"}, records)


def test_merge_shards_disjoint_files_continue_one_draw():
    """Dispatches split by --only write same-label files with disjoint cases: one draw."""
    draws = run.merge_shards([_shard("a.jsonl", "c1", "c2"), _shard("b.jsonl", "c3", "c4")])
    assert len(draws) == 1
    assert [p.name for p in draws[0]["paths"]] == ["a.jsonl", "b.jsonl"]
    assert len(draws[0]["headers"]) == 2
    assert set(draws[0]["records"]) == {"c1", "c2", "c3", "c4"}


def test_merge_shards_overlapping_files_stay_two_draws():
    """A same-label file that repeats a case is a separate draw, so the rerun shows."""
    draws = run.merge_shards([_shard("a.jsonl", "c1", "c2"), _shard("b.jsonl", "c2", "c3")])
    assert len(draws) == 2
    assert set(draws[0]["records"]) == {"c1", "c2"}
    assert set(draws[1]["records"]) == {"c2", "c3"}


def test_cpu_scope_ids_categories_and_lowconf_dir():
    noise_between = _case("nb", "noise", [{"kind": "noise", "start": 0, "end": 1},
                                          {"kind": "speech", "language": "en", "start": 1, "end": 2}])
    noise_only = _case("no", "noise", [{"kind": "noise", "start": 0, "end": 1}])
    cases = [_case("ml", "monolingual_long", []), _case("lc", "switch_lowconf", []),
             noise_between, noise_only, _case("s", "sustained", [])]
    ids = run.cpu_scope_ids(cases, "/x/dev")
    assert ids == ["ml", "lc", "nb"]
    # a dir named *lowconf* is the dev counterpart: every case is in scope, whatever its category
    assert run.cpu_scope_ids([_case("s", "sustained", [])], "/x/dev-lowconf") == ["s"]


def test_arm_resources_per_hour_and_peak():
    records = {
        "c1": {"status": "ok", "wall_seconds": 100.0, "cpu_seconds": 200.0,
               "peak_rss_mib": 1000.0, "audio_seconds": 180.0},
        "c2": {"status": "ok", "wall_seconds": 50.0, "cpu_seconds": 100.0,
               "peak_rss_mib": 1500.0, "audio_seconds": 180.0},
        "c3": {"status": "failed"},
    }
    res = run.arm_resources(records)
    # 360 s of audio = 0.1 h: wall 150 s -> 1500 s/h, cpu 300 s -> 3000 s/h
    assert res["wall_s_per_audio_h"] == 1500.0
    assert res["cpu_s_per_audio_h"] == 3000.0
    assert res["peak_rss_mib"] == 1500.0
    assert run.arm_resources({}) == {"wall_s_per_audio_h": None, "cpu_s_per_audio_h": None,
                                    "peak_rss_mib": None}


def test_the_o1_arm_decodes_with_both_onnx_switches_on_and_o0_with_the_shipped_policy(monkeypatch):
    """The shipped ONNX policy detects once per file, so an O1 that only asked for the mode would decode like O0."""
    from evermatter import media_models, onnx_asr_runtime

    monkeypatch.setattr(onnx_asr_runtime, "_backend", None)  # `get_backend` builds a fresh one under the shipped policy
    shipped = media_models.model_spec("speech")["decoding"]
    assert shipped["per_window"] is False and shipped["continue_single_timestamp"] is False

    o0 = run.OnnxSession(None, run.ARMS["O0"].onnx_decoding)
    o1 = run.OnnxSession(None, run.ARMS["O1"].onnx_decoding)

    assert o0.backend.supports_per_window is False
    assert not onnx_asr_runtime.continuation_enabled(o0.spec["decoding"])
    assert "policy_override" not in o0.describe()
    assert o1.backend.supports_per_window is True
    assert onnx_asr_runtime.continuation_enabled(o1.spec["decoding"])
    # The run header names what the arm switched on, and the shipped policy is untouched afterwards.
    assert o1.describe()["policy_override"] == {
        "decoding": {"per_window": True, "continue_single_timestamp": True}
    }
    assert media_models.model_spec("speech")["decoding"]["per_window"] is False


def _speech_part(config):
    return {"type": "speech", "config": config, "split": "test", "utterances": 1, "language": "x"}


def _utterance(sentence_id):
    return run.Utterance(sentence_id, "f.flac", "t", "t", 16000 * 7, "f")


def test_build_refuses_a_case_that_uses_an_excluded_sentence_id():
    """Protocol 2 section 4 item 5: the build check names the case whose pick is a spent id."""
    recipes = {"exclude": [{"config": "cs_cz", "sentence_id": 42}],
               "cases": [{"id": "h2-mono-cs", "category": "monolingual",
                          "parts": [_speech_part("cs_cz")]},
                         {"id": "h2-mono-sk", "category": "monolingual",
                          "parts": [_speech_part("sk_sk")]}]}
    plan = {"h2-mono-cs": [[_utterance(43)]], "h2-mono-sk": [[_utterance(42)]]}  # 42 spent in cs_cz only
    run.check_no_excluded(recipes, plan)
    with pytest.raises(SystemExit, match="h2-mono-cs"):
        run.check_no_excluded(recipes, {"h2-mono-cs": [[_utterance(42)]],
                                        "h2-mono-sk": [[_utterance(42)]]})


def _noise_between_record(ins, noise_chars, gap_chars, ref_chars=100):
    return {"status": "ok",
            "metrics": {"noise_chars": noise_chars, "gap_chars": gap_chars},
            "char_ops": {"ins": ins},
            "regions": [{"kind": "noise"}, {"kind": "speech", "ref_chars": ref_chars}]}


def test_protocol2_noise_between_scores_noise_and_gap_chars_not_insertions():
    """Protocol 2 section 2 item 6: noise_chars + gap_chars vs the baseline's + L; an insertion
    inside speech never reaches the check."""
    ids = ["nb-1"]
    base = {"nb-1": _noise_between_record(ins=3, noise_chars=2, gap_chars=2)}
    # 40 insertions inside speech, the same 4 noise+gap characters as the baseline: passes
    x = {"nb-1": _noise_between_record(ins=40, noise_chars=2, gap_chars=2)}
    out = run._noise_gap_over(x, base, ids, 0.01)
    assert out["verdict"] == "pass" and out["n"] == 1
    # the same insertions but 3 extra gap characters: 7 > 4 + 1% of 100
    x = {"nb-1": _noise_between_record(ins=3, noise_chars=2, gap_chars=5)}
    out = run._noise_gap_over(x, base, ids, 0.01)
    assert out["verdict"] == "fail" and out["failed"] == ["nb-1"]


def test_protocol2_wall_time_uses_the_mean_over_two_draws():
    """Protocol 2 section 2 item 5: the mean of an arm's draw totals vs the mean of A0's —
    a single draw's machine swing cannot read the check."""
    def scored(*walls):
        return {f"c{i}": {"status": "ok", "metrics": {"wall_seconds": w}}
                for i, w in enumerate(walls)}
    ids = ["c0", "c1"]
    a0 = [scored(50, 50), scored(10, 10)]  # draw totals 100, 20 -> mean 60
    slow_second = [scored(20, 20), scored(60, 60)]  # 40, 120 -> mean 80 > 1.25 x 60
    out = run._wall_mean_check(slow_second, a0, ids)
    assert out["verdict"] == "fail"  # draw 1 alone would pass (40 <= 125)
    fast = [scored(20, 20), scored(12, 12)]  # 40, 24 -> mean 32
    out = run._wall_mean_check(fast, a0, ids)
    assert out["verdict"] == "pass" and out["value"] == 32 and out["baseline"] == 60
