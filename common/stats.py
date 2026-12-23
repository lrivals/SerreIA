"""Drift between two samples (docs/24 L0), shared by the dataset statistics (`vision`) and
the time series (`sim`, the forecast bench): numpy and pandas only, no scipy.

- `ks_2samp`: two-sample Kolmogorov-Smirnov statistic and asymptotic p-value. The p-value
  takes effective sizes: on an autocorrelated series, pass `sim.stats.effective_sample_size`
  instead of the row count, or the test rejects for any difference.
- `split_shift`: per column, means, standardized mean gap and KS between a reference sample
  (train) and another (test).
"""

from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd


def _kolmogorov_q(lam: float) -> float:
    """P(K > lam) of the Kolmogorov distribution (alternating series)."""
    if lam < 0.27:  # the series converges badly there; Q(0.27) = 1.0 to 1e-6
        return 1.0
    j = np.arange(1, 101)
    q = 2 * np.sum((-1.0) ** (j - 1) * np.exp(-2 * j**2 * lam**2))
    return float(min(1.0, max(0.0, q)))


def ks_2samp(a, b, n_a: float | None = None, n_b: float | None = None) -> tuple[float, float]:
    """(D, p) of the two-sample KS test, NaN removed. `n_a`, `n_b`: effective sizes for the
    p-value (default: the sample sizes). (nan, nan) if a sample is empty."""
    a = np.sort(np.asarray(a, float)[~np.isnan(np.asarray(a, float))])
    b = np.sort(np.asarray(b, float)[~np.isnan(np.asarray(b, float))])
    if len(a) == 0 or len(b) == 0:
        return float("nan"), float("nan")
    grid = np.concatenate([a, b])
    d = float(
        np.max(np.abs(np.searchsorted(a, grid, "right") / len(a)
                      - np.searchsorted(b, grid, "right") / len(b)))
    )  # fmt: skip
    na, nb = float(n_a or len(a)), float(n_b or len(b))
    en = np.sqrt(na * nb / (na + nb))
    return d, _kolmogorov_q((en + 0.12 + 0.11 / en) * d)


def split_shift(
    ref: pd.DataFrame,
    other: pd.DataFrame,
    cols: Sequence[str] | None = None,
    n_eff: Mapping[str, tuple[float, float]] | None = None,
) -> pd.DataFrame:
    """Drift of each numeric column from `ref` (train) to `other` (test).

    Columns: n_ref, n_autre, moy_ref, moy_autre, `ecart_std` (mean gap in std of ref), `ks`
    (D, 0: same distribution, 1: disjoint) and `p` (with the effective sizes of `n_eff` when
    given for that column). A small p with a small D is a large sample, not a real drift:
    read D first."""
    if cols is None:
        cols = [c for c in ref.columns if c in other.columns and is_numeric(ref[c])]
    rows = {}
    for c in cols:
        a, b = ref[c].dropna().astype(float), other[c].dropna().astype(float)
        if a.empty or b.empty:
            continue
        sa = a.std()
        d, p = ks_2samp(a, b, *(n_eff or {}).get(c, (None, None)))
        rows[c] = {
            "n_ref": int(len(a)),
            "n_autre": int(len(b)),
            "moy_ref": float(a.mean()),
            "moy_autre": float(b.mean()),
            "ecart_std": float((b.mean() - a.mean()) / sa) if sa > 0 else float("nan"),
            "ks": d,
            "p": p,
        }
    return pd.DataFrame(rows).T


def is_numeric(s: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s)
