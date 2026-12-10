"""How much a change moved a metric: the mean difference with a bootstrap 95% CI.

:func:`~bencher.report_export.compare_results` attaches one :func:`change_between`
record to each compared metric, under the ``change`` key. The record is separate
from the metric's threshold ``verdict``; it says whether the data support a
change at all.

* **Paired** (``"paired_bootstrap"``): over the input points both sides swept, each
  point is reduced to its mean over repeats and the per-point difference
  (candidate - baseline) is bootstrapped. Pairing removes the spread that comes
  from the sweep itself.
* **Unpaired** (``"bootstrap"``): with no swept input, or one shared input point,
  the samples are repeats, and the difference of the two means is bootstrapped,
  each side resampled on its own.

The CI is the 2.5th to 97.5th percentile of :data:`RESAMPLES` bootstrap means drawn
with a fixed seed, so the same data give the same record every time.

``stat_verdict`` reads the CI against 0 and against an equivalence margin of
``±equivalence_percent`` of the baseline mean (the comparison's
``regression_percentage``, 10% by default):

* ``"equivalent within ±X%"`` -- the whole CI lies inside the margin (a TOST-style
  equivalence test), even when it excludes 0: the change is too small to matter.
* ``"improved"`` / ``"regressed"`` -- the CI excludes 0, in the result variable's
  better / worse direction; ``"increased"`` / ``"decreased"`` for a variable with
  no direction.
* ``"no significant change"`` -- the CI holds 0 and reaches past the margin.
* ``"too few samples"`` -- fewer than :data:`MIN_SAMPLES` finite points (paired)
  or samples on a side (unpaired): no CI is given.
* ``"not comparable"`` -- the sides swept different inputs or share no input point;
  ``reason`` says which.

``_cell_changes`` gives each input cell with a candidate sample its own record: the change of the
cell mean with a t interval at the family-wise level that regression detection uses
for the cells (``1 - 0.05/m`` over the ``m`` cells, Bonferroni), and the cell's
verdict by the same rule. So the interval a reader sees is the one behind the
verdict.

Numpy only, so it works on a light install.
"""

from __future__ import annotations

import math
import warnings
from functools import lru_cache
from statistics import NormalDist
from typing import TYPE_CHECKING

import numpy as np

from bencher.verdict import CHANGED_SIZE_NOT_CLEAR

if TYPE_CHECKING:
    import xarray as xr

CI_LEVEL = 0.95
RESAMPLES = 10_000
# A CI needs at least this many finite points (paired) or samples per side (unpaired).
MIN_SAMPLES = 2
SEED = 20_261_016

IMPROVED = "improved"
REGRESSED = "regressed"
INCREASED = "increased"
DECREASED = "decreased"
NO_SIGNIFICANT_CHANGE = "no significant change"
EQUIVALENT = "equivalent within"
TOO_FEW_SAMPLES = "too few samples"
NOT_COMPARABLE = "not comparable"

# Index arrays above this many entries are drawn in chunks, to bound memory.
_CHUNK_ENTRIES = 2_000_000


def _finite(values: np.ndarray) -> np.ndarray:
    values = np.asarray(values, dtype=float).ravel()
    return values[np.isfinite(values)]


