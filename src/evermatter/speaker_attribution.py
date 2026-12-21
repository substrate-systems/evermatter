"""Speaker attribution: map diarized clusters → enrolled voice profiles.

Each anonymous diarization cluster is matched against the set of enrolled voice profiles. The
best match above a profile's threshold (by a margin over the cluster's second-best profile, and
either confidently high OR clearly standing out from other clusters) wins the named label; each
profile may label more than one cluster-group if a speaker is split across non-merging groups.
Unmatched clusters become stable anonymous `Speaker A/B/…` labels by first-onset order.

Pure / torch-free (numpy only) so it unit-tests without a GPU. Ported from a production
`speaker_attribution` module (single-host host-vs-guest → multi-profile), adapted to
Evermatter's anonymous `Speaker A` labelling and `EVERMATTER_VOICE_*` env overrides.

The attribution is a deterministic *measurement* — a frozen cosine comparison against an
enrolled centroid with fixed thresholds — not a judgment and not an LLM. It prefers leaving a
cluster anonymous over assigning an uncertain name (never mis-names).
"""
from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

from .speaker_policy import SpeakerPolicy, current


def _anon_label(i: int) -> str:
    """0-indexed guest order → 'Speaker A', 'Speaker B', … (matches Evermatter's anonymous scheme)."""
    return f"Speaker {chr(ord('A') + i)}" if i < 26 else f"Speaker {i + 1}"


@dataclass(frozen=True)
class Profile:
    """An enrolled speaker: a name, its centroids, and an optional floor that the owner set for it.

    `centroid` is the primary centroid, the one with the most samples. `centroids` holds every centroid,
    the primary among them; a profile written before profiles held several has the primary alone.
    """

    name: str
    centroid: np.ndarray
    # None takes the speaker policy's floor; a value is the owner's override for this profile.
    threshold: float | None = None
    centroids: tuple[np.ndarray, ...] = field(default=(), compare=False)

    def score(self, vector) -> float:
        """The profile's cosine for `vector`: its best centroid's."""
        return max(cosine(vector, c) for c in (self.centroids or (self.centroid,)))


@dataclass(frozen=True)
class Attribution:
    """Result for one cluster: the resolved label, a confidence, and the matched profile (or None)."""

    label: str
    confidence: float
    matched_profile: str | None


def cosine(a, b) -> float:
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(np.dot(a.ravel(), b.ravel()) / (na * nb))


def _group_clusters(
    cluster_ids: list, embeddings: Mapping[Hashable, np.ndarray], merge_threshold: float
) -> list[list]:
    """Merge clusters that are the same speaker into groups via **average-linkage** (UPGMA).

    Undoes diarizer over-splitting so attribution decides per *speaker*, not per fragment. Groups
    merge only when their *average* pairwise cosine clears ``merge_threshold``. Average-linkage
    (not single-linkage) prevents a weak near-threshold bridge fragment from chaining two genuinely
    distinct speakers into one. Returns a deterministic partition of every input cluster_id.
    """
    n = len(cluster_ids)
    if n == 0:
        return []
    if n == 1:
        return [list(cluster_ids)]

    mat = np.stack([np.asarray(embeddings[c], dtype=float).ravel() for c in cluster_ids])
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    unit = mat / np.where(norms == 0.0, 1.0, norms)
    dist = 1.0 - np.clip(unit @ unit.T, -1.0, 1.0)

    cutoff = 1.0 - merge_threshold
    members: dict[int, list[int]] = {i: [i] for i in range(n)}
    sizes: dict[int, int] = {i: 1 for i in range(n)}
    gdist = dist.astype(float).copy()
    np.fill_diagonal(gdist, np.inf)
    live = list(range(n))  # ascending, so the lower-index slot always survives a merge

    while len(live) > 1:
        best_d, lo, hi = np.inf, -1, -1
        for x in range(len(live)):
            for y in range(x + 1, len(live)):
                a, b = live[x], live[y]
                if gdist[a, b] < best_d:
                    best_d, lo, hi = gdist[a, b], a, b
        if best_d > cutoff:
            break
        na, nb = sizes[lo], sizes[hi]
        for c in live:
            if c == lo or c == hi:
                continue
            gdist[lo, c] = gdist[c, lo] = (na * gdist[lo, c] + nb * gdist[hi, c]) / (na + nb)
        sizes[lo] = na + nb
        members[lo].extend(members[hi])
        live.remove(hi)

    return [
        [cluster_ids[i] for i in sorted(members[slot])]
        for slot in sorted(live, key=lambda s: min(members[s]))
    ]


