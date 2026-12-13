"""The chance level a similarity must clear, measured from the population it is one of.

Shared by the working set's anchor bands and the CLIP lane, so neither fixes a cosine.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Mapping
from typing import Any

#: A spread below this is a population whose rows are all alike (empty or
#: identical), which has no chance level to measure a query against.
_BAND_MIN_SPREAD = 1e-6


def semantic_band(similarities: Any, *, alpha: float, min_population: int) -> frozenset[int] | None:
    """Rows whose similarity to the query clears the chance maximum; None when
    the population cannot be calibrated.

    `m = median(s)`, `σ = 1.4826 · MAD(s)`, and `k(N, α) = Φ⁻¹((1-α)^(1/N))` is
    the level the largest of N unrelated similarities exceeds with probability
    α. Row i clears when `s_i ≥ m + k·σ`. The median and MAD are unmoved by the
    few rows a query is really about, and the rule is invariant to adding a
    constant to every similarity or scaling them all, so no number in it
    belongs to one model, one language or one vault. Fewer than
    `min_population` rows, or a degenerate spread, has no chance level (design
    §5.1).
    """
    import numpy as np

    threshold = semantic_threshold(similarities, alpha=alpha, min_population=min_population)
    if threshold is None:
        return None
    values = np.asarray(similarities, dtype="float64").reshape(-1)
    return frozenset(int(i) for i in np.flatnonzero(values >= threshold))


def semantic_threshold(similarities: Any, *, alpha: float, min_population: int) -> float | None:
    """The similarity `m + k·σ` that `semantic_band` requires of a row; None when the population cannot be calibrated.

    A caller tests other rows against the level of this population, so they neither move it nor get one of their own.
    """
    import numpy as np

    return chance_floor(
        similarities, choices=int(np.asarray(similarities).size), alpha=alpha, min_population=min_population,
    )


def chance_floor(similarities: Any, *, choices: int, alpha: float, min_population: int) -> float | None:
    """The similarity that the best of `choices` unrelated rows exceeds with probability `alpha`.

    `similarities` is the population that calibrates chance: its median and MAD, as in `semantic_band`. `choices` is
    how many rows the caller picks its best from. `semantic_band` picks from the whole population; a step that picks
    only among the rows of a few pages tests them at a lower level, because fewer rows mean a lower chance maximum.
    None when the population cannot be calibrated or `choices` is not positive.
    """
    level = chance_level(similarities, alpha=alpha, min_population=min_population)
    return None if level is None else level(choices)


def chance_level(similarities: Any, *, alpha: float, min_population: int) -> Callable[[int], float | None] | None:
    """`chance_floor` for one population and any number of choices, with the median and MAD computed once.

    None when the population cannot be calibrated.
    """
    import numpy as np

    values = np.asarray(similarities, dtype="float64").reshape(-1)
    if int(values.size) < max(1, int(min_population)) or not np.all(np.isfinite(values)):
        return None
    centre = float(np.median(values))
    spread = 1.4826 * float(np.median(np.abs(values - centre)))
    if spread < _BAND_MIN_SPREAD:
        return None

    def floor(choices: int) -> float | None:
        if choices < 1:
            return None
        return centre + statistics.NormalDist().inv_cdf(math.pow(1.0 - float(alpha), 1.0 / int(choices))) * spread

    return floor


def best_above_chance(
    best: Mapping[str, tuple[float, Any, int]], floor: Callable[[int], float | None],
) -> list[str]:
    """The pages of `best` whose best row beats chance for all of their rows together, best score first.

    `best` maps a page to its best row's score, that row and the page's row count. The rows of all the pages set
    how many choices chance had, so pages tested together never get a lower level than any one of them alone.
    """
    level = floor(sum(rows for _score, _row, rows in best.values())) if best else None
    if level is None:
        return []
    return sorted((path for path, row in best.items() if row[0] >= level), key=lambda p: (-best[p][0], p))
