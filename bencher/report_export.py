"""Machine-readable export of benchmark results for agents and CI.

Bencher already *computes* per-metric verdicts, optimal values, and regression
deltas during collection — but historically only emitted them as HTML, pickle,
or human-prose markdown. This module turns those already-computed values into a
stable JSON contract so an automated workflow can read ground truth instead of
scraping logs or parsing rendered reports.

Two artifacts:

* :func:`result_to_dict` / :func:`result_to_json` — a single run's metrics +
  regression verdicts + provenance (``result.json``).
* :func:`compare_results` — an A/B diff between two independently-collected
  results (``comparison.json``). It reuses the over-time
  :func:`~bencher.regression.detect_regressions` path verbatim by stacking the
  two results on a synthetic 2-point ``over_time`` axis, so the A/B verdict
  shares identical direction/threshold semantics with the normal pipeline.

The contracts carry ``schema_version`` so downstream consumers can pin to a
shape. It counts breaking changes only: an added key (such as ``claim`` on a
metric whose result variable declares one, or ``claims`` and ``unpaired`` on a
comparison) leaves it alone, so a reader must tolerate keys it does not know.
"""

from __future__ import annotations

import enum
import json
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from bencher.change_stats import (
    _CELL_ALPHA,
    _NOT_JUDGED,
    IMPROVED,
    MIN_SAMPLES,
    NOT_COMPARABLE,
    REGRESSED,
    _cell_changes,
    _welch_interval,
    change_between,
    not_comparable,
)
from bencher.claims import evaluate_claim, outcome_to_dict
from bencher.history import (
    _concat_keep_dim_coords,
    _grid_against_points,
    _keep_shared_points,
    _points_only_one_side_holds,
)
from bencher.regression import (
    _finite_or_none,
    detect_regressions,
)
from bencher.variables.results import SCALAR_RESULT_TYPES, OptDir

# Re-exported: these lived here before bencher.verdict split them out.
from bencher.verdict import _CHANGED_SIZE_NOT_CLEAR, _cell_label, _finite_value, _verdict

if TYPE_CHECKING:
    import param
    import xarray as xr

    from bencher.bench_cfg import BenchRunCfg
    from bencher.regression import RegressionResult
    from bencher.results.bench_result import BenchResult

SCHEMA_VERSION = 1


def _provenance(bench_res: BenchResult) -> dict:
    """Best-effort provenance for a result (time-event label if recorded)."""
    cfg = bench_res.bench_cfg
    prov: dict = {}
    execution = getattr(cfg, "execution", None)
    if execution is not None:
        prov.update(execution.to_dict())
    time_event = getattr(cfg, "time_event", None)
    if time_event:
        prov["time_event"] = time_event
    return prov


def _metric_entry(bench_res: BenchResult, rv: param.Parameter) -> dict:
    """Per-metric summary: identity + optimal value/inputs when computable."""
    entry: dict = {
        "variable": rv.name,
        "units": getattr(rv, "units", None),
        "direction": rv.direction.value if hasattr(rv, "direction") else OptDir.none.value,
    }
    # Optimal value/inputs can fail for degenerate datasets (empty, all-NaN,
    # ties spanning multiple coords). Treat as best-effort — never fatal.
    try:
        opt_indices = bench_res.get_optimal_value_indices(rv)
        entry["optimal_value"] = _finite_or_none(float(np.asarray(opt_indices.values).ravel()[0]))
        entry["optimal_inputs"] = {
            iv.name: _coord_scalar(opt_indices.coords[iv.name].values)
            for iv in bench_res.bench_cfg.input_vars
            if iv.name in opt_indices.coords
        }
    except (ValueError, IndexError, KeyError, TypeError):
        entry["optimal_value"] = None
        entry["optimal_inputs"] = {}
    # This run's samples only, not an accumulated over_time history.
    da = _snapshot_ds(bench_res)[rv.name]
    precision = _metric_precision(da)
    if precision is not None:
        entry["precision"] = precision
    claim = getattr(rv, "claim", None)
    if claim is not None:
        entry["claim"] = {"claim": str(claim), **outcome_to_dict(evaluate_claim(claim, da))}
    return entry


