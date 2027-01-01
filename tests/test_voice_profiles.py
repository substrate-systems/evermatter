"""Unit tests for the local voice-profile JSON store (pure, numpy + stdlib)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from evermatter import state_paths
from evermatter import voice_profiles as vp


def test_store_path_is_operational_infra_not_a_note_tree():
    p = vp.voice_profiles_path(Path("/vault"))
    # Dot-prefixed file in external state, beside the embedding sidecars.
    assert p.name == ".voice_profiles.json"
    assert p.name.startswith(".")
    assert p.parent == state_paths.vault_state_dir(Path("/vault"))
    assert "Knowledge Base" not in p.parts
    assert not any(seg in ("Notes", "Entities", "Sources", "Evidence") for seg in p.parts)


def test_missing_and_corrupt_store_reads_empty(tmp_path):
    missing = tmp_path / "nope.json"
    assert vp.load_store(missing) == {}
    assert vp.load_profiles(missing) == {}
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    assert vp.load_store(corrupt) == {}
    assert vp.load_profiles(corrupt) == {}


def test_save_list_remove_round_trip(tmp_path):
    path = tmp_path / ".voice_profiles.json"
    vp.save_profile(path, "ALICE", np.array([1.0, 0.0, 0.0]), is_self=True)
    listed = vp.list_profiles(path)
    assert len(listed) == 1
    assert listed[0]["name"] == "ALICE"
    assert listed[0]["is_self"] is True
    assert listed[0]["samples"] == 1

    profiles = vp.load_profiles(path)
    assert "ALICE" in profiles
    assert profiles["ALICE"].name == "ALICE"
    assert profiles["ALICE"].centroid.shape == (3,)

    assert vp.remove_profile(path, "ALICE") is True
    assert vp.list_profiles(path) == []
    assert vp.remove_profile(path, "ALICE") is False  # already gone


def test_multi_sample_running_average(tmp_path):
    # The fold into one centroid, which runs while the policy holds no join values.
    path = tmp_path / ".voice_profiles.json"
    unjoined = _policy(print_join=None, print_margin=None)
    vp.save_profile(path, "ALICE", np.array([0.0, 0.0, 0.0]), policy=unjoined)
    rec = vp.save_profile(path, "ALICE", np.array([3.0, 6.0, 9.0]), policy=unjoined)
    # running average of [0,0,0] and [3,6,9] over 2 samples, stored at unit length
    assert rec["samples"] == 2
    np.testing.assert_allclose(rec["centroid"], np.array([1.0, 2.0, 3.0]) / np.sqrt(14.0))
    # is_self sticks once set, even if a later sample omits it
    vp.save_profile(path, "ALICE", np.array([0.0, 0.0, 0.0]), is_self=True, policy=unjoined)
    rec2 = vp.save_profile(path, "ALICE", np.array([0.0, 0.0, 0.0]), policy=unjoined)
    assert rec2["is_self"] is True
    assert rec2["samples"] == 4


def test_load_profiles_skips_malformed_entries(tmp_path):
    path = tmp_path / ".voice_profiles.json"
    path.write_text(
        '{"Good": {"centroid": [1,0,0], "threshold": 0.4, "samples": 1},'
        ' "NoCentroid": {"threshold": 0.4}, "Junk": 5}',
        encoding="utf-8",
    )
    profiles = vp.load_profiles(path)
    assert set(profiles) == {"Good"}


def test_one_raw_sample_barely_moves_a_centroid_of_many(tmp_path):
    # A raw ECAPA vector is about a hundred times longer than a stored unit centroid. Folded unscaled,
    # one new sample turned a centroid of many samples towards itself.
    path = tmp_path / ".voice_profiles.json"
    path.write_text('{"ALICE": {"centroid": [1.0, 0.0, 0.0], "threshold": 0.4, "samples": 300}}', encoding="utf-8")

    # Without join values the sample folds into the one centroid, so the fold's weight is what moves it.
    rec = vp.save_profile(path, "ALICE", np.array([0.0, 150.0, 0.0]), policy=_policy(print_join=None, print_margin=None))

    centroid = np.asarray(rec["centroid"])
    assert rec["samples"] == 301
    assert np.linalg.norm(centroid) == pytest.approx(1.0)
    assert centroid[0] == pytest.approx(1.0, abs=1e-4)  # one sample in 301 moves the direction by about 1/300


def _policy(**values):
    import dataclasses

    from evermatter import speaker_policy

    return dataclasses.replace(speaker_policy.current(), **values)


def test_a_distant_sample_becomes_a_second_centroid_and_matches_by_it(tmp_path):
    """Catches a profile that matches far-field speech only through a centroid averaged with close speech."""
    path = tmp_path / ".voice_profiles.json"
    joined = _policy(print_join=0.7, print_margin=0.05)
    headset, distant = np.array([1.0, 0.0, 0.0]), np.array([0.3, 0.954, 0.0])
    vp.save_profile(path, "ALICE", headset, policy=joined)
    rec = vp.save_profile(path, "ALICE", distant, policy=joined)

    assert len(rec["centroids"]) == 2
    profile = vp.load_profiles(path)["ALICE"]
    assert profile.score(distant) == pytest.approx(1.0, abs=1e-6)


def test_without_the_join_values_a_sample_folds_into_the_one_centroid(tmp_path):
    """Catches a join that runs on guessed values before calibration."""
    path = tmp_path / ".voice_profiles.json"
    unjoined = _policy(print_join=None, print_margin=None)
    vp.save_profile(path, "ALICE", np.array([1.0, 0.0, 0.0]), policy=unjoined)
    rec = vp.save_profile(path, "ALICE", np.array([0.0, 1.0, 0.0]), policy=unjoined)

    assert len(rec["centroids"]) == 1
    assert rec["samples"] == 2


def test_a_retained_release_reads_the_centroid_with_most_samples_and_its_own_count(tmp_path):
    """Catches a rollback that matches no profile, or folds a new sample with the weight of every centroid."""
    path = tmp_path / ".voice_profiles.json"
    joined = _policy(print_join=0.7, print_margin=0.05)
    headset, distant = np.array([1.0, 0.0, 0.0]), np.array([0.0, 1.0, 0.0])
    vp.save_profile(path, "ALICE", headset, policy=joined)
    for _ in range(2):
        rec = vp.save_profile(path, "ALICE", distant, policy=joined)

    # A retained release reads only these two keys.
    np.testing.assert_allclose(rec["centroid"], distant)
    assert rec["samples"] == 2
    assert vp.list_profiles(path)[0]["samples"] == 3


def test_a_single_centroid_record_migrates_and_the_former_default_threshold_is_dropped(tmp_path):
    """Catches a stored former default that keeps overriding the policy's floor after an upgrade."""
    path = tmp_path / ".voice_profiles.json"
    path.write_text(
        '{"ALICE": {"centroid": [1.0, 0.0, 0.0], "threshold": 0.4, "samples": 3},'
        ' "BOB": {"centroid": [0.0, 1.0, 0.0], "threshold": 0.55, "samples": 1}}',
        encoding="utf-8",
    )
    profiles = vp.load_profiles(path)

    assert (profiles["ALICE"].threshold, profiles["BOB"].threshold) == (None, 0.55)
    assert len(profiles["ALICE"].centroids) == 1


def test_a_store_that_does_not_read_refuses_a_write_and_keeps_its_bytes(tmp_path):
    """Catches a failed read that is taken for an empty store, so the next write wipes every profile."""
    path = tmp_path / ".voice_profiles.json"
    path.write_bytes(b'{"ALICE": {"centroid": [1.0, 0.0')
    before = path.read_bytes()

    with pytest.raises(vp.StoreUnreadable):
        vp.save_profile(path, "BOB", np.array([0.0, 1.0, 0.0]))
    with pytest.raises(vp.StoreUnreadable):
        vp.remove_profile(path, "ALICE")
    assert path.read_bytes() == before