def _bootstrap_means(rng: np.random.Generator, values: np.ndarray) -> np.ndarray:
    """:data:`RESAMPLES` means of *values* resampled with replacement."""
    out = np.empty(RESAMPLES)
    chunk = max(1, _CHUNK_ENTRIES // len(values))
    for start in range(0, RESAMPLES, chunk):
        stop = min(RESAMPLES, start + chunk)
        idx = rng.integers(0, len(values), size=(stop - start, len(values)))
        out[start:stop] = values[idx].mean(axis=1)
    return out


def _percentile_ci(diffs: np.ndarray) -> tuple[float, float]:
    tail = (1.0 - CI_LEVEL) / 2.0 * 100.0
    low, high = np.percentile(diffs, [tail, 100.0 - tail])
    return float(low), float(high)


def stat_verdict(
    ci_low: float, ci_high: float, baseline_mean: float, direction: str, margin_percent: float
) -> str:
    """Read a CI of (candidate - baseline) against 0 and the equivalence margin."""
    margin = abs(baseline_mean) * margin_percent / 100.0
    if margin > 0 and -margin <= ci_low and ci_high <= margin:
        return f"{EQUIVALENT} ±{margin_percent:g}%"
    if ci_low <= 0.0 <= ci_high:
        return NO_SIGNIFICANT_CHANGE
    rose = ci_low > 0.0
    if direction == "minimize":
        return REGRESSED if rose else IMPROVED
    if direction == "maximize":
        return IMPROVED if rose else REGRESSED
    return INCREASED if rose else DECREASED


# Above this many degrees of freedom the Cornish-Fisher series is exact to 4 digits.
_T_SERIES_DF = 300


def _t_central_mass(theta: float, df: int) -> float:
    """``P(|T| < sqrt(df) * tan(theta))`` for Student's t with integer *df*.

    The closed form for integer degrees of freedom (Abramowitz and Stegun 26.7.3-4).
    """
    c2, s, c = math.cos(theta) ** 2, math.sin(theta), math.cos(theta)
    term = total = 1.0
    if df % 2:
        if df == 1:
            return 2.0 * theta / math.pi
        for k in range(1, (df - 1) // 2):
            term *= 2 * k / (2 * k + 1) * c2
            total += term
        return 2.0 / math.pi * (theta + s * c * total)
    for k in range(1, df // 2):
        term *= (2 * k - 1) / (2 * k) * c2
        total += term
    return s * total


@lru_cache(maxsize=256)
def _t_quantile(p: float, df: float) -> float:
    """The *p* quantile (``p > 0.5``) of Student's t, with *df* rounded down.

    The standard library only, so it works on a light install. Rounding
    *df* down widens the interval, which errs on the side of fewer alarms.
    """
    df = max(1, int(df))
    if df > _T_SERIES_DF:
        z = NormalDist().inv_cdf(p)
        return (
            z
            + (z**3 + z) / (4 * df)
            + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * df**2)
            + (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / (384 * df**3)
        )
    target = 2.0 * p - 1.0
    low, high = 0.0, math.pi / 2.0
    for _ in range(80):
        mid = (low + high) / 2.0
        if _t_central_mass(mid, df) < target:
            low = mid
        else:
            high = mid
    return math.sqrt(df) * math.tan((low + high) / 2.0)


def _welch_interval(
    before: np.ndarray, after: np.ndarray, alpha: float
) -> tuple[float, float, float] | None:
    """``mean(after) - mean(before)`` with its two-sided ``1 - alpha`` Welch t interval.

    The degrees of freedom are Hsu's ``min(na, nb) - 1``, not the Welch-Satterthwaite
    estimate. At the far tail that a Bonferroni level asks for, with few samples on a
    side, the Satterthwaite estimate gives too many false alarms (about 3.5 times the
    stated rate at 3 against 9 samples and a 1 - 0.05/400 level); Hsu's rule keeps
    the rate at or under the stated level for any ratio of the two variances.

    A side with one finite sample borrows the other side's spread. Returns ``None``
    when neither side has two finite samples (no estimate of the noise), or a side
    has none.
    """
    before, after = _finite(before), _finite(after)
    nb, na = len(before), len(after)
    if nb == 0 or na == 0 or max(nb, na) < MIN_SAMPLES:
        return None
    diff = float(after.mean() - before.mean())
    if na < MIN_SAMPLES or nb < MIN_SAMPLES:
        spread = before if na < MIN_SAMPLES else after  # the side with 2+ samples
        se2 = float(spread.var(ddof=1)) * (1.0 / na + 1.0 / nb)
        df = len(spread) - 1
    else:
        se2 = float(after.var(ddof=1)) / na + float(before.var(ddof=1)) / nb
        df = min(na, nb) - 1
    half = _t_quantile(1.0 - alpha / 2.0, df) * math.sqrt(se2)
    return diff, diff - half, diff + half


# History runs that hold a cell before the noise between runs can be estimated.
MIN_RUNS_FOR_RUN_NOISE = 3
# The noise behind a cell's interval, as its text says it.
REPEAT_NOISE_ONLY = "repeat noise only"
RUN_NOISE = "the larger of repeat noise and run-to-run noise"


def _cell_change_interval(
    history_runs: list[np.ndarray], current: np.ndarray, alpha: float
) -> tuple[float, float, float, str] | None:
    """The change of one cell's mean with its two-sided ``1 - alpha`` interval.

    *history_runs* holds the cell's samples in each earlier run; a run that did not
    measure the cell is left out. The interval is the Welch interval of the current
    samples against all history samples (:func:`_welch_interval`: the repeat noise).
    With :data:`MIN_RUNS_FOR_RUN_NOISE` or more runs that hold the cell, it is widened
    to the t interval of the current run mean against the mean of the run means,
    ``t(1 - alpha/2, k - 1) * s_runs * sqrt(1 + 1/k)``, when that is wider: an offset
    between runs (warm-up, machine load) then counts as noise. Returns
    ``(change, low, high, noise)``, with *noise* :data:`REPEAT_NOISE_ONLY` or
    :data:`RUN_NOISE`, or ``None`` when there is no estimate of the noise.
    """
    runs = [r for r in (_finite(r) for r in history_runs) if len(r)]
    before = np.concatenate(runs) if runs else np.array([])
    interval = _welch_interval(before, current, alpha)
    if interval is None:
        return None
    diff, low, high = interval
    if len(runs) < MIN_RUNS_FOR_RUN_NOISE:
        return diff, low, high, REPEAT_NOISE_ONLY
    run_means = np.array([float(r.mean()) for r in runs])
    k = len(run_means)
    between = (
        _t_quantile(1.0 - alpha / 2.0, k - 1)
        * float(run_means.std(ddof=1))
        * math.sqrt(1.0 + 1.0 / k)
    )
    half = max(high - diff, between)
    return diff, diff - half, diff + half, RUN_NOISE


def _mean_interval(values: np.ndarray, alpha: float) -> tuple[float, float, float] | None:
    """``mean(values)`` with its two-sided ``1 - alpha`` t interval, or ``None`` below 2."""
    values = _finite(values)
    n = len(values)
    if n < MIN_SAMPLES:
        return None
    mean = float(values.mean())
    half = _t_quantile(1.0 - alpha / 2.0, n - 1) * float(values.std(ddof=1)) / math.sqrt(n)
    return mean, mean - half, mean + half


def _record(
    *,
    method: str | None,
    n: int,
    n_baseline: int,
    n_candidate: int,
    mean_diff: float | None,
    ci: tuple[float, float] | None,
    verdict: str,
    margin_percent: float,
    reason: str | None = None,
) -> dict:
    record = {
        "mean_diff": mean_diff,
        "ci_low": None if ci is None else ci[0],
        "ci_high": None if ci is None else ci[1],
        "ci_level": CI_LEVEL,
        "method": method,
        "n": n,
        "n_baseline": n_baseline,
        "n_candidate": n_candidate,
        "resamples": RESAMPLES if ci is not None else 0,
        "equivalence_percent": margin_percent,
        "stat_verdict": verdict,
    }
    if reason is not None:
        record["reason"] = reason
    return record


def paired_change(
    before: np.ndarray, after: np.ndarray, direction: str, margin_percent: float
) -> dict:
    """Bootstrap the mean of per-point differences ``after - before``.

    *before* and *after* hold one value per input point, in the same order; a point
    that is non-finite on either side is dropped.
    """
    before = np.asarray(before, dtype=float).ravel()
    after = np.asarray(after, dtype=float).ravel()
    keep = np.isfinite(before) & np.isfinite(after)
    before, after = before[keep], after[keep]
    n = len(before)
    diffs = after - before
    mean_diff = float(diffs.mean()) if n else None
    if n < MIN_SAMPLES:
        return _record(
            method="paired_bootstrap",
            n=n,
            n_baseline=n,
            n_candidate=n,
            mean_diff=mean_diff,
            ci=None,
            verdict=TOO_FEW_SAMPLES,
            margin_percent=margin_percent,
        )
    ci = _percentile_ci(_bootstrap_means(np.random.default_rng(SEED), diffs))
    return _record(
        method="paired_bootstrap",
        n=n,
        n_baseline=n,
        n_candidate=n,
        mean_diff=mean_diff,
        ci=ci,
        verdict=stat_verdict(*ci, float(before.mean()), direction, margin_percent),
        margin_percent=margin_percent,
    )


def unpaired_change(
    before: np.ndarray, after: np.ndarray, direction: str, margin_percent: float
) -> dict:
    """Bootstrap ``mean(after) - mean(before)``, each side resampled on its own.

    Non-finite samples are dropped; ``n`` is the smaller side's count.
    """
    before, after = _finite(before), _finite(after)
    n = min(len(before), len(after))
    mean_diff = float(after.mean() - before.mean()) if n else None
    if n < MIN_SAMPLES:
        return _record(
            method="bootstrap",
            n=n,
            n_baseline=len(before),
            n_candidate=len(after),
            mean_diff=mean_diff,
            ci=None,
            verdict=TOO_FEW_SAMPLES,
            margin_percent=margin_percent,
        )
    rng = np.random.default_rng(SEED)
    base_means = _bootstrap_means(rng, before)
    cand_means = _bootstrap_means(rng, after)
    ci = _percentile_ci(cand_means - base_means)
    return _record(
        method="bootstrap",
        n=n,
        n_baseline=len(before),
        n_candidate=len(after),
        mean_diff=mean_diff,
        ci=ci,
        verdict=stat_verdict(*ci, float(before.mean()), direction, margin_percent),
        margin_percent=margin_percent,
    )


def _points(da: xr.DataArray) -> xr.DataArray:
    """One value per input point: the mean over repeats."""
    if "repeat" in da.dims:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            da = da.mean(dim="repeat", skipna=True)
    return da


def not_comparable(reason: str, margin_percent: float) -> dict:
    """A record with no estimate, saying why there is none."""
    return _record(
        method=None,
        n=0,
        n_baseline=0,
        n_candidate=0,
        mean_diff=None,
        ci=None,
        verdict=NOT_COMPARABLE,
        margin_percent=margin_percent,
        reason=reason,
    )


def change_between(
    base: xr.DataArray, cand: xr.DataArray, direction: str, margin_percent: float
) -> dict:
    """The ``change`` record for one metric: paired over the shared input points.

    A swept input on both sides is aligned on its values; one on a single side must
    hold one value, and is dropped. One shared point compares the repeats there.
    """
    import xarray as xr

    base, cand = base.astype(float), cand.astype(float)
    base_dims, cand_dims = set(base.dims) - {"repeat"}, set(cand.dims) - {"repeat"}
    base_only, cand_only = base_dims - cand_dims, cand_dims - base_dims
    if any(base.sizes[d] > 1 for d in base_only) or any(cand.sizes[d] > 1 for d in cand_only):
        return not_comparable("the sides swept different inputs", margin_percent)
    base = base.isel(dict.fromkeys(base_only, 0), drop=True)
    cand = cand.isel(dict.fromkeys(cand_only, 0), drop=True)
    base, cand = xr.align(base, cand, join="inner", exclude=["repeat"])
    base_points, cand_points = _points(base), _points(cand)
    if base_points.size == 0:
        return not_comparable("the sides share no swept input point", margin_percent)
    if base_points.size == 1:
        return unpaired_change(base.values, cand.values, direction, margin_percent)
    cand_points = cand_points.transpose(*base_points.dims)
    return paired_change(base_points.values, cand_points.values, direction, margin_percent)


_NOT_JUDGED = "not judged"
# The family-wise false-alarm rate of the per-cell check; regression detection uses it too.
_CELL_ALPHA = 0.05


def _cell_verdict(
    diff: float, low: float, high: float, baseline_mean: float, direction: str, margin: float
) -> str:
    """A cell's verdict: the move clears the margin and its interval clears 0, on one side.

    The same rule regression detection applies to a cell: the change of the cell mean
    must pass the margin (*margin* percent of the baseline mean; a baseline mean of 0
    gives a margin of 0, so the absolute change counts), and the whole interval must
    lie on that side of 0. An interval that clears 0 while the mean does not pass the
    margin, but the interval reaches past it, reads :data:`CHANGED_SIZE_NOT_CLEAR`.
    """
    rose = diff > 0
    if (rose and low <= 0.0) or (not rose and high >= 0.0):
        return "unchanged"
    size = margin * abs(baseline_mean) / 100.0
    if not abs(diff) > size:
        far = high if rose else -low
        return CHANGED_SIZE_NOT_CLEAR if far > size else "unchanged"
    if direction == "minimize":
        return REGRESSED if rose else IMPROVED
    if direction == "maximize":
        return IMPROVED if rose else REGRESSED
    return INCREASED if rose else DECREASED


def _cell_changes(
    base: xr.DataArray, cand: xr.DataArray, direction: str, margin_percent: float
) -> list[dict]:
    """One record for each input cell with a candidate sample: the change, its CI and n.

    Each record has ``inputs`` (the cell's input values), ``n_baseline`` and
    ``n_candidate`` (finite repeats), ``baseline_mean``, ``mean_diff`` (candidate -
    baseline), ``change_percent``, ``ci_low``/``ci_high`` (the change, at level
    ``ci_level``), ``noise`` (the noise behind the interval: ``"repeat noise only"``,
    as one run on each side has no estimate of the noise between runs; ``None`` with no
    CI) and ``verdict``: ``"regressed"``, ``"improved"`` (or
    ``"increased"``/``"decreased"`` with no direction), ``"changed, size not clear"``
    (the interval clears 0 and reaches past the margin, the mean does not pass it),
    ``"unchanged"``, or ``"not judged"`` when there is no estimate of the noise (one
    sample on each side, or none on the baseline side), so there is no CI.

    ``ci_level`` is ``1 - 0.05/m``, with ``m`` the cells that have a candidate
    sample, and the interval is a t interval with Hsu's degrees of freedom: the
    level and the interval of regression detection's check for each cell. Empty
    when the sides swept different inputs, or there is fewer than 2 cells.
    """
    base, cand = base.astype(float), cand.astype(float)
    base_dims, cand_dims = set(base.dims) - {"repeat"}, set(cand.dims) - {"repeat"}
    base_only, cand_only = base_dims - cand_dims, cand_dims - base_dims
    if any(base.sizes[d] > 1 for d in base_only) or any(cand.sizes[d] > 1 for d in cand_only):
        return []
    base = base.isel(dict.fromkeys(base_only, 0), drop=True)
    cand = cand.isel(dict.fromkeys(cand_only, 0), drop=True)
    dims = [d for d in cand.dims if d != "repeat"]
    if not dims:
        return []
    if "repeat" not in cand.dims:
        cand = cand.expand_dims("repeat", axis=-1)
    if "repeat" not in base.dims:
        base = base.expand_dims("repeat", axis=-1)
    cand_values = np.asarray(cand.transpose(*dims, "repeat").values).reshape(
        -1, cand.sizes["repeat"]
    )
    n_cells = int(np.isfinite(cand_values).any(axis=1).sum())
    if n_cells < MIN_SAMPLES:
        return []
    alpha = _CELL_ALPHA / n_cells

    import xarray as xr

    # Every cell with a candidate sample counts in m, so each one gets a record; a
    # cell the baseline lacks has no baseline sample and is not judged.
    base, cand = xr.align(base, cand, join="right", exclude=["repeat"])
    stacked_base = base.transpose(*dims, "repeat").stack(_cell=dims)
    stacked_cand = cand.transpose(*dims, "repeat").stack(_cell=dims)
    index = stacked_cand.indexes["_cell"]
    out = []
    for i in range(stacked_cand.sizes["_cell"]):
        after = _finite(np.asarray(stacked_cand.isel(_cell=i).values))
        if len(after) == 0:
            continue
        before = _finite(np.asarray(stacked_base.isel(_cell=i).values))
        key = index[i] if isinstance(index[i], tuple) else (index[i],)
        inputs = {
            d: (v.item() if hasattr(v, "item") else v) for d, v in zip(dims, key, strict=True)
        }
        base_mean = float(before.mean()) if len(before) else None
        mean_diff = None if base_mean is None else float(after.mean()) - base_mean
        record = {
            "inputs": inputs,
            "n_baseline": len(before),
            "n_candidate": len(after),
            "baseline_mean": base_mean,
            "mean_diff": mean_diff,
            "change_percent": None,
            "ci_low": None,
            "ci_high": None,
            "ci_level": 1.0 - alpha,
            "noise": None,
            "verdict": _NOT_JUDGED,
        }
        if base_mean and mean_diff is not None:
            record["change_percent"] = 100.0 * mean_diff / abs(base_mean)
        # Compare has one run on each side: the interval is the repeat noise only.
        interval = _cell_change_interval([before], after, alpha) if len(before) else None
        if interval is not None:
            diff, low, high, noise = interval
            record.update(
                ci_low=low,
                ci_high=high,
                noise=noise,
                verdict=_cell_verdict(diff, low, high, base_mean, direction, margin_percent),
            )
        out.append(record)
    return out