def _metric_precision(da: xr.DataArray) -> dict | None:
    """What one run's design can tell from repeat noise in each cell of the input grid.

    A cell is one point of the grid; its samples lie along ``repeat``. For each cell
    with :data:`~bencher.change_stats.MIN_SAMPLES` or more finite samples the
    half-width is that of the two-sided Welch t interval of the change in the cell
    mean against a rerun with the same ``n`` and spread
    (:func:`~bencher.change_stats._welch_interval`, the interval that regression
    detection and compare use): ``t(1 - alpha / (2 k), n - 1) * s * sqrt(2 / n)``. It
    counts only the noise between repeats in this run: an offset between runs
    (warm-up, machine load) is not in it. The level is Bonferroni over the ``k`` cells
    that hold a sample. A cell with fewer samples has no estimate of its noise: it is
    not judged and has no half-width. ``missing_samples`` counts the samples of the
    measured cells that hold no finite value (a failed sample or a NaN result); a
    cell with no sample at all was not run and adds none. Returns ``None`` when *da*
    has no ``repeat`` dimension.
    """
    if "repeat" not in da.dims:
        return None
    cell_dims = [d for d in da.dims if d != "repeat"]
    values = np.asarray(da.transpose(*cell_dims, "repeat").values, dtype=float)
    values = values.reshape(-1, values.shape[-1])
    finite = np.isfinite(values)
    counts = finite.sum(axis=1)
    cells = int((counts > 0).sum())
    alpha = _CELL_ALPHA / max(cells, 1)
    judged = []
    for index, (row, ok) in enumerate(zip(values, finite, strict=True)):
        n = int(ok.sum())
        if n < MIN_SAMPLES:
            continue
        # Scaled so that the squares in std() do not overflow for samples near 1e200.
        scale = float(np.abs(row[ok]).max()) or 1.0
        samples = row[ok] / scale
        # The interval of the change against a rerun with the same n and spread.
        interval = _welch_interval(samples, samples, alpha)
        if interval is None:  # pragma: no cover - n >= MIN_SAMPLES gives an interval
            continue
        half = (interval[2] - interval[0]) * scale
        mean = float(samples.mean()) * scale
        # A mean inside its own half-width is zero within the noise: a percent of it
        # says nothing (1e-12 +- 1 would print 1e14 %).
        percent = 100.0 * half / abs(mean) if abs(mean) > half else None
        judged.append((half, percent, n, index))
    occupied = counts[counts > 0]
    precision: dict = {
        "n_per_cell": int(occupied.min()) if cells else 0,
        "n_per_cell_max": int(occupied.max()) if cells else 0,
        "missing_samples": int((~finite[counts > 0]).sum()),
        "cells": cells,
        "cells_not_judged": cells - len(judged),
        "median_ci_half_width": None,
        "median_ci_half_width_percent": None,
        "worst_cell": None,
    }
    if not judged:
        return precision
    halves = [h for h, _, _, _ in judged]
    percents = [p for _, p, _, _ in judged if p is not None]
    precision["median_ci_half_width"] = _finite_or_none(float(np.median(halves)))
    # Percent only when every judged cell has a mean clear of 0, so the cells compare alike.
    by_percent = len(percents) == len(judged)
    if by_percent:
        precision["median_ci_half_width_percent"] = _finite_or_none(float(np.median(percents)))
    half, percent, n, index = max(judged, key=lambda j: (j[1] or 0.0) if by_percent else j[0])
    position = np.unravel_index(index, [da.sizes[d] for d in cell_dims]) if cell_dims else ()
    precision["worst_cell"] = {
        "inputs": {
            d: _coord_scalar(da[d].values[i])
            for d, i in zip(cell_dims, position, strict=True)
            if d in da.coords
        },
        "n": n,
        "ci_half_width": _finite_or_none(half),
        "ci_half_width_percent": None if percent is None else _finite_or_none(percent),
    }
    return precision


def _sig(value: float, digits: int) -> str:
    """*value* to *digits* significant digits, without an exponent (250, not 2.5e+02)."""
    return np.format_float_positional(
        value, precision=digits, unique=False, fractional=False, trim="-"
    )


