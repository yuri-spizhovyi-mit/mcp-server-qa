"""Rates with intervals, and whether one variant is worse than another (AGT-06, GATE-05).

- `wilson`: the Wilson score interval for k successes in n tries (95% by default). Unlike
  "p ± 1.96·sqrt(p(1-p)/n)", it stays inside [0, 1] and is sensible at 0/n and n/n.
- `fisher_worse`: Fisher's exact test, one-sided: the probability, if both variants had the
  same success rate, of the variant doing this badly or worse given the totals. The plan's
  gate calls a variant worse at p < 0.05.
- `smallest_detectable_drop`: the smallest drop from the baseline rate that this test, at this
  sample size, finds at least 80% of the time. Exact: it sums the test's verdict over every
  pair of outcomes, weighted by their binomial probabilities. A "no significant difference"
  only means "no drop of this size or larger was likely missed".

Plain Python (math.comb), so it runs anywhere without SciPy; `tests/test_agent_ollama.py` checks
it against published values. The agent report and `mcpqa gate` both use it.
"""

from __future__ import annotations

import math
from functools import cache

Z95 = 1.959963984540054


def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    # At k = 0 and k = n the bound is exactly 0 or 1; computed, it is off by a rounding error.
    return (0.0 if k == 0 else centre - half), (1.0 if k == n else centre + half)


@cache
def fisher_worse(base_k: int, base_n: int, k: int, n: int) -> float:
    """One-sided p: P(the variant's successes <= k) under the hypergeometric null, margins fixed."""
    total_k, total = base_k + k, base_n + n
    denominator = math.comb(total, n)
    low = max(0, total_k - base_n)
    return sum(math.comb(total_k, j) * math.comb(total - total_k, n - j) for j in range(low, k + 1)) / denominator


def _binomial(n: int, p: float) -> list[float]:
    return [math.comb(n, k) * p ** k * (1 - p) ** (n - k) for k in range(n + 1)]


def power(base_rate: float, drop: float, base_n: int, n: int, alpha: float = 0.05) -> float:
    """P(fisher_worse < alpha) when the baseline succeeds at base_rate and the variant at base_rate - drop."""
    base, variant = _binomial(base_n, base_rate), _binomial(n, max(0.0, base_rate - drop))
    total = 0.0
    for bk, pb in enumerate(base):
        if pb < 1e-12:
            continue
        for k, pv in enumerate(variant):
            if pv >= 1e-12 and fisher_worse(bk, base_n, k, n) < alpha:
                total += pb * pv
    return total


def smallest_detectable_drop(base_rate: float, base_n: int, n: int, target: float = 0.8,
                             alpha: float = 0.05, step: float = 0.01) -> float | None:
    """The smallest drop, in steps of `step`, detected with probability >= target; None if none is."""
    drop = step
    while drop <= base_rate + 1e-9:
        if power(base_rate, drop, base_n, n, alpha) >= target:
            return round(drop, 4)
        drop += step
    return None