def attribute_clusters(
    cluster_embeddings: Mapping[Hashable, np.ndarray],
    first_onset: Mapping[Hashable, float],
    profiles: Mapping[str, Profile],
    *,
    policy: SpeakerPolicy | None = None,
) -> dict[Hashable, Attribution]:
    """Attribute each diarized cluster to a named profile or a stable anonymous `Speaker #` label.

    Clusters are first grouped into *speakers* (``merge_threshold`` on mutual cosine), then the
    named-vs-anonymous decision is made on each group's MEAN embedding — so one unlucky high-scoring
    fragment can't flip the call. A group is named its best profile only if it clears the floor +
    cross-profile margin AND (scores confidently OR clearly out-scores every other group for that
    profile). Every input cluster maps to its group's resolved label.
    """
    policy = policy or current()
    cluster_ids = list(cluster_embeddings)
    profile_list = list(profiles.values())
    groups = _group_clusters(cluster_ids, cluster_embeddings, policy.merge_threshold)

    # Pass 1: each speaker-group's mean embedding, per-profile cosines, and first onset.
    group_info: list[tuple[list, dict[str, float], float]] = []
    for members in groups:
        gcent = np.mean(
            np.stack([np.asarray(cluster_embeddings[c], dtype=float).ravel() for c in members]),
            axis=0,
        )
        scores = {p.name: p.score(gcent) for p in profile_list}
        g_onset = min((first_onset.get(c, float("inf")) for c in members), default=float("inf"))
        group_info.append((members, scores, g_onset))

    # Pass 2: decide each group RELATIVE to the others.
    result: dict[Hashable, Attribution] = {}
    anon_groups: list[tuple[float, list, float]] = []
    for idx, (members, scores, g_onset) in enumerate(group_info):
        named: tuple[str, float] | None = None
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        if ranked:
            best_name, best_score = ranked[0]
            second_score = ranked[1][1] if len(ranked) > 1 else float("-inf")
            owner_floor = profiles[best_name].threshold
            threshold = policy.floor if owner_floor is None else owner_floor
            other_best = max(
                (group_info[j][1][best_name] for j in range(len(group_info)) if j != idx),
                default=float("-inf"),
            )
            clears_floor = best_score >= threshold
            beats_other_profiles = (best_score - second_score) >= policy.margin
            confident = best_score >= threshold + policy.confident_delta
            stands_out = (best_score - other_best) >= policy.relative_gap
            if clears_floor and beats_other_profiles and (confident or stands_out):
                named = (best_name, round(best_score, 4))
        if named is not None:
            for c in members:
                result[c] = Attribution(named[0], named[1], named[0])
        else:
            nearest = round(max(scores.values()), 4) if scores else 0.0
            anon_groups.append((g_onset, members, nearest))

    # Unmatched groups → anonymous Speaker A/B/…, enumerated by each group's first onset.
    anon_groups.sort(key=lambda t: (t[0], str(t[1])))
    for i, (_onset, members, nearest) in enumerate(anon_groups):
        for c in members:
            result[c] = Attribution(label=_anon_label(i), confidence=nearest, matched_profile=None)

    return result


def match_turns(
    turns: Sequence[tuple[float, float, Hashable, np.ndarray | None]],
    attributions: Mapping[Hashable, Attribution],
    profiles: Mapping[str, Profile],
    *,
    policy: SpeakerPolicy | None = None,
) -> dict[int, Attribution]:
    """Name single turns of the clusters that stayed anonymous, by index into `turns`.

    A turn of `(start, end, cluster, vector)` is matched when it lasts at least `min_turn_seconds`, its
    best profile clears `turn_threshold`, and that profile beats every other profile by the margin. A
    far-field voice that misses the floor as a cluster mean can then be named turn by turn. Without both
    calibrated values the rule is off and no turn is matched.
    """
    policy = policy or current()
    if not policy.turns_on or not profiles:
        return {}
    named: dict[int, Attribution] = {}
    for index, (start, end, cluster, vector) in enumerate(turns):
        held = attributions.get(cluster)
        if vector is None or (held is not None and held.matched_profile is not None):
            continue
        if end - start < policy.min_turn_seconds:
            continue
        ranked = sorted(((p.score(vector), p.name) for p in profiles.values()), reverse=True)
        best_score, best_name = ranked[0]
        second = ranked[1][0] if len(ranked) > 1 else float("-inf")
        if best_score >= policy.turn_threshold and best_score - second >= policy.margin:
            named[index] = Attribution(best_name, round(best_score, 4), best_name)
    return named


def join_target(centroids: Sequence[np.ndarray], sample, *, join: float, margin: float) -> int | None:
    """The index of the centroid that `sample` joins, or None when it starts a centroid of its own.

    A sample joins its nearest centroid when that cosine clears `join` and beats the runner-up by `margin`.
    It is compared with centroids, never with single samples, because single linkage between samples
    would chain different people together.
    """
    if not centroids:
        return None
    scores = [cosine(sample, c) for c in centroids]
    best = max(range(len(scores)), key=scores.__getitem__)
    runner_up = max((score for i, score in enumerate(scores) if i != best), default=float("-inf"))
    return best if scores[best] >= join and scores[best] - runner_up >= margin else None


def count_distinct_speakers(attributions: Mapping[Hashable, Attribution]) -> int:
    return len({a.label for a in attributions.values()})