def _precision_line(variable: str, precision: dict, units: str | None = None) -> str:
    """One line that says what the design can tell from noise in one cell."""
    n_low, n_high = precision["n_per_cell"], precision["n_per_cell_max"]
    n_text = f"{n_low}" if n_low == n_high else f"{n_low} to {n_high}"
    plural = "" if n_high == 1 else "s"
    cells = f"{precision['cells']} cell" + ("" if precision["cells"] == 1 else "s")
    lead = f"{variable}: {n_text} sample{plural} per cell, {cells}"
    worst = precision["worst_cell"]
    if worst is None:
        return (
            f"{lead}; with fewer than 2 samples a cell has no estimate of its noise, "
            "so a change in one cell cannot be judged"
        )
    # One form at any number of repeats: the half-width in the metric's units, then
    # the percent of the mean when every judged cell has a mean clear of 0.
    unit = f" {units}" if units else ""

    def half_text(half: float | None) -> str:
        # None is a half-width past the float range (a spread near the float max).
        return f"±{'inf' if half is None else _sig(half, 3)}{unit}"

    typical = half_text(precision["median_ci_half_width"])
    worst_text = half_text(worst["ci_half_width"])
    if precision["median_ci_half_width_percent"] is not None:
        typical += f" or ±{_sig(precision['median_ci_half_width_percent'], 2)}%"
        worst_text += f" or ±{_sig(worst['ci_half_width_percent'], 2)}%"
    where = _cell_label(worst["inputs"])
    # The half-width is the bound of the interval: a true change of that size clears
    # it about half the time, and a change of twice that size almost every time.
    line = (
        f"{lead}; in the median cell a change under about {typical} cannot be told from "
        "repeat noise; plan for about twice that to find a change "
        f"(worst cell {worst_text}"
        + (f" at {where}" if where else "")
        + f"; 95% Welch t interval, Bonferroni over {cells}; "
        "repeat noise only, an offset between runs adds to this)"
    )
    if skipped := precision["cells_not_judged"]:
        line += (
            "; 1 cell with fewer than 2 samples is not judged"
            if skipped == 1
            else f"; {skipped} cells with fewer than 2 samples are not judged"
        )
    return line


def _coord_scalar(values: np.ndarray) -> Any:
    """Coerce an optimal-input coordinate to a JSON-safe scalar."""
    arr = np.asarray(values).ravel()
    if arr.size == 0:
        return None
    val = arr[0] if arr.size == 1 else arr[-1]
    item = val.item() if hasattr(val, "item") else val
    if isinstance(item, float):
        return _finite_or_none(item)
    return item


def series_for_var(ds: xr.Dataset, var_name: str) -> list[dict]:
    """Per-time-event mean/std/n for a scalar result var across the over_time axis.

    Reduces over every dim except ``over_time`` (the sweep inputs + ``repeat``)
    with NaN-aware reductions, mirroring the history reduction used elsewhere.
    The ``over_time`` coordinate labels can carry embedded newlines (long labels
    are wrapped in place), so strip them back to single-line strings.

    Returns one ``{time_event, mean, std, n}`` record per over-time event, with
    ``mean``/``std`` coerced finite-or-None so the output stays strict-JSON safe.
    """
    da = ds[var_name]
    reduce_dims = [d for d in da.dims if d != "over_time"]
    with warnings.catch_warnings():
        # An all-NaN event (a metric never recorded that run) legitimately
        # reduces to NaN -> None below; numpy's empty-slice warning is noise.
        warnings.simplefilter("ignore", RuntimeWarning)
        mean = da.mean(dim=reduce_dims, skipna=True).values
        std = da.std(dim=reduce_dims, skipna=True).values
    n = da.notnull().sum(dim=reduce_dims).values
    labels = [str(t).replace("\n", " ") for t in ds["over_time"].values]
    return [
        {
            "time_event": labels[i],
            "mean": _finite_or_none(float(mean[i])),
            "std": _finite_or_none(float(std[i])),
            "n": int(n[i]),
        }
        for i in range(len(labels))
    ]


def result_to_dict(bench_res: BenchResult, *, include_series: bool = False) -> dict:
    """Build the stable, JSON-serializable contract for a single result.

    Args:
        bench_res: A collected :class:`BenchResult` (e.g. from
            ``plot_sweep(auto_plot=False)`` / :meth:`Bench.collect`).
        include_series: When True and the result carries an ``over_time`` axis,
            attach a per-time-event ``series`` (:func:`series_for_var`) to each
            scalar metric — the trend behind the regression verdict, for callers
            that render sparklines. Off by default so the base contract stays
            byte-stable.

    Returns:
        A dict with ``schema_version``, ``bench_name``, ``provenance``,
        ``input_vars``, ``over_time``, ``metrics``, and ``regressions``. A metric
        whose result variable declares a claim (``ResultFloat(claim="< 0.7")``)
        carries ``claim``: the claim text, ``holds`` (None when nothing was
        recorded), the worst sample's ``worst_value`` and ``worst_inputs``, and
        the number of ``samples`` judged. When the file that defines the
        benchmark is known, ``source`` holds its ``hash`` and repo-relative
        ``path`` (:mod:`bencher.source_link`).
    """
    cfg = bench_res.bench_cfg
    scalar_vars = [rv for rv in cfg.result_vars if isinstance(rv, SCALAR_RESULT_TYPES)]

    regressions = (
        bench_res.regression_report.to_dict()
        if getattr(bench_res, "regression_report", None) is not None
        else {"has_regressions": False, "has_blocking_regressions": False, "results": []}
    )

    metrics = [_metric_entry(bench_res, rv) for rv in scalar_vars]
    if include_series:
        ds = getattr(bench_res, "ds", None)
        if ds is not None and "over_time" in getattr(ds, "dims", ()):
            for metric in metrics:
                if metric["variable"] in ds:
                    metric["series"] = series_for_var(ds, metric["variable"])

    summary = {
        "schema_version": SCHEMA_VERSION,
        "bench_name": bench_res.identity.bench_name,
        "provenance": _provenance(bench_res),
        "input_vars": [
            {"name": iv.name, "units": getattr(iv, "units", None)} for iv in cfg.input_vars
        ],
        "over_time": bool(getattr(cfg, "over_time", False)),
        "metrics": metrics,
        "regressions": regressions,
    }
    source = getattr(cfg, "source", None)
    if source is not None:
        summary["source"] = source.to_dict()
    return summary


def result_to_json(
    bench_res: BenchResult, path: str | Path, *, indent: int = 2, include_series: bool = False
) -> Path:
    """Write :func:`result_to_dict` for *bench_res* to *path* as JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(result_to_dict(bench_res, include_series=include_series), indent=indent),
        encoding="utf-8",
    )
    return path


def _snapshot_ds(bench_res: BenchResult) -> xr.Dataset:
    """Return a single-snapshot dataset (collapse a pre-existing over_time axis)."""
    ds = bench_res.ds
    if "over_time" in ds.dims:
        ds = ds.isel(over_time=-1, drop=True)
    return ds


def _margin(reg: RegressionResult, run_cfg: BenchRunCfg) -> float:
    """The equivalence margin in percent: the metric's own percentage threshold, or the run's."""
    margin = _finite_value(reg.threshold) if reg.method == "percentage" else None
    return float(run_cfg.regression_percentage) if margin is None else margin


def _cells(
    reg: RegressionResult,
    base_ds: xr.Dataset,
    cand_ds: xr.Dataset,
    run_cfg: BenchRunCfg,
    regressed_cells: list[dict],
    unclear_cells: list[dict],
) -> list[dict]:
    """The metric's ``cells``: ``_cell_changes``, with the cells detection flagged.

    Regression detection decides which cells regressed (it runs the metric's own
    method). A cell it did not flag never reads ``regressed`` here, so the cells
    shown always agree with the metric's verdict. A cell detection lists as
    ``size_unclear`` reads ``changed, size not clear``.
    """
    if reg.variable not in base_ds or reg.variable not in cand_ds:
        return []
    cells = _cell_changes(
        base_ds[reg.variable], cand_ds[reg.variable], reg.direction, _margin(reg, run_cfg)
    )
    for cell in cells:
        # Detection keeps an input that one side swept at one value; the cell drops it.
        def flagged(found: list[dict], cell: dict = cell) -> bool:
            return any(all(r.get(k) == v for k, v in cell["inputs"].items()) for r in found)

        if flagged(regressed_cells):
            cell["verdict"] = REGRESSED
        elif flagged(unclear_cells):
            cell["verdict"] = _CHANGED_SIZE_NOT_CLEAR
        elif cell["verdict"] == REGRESSED:
            cell["verdict"] = "unchanged"
    return cells


def _change(
    reg: RegressionResult, base_ds: xr.Dataset, cand_ds: xr.Dataset, run_cfg: BenchRunCfg
) -> dict:
    """The metric's ``change`` record: mean difference, bootstrap CI and stat verdict.

    The equivalence margin is the percent threshold the verdict uses: the
    metric's own when its method is ``percentage`` (an override can set it),
    else ``run_cfg.regression_percentage``.
    """
    margin = _margin(reg, run_cfg)
    if reg.variable not in base_ds or reg.variable not in cand_ds:
        return not_comparable("only one side measures it", margin)
    return change_between(base_ds[reg.variable], cand_ds[reg.variable], reg.direction, margin)


_NO_SHARED_POINT = "no shared point"
_GRID_AGAINST_POINTS = "a grid against a points list; sweep both sides the same way"


def _margin_of_run(run_cfg: BenchRunCfg) -> float:
    return float(run_cfg.regression_percentage)


def _not_comparable_metric(rv: Any, reason: str, margin: float) -> dict:
    """A metric with no verdict, because the sides share nothing to compare."""
    direction = getattr(rv, "direction", OptDir.none)
    return {
        "variable": rv.name,
        "baseline_value": None,
        "current_value": None,
        "change_percent": None,
        "direction": getattr(direction, "value", str(direction)),
        "method": None,
        "regressed": False,
        "verdict": NOT_COMPARABLE,
        "reason": reason,
        "change": not_comparable(reason, margin),
        "cells": [],
        "cells_total": 0,
        "cells_regressed": 0,
        "cells_improved": 0,
        "cells_size_unclear": 0,
        "cells_not_judged": 0,
    }


def compare_results(
    baseline: BenchResult, candidate: BenchResult, *, run_cfg: BenchRunCfg | None = None
) -> dict:
    """Diff two independently-collected results into an A/B comparison contract.

    Stacks *baseline* and *candidate* on a synthetic 2-point ``over_time`` axis
    (baseline first, candidate last) and runs the regular
    :func:`~bencher.regression.detect_regressions` over it, so the A/B verdict
    uses identical direction/threshold logic to the over-time path.

    Args:
        baseline: The reference result.
        candidate: The result being compared against the baseline.
        run_cfg: Optional :class:`BenchRunCfg` controlling the detector. When
            omitted, a percentage comparison (``regression_method='percentage'``)
            is used — the natural choice for a two-point A/B.

    A scalar metric that only one side has is listed in ``unpaired``: it has
    nothing on the other side to compare against. A claim on a metric the
    baseline does not have is still judged in ``claims``.

    Returns:
        A dict with ``schema_version``, ``baseline``/``candidate`` provenance,
        per-metric ``metrics`` (with a ``verdict`` and a ``change``), a ``summary`` count,
        ``claims`` and ``unpaired``. A metric whose candidate result variable
        declares a claim carries ``claim``: the claim text and its outcome on each
        of ``baseline`` and ``candidate`` (shaped as in :func:`result_to_dict`).

        ``claims`` has one entry for each claim the candidate's scalar result
        variables declare, in declaration order, whether or not the baseline has
        that metric: ``{"variable", "claim", "candidate", "baseline"}``. Each side
        is an outcome shaped as in :func:`result_to_dict`; ``baseline`` is
        ``None`` when the baseline does not measure the metric. For a metric in
        ``metrics`` that the baseline measures, the entry repeats that metric's
        ``claim``.

        ``verdict`` is ``regressed`` when the metric's mean over the grid regressed
        or any cell of the grid did (regression detection checks each cell); else
        ``changed, size not clear`` when a cell's interval clears 0 on the bad side and
        reaches past the margin while its mean does not pass it (not a regression: it never fails
        a run); else ``improved`` when the mean or any cell improved; else
        ``unchanged``. When the two sides swept points lists that share no point,
        the verdict is ``not comparable`` with ``reason: "no shared point"``; when
        one side is a grid and the other a points list over the same inputs, the
        reason says so.
        ``summary`` counts the metrics by verdict, with one key for each verdict.
        ``regressed`` is ``verdict == "regressed"``. ``cells`` has one record for
        each input cell with a candidate sample (a grid cell the baseline lacks is
        ``not judged``; a point only one side measured is left out, see
        ``unpaired``; empty with fewer than 2 cells): ``inputs``,
        ``n_baseline``, ``n_candidate``, ``baseline_mean``, ``mean_diff``,
        ``change_percent``, ``ci_low``/``ci_high`` at ``ci_level``, ``noise`` and
        ``verdict``. ``cells_total``, ``cells_regressed``, ``cells_improved``,
        ``cells_size_unclear`` and ``cells_not_judged`` count them.

        ``unpaired`` is ``{"candidate_only": [...], "baseline_only": [...]}``: the
        names of the scalar metrics that only one side declares. When the sides
        swept other points lists, the verdict, the intervals and the cells use only
        the points that both sides measured, and ``unpaired`` also has ``"points"``:
        ``{"baseline_only": [...], "candidate_only": [...]}``, the labels of the
        points that were left out.

        ``change`` on each metric estimates the move from the data alone (see
        :mod:`bencher.change_stats`): ``mean_diff`` (candidate - baseline), its
        bootstrap 95% CI ``ci_low``/``ci_high`` (``None`` when there are too few
        samples), ``ci_level``, ``method`` (``"paired_bootstrap"`` or
        ``"bootstrap"``), the counts ``n``/``n_baseline``/``n_candidate``,
        ``resamples``, ``equivalence_percent`` and ``stat_verdict``. It never
        changes ``verdict``, which still comes from the regression threshold.
        When only one side measures the metric, or the sides swept different
        inputs or share no swept input point, the record is "not comparable":
        ``method`` is ``None``, ``mean_diff`` and the CI are ``None``, the counts
        and ``resamples`` are 0, and a ``reason`` key (only this record has it)
        says why.

    Raises:
        ValueError: when the two results share no comparable scalar metric. The
            compare then fails (``bencher compare`` and ``bencher ab`` exit 1) and no
            claim is judged; the message names the metrics on each side.
    """
    base_names = [
        rv.name for rv in baseline.bench_cfg.result_vars if isinstance(rv, SCALAR_RESULT_TYPES)
    ]
    cand_scalar = [
        rv for rv in candidate.bench_cfg.result_vars if isinstance(rv, SCALAR_RESULT_TYPES)
    ]
    cand_names = {rv.name for rv in cand_scalar}
    shared = [rv for rv in cand_scalar if rv.name in base_names]
    candidate_only = [rv.name for rv in cand_scalar if rv.name not in base_names]
    baseline_only = [name for name in base_names if name not in cand_names]
    if not shared:
        raise ValueError(
            "compare_results: baseline and candidate share no comparable scalar result variables"
            f" (candidate only: {', '.join(candidate_only) or 'none'};"
            f" baseline only: {', '.join(baseline_only) or 'none'})"
        )

    if run_cfg is None:
        from bencher.bench_cfg import BenchRunCfg

        run_cfg = BenchRunCfg(regression_method="percentage")

    base_ds = _snapshot_ds(baseline)
    cand_ds = _snapshot_ds(candidate)
    names = [rv.name for rv in shared]
    left_out = _points_only_one_side_holds(base_ds, cand_ds, names)
    # One filter for detection, the cells and the change record: only the points that
    # both sides measured, so the count behind the family-wise level, the cells
    # judged and the intervals shown agree. Claims still see every point.
    base_pts, cand_pts, no_shared_point = _keep_shared_points(base_ds, cand_ds, names)
    apart_reason = _NO_SHARED_POINT if no_shared_point else None
    results: list[RegressionResult] = []
    if _grid_against_points(base_ds, cand_ds):
        # A grid and a points list cannot be stacked on one axis: no verdict.
        apart_reason = _GRID_AGAINST_POINTS
    if apart_reason is None:
        # Keep each point's input coords one-dimensional, so the detector sees the
        # points dims.
        combined = _concat_keep_dim_coords(base_pts, cand_pts)
        combined = combined.assign_coords(over_time=["baseline", "candidate"])
        # detect_regressions only inspects bench_cfg.result_vars; reuse candidate's.
        results = detect_regressions(combined, candidate.bench_cfg, run_cfg).results

    # The candidate declares what the change is meant to make true. Judging the
    # baseline by the same claim, where it has the metric, shows whether the
    # change made it true.
    claims = [
        {
            "variable": rv.name,
            "claim": str(rv.claim),
            "candidate": outcome_to_dict(evaluate_claim(rv.claim, cand_ds[rv.name])),
            "baseline": (
                outcome_to_dict(evaluate_claim(rv.claim, base_ds[rv.name]))
                if rv.name in base_names
                else None
            ),
        }
        for rv in cand_scalar
        if getattr(rv, "claim", None) is not None
    ]
    claim_of = {c["variable"]: c for c in claims if c["baseline"] is not None}
    metrics = []
    counts = {"improved": 0, "regressed": 0, _CHANGED_SIZE_NOT_CLEAR: 0, "unchanged": 0}
    regressed_cells: dict[str, list[dict]] = {}
    unclear_cells: dict[str, list[dict]] = {}
    for r in results:
        if r.cell is not None and r.regressed:
            regressed_cells.setdefault(r.variable, []).append(r.cell)
        elif r.cell is not None and r.size_unclear:
            unclear_cells.setdefault(r.variable, []).append(r.cell)
    for r in results:
        if r.cell is not None:  # one metric per variable; cells are details of it
            continue
        cells = _cells(
            r,
            base_pts,
            cand_pts,
            run_cfg,
            regressed_cells.get(r.variable, []),
            unclear_cells.get(r.variable, []),
        )
        cell_verdicts = [c["verdict"] for c in cells]
        verdict = _verdict(r.to_dict())
        if verdict == "regressed" or r.variable in regressed_cells:
            verdict = "regressed"
        elif _CHANGED_SIZE_NOT_CLEAR in cell_verdicts:
            verdict = _CHANGED_SIZE_NOT_CLEAR
        elif IMPROVED in cell_verdicts:
            verdict = "improved"
        counts[verdict] += 1
        metric = {
            "variable": r.variable,
            "baseline_value": _finite_or_none(r.baseline_value),
            "current_value": _finite_or_none(r.current_value),
            "change_percent": _finite_or_none(r.change_percent),
            "direction": r.direction,
            "method": r.method,
            "regressed": verdict == "regressed",
            "verdict": verdict,
            "change": _change(r, base_pts, cand_pts, run_cfg),
            "cells": cells,
            "cells_total": len(cells),
            "cells_regressed": cell_verdicts.count(REGRESSED),
            "cells_improved": cell_verdicts.count(IMPROVED),
            "cells_size_unclear": cell_verdicts.count(_CHANGED_SIZE_NOT_CLEAR),
            "cells_not_judged": cell_verdicts.count(_NOT_JUDGED),
        }
        if (claim := claim_of.get(r.variable)) is not None:
            metric["claim"] = {
                "claim": claim["claim"],
                "baseline": claim["baseline"],
                "candidate": claim["candidate"],
            }
        metrics.append(metric)
    if apart_reason is not None:
        # The sides measured other points, or one is a grid and the other a points
        # list: there is nothing to pair, so no verdict.
        for rv in shared:
            counts[NOT_COMPARABLE] = counts.get(NOT_COMPARABLE, 0) + 1
            metrics.append(_not_comparable_metric(rv, apart_reason, _margin_of_run(run_cfg)))

    unpaired: dict[str, Any] = {"candidate_only": candidate_only, "baseline_only": baseline_only}
    if left_out["baseline_only"] or left_out["candidate_only"]:
        unpaired["points"] = left_out
    return {
        "schema_version": SCHEMA_VERSION,
        "baseline": {
            "bench_name": baseline.bench_cfg.bench_name,
            "provenance": _provenance(baseline),
        },
        "candidate": {
            "bench_name": candidate.bench_cfg.bench_name,
            "provenance": _provenance(candidate),
        },
        "metrics": metrics,
        "summary": counts,
        "claims": claims,
        "unpaired": unpaired,
    }


def _json_default(value: object) -> object:
    """JSON for a cell input that ``json`` cannot write: an enum's value, a date as ISO text."""
    if isinstance(value, enum.Enum):
        return value.value  # json calls this again if the value needs it
    for name in ("isoformat", "item"):  # a date or datetime; a numpy scalar
        method = getattr(value, name, None)
        if callable(method):
            return method()
    return str(value)


def comparison_to_json(
    baseline: BenchResult,
    candidate: BenchResult,
    path: str | Path,
    *,
    run_cfg: BenchRunCfg | None = None,
    indent: int = 2,
) -> Path:
    """Write :func:`compare_results` for the two results to *path* as JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = compare_results(baseline, candidate, run_cfg=run_cfg)
    path.write_text(json.dumps(data, indent=indent, default=_json_default), encoding="utf-8")
    return path
