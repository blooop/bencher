"""Benchmark regression detection for over-time benchmarks.

Provides statistical methods to detect if benchmark values have changed
significantly between runs. Supports a percentage threshold and an
adaptive MAD-based detector with an optional percent floor for dual-band
suppression.
"""

from __future__ import annotations

import itertools
import logging
import math
import numbers
import warnings
from dataclasses import dataclass, field
from functools import cache
from typing import TYPE_CHECKING, Any

import numpy as np

from bencher.change_stats import (
    _CELL_ALPHA,
    _REPEAT_NOISE_ONLY,
    MIN_SAMPLES,
    _cell_change_interval,
    _mean_interval,
)
from bencher.history import BIRTH_ATTR, _points_cells_of_every_run
from bencher.optional_deps import FULL_INSTALL_COMMAND, full_install_required
from bencher.variables.results import SCALAR_RESULT_TYPES, OptDir
from bencher.verdict import _CHANGED_SIZE_NOT_CLEAR, _cell_label

if TYPE_CHECKING:
    from pathlib import Path

    import holoviews as hv
    import xarray as xr

    from bencher.bench_cfg import BenchCfg, BenchRunCfg
    from bencher.bench_report import BenchReport
    from bencher.results.bench_result import BenchResult

logger = logging.getLogger(__name__)

# Default thresholds per method — used when the user hasn't explicitly set a threshold.
_METHOD_DEFAULTS = {
    "percentage": 10.0,  # percent change
    "adaptive": 3.5,  # robust z-score threshold in MAD units
}

# Consistency factor so MAD estimates the standard deviation of a Gaussian.
_MAD_TO_SIGMA = 1.4826

# Drift threshold defaults to this fraction of regression_mad when not set by caller.
_DRIFT_FRAC = 0.85

# Hampel filter cutoff (in MAD units) used to drop outliers from the slope fit.
_HAMPEL_K = 5.0

# Fewest points that have a step between them (for a diff or an extrapolation).
_MIN_POINTS_FOR_STEP = 2

# Fewest history points for which the median + MAD noise scale is trusted.
_MIN_ROBUST_HISTORY = 4


# Marker appended to a young-baseline regression's Variable cell in the markdown
# table (young regressions are reported but never block — see young_baseline).
_YOUNG_MARKER = "†"


class RegressionError(Exception):
    """Raised when regression detection finds regressions and regression_fail is True."""


@dataclass
class RegressionResult:
    """Result of regression detection for a single variable."""

    variable: str
    method: str
    regressed: bool
    current_value: float
    baseline_value: float
    change_percent: float
    threshold: float
    direction: str
    details: str
    band_lower: float | None = None
    band_upper: float | None = None
    # Optional second acceptance band (dual-band adaptive). When both bands are
    # populated a value must lie outside BOTH to count as a regression.
    percent_band_lower: float | None = None
    percent_band_upper: float | None = None
    # Arrays retained so the result can be replotted without re-running detection.
    historical: np.ndarray | None = None
    current_samples: np.ndarray | None = None
    # Optional per-sample historical data (flat: all repeats from all historical
    # time points) with paired x-coords — used to render a scatter overlay
    # showing the full spread at each time point, not just the per-time mean.
    historical_all: np.ndarray | None = None
    historical_all_x: np.ndarray | None = None
    # x-axis coordinates for the historical and current points (typically the
    # ``over_time`` datetimes). Optional: falls back to integer indices.
    historical_x: np.ndarray | None = None
    current_x: np.ndarray | None = None
    # True when the variable's baseline is younger than regression_min_history
    # (freshly added column, or restarted by a meaning_version bump). Young
    # regressions are reported but never trigger regression_fail.
    young_baseline: bool = False
    # The input cell this result checks (input name -> value), or None for the
    # result on the mean over the whole grid.
    cell: dict | None = None
    # True for a cell whose interval clears 0 on the bad side while its mean does not
    # clear the margin: "changed, size not clear". It is not a regression.
    size_unclear: bool = False

    def render_png(
        self,
        historical: np.ndarray | None = None,
        current: np.ndarray | float | None = None,
        path: str | Path | None = None,
        figsize: tuple[float, float] = (8.0, 5.0),
        dpi: int = 100,
    ) -> str:
        """Render this result as a diagnostic PNG (see :func:`render_regression_png`)."""
        return render_regression_png(
            self, historical=historical, current=current, path=path, figsize=figsize, dpi=dpi
        )

    def render_overlay(
        self,
        historical: np.ndarray | None = None,
        current: np.ndarray | float | None = None,
        **kwargs: Any,
    ) -> hv.Element | hv.Overlay:
        """Build a :class:`holoviews.Overlay` of this result (see :func:`build_regression_overlay`).

        Sizing keywords (``width``, ``height``, ``fig_inches``) pass straight
        through, so a report can size the overlay like any other plot in it.
        """
        return build_regression_overlay(self, historical=historical, current=current, **kwargs)

    def to_dict(self) -> dict:
        """Return a JSON-serializable summary of this result.

        Emits only scalar fields — the numpy ``historical``/``current_samples``
        arrays (kept for replotting) are intentionally omitted. Non-finite
        floats (NaN/inf, e.g. a zero-baseline percent change) become ``None``
        so the output is strict, ``json.dumps``-able JSON.
        """
        out = {
            "variable": self.variable,
            "method": self.method,
            "regressed": bool(self.regressed),
            "current_value": _finite_or_none(self.current_value),
            "baseline_value": _finite_or_none(self.baseline_value),
            "change_percent": _finite_or_none(self.change_percent),
            "threshold": _finite_or_none(self.threshold),
            "direction": self.direction,
            "details": self.details,
        }
        for band in ("band_lower", "band_upper", "percent_band_lower", "percent_band_upper"):
            value = getattr(self, band)
            if value is not None:
                out[band] = _finite_or_none(value)
        # Emitted only when set so the base JSON contract stays byte-stable.
        if self.young_baseline:
            out["young_baseline"] = True
        if self.cell is not None:
            out["cell"] = {k: _json_coord(v) for k, v in self.cell.items()}
        if self.size_unclear:
            out["size_unclear"] = True
            out["verdict"] = _CHANGED_SIZE_NOT_CLEAR
        return out


def _json_coord(value: Any) -> Any:
    """A cell coordinate as strict JSON: a non-finite float is null, a date is ISO text."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return _finite_or_none(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


@dataclass
class RegressionReport:
    """Aggregates regression results for all variables in a benchmark."""

    results: list[RegressionResult] = field(default_factory=list)

    @property
    def has_regressions(self) -> bool:
        return any(r.regressed for r in self.results)

    @property
    def has_blocking_regressions(self) -> bool:
        """True when any regression has a mature baseline and may fail the run.

        Regressions on young baselines (see ``regression_min_history``) are
        notify-only: reported in the summary/export but never blocking.
        """
        return any(r.regressed and not r.young_baseline for r in self.results)

    @property
    def regressed_variables(self) -> list[RegressionResult]:
        return [r for r in self.results if r.regressed]

    @property
    def size_unclear_cells(self) -> list[RegressionResult]:
        """The cells that changed by a size the data cannot pin down (not regressions)."""
        return [r for r in self.results if r.size_unclear]

    def summary(self) -> str:
        lines = []
        regressed = self.regressed_variables
        if not regressed:
            lines.append("No regressions detected.")
        else:
            n_vars = len({r.variable for r in regressed})
            lines.append(f"Regressions detected in {n_vars} variable(s):")
            for r in regressed:
                line = _format_summary_line(r)
                if r.young_baseline:
                    line += " [young baseline - notify only]"
                lines.append(line)
        if unclear := self.size_unclear_cells:
            lines.append(_unclear_line(unclear))
        return "\n".join(lines)

    def to_markdown(self) -> str:
        """Return a nicely formatted Markdown summary of all regression results."""
        regressed = self.regressed_variables
        regressed_names = {r.variable for r in regressed}
        passed = [r for r in self.results if r.cell is None and r.variable not in regressed_names]

        lines: list[str] = []
        if regressed:
            lines.append(f"**{len(regressed)} regression(s) detected**\n")
            lines.append("| Variable | Change | Baseline | Current | Method | Threshold |")
            lines.append("|----------|-------:|----------:|--------:|--------|----------:|")
            lines.extend(_format_markdown_row(r) for r in regressed)
            if any(r.young_baseline for r in regressed):
                lines.append("")
                lines.append(f"*{_YOUNG_MARKER} young baseline — notify only, does not block*")
        else:
            lines.append("**No regressions detected**\n")
        if unclear := self.size_unclear_cells:
            lines.append("")
            lines.append(f"*{_unclear_line(unclear)}*")

        if passed:
            lines.append("")
            lines.append(
                f"*{len(passed)} variable(s) within threshold: "
                f"{', '.join(r.variable for r in passed)}*"
            )

        return "\n".join(lines)

    def to_dict(self) -> dict:
        """Return a JSON-serializable summary of all regression results.

        Mirrors :meth:`to_markdown`/:meth:`summary` but emits structured data
        for agents and CI to consume instead of prose.
        """
        return {
            "has_regressions": self.has_regressions,
            "has_blocking_regressions": self.has_blocking_regressions,
            "results": [r.to_dict() for r in self.results],
        }

    def append_to_report(self, report: BenchReport) -> None:
        """Append a formatted regression summary to a :class:`BenchReport`."""
        report.append_markdown(self.to_markdown(), name="Regression Report")

    def prepend_to_result(self, report: BenchReport, bench_res: BenchResult) -> None:
        """Insert a formatted regression summary at the top of *bench_res*'s tab."""
        from bencher.optional_deps import pn

        md = pn.pane.Markdown(self.to_markdown(), name="Regression Report", width=800)
        report.prepend_to_result(bench_res, md)


@dataclass(frozen=True)
class MethodCells:
    """Per-method rendering of a single regression result.

    Each detector has a different gate — percent ratio, MAD-sigma, absolute
    delta, hard limit — so the report cells must describe it in its own
    units. This bundle is the single source of truth consumed by both the
    built-in text summary and the markdown table, and is exposed as public
    API so downstream report builders can produce their own layouts
    (custom columns, non-markdown output, templated HTML, GitHub PR
    comments with status decoration, etc.) without reimplementing method
    dispatch and drifting when new detection methods are added.

    Example — building a minimal custom row from a RegressionResult::

        from bencher import method_cells
        cells = method_cells(result)
        row = f"{result.variable}: {cells.change} (gate {cells.threshold})"

    Attributes:
        change: Change column (markdown) — gated quantity in its own units.
        baseline: Baseline column (markdown) — em-dash for absolute (no
            historical baseline exists).
        threshold: Threshold column (markdown) — carries the gate's native
            units (``±T%``, ``T sigma``, ``±T``, or a direction-aware inequality).
        summary_lead: First clause of the summary line, before the details
            parenthesis. Captures the gated quantity in sentence form.
        summary_standalone: When True, the summary line skips the
            ``(baseline=…, current=…, threshold=…)`` tail because
            ``summary_lead`` already contains the relevant values. Used by
            the absolute method (no baseline, limit is in the lead).
    """

    change: str
    baseline: str
    threshold: str
    summary_lead: str
    summary_standalone: bool = False


def method_cells(r: RegressionResult) -> MethodCells:
    """Build the per-method cell bundle for a :class:`RegressionResult`.

    Returns a :class:`MethodCells` with pre-rendered display strings for
    the result's change, baseline, and threshold, plus the summary lead
    clause. Dispatches on ``r.method`` so each gate describes itself in
    its native units. Safe to call on any ``RegressionResult`` — unknown
    methods fall back to the percentage-style rendering.

    Intended for consumers that want to embed regression results in a
    custom layout while staying consistent with how the built-in
    :meth:`RegressionReport.summary` and :meth:`RegressionReport.to_markdown`
    present each method.

    Notes on the ``absolute`` branch: ``baseline_value`` and ``threshold``
    both hold the limit for this detector (see :func:`detect_absolute`);
    the code reads from ``threshold`` to make the intent ("this is the
    gate value") explicit.
    """
    c, b, t = r.current_value, r.baseline_value, r.threshold
    if r.method == "absolute":
        if r.direction == OptDir.maximize.value:
            ineq, label = "≥", "floor"
        elif r.direction == OptDir.minimize.value:
            ineq, label = "≤", "ceiling"
        else:
            ineq, label = "", "limit"
        threshold_cell = f"{ineq} {t:.4g}" if ineq else f"{t:.4g}"
        return MethodCells(
            change="—",
            baseline="—",
            threshold=threshold_cell,
            summary_lead=f"current={c:.4g} vs {label}={t:.4g}",
            summary_standalone=True,
        )
    if r.method == "delta":
        # The gate is in absolute units; percent change is informational at
        # best and misleading at worst (scales with baseline magnitude).
        delta = c - b
        return MethodCells(
            change=f"{delta:+.4g}",
            baseline=f"{b:.4g}",
            threshold=f"±{t:.4g}",
            summary_lead=f"Δ={delta:+.4g}",
        )
    if r.method == "adaptive":
        # Threshold is MAD-sigma units, not percent — flag sigma so the threshold
        # isn't read as a bare percent next to the change_percent value.
        return MethodCells(
            change=f"{r.change_percent:+.1f}%",
            baseline=f"{b:.4g}",
            threshold=f"{t:g}σ",
            summary_lead=f"{r.change_percent:+.2f}% change",
        )
    # percentage and unknown-method fallback.
    return MethodCells(
        change=f"{r.change_percent:+.1f}%",
        baseline=f"{b:.4g}",
        threshold=f"±{t:g}%",
        summary_lead=f"{r.change_percent:+.2f}% change",
    )


def _result_label(r: RegressionResult) -> str:
    """The variable, and its cell when it has one: ``cost @ object=mug, speed=1.0``."""
    if r.cell is None:
        return r.variable
    return f"{r.variable} @ {_cell_label(r.cell)}"


def _format_summary_line(r: RegressionResult) -> str:
    cells = method_cells(r)
    if cells.summary_standalone:
        return f"  {_result_label(r)}: {cells.summary_lead} (method={r.method})"
    return (
        f"  {_result_label(r)}: {cells.summary_lead} "
        f"(baseline={r.baseline_value:.4g}, current={r.current_value:.4g}, "
        f"method={r.method}, threshold={cells.threshold})"
    )


def _unclear_line(unclear: list[RegressionResult]) -> str:
    """One line that lists the cells whose change has a size the data cannot pin down."""
    n = len(unclear)
    cells = "; ".join(f"{_result_label(r)} ({_format_change(r.change_percent)})" for r in unclear)
    return (
        f"{n} cell{'' if n == 1 else 's'} {_CHANGED_SIZE_NOT_CLEAR}: {cells}"
        " (the interval clears 0 but not the margin; not a regression)"
    )


def _format_change(change_percent: float) -> str:
    return f"{change_percent:+.1f}%" if math.isfinite(change_percent) else "n/a"


def _format_markdown_row(r: RegressionResult) -> str:
    cells = method_cells(r)
    variable = f"{_result_label(r)} {_YOUNG_MARKER}" if r.young_baseline else _result_label(r)
    return (
        f"| {variable} | {cells.change} | {cells.baseline} | "
        f"{r.current_value:.4g} | {r.method} | {cells.threshold} |"
    )


def _regression_plot_spec(
    result: RegressionResult,
    historical: np.ndarray | None,
    current: np.ndarray | float | None,
) -> dict:
    """Prepare the data + styling used by both the matplotlib and holoviews renderers.

    Resolves the history and current arrays from the arguments first, falling
    back to anything stored on *result*. Returns a dict of primitives the
    backend-specific renderers consume. Keeping this shared guarantees the PNG
    and in-report plots stay in sync as the diagnostic evolves.
    """
    if historical is None:
        historical = result.historical if result.historical is not None else np.array([])
    hist = _clean_1d(np.asarray(historical, dtype=float))

    if current is None:
        current = result.current_samples
    if current is None:
        curr_samples = np.array([result.current_value], dtype=float)
    else:
        curr_samples = _clean_1d(np.asarray(current, dtype=float).ravel())
        if len(curr_samples) == 0:
            curr_samples = np.array([result.current_value], dtype=float)
    curr_mean = float(np.mean(curr_samples))

    # Use the recorded over_time coordinates when they line up with history
    # so the x-axis shows real timestamps. Non-numeric / non-datetime labels
    # (e.g. git_time_event strings) can't be combined with HSpan/HLine in
    # holoviews, so they fall back to integer indices with the labels
    # surfaced as tick overrides instead.
    hist_x: np.ndarray
    xticks: list[tuple[int, str]] | None = None
    if result.historical_x is not None and len(result.historical_x) == len(hist):
        raw_x = np.asarray(result.historical_x)
        if np.issubdtype(raw_x.dtype, np.number) or np.issubdtype(raw_x.dtype, np.datetime64):
            hist_x = raw_x
            xlabel = "time"
        else:
            hist_x = np.arange(len(hist))
            xticks = [(i, str(v)) for i, v in enumerate(raw_x)]
            xlabel = "time"
    else:
        hist_x = np.arange(len(hist))
        xlabel = "run index"

    # Pick x_current so its dtype matches hist_x. Mixing e.g. datetime64 and
    # int64 on the same axis raises in holoviews' range computation.
    current_x_arr = np.asarray(result.current_x) if result.current_x is not None else None
    if current_x_arr is not None:
        hist_is_dt = np.issubdtype(hist_x.dtype, np.datetime64)
        cur_is_dt = np.issubdtype(current_x_arr.dtype, np.datetime64)
        hist_is_num = np.issubdtype(hist_x.dtype, np.number)
        cur_is_num = np.issubdtype(current_x_arr.dtype, np.number)
        current_x_matches_hist = (hist_is_dt and cur_is_dt) or (hist_is_num and cur_is_num)
    else:
        current_x_matches_hist = False
    if current_x_matches_hist:
        x_current = current_x_arr
    elif current_x_arr is not None and xticks is not None:
        # String current_x — place it one step past the last history tick and
        # append it to the tick overrides.
        x_current = len(hist_x)
        xticks.append((x_current, str(result.current_x)))
    elif len(hist_x) > 0:
        # Extrapolate one step beyond the last history point.
        if np.issubdtype(hist_x.dtype, np.datetime64):
            if len(hist_x) >= _MIN_POINTS_FOR_STEP:
                x_current = hist_x[-1] + (hist_x[-1] - hist_x[-2])
            else:
                # Single datetime point — nudge forward by a small timedelta so
                # the current marker doesn't overlap the history point exactly.
                x_current = hist_x[-1] + np.timedelta64(1, "s")
        else:
            x_current = hist_x[-1] + 1
    else:
        x_current = 0

    verdict_color = "#d62728" if result.regressed else "#2ca02c"
    if result.regressed:
        # For adaptive, surface which sub-test triggered so drift-only
        # regressions (where the current value may sit inside the step-test
        # band) aren't visually confusing.
        fired = ""
        if "fired=" in result.details:
            fired = result.details.split("fired=")[1].split(",")[0]
        verdict_label = f"REGRESSED ({fired})" if fired else "REGRESSED"
    else:
        verdict_label = "OK"

    change_str = (
        f"{result.change_percent:+.1f}%"
        if np.isfinite(result.change_percent)
        else f"{result.change_percent}"
    )
    title = f"{result.variable} — {result.method} — {verdict_label}  (Δ {change_str})"

    baseline = result.baseline_value

    def _clip(band: tuple[float, float] | None) -> tuple[float, float] | None:
        """Clip the band to the side(s) that actually gate regressions.

        Stored bands are symmetric around the baseline, but for directional
        metrics only one side flags a regression. Minimize only trips on
        values above baseline; maximize only trips on values below. None
        flags either side, so the full symmetric band stays.
        """
        if band is None:
            return None
        lo, hi = band
        if result.direction == OptDir.minimize.value:
            return (baseline, hi)
        if result.direction == OptDir.maximize.value:
            return (lo, baseline)
        return (lo, hi)

    mad_band = (
        _clip((result.band_lower, result.band_upper))
        if result.band_lower is not None and result.band_upper is not None
        else None
    )
    pct_band = (
        _clip((result.percent_band_lower, result.percent_band_upper))
        if result.percent_band_lower is not None and result.percent_band_upper is not None
        else None
    )

    # Shared declarative band layers — both matplotlib and holoviews iterate
    # this list so the two backends render the same thing by construction.
    # Each entry is (lo, hi, color, alpha, label). The acceptance band shades
    # green: it represents the *valid* region, not the pass/fail verdict
    # (verdict colouring lives on the current marker + connector).
    #
    # When the detector produces two bands (adaptive's dual-band gate: MAD and
    # percent), a value is acceptable iff it lies inside EITHER band, so the
    # combined acceptance region is the union — [min(lows), max(highs)]. A
    # single merged band keeps the plot readable.
    valid_color = "#2ca02c"
    band_layers: list[tuple[float, float, str, float, str]] = []
    if mad_band is not None and pct_band is not None:
        combined_lo = min(mad_band[0], pct_band[0])
        combined_hi = max(mad_band[1], pct_band[1])
        band_layers.append((combined_lo, combined_hi, valid_color, 0.15, "acceptance band"))
    elif mad_band is not None:
        band_layers.append((mad_band[0], mad_band[1], valid_color, 0.15, "acceptance band"))
    elif pct_band is not None:
        band_layers.append((pct_band[0], pct_band[1], valid_color, 0.15, "acceptance band"))

    # Per-sample historical scatter: mirrors the current-run alpha scatter so
    # history and current use the same visual language. Prefer per-repeat data
    # when available (populated by detect_regressions); otherwise fall back to
    # the per-time mean array itself so direct detect_* calls still get dots.
    # Works even on categorical x-axes (string labels → integer xticks) as
    # long as historical_all_x is numeric and aligned with the integer hist_x
    # positions that back the tick labels.
    hist_scatter_x: np.ndarray | None = None
    hist_scatter_y: np.ndarray | None = None
    if (
        result.historical_all is not None
        and result.historical_all_x is not None
        and len(result.historical_all) == len(result.historical_all_x)
        and len(result.historical_all) > 0
    ):
        raw = np.asarray(result.historical_all_x)
        hist_is_dt = np.issubdtype(hist_x.dtype, np.datetime64)
        raw_is_dt = np.issubdtype(raw.dtype, np.datetime64)
        hist_is_num = np.issubdtype(hist_x.dtype, np.number)
        raw_is_num = np.issubdtype(raw.dtype, np.number)
        if (hist_is_dt and raw_is_dt) or (hist_is_num and raw_is_num):
            hist_scatter_x = raw
            hist_scatter_y = np.asarray(result.historical_all, dtype=float)
    if hist_scatter_x is None and len(hist) > 0 and xticks is None:
        hist_scatter_x = hist_x
        hist_scatter_y = hist

    return {
        "hist": hist,
        "hist_x": hist_x,
        "hist_scatter_x": hist_scatter_x,
        "hist_scatter_y": hist_scatter_y,
        "xticks": xticks,
        "curr_samples": curr_samples,
        "curr_mean": curr_mean,
        "x_current": x_current,
        "band_layers": band_layers,
        "baseline": result.baseline_value,
        "verdict_color": verdict_color,
        "title": title,
        "xlabel": xlabel,
        "ylabel": result.variable,
    }


def _ensure_matplotlib_backend_loaded() -> None:
    """Register the holoviews matplotlib backend without changing the default.

    render_regression_png needs matplotlib to export a PNG, but the report path
    uses bokeh — calling hv.extension('matplotlib') naively would flip the
    global default mid-run. This loads the renderer if missing, then restores
    the prior default. Selects the non-interactive Agg backend when no
    matplotlib backend has been configured yet (``force=False``), so holoviews
    doesn't pick up Tk/Qt on a fresh process (which leaks ``main thread is not
    in main loop`` tracebacks at interpreter shutdown). If the caller has
    already configured a backend (e.g., Jupyter's inline backend), that choice
    is left alone.
    """
    import matplotlib as mpl

    mpl.use("Agg", force=False)

    with full_install_required():
        import holoviews as hv

    if "matplotlib" in hv.Store.renderers:
        return
    prev_backend = hv.Store.current_backend
    hv.extension("matplotlib", logo=False)
    if hv.Store.current_backend != prev_backend:
        hv.Store.set_current_backend(prev_backend)


def build_regression_overlay(
    result: RegressionResult,
    historical: np.ndarray | None = None,
    current: np.ndarray | float | None = None,
    width: int = 700,
    height: int = 350,
    fig_inches: tuple[float, float] = (7.0, 3.5),
) -> hv.Element | hv.Overlay:
    """Build a :class:`holoviews.Overlay` diagnostic of a regression result.

    Opts are applied per-backend so the same overlay renders correctly under
    both bokeh (for embedded HTML reports) and matplotlib (for PNG export via
    :func:`render_regression_png`). History always shows as mean line + raw
    alpha scatter; regression-specific layers (acceptance band, baseline,
    verdict-coloured current marker) are conditional on the data in *result*.

    Args:
        result: The :class:`RegressionResult` to visualise.
        historical: Optional 1-D array of historical per-time-point means.
            Falls back to ``result.historical`` if omitted.
        current: Optional current-run sample array (or scalar). Falls back to
            ``result.current_samples`` / ``result.current_value``.
        width: Pixel width for the bokeh backend.
        height: Pixel height for the bokeh backend.
        fig_inches: Figure size in inches for the matplotlib backend.
    """
    with full_install_required():
        import holoviews as hv

    spec = _regression_plot_spec(result, historical, current)
    hist = spec["hist"]
    hist_x = spec["hist_x"]
    verdict_color = spec["verdict_color"]
    x_current = spec["x_current"]

    # Build an explicit x range so band/baseline render correctly regardless
    # of whether the x-axis is numeric, datetime, or categorical (xticks).
    x_start = hist_x[0] if len(hist_x) > 0 else x_current
    x_end = x_current

    # Each element duplicates its style opts across both backends so they
    # apply regardless of which renderer is active — holoviews does NOT
    # carry no-backend opts across backend boundaries, so omitting the
    # backend kwarg silently drops styles like alpha when rendering as PNG.
    # Elements whose identity matters for the legend carry a ``label`` kwarg;
    # decorative layers (hist-sample scatter, current-sample scatter, dotted
    # connector) are label-less so the legend stays compact.
    layers = []
    for lo, hi, color, alpha, label in spec["band_layers"]:
        # Holoviews' matplotlib backend silently drops ``color`` opts on
        # hv.Area (Curve/Scatter honour it, Area does not), which made every
        # band render in whatever matplotlib colour-cycled next — so a
        # non-regressed acceptance band rendered pink. Setting facecolor on
        # the PolyCollection via a hook is the only path that actually sticks.
        def _area_color_hook(
            plot: Any, _element: hv.Element, _fc: str = color, _alpha: float = alpha
        ) -> None:
            artist = plot.handles.get("artist")
            if artist is not None:
                artist.set_facecolor(_fc)
                artist.set_edgecolor("none")
                artist.set_alpha(_alpha)

        layers.append(
            hv.Area(
                ([x_start, x_end], [lo, lo], [hi, hi]),
                kdims=[spec["xlabel"]],
                vdims=[spec["ylabel"], "band_upper"],
                label=label,
            ).opts(
                hv.opts.Area(backend="bokeh", color=color, alpha=alpha, line_alpha=0),
                hv.opts.Area(backend="matplotlib", hooks=[_area_color_hook]),
            )
        )
    layers.append(
        hv.Curve(
            [(x_start, spec["baseline"]), (x_end, spec["baseline"])],
            spec["xlabel"],
            spec["ylabel"],
            label=f"baseline={spec['baseline']:.3g}",
        ).opts(
            hv.opts.Curve(
                backend="bokeh",
                color="#555555",
                alpha=0.7,
                line_dash="dashed",
                line_width=1,
            ),
            hv.opts.Curve(
                backend="matplotlib",
                color="#555555",
                alpha=0.7,
                linestyle="--",
                linewidth=1,
            ),
        )
    )
    if spec["hist_scatter_x"] is not None and spec["hist_scatter_y"] is not None:
        layers.append(
            hv.Scatter(
                list(zip(spec["hist_scatter_x"], spec["hist_scatter_y"], strict=True)),
                spec["xlabel"],
                spec["ylabel"],
            ).opts(
                hv.opts.Scatter(
                    backend="bokeh",
                    color="#1f77b4",
                    alpha=0.35,
                    size=3,
                    show_legend=False,
                ),
                hv.opts.Scatter(
                    backend="matplotlib",
                    color="#1f77b4",
                    alpha=0.35,
                    s=8,
                    show_legend=False,
                ),
            )
        )
    if len(hist) > 0:
        layers.append(
            hv.Curve(
                list(zip(hist_x, hist, strict=True)),
                spec["xlabel"],
                spec["ylabel"],
                label="history",
            ).opts(
                hv.opts.Curve(backend="bokeh", color="#1f77b4", alpha=0.7, line_width=1.5),
                hv.opts.Curve(backend="matplotlib", color="#1f77b4", alpha=0.7, linewidth=1.2),
            )
        )
        # Dotted connector from the last history point to the current marker
        # so the jump that triggered the regression is visually obvious.
        layers.append(
            hv.Curve(
                [(hist_x[-1], hist[-1]), (x_current, spec["curr_mean"])],
                spec["xlabel"],
                spec["ylabel"],
            ).opts(
                hv.opts.Curve(
                    backend="bokeh",
                    color=verdict_color,
                    alpha=0.8,
                    line_dash="dotted",
                    line_width=1.5,
                    show_legend=False,
                ),
                hv.opts.Curve(
                    backend="matplotlib",
                    color=verdict_color,
                    alpha=0.8,
                    linestyle=":",
                    linewidth=1.2,
                    show_legend=False,
                ),
            )
        )
    if len(spec["curr_samples"]) > 1:
        layers.append(
            hv.Scatter(
                [(x_current, v) for v in spec["curr_samples"]],
                spec["xlabel"],
                spec["ylabel"],
            ).opts(
                hv.opts.Scatter(
                    backend="bokeh",
                    color=verdict_color,
                    alpha=0.35,
                    size=5,
                    show_legend=False,
                ),
                hv.opts.Scatter(
                    backend="matplotlib",
                    color=verdict_color,
                    alpha=0.35,
                    s=18,
                    show_legend=False,
                ),
            )
        )
    layers.append(
        hv.Scatter(
            [(x_current, spec["curr_mean"])],
            spec["xlabel"],
            spec["ylabel"],
            label=f"current={spec['curr_mean']:.3g}",
        ).opts(
            hv.opts.Scatter(
                backend="bokeh",
                color=verdict_color,
                size=10,
                line_color="black",
                line_width=1,
            ),
            hv.opts.Scatter(
                backend="matplotlib",
                color=verdict_color,
                s=70,
                edgecolors="black",
                linewidth=0.7,
            ),
        )
    )

    overlay = layers[0]
    for layer in layers[1:]:
        overlay = overlay * layer

    # Compact font sizing — the PNGs render at ~4-9 inches wide so the default
    # matplotlib font sizes overflow the figure. Bokeh accepts the same dict.
    fontsize = {"title": 9, "labels": 8, "xticks": 6, "yticks": 7, "legend": 6}

    # holoviews' matplotlib backend defaults to a square data aspect, centers a
    # small axes inside the figure, and drops Element ``label=`` on Area/Curve
    # overlays so its own legend only shows a subset of layers. The hooks below
    # stretch the axes, set the title manually, and build a proxy legend from
    # the spec so every rendered layer can appear in the legend.
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    title = spec["title"]
    baseline = spec["baseline"]
    hist_len = len(hist)
    legend_entries: list = []
    for _lo, _hi, color, alpha, band_label in spec["band_layers"]:
        legend_entries.append(Patch(facecolor=color, alpha=alpha, label=band_label))
    legend_entries.append(
        Line2D([], [], color="#555555", alpha=0.7, linestyle="--", label=f"baseline={baseline:.3g}")
    )
    if hist_len > 0:
        legend_entries.append(Line2D([], [], color="#1f77b4", alpha=0.7, label="history"))
    legend_entries.append(
        Line2D(
            [],
            [],
            marker="o",
            linestyle="",
            color=verdict_color,
            markersize=7,
            markeredgecolor="black",
            markeredgewidth=0.7,
            label=f"current={spec['curr_mean']:.3g}",
        )
    )

    legend_handles = tuple(legend_entries)

    def _fill_fig_hook(
        plot: Any,
        _element: hv.Element,
        _title: str = title,
        _title_color: str = verdict_color,
        _title_fs: int = fontsize["title"],
        _legend_fs: int = fontsize["legend"],
        _legend: tuple = legend_handles,
    ) -> None:
        ax = plot.handles["axis"]
        ax.set_aspect("auto")
        # left 0.15 leaves room for y-label + ticks, top 0.86 leaves room for
        # the title, bottom 0.22 leaves room for rotated xtick labels.
        ax.set_position([0.15, 0.22, 0.82, 0.64])
        ax.set_title(_title, color=_title_color, fontsize=_title_fs, fontweight="bold")
        ax.legend(
            handles=_legend,
            loc="upper left",
            fontsize=_legend_fs,
            framealpha=0.85,
            ncol=2,
            handlelength=1.2,
            borderpad=0.3,
            labelspacing=0.3,
        )

    mpl_hooks = [_fill_fig_hook]
    overlay_opts = [
        hv.opts.Overlay(title=spec["title"], show_grid=True, show_legend=True, fontsize=fontsize),
        hv.opts.Overlay(
            backend="bokeh",
            width=width,
            height=height,
            legend_position="top_left",
        ),
    ]
    if spec["xticks"] is not None:
        # bokeh accepts [(pos, label), ...] directly; matplotlib silently
        # ignores the label half and falls back to integer tick text, so
        # labels have to be pushed in via a plot hook on that backend.
        xticks_pairs = spec["xticks"]
        xtick_fontsize = fontsize["xticks"]

        def _mpl_xticks_hook(
            plot: Any,
            _element: hv.Element,
            _pairs: list[tuple[int, str]] = xticks_pairs,
            _fs: int = xtick_fontsize,
        ) -> None:
            ax = plot.handles["axis"]
            positions = [p for p, _ in _pairs]
            labels = [lbl for _, lbl in _pairs]
            ax.set_xticks(positions)
            ax.set_xticklabels(labels, rotation=30, ha="right", fontsize=_fs)

        mpl_hooks.append(_mpl_xticks_hook)
        overlay_opts.append(hv.opts.Overlay(backend="bokeh", xticks=xticks_pairs, xrotation=30))
    overlay_opts.append(
        hv.opts.Overlay(backend="matplotlib", fig_inches=fig_inches, hooks=mpl_hooks)
    )
    return overlay.opts(*overlay_opts)


def render_regression_png(
    result: RegressionResult,
    historical: np.ndarray | None = None,
    current: np.ndarray | float | None = None,
    path: str | Path | None = None,
    figsize: tuple[float, float] = (8.0, 5.0),
    dpi: int = 100,
) -> str:
    """Render a diagnostic PNG by saving the shared holoviews overlay via matplotlib.

    Produces the same plot as the in-report bokeh overlay — it calls
    :func:`build_regression_overlay` and hands the result to holoviews'
    matplotlib renderer, so there's a single source of truth for the
    diagnostic visual.

    Args:
        result: The :class:`RegressionResult` produced by a ``detect_*`` call.
        historical: 1-D array of historical per-time-point means. Falls back
            to ``result.historical``.
        current: Current-run sample(s). Falls back to ``result.current_samples``
            / ``result.current_value``.
        path: Output PNG path. If ``None``, a path is generated via
            :func:`bencher.utils.gen_image_path` so the file lives under the
            bencher cache directory.
        figsize: Figure size in inches (matplotlib ``fig_inches``).
        dpi: Output DPI (500x320 at ``dpi=100`` works well for GitHub comments).

    Returns:
        Absolute path to the saved PNG as a string.
    """
    with full_install_required():
        import holoviews as hv

    if path is None:
        from bencher.utils import gen_image_path

        path = gen_image_path(f"regression_{result.variable}")
    path_str = str(path)

    _ensure_matplotlib_backend_loaded()
    overlay = build_regression_overlay(
        result, historical=historical, current=current, fig_inches=figsize
    )
    # hv.renderer(...).save re-tightens the bbox and collapses the figure to
    # roughly square regardless of fig_inches. Rendering to a Figure and
    # using matplotlib's own savefig preserves the requested inches.
    import matplotlib.pyplot as plt

    fig = hv.render(overlay, backend="matplotlib")
    fig.savefig(path_str, dpi=dpi)
    plt.close(fig)
    return path_str


def _clean_1d(a: np.ndarray) -> np.ndarray:
    """Flatten to 1-D float and remove NaNs."""
    flat = np.asarray(a, dtype=float).ravel()
    return flat[~np.isnan(flat)]


def _finite_or_none(value: float | None) -> float | None:
    """Coerce a float to a strict-JSON-safe value: non-finite (NaN/inf) -> None.

    An int too large to convert to a float (JSON integers are
    arbitrary-precision) is not JSON-safe either, so it degrades to ``None``
    rather than raising ``OverflowError`` out of ``to_dict``.
    """
    if value is None:
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if np.isfinite(value) else None


def _safe_change_percent(current: float, baseline: float) -> float:
    """Calculate percentage change, handling zero baseline gracefully."""
    if baseline == 0:
        if current == 0:
            return 0.0
        return float("inf") if current > 0 else float("-inf")
    return ((current - baseline) / abs(baseline)) * 100.0


def _is_regression(change_percent: float, direction: OptDir) -> bool:
    """Determine if a change constitutes a regression given the optimization direction."""
    if direction == OptDir.minimize:
        return change_percent > 0  # higher is worse
    if direction == OptDir.maximize:
        return change_percent < 0  # lower is worse
    return True  # OptDir.none — any significant change is a regression


def _exceeds_directional_threshold(
    change_percent: float,
    threshold_percent: float,
    direction: OptDir,
) -> bool:
    """Check if change exceeds threshold in the direction-appropriate sense."""
    if direction == OptDir.minimize:
        return change_percent > threshold_percent
    if direction == OptDir.maximize:
        return change_percent < -threshold_percent
    return abs(change_percent) > threshold_percent


def detect_percentage(
    variable: str,
    historical: np.ndarray,
    current: np.ndarray,
    threshold_percent: float = 5.0,
    direction: OptDir = OptDir.minimize,
) -> RegressionResult:
    """Compare current mean vs historical mean by percentage threshold.

    Simple escape hatch: one directional rule comparing the current mean
    against the historical mean. Same shape as :func:`detect_delta` and
    :func:`detect_absolute`; contrast with :func:`detect_adaptive` which
    layers noise modelling, drift test, and a dual-band AND gate.
    """
    hist_clean = _clean_1d(historical)
    curr_clean = _clean_1d(current)
    hist_mean = float(np.mean(hist_clean)) if len(hist_clean) else float("nan")
    curr_mean = float(np.mean(curr_clean)) if len(curr_clean) else float("nan")
    change = _safe_change_percent(curr_mean, hist_mean)

    exceeds = _exceeds_directional_threshold(change, threshold_percent, direction)
    regressed = exceeds and _is_regression(change, direction)

    frac = threshold_percent / 100.0
    return RegressionResult(
        variable=variable,
        method="percentage",
        regressed=regressed,
        current_value=curr_mean,
        baseline_value=hist_mean,
        change_percent=change,
        threshold=threshold_percent,
        direction=direction.value,
        details=f"Change {change:+.2f}% vs threshold {threshold_percent}%",
        band_lower=hist_mean * (1.0 - frac),
        band_upper=hist_mean * (1.0 + frac),
    )


def _robust_scale(values: np.ndarray) -> tuple[float, float]:
    """Return (median, MAD-based sigma) for a 1-D numeric array.

    The MAD is scaled by 1.4826 so it matches the standard deviation for
    Gaussian data.
    """
    median = float(np.median(values))
    mad = float(np.median(np.abs(values - median)))
    return median, _MAD_TO_SIGMA * mad


def _residual_sigma(values: np.ndarray) -> float:
    """Estimate step-to-step noise via MAD of first differences.

    For data ``y[i] = trend[i] + eps[i]`` the diff ``y[i+1] - y[i]`` has variance
    ``2 * sigma^2``, so ``MAD(diff) * 1.4826 / sqrt(2)`` recovers sigma even
    when ``trend`` is non-stationary. This prevents a gradual drift from
    inflating its own noise estimate and masking itself.
    """
    if len(values) < _MIN_POINTS_FOR_STEP:
        return 0.0
    diffs = np.diff(values)
    mad = float(np.median(np.abs(diffs - np.median(diffs))))
    return _MAD_TO_SIGMA * mad / np.sqrt(2.0)


def drift_test_available() -> bool:
    """True when scipy is installed, which the adaptive method's drift test needs.

    Only a missing scipy makes this False. A scipy that is installed but fails to
    import raises, so a broken install does not look like a light one.
    """
    try:
        import scipy.stats  # noqa: F401
    except ModuleNotFoundError as exc:
        if (exc.name or "").partition(".")[0] != "scipy":
            raise
        return False
    return True


def _uses_adaptive(run_cfg: BenchRunCfg) -> bool:
    if run_cfg.regression_method == "adaptive":
        return True
    overrides, _ = _normalize_overrides(getattr(run_cfg, "regression_overrides", None))
    return any("adaptive" in spec for spec in overrides.values())


@cache
def _warn_drift_test_unavailable() -> None:
    # Once per process: an over_time loop would otherwise repeat it every run.
    logger.warning(
        "bencher: regression_method='adaptive' runs its drift test only with scipy, "
        "which this light install does not have; the step test still runs. `%s` adds it.",
        FULL_INSTALL_COMMAND,
    )


def warn_if_drift_test_unavailable(run_cfg: BenchRunCfg) -> None:
    """Before the sweep, say that a light install skips the adaptive drift test."""
    if (
        run_cfg.over_time
        and run_cfg.regression_detection
        and not drift_test_available()
        and _uses_adaptive(run_cfg)
    ):
        _warn_drift_test_unavailable()


def detect_adaptive(
    variable: str,
    historical_time_means: np.ndarray,
    current: np.ndarray,
    regression_mad: float = 3.5,
    drift_threshold: float | None = None,
    mk_alpha: float = 0.1,
    direction: OptDir = OptDir.minimize,
    historical_samples: np.ndarray | None = None,
    regression_percentage: float | None = None,
    sparse_fallback: bool = True,
) -> RegressionResult | None:
    """Robust regression detection combining step and drift tests.

    The method estimates the metric's inherent noise from history using a
    median + MAD (median absolute deviation) scale and expresses the current
    run's deviation in those noise units. Two orthogonal tests run in parallel:

    * **Short-term step** — flags if ``(current_mean - baseline) / noise_floor``
      exceeds ``regression_mad`` in the regression direction.
    * **Long-term drift** — fits a Theil-Sen slope on the historical time-point
      means (after a Hampel filter removes isolated outliers) and flags if the
      total projected drift, scaled by ``noise_floor``, exceeds
      ``drift_threshold`` and a Mann-Kendall test confirms monotonic trend
      with ``p < mk_alpha``.

    Args:
        variable: Name of the result variable being checked.
        historical_time_means: 1-D array of per-time-point mean values from
            history (one entry per prior run).
        current: Current run values (will be averaged).
        regression_mad: Step-test threshold in MAD-sigma units.
        drift_threshold: Drift-test threshold in MAD-sigma units. If ``None``,
            defaults to ``_DRIFT_FRAC * regression_mad`` so users need to tune
            only one knob.
        mk_alpha: Significance level for the Mann-Kendall trend guard.
        direction: Optimization direction from the result variable.
        historical_samples: Optional flat array of all historical samples
            (not per-time means). Used for the sparse-history fallback so the
            delegated ``percentage`` detector sees the same input it would
            have received from ``detect_regressions`` directly. Falls back to
            ``historical_time_means`` when not provided.
        regression_percentage: Optional minimum percent change required to
            flag a regression (directional, i.e. interpreted against
            ``direction``). When set, acts as a second acceptance band: a
            regression fires only when BOTH the MAD test and the percent
            change exceed their thresholds. Suppresses noise-floor false
            positives on metrics with few repeats or very tight history.
        sparse_fallback: When history is too sparse for a robust MAD scale
            (fewer than 4 points), fall back to a percentage check at
            ``regression_percentage``. Override checks pass ``False`` so a
            listed variable is never judged by a threshold outside its spec;
            the check then returns ``None`` until history accumulates.
    """
    if drift_threshold is None:
        drift_threshold = _DRIFT_FRAC * regression_mad

    hist_clean = _clean_1d(historical_time_means)
    curr_clean = _clean_1d(current)
    curr_mean = float(np.mean(curr_clean)) if len(curr_clean) else float("nan")

    # Not enough history for a robust scale — fall back to a percentage
    # check. Use the full per-sample history when available so the fallback
    # behaves like a direct call to detect_percentage.
    if len(hist_clean) < _MIN_ROBUST_HISTORY:
        if not sparse_fallback:
            return None
        fallback_hist = (
            _clean_1d(historical_samples) if historical_samples is not None else hist_clean
        )
        # Sparse history -> percentage check. When ``regression_percentage`` is
        # set it doubles as the percentage threshold so the sparse regime honours
        # the same knob the user configured for dual-band suppression.
        effective_pct = (
            regression_percentage
            if regression_percentage is not None
            else _METHOD_DEFAULTS["percentage"]
        )
        result = detect_percentage(
            variable,
            fallback_hist,
            curr_clean,
            threshold_percent=effective_pct,
            direction=direction,
        )
        if regression_percentage is not None:
            baseline = result.baseline_value
            result.percent_band_lower = baseline * (1.0 - regression_percentage / 100.0)
            result.percent_band_upper = baseline * (1.0 + regression_percentage / 100.0)
        return result

    baseline, mad_sigma = _robust_scale(hist_clean)
    noise_floor = max(mad_sigma, 1e-6 * abs(baseline), 1e-12)

    # Step test — current mean vs robust baseline in MAD-sigma units.
    z_step = (curr_mean - baseline) / noise_floor
    step_mad = _is_regression(z_step, direction) and abs(z_step) > regression_mad

    # Drift test — Theil-Sen slope on Hampel-filtered history, MK significance.
    # Use residual (detrended) noise as the denominator so a real drift can't
    # inflate its own noise estimate and mask itself.
    deviations = np.abs(hist_clean - baseline)
    keep = deviations <= _HAMPEL_K * max(mad_sigma, 1e-12)
    filtered = hist_clean[keep] if keep.sum() >= _MIN_ROBUST_HISTORY else hist_clean
    indices = np.arange(len(filtered), dtype=float)

    resid_sigma = _residual_sigma(filtered)
    drift_noise = max(resid_sigma, 1e-6 * abs(baseline), 1e-12)

    if drift_test_available():
        from scipy.stats import kendalltau, theilslopes

        slope = float(theilslopes(filtered, indices)[0])
        # Slope is per index-step; total drift across n points spans (n-1) steps.
        drift_total = slope * (len(filtered) - 1)
        z_drift = drift_total / drift_noise
        _, mk_p = kendalltau(indices, filtered)
        mk_p = float(mk_p) if not np.isnan(mk_p) else 1.0
        drift_mad = (
            _is_regression(z_drift, direction)
            and abs(z_drift) > drift_threshold
            and mk_p < mk_alpha
        )
        drift_details = (
            f"z_drift={z_drift:+.2f} (|z|>{drift_threshold:.2f}), mk_p={mk_p:.3g} (<{mk_alpha})"
        )
    else:
        # A light install has no scipy: the step test above still judges the run,
        # and the drift test is skipped rather than losing the sweep's result.
        drift_total = 0.0
        drift_mad = False
        drift_details = f"drift=not checked (needs `{FULL_INSTALL_COMMAND}`)"

    change = _safe_change_percent(curr_mean, baseline)

    # Dual-band gate: when regression_percentage is set, each test must also
    # be confirmed by a percent-change gate. The step gate uses the observed
    # current-vs-baseline change; the drift gate uses the projected end-of-
    # history drift so a trend that doesn't cumulatively move more than the
    # threshold is treated as inside the band.
    if regression_percentage is not None:
        step_pct_ok = _exceeds_directional_threshold(change, regression_percentage, direction)
        drift_change = _safe_change_percent(baseline + drift_total, baseline)
        drift_pct_ok = _exceeds_directional_threshold(
            drift_change, regression_percentage, direction
        )
        percent_band_lower = baseline * (1.0 - regression_percentage / 100.0)
        percent_band_upper = baseline * (1.0 + regression_percentage / 100.0)
    else:
        step_pct_ok = True
        drift_pct_ok = True
        percent_band_lower = None
        percent_band_upper = None

    step_regressed = step_mad and step_pct_ok
    drift_regressed = drift_mad and drift_pct_ok
    regressed = step_regressed or drift_regressed

    fired = []
    if step_regressed:
        fired.append("step")
    if drift_regressed:
        fired.append("drift")
    fired_str = "+".join(fired) if fired else "none"
    details = (
        f"fired={fired_str}, z_step={z_step:+.2f} (|z|>{regression_mad}), "
        f"{drift_details}, "
        f"baseline={baseline:.4g}, noise={noise_floor:.4g}"
    )
    if regression_percentage is not None:
        details += f", pct={regression_percentage}% (change={change:+.2f}%)"

    return RegressionResult(
        variable=variable,
        method="adaptive",
        regressed=regressed,
        current_value=curr_mean,
        baseline_value=baseline,
        change_percent=change,
        threshold=regression_mad,
        direction=direction.value,
        details=details,
        band_lower=baseline - regression_mad * noise_floor,
        band_upper=baseline + regression_mad * noise_floor,
        percent_band_lower=percent_band_lower,
        percent_band_upper=percent_band_upper,
    )


def detect_delta(
    variable: str,
    historical_time_means: np.ndarray,
    current: np.ndarray,
    max_delta: float,
    direction: OptDir = OptDir.minimize,
) -> RegressionResult:
    """Fail when the current mean's delta from history exceeds ``max_delta``.

    Simple escape hatch: one directional rule on the absolute-unit delta
    between the current mean and the mean of all historical per-time means.
    ``minimize`` fails when ``curr - hist_mean > max_delta``; ``maximize``
    fails when ``hist_mean - curr > max_delta``; ``none`` uses ``|delta|``.
    Same shape as :func:`detect_percentage` and :func:`detect_absolute`;
    contrast with :func:`detect_adaptive` which layers noise modelling and
    drift testing. Selected via ``regression_method='delta'``.
    """
    hist_clean = _clean_1d(historical_time_means)
    hist_mean = float(np.nanmean(hist_clean)) if len(hist_clean) else float("nan")
    curr_clean = _clean_1d(current)
    curr_mean = float(np.mean(curr_clean)) if len(curr_clean) else float("nan")
    delta = curr_mean - hist_mean

    if direction == OptDir.minimize:
        regressed = delta > max_delta
    elif direction == OptDir.maximize:
        regressed = delta < -max_delta
    else:
        regressed = abs(delta) > max_delta

    return RegressionResult(
        variable=variable,
        method="delta",
        regressed=regressed,
        current_value=curr_mean,
        baseline_value=hist_mean,
        change_percent=_safe_change_percent(curr_mean, hist_mean),
        threshold=max_delta,
        direction=direction.value,
        details=f"delta={delta:+.4g} vs max |{max_delta}|",
        band_lower=hist_mean - max_delta,
        band_upper=hist_mean + max_delta,
    )


def detect_absolute(
    variable: str,
    current: np.ndarray,
    limit: float,
    direction: OptDir = OptDir.minimize,
) -> RegressionResult | None:
    """Fail when current mean violates an absolute limit in the direction of OptDir.

    Simple escape hatch: one directional rule against a fixed limit — no
    historical data required. For ``OptDir.minimize`` ``limit`` is a ceiling;
    for ``OptDir.maximize`` it's a floor; ``OptDir.none`` has no direction to
    check against, so the guard warns and returns ``None`` rather than
    reporting a check that never ran. Same shape as
    :func:`detect_percentage` and :func:`detect_delta`; contrast with
    :func:`detect_adaptive` which needs history to estimate noise.
    """
    curr_clean = _clean_1d(current)
    curr_mean = float(np.mean(curr_clean)) if len(curr_clean) else float("nan")

    if direction == OptDir.minimize:
        regressed = curr_mean > limit
        detail = f"current={curr_mean:.4g} vs ceiling {limit}"
    elif direction == OptDir.maximize:
        regressed = curr_mean < limit
        detail = f"current={curr_mean:.4g} vs floor {limit}"
    else:
        logger.warning(
            f"absolute regression check skipped for '{variable}': OptDir.none has no direction"
        )
        return None

    return RegressionResult(
        variable=variable,
        method="absolute",
        regressed=regressed,
        current_value=curr_mean,
        baseline_value=float(limit),
        change_percent=float("nan"),
        threshold=float(limit),
        direction=direction.value,
        details=detail,
    )


def _compute_history_arrays(
    da: xr.DataArray,
) -> tuple[np.ndarray | None, np.ndarray | None, np.ndarray | None]:
    """Aggregate history into per-time means + per-sample scatter arrays.

    Returns ``(time_means, hist_samples_flat, hist_x_flat)`` or all-``None``
    when there is no history to summarise. Per-time means collapse every
    non-time dim into one scalar per run so detection and plotting both see
    a 1-D series; the scatter arrays preserve per-repeat spread broadcast
    against the historical over_time coords.
    """
    if da.sizes.get("over_time", 0) < _MIN_POINTS_FOR_STEP:
        return None, None, None

    reduce_dims = [d for d in da.dims if d != "over_time"]
    time_means = (
        da.isel(over_time=slice(None, -1)).mean(dim=reduce_dims, skipna=True).values.astype(float)
    )

    hist_slice = da.isel(over_time=slice(None, -1))
    if hist_slice.size == 0:
        return time_means, None, None

    hist_2d = np.moveaxis(
        np.asarray(hist_slice.values, dtype=float),
        list(hist_slice.dims).index("over_time"),
        0,
    ).reshape(hist_slice.sizes["over_time"], -1)
    hist_samples_flat = hist_2d.ravel()
    hist_x_flat = np.repeat(da["over_time"].values[:-1], hist_2d.shape[1])
    return time_means, hist_samples_flat, hist_x_flat


def _attach_plot_metadata(
    result: RegressionResult,
    *,
    time_coord: np.ndarray,
    current_samples: np.ndarray,
    time_means: np.ndarray | None,
    hist_samples_flat: np.ndarray | None,
    hist_x_flat: np.ndarray | None,
) -> None:
    """Attach the history/current arrays a RegressionResult needs for replay plotting."""
    result.current_x = time_coord[-1]
    result.current_samples = current_samples
    if time_means is not None:
        result.historical = time_means
        result.historical_x = time_coord[:-1]
    if hist_samples_flat is not None and hist_x_flat is not None:
        mask = ~np.isnan(hist_samples_flat)
        result.historical_all = hist_samples_flat[mask]
        result.historical_all_x = hist_x_flat[mask]


# Single source of truth for the regression check methods: each method's
# benchmark-wide threshold attribute on run_cfg, used both to resolve the
# primary method into a {method: threshold} spec and to validate override
# specs. Methods in _HISTORY_FREE_METHODS run from the very first recording;
# all others skip until over_time history exists.
_METHOD_THRESHOLD_ATTR = {
    "percentage": "regression_percentage",
    "adaptive": "regression_mad",
    "delta": "regression_delta",
    "absolute": "regression_absolute",
}
_HISTORY_FREE_METHODS = frozenset({"absolute"})


def _valid_threshold(value: object) -> float | None:
    """Return ``value`` as a finite float, or ``None`` if it isn't one.

    Rejects bools (``True`` would silently become 1.0) and non-finite numbers
    (a NaN threshold makes every comparison False, so the check would look
    configured but could never fire). Accepts any real number, including
    numpy scalars.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _normalize_overrides(overrides: Any) -> tuple[dict, dict]:
    """Validate ``run_cfg.regression_overrides`` into ``{var: {method: threshold}}``.

    A bare number is shorthand for ``{"absolute": value}``. Malformed entries
    are dropped with a warning, never raised: an unknown method key or a bad
    threshold loses that one check, and a spec left with no valid checks
    falls back to the benchmark-wide method (so a typo'd key can't silently
    disable detection). Only a literal empty spec opts the variable out of
    detection — the variable was explicitly listed with no checks.

    A ``min_history`` key inside a spec is not a check: it is the per-variable
    override of ``regression_min_history`` and is returned separately as the
    second element ``{var: min_history}``. A spec containing only
    ``min_history`` keeps the benchmark-wide method.
    """
    normalized: dict = {}
    min_history: dict = {}
    if not overrides:
        return normalized, min_history
    for var_name, spec in overrides.items():
        shorthand = _valid_threshold(spec)
        if shorthand is not None:
            normalized[var_name] = {"absolute": shorthand}
        elif isinstance(spec, dict):
            valid = {}
            has_min_history = False
            for method, threshold in spec.items():
                if method == "min_history":
                    if (
                        isinstance(threshold, int)
                        and not isinstance(threshold, bool)
                        and (threshold >= 1)
                    ):
                        min_history[var_name] = threshold
                        has_min_history = True
                    else:
                        logger.warning(
                            f"regression_overrides['{var_name}']: 'min_history' must be "
                            f"an int >= 1, got {threshold!r}; ignored"
                        )
                    continue
                if method not in _METHOD_THRESHOLD_ATTR:
                    logger.warning(
                        f"regression_overrides['{var_name}']: unknown method '{method}' ignored"
                    )
                    continue
                valid_threshold = _valid_threshold(threshold)
                if valid_threshold is None:
                    logger.warning(
                        f"regression_overrides['{var_name}']: '{method}' threshold must be "
                        f"a finite number, got {threshold!r}; check ignored"
                    )
                    continue
                valid[method] = valid_threshold
            if valid or (not spec and not has_min_history):
                normalized[var_name] = valid
            elif not has_min_history:
                logger.warning(
                    f"regression_overrides['{var_name}']: no valid checks in spec; "
                    "keeping the benchmark-wide method"
                )
        else:
            logger.warning(
                f"regression_overrides['{var_name}']: expected a finite number or "
                f"{{method: threshold}} dict, got {spec!r}; ignored"
            )
    return normalized, min_history


def _run_check(
    check_method: str,
    threshold: float,
    *,
    var_name: str,
    direction: OptDir,
    current_mean_scalar: np.ndarray,
    time_means_arr: np.ndarray | None,
    historical_clean: np.ndarray,
    dual_band_percentage: float,
    allow_sparse_fallback: bool,
) -> RegressionResult | None:
    """Dispatch one (method, threshold) check for a single variable.

    Shared by the benchmark-wide method and per-variable overrides so both
    paths stay in lockstep. ``dual_band_percentage`` is the adaptive method's
    percent gate (always the benchmark-wide ``regression_percentage``; an
    adaptive override's threshold is its MAD limit). ``allow_sparse_fallback``
    is False for override checks: with sparse history the adaptive detector
    would otherwise degrade to a percentage check at the benchmark-wide
    threshold, contradicting the contract that a listed variable is checked
    only by its spec. Callers must ensure history exists for every method
    outside ``_HISTORY_FREE_METHODS``.
    """
    if check_method == "percentage":
        return detect_percentage(
            var_name, time_means_arr, current_mean_scalar, threshold, direction
        )
    if check_method == "adaptive":
        return detect_adaptive(
            var_name,
            time_means_arr,
            current_mean_scalar,
            regression_mad=threshold,
            direction=direction,
            historical_samples=historical_clean,
            regression_percentage=dual_band_percentage,
            sparse_fallback=allow_sparse_fallback,
        )
    if check_method == "delta":
        return detect_delta(
            var_name, time_means_arr, current_mean_scalar, max_delta=threshold, direction=direction
        )
    if check_method == "absolute":
        return detect_absolute(var_name, current_mean_scalar, limit=threshold, direction=direction)
    raise ValueError(f"Unknown regression check method '{check_method}'")


@dataclass(frozen=True)
class _CellMove:
    """How a cell's interval lies: on the bad side of its reference, and how far."""

    bad_side: bool  # the whole interval lies on the bad side of 0 (or of the limit)
    far_end: float  # the end of the interval farthest from the reference, as a size
    note: str


def _cell_move(
    check_method: str,
    current: np.ndarray,
    hist_runs: np.ndarray,
    threshold: float,
    direction: OptDir,
    alpha: float,
) -> _CellMove | None:
    """The interval of a cell's move, or ``None`` when there is no estimate of its noise.

    For a history check the interval is the two-sided ``1 - alpha`` interval of the
    change in the cell mean (:func:`~bencher.change_stats._cell_change_interval`):
    repeat noise, widened to the noise between runs when 3 or more earlier runs hold
    the cell. For ``absolute`` it is the t interval of the current cell mean against
    the limit. ``bad_side`` is True when the whole interval lies on the bad side.
    """
    if check_method == "absolute":
        interval = _mean_interval(current, alpha)
        if interval is None:
            return None
        _, low, high = interval
        ref, noise = threshold, ""
    else:
        change = _cell_change_interval(list(hist_runs), current, alpha)
        if change is None:
            return None
        _, low, high, noise = change
        ref = 0.0
    up, down = low > ref, high < ref
    if direction == OptDir.minimize:
        bad_side, far = up, high - ref
    elif direction == OptDir.maximize:
        bad_side, far = down, ref - low
    else:
        bad_side, far = up or down, (high - ref if up else ref - low)
    what = "cell mean" if check_method == "absolute" else "change"
    note = f"{100.0 * (1.0 - alpha):.4g}% CI of the {what} [{low:.4g}, {high:.4g}]"
    if noise == _REPEAT_NOISE_ONLY:
        note += f", {_REPEAT_NOISE_ONLY}"
    elif noise:
        note += f", from {noise}"
    return _CellMove(bad_side=bad_side, far_end=far, note=note)


def _margin_of(check_method: str, threshold: float, percent: float, baseline: float) -> float:
    """The size a move must pass to count, in the metric's units (0 for a hard limit)."""
    if check_method == "delta":
        return threshold
    if check_method == "percentage":
        return threshold * abs(baseline) / 100.0
    if check_method == "adaptive":
        return percent * abs(baseline) / 100.0
    return 0.0


def _coord_value(value: Any) -> Any:
    """A coordinate value as a plain Python scalar, for the ``cell`` dict and its label."""
    return value.item() if hasattr(value, "item") else value


def _cell_result(
    result: RegressionResult,
    move: _CellMove,
    key: Any,
    input_dims: list,
    n_cells: int,
    young: bool,
) -> RegressionResult:
    """*result* named for its cell, with the cell's interval in its details."""
    key = key if isinstance(key, tuple) else (key,)
    result.cell = {d: _coord_value(v) for d, v in zip(input_dims, key, strict=True)}
    result.details = f"{result.details}; {move.note} over {n_cells} cells"
    result.young_baseline = young
    return result


def _check_cells(
    da: xr.DataArray,
    checks: dict,
    *,
    var_name: str,
    direction: OptDir,
    is_override: bool,
    dual_band_percentage: float,
    time_coord: np.ndarray,
    young: bool,
) -> tuple[list[RegressionResult], int]:
    """Run each check on every cell of the input grid; return the cells that regressed.

    Also returns the count of cells that are not judged: with one sample on each
    side (or no history) there is no estimate of the noise, so the cell never counts.

    A cell counts when its check fires on the cell mean and the move is clear of the
    cell's noise (:func:`_cell_move`). Each cell's interval is at level
    ``1 - _CELL_ALPHA / m`` over the *m* cells that have a current sample
    (Bonferroni). The noise is the larger of the repeat noise and the noise between
    runs once 3 or more earlier runs hold the cell, so a grid with no change raises a
    false alarm in at most about ``_CELL_ALPHA`` of runs, however many cells it has,
    even when each run moves by an offset. With fewer runs only the repeat noise is
    known and the cell's text says "repeat noise only": an offset can then alarm.

    A cell whose interval clears 0 on the bad side and reaches past the margin, while
    no check fires on its mean, is listed with ``size_unclear``: "changed, size not
    clear". It is not a regression and never fails a run. A cell whose whole interval
    lies between 0 and the margin is a clear move under the margin: it is not listed.
    """
    input_dims = [d for d in da.dims if d not in ("over_time", "repeat")]
    if not input_dims or da.size == 0:  # one cell is the pooled result, or no cell
        return [], 0
    # Reshape with numpy, not `da.stack`: xarray before 2025.8 cannot broadcast a
    # pandas 3 (Arrow-backed) string coordinate over a dimension of length 1, so the
    # stack raised IndexError on a grid such as 5 strings x 1 float.
    values = np.asarray(da.transpose(*input_dims, "over_time", ...).values, dtype=float)
    values = values.reshape(
        -1, da.sizes["over_time"], math.prod(values.shape[len(input_dims) + 1 :])
    )
    index = list(itertools.product(*(da[d].values for d in input_dims)))

    current_counts = np.isfinite(values[:, -1, :]).sum(axis=1)
    n_cells = int((current_counts > 0).sum())
    if n_cells < 2:  # noqa: PLR2004 - one cell is the pooled result
        return [], 0
    alpha = _CELL_ALPHA / n_cells

    out: list[RegressionResult] = []
    not_judged = 0
    for i in np.nonzero(current_counts)[0]:
        current = _clean_1d(values[i, -1, :])
        hist_runs = values[i, :-1, :]
        historical = _clean_1d(hist_runs)
        if not _cell_can_be_judged(checks, len(current), len(historical)):
            not_judged += 1
            continue
        if hist_runs.shape[0] and len(historical):
            with np.errstate(all="ignore"), warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                time_means = np.nanmean(hist_runs, axis=1)
            # A run that did not measure the cell is no part of its history.
            time_means = time_means[np.isfinite(time_means)]
        else:
            time_means = None
        moves: dict[str, _CellMove | None] = {}
        for check_method, threshold in checks.items():
            if check_method == "absolute" and direction == OptDir.none:
                continue
            if check_method not in _HISTORY_FREE_METHODS and time_means is None:
                continue
            key_method = "absolute" if check_method == "absolute" else "history"
            if key_method not in moves:
                moves[key_method] = _cell_move(
                    check_method, current, hist_runs, threshold, direction, alpha
                )
        # A cell counts (regressed, or size not clear) only when its interval lies on
        # the bad side; a check whose interval is missing can still leave it not judged.
        # Skip the checks, the slow part on a large grid, when neither can happen.
        if all(move is not None and not move.bad_side for move in moves.values()):
            continue
        regressed = unjudged_firing = False
        unclear: tuple[RegressionResult, _CellMove] | None = None
        for check_method, threshold in checks.items():
            with_history = check_method not in _HISTORY_FREE_METHODS
            if with_history and time_means is None:
                continue
            if check_method == "absolute" and direction == OptDir.none:
                continue
            result = _run_check(
                check_method,
                threshold,
                var_name=var_name,
                direction=direction,
                current_mean_scalar=np.array([float(current.mean())]),
                time_means_arr=time_means,
                historical_clean=historical,
                dual_band_percentage=dual_band_percentage,
                allow_sparse_fallback=not is_override,
            )
            if result is None:
                continue
            move = moves["absolute" if check_method == "absolute" else "history"]
            if not result.regressed:
                # The interval clears 0 but the mean does not clear the margin: a
                # change whose size the data cannot pin down.
                if (
                    with_history
                    and move is not None
                    and move.bad_side
                    and move.far_end
                    > _margin_of(
                        check_method, threshold, dual_band_percentage, float(historical.mean())
                    )
                    and unclear is None
                ):
                    unclear = (result, move)
                continue
            if move is None or not move.bad_side:
                unjudged_firing |= move is None
                continue
            regressed = True
            out.append(
                _cell_result(result, move, index[i], input_dims, n_cells, with_history and young)
            )
            _attach_plot_metadata(
                out[-1],
                time_coord=time_coord,
                current_samples=current,
                time_means=time_means if with_history else None,
                hist_samples_flat=None,
                hist_x_flat=None,
            )
        if unclear is not None and not regressed:
            result, move = unclear
            result.size_unclear = True
            out.append(_cell_result(result, move, index[i], input_dims, n_cells, young=False))
            result.details = f"{_CHANGED_SIZE_NOT_CLEAR}: {result.details}"
            _attach_plot_metadata(
                result,
                time_coord=time_coord,
                current_samples=current,
                time_means=time_means,
                hist_samples_flat=None,
                hist_x_flat=None,
            )
        not_judged += unjudged_firing
    return out, not_judged


def _cell_can_be_judged(checks: dict, n_current: int, n_history: int) -> bool:
    """Whether some check has an estimate of the cell's noise (see :func:`_cell_move`)."""
    for check_method in checks:
        if check_method == "absolute":
            if n_current >= MIN_SAMPLES:
                return True
        elif n_current and n_history and max(n_current, n_history) >= MIN_SAMPLES:
            return True
    return False


def _history_points_since_birth(dataset: xr.Dataset, da: xr.DataArray) -> int:
    """Historical over_time points available for *da*, excluding the current run.

    Counts from the column's birth coordinate (stamped by history
    reconciliation on freshly added or meaning_version-restarted columns) so
    NaN backfill before the column existed does not inflate its baseline age.
    Columns without a birth marker — as old as the history itself, or a
    dataset without over_time coordinates — count the full window. A birth
    value no longer present in the coordinates means the birth has aged out
    past max_time_events, so the whole (trimmed) window is real history.

    When over_time labels are duplicated (a reused ``TimeEvent``), the birth
    value can match more than one coordinate. We take the *last* occurrence:
    if the column was truly born on the later duplicate this is exact, and if
    it was born on an earlier one this undercounts history — erring toward
    "younger", which is only ever notify-only and never a premature block.
    """
    n_time = int(dataset.sizes.get("over_time", 0))
    birth = da.attrs.get(BIRTH_ATTR)
    if birth is None or "over_time" not in dataset.coords:
        return max(n_time - 1, 0)
    matches = np.nonzero(dataset["over_time"].values == birth)[0]
    start = int(matches[-1]) if len(matches) else 0
    return max(n_time - start - 1, 0)


def _check_pooled(
    da: xr.DataArray,
    current_clean: np.ndarray,
    checks: dict[str, float],
    *,
    var_name: str,
    direction: OptDir,
    is_override: bool,
    dual_band_percentage: float,
    time_coord: np.ndarray,
    young: bool,
) -> list[RegressionResult]:
    """Run each check on the grid mean of *da*; *current_clean* is its current samples."""
    out: list[RegressionResult] = []
    current_mean_scalar = np.array([float(da.isel(over_time=-1).mean(skipna=True).values)])

    # History arrays are only needed by history-based checks; a spec of
    # hard limits alone skips the (growing) history aggregation.
    if any(m not in _HISTORY_FREE_METHODS for m in checks):
        historical_clean = _clean_1d(da.isel(over_time=slice(None, -1)).values)
        time_means_arr, hist_samples_flat, hist_x_flat = _compute_history_arrays(da)
        history_available = time_means_arr is not None and len(historical_clean) > 0
    else:
        historical_clean = np.array([])
        time_means_arr = hist_samples_flat = hist_x_flat = None
        history_available = False

    for check_method, threshold in checks.items():
        with_history = check_method not in _HISTORY_FREE_METHODS
        # History-free checks run from the first recording; the rest need a baseline.
        if with_history and not history_available:
            continue
        result = _run_check(
            check_method,
            threshold,
            var_name=var_name,
            direction=direction,
            current_mean_scalar=current_mean_scalar,
            time_means_arr=time_means_arr,
            historical_clean=historical_clean,
            dual_band_percentage=dual_band_percentage,
            allow_sparse_fallback=not is_override,
        )
        if result is None:
            continue
        # History-free checks (hard limits) gate regardless of baseline age.
        result.young_baseline = with_history and young
        _attach_plot_metadata(
            result,
            time_coord=time_coord,
            current_samples=current_clean,
            time_means=time_means_arr if with_history else None,
            hist_samples_flat=hist_samples_flat if with_history else None,
            hist_x_flat=hist_x_flat if with_history else None,
        )
        out.append(result)
    return out


def detect_regressions(
    dataset: xr.Dataset, bench_cfg: BenchCfg, run_cfg: BenchRunCfg
) -> RegressionReport:
    """Run regression detection on a dataset with over_time dimension.

    For each numeric result variable, dispatches to the detector chosen by
    ``run_cfg.regression_method`` (``percentage``, ``adaptive``, ``delta``, or
    ``absolute``). ``absolute`` runs even with a single over_time point since
    it needs no baseline; every other method requires history.

    Variables named in ``run_cfg.regression_overrides`` are instead checked by
    exactly the methods in their spec (``{method: threshold}``, or a bare
    number as shorthand for an absolute limit), so thresholds — and methods —
    can differ per variable, including multiple independent checks on one
    variable. History-needing override checks skip until history exists
    (including adaptive overrides, which never fall back to a percentage
    check); ``absolute`` checks fire from the first recording.

    Args:
        dataset: xarray Dataset with an over_time dimension.
        bench_cfg: BenchCfg with ``result_vars`` list.
        run_cfg: BenchRunCfg. Reads ``regression_method`` and its
            method-specific threshold: ``regression_percentage`` for
            ``percentage``; ``regression_mad`` (plus ``regression_percentage``
            as a dual-band gate) for ``adaptive``; ``regression_delta`` for
            ``delta``; ``regression_absolute`` for ``absolute``. Also reads
            ``regression_overrides`` for per-variable specs.

    Returns:
        RegressionReport with one result per variable per fired detector/guard.
    """
    report = RegressionReport()

    if "over_time" not in dataset.dims:
        return report

    overrides, min_history_overrides = _normalize_overrides(
        getattr(run_cfg, "regression_overrides", None)
    )
    default_min_history = getattr(run_cfg, "regression_min_history", 1) or 1
    method = run_cfg.regression_method

    regression_percentage = getattr(run_cfg, "regression_percentage", None)
    if regression_percentage is None:
        regression_percentage = _METHOD_DEFAULTS["percentage"]

    if method not in _METHOD_THRESHOLD_ATTR:
        logger.warning(f"Unknown regression method '{method}', falling back to percentage")
        method = "percentage"

    # Resolve the benchmark-wide method into the same {method: threshold} spec
    # shape as an override, so the loop below treats both paths identically. A
    # method whose threshold is unset (and has no default) disables benchmark-
    # wide detection with a warning — but never the overrides, which carry
    # their own thresholds.
    threshold_attr = _METHOD_THRESHOLD_ATTR[method]
    primary_threshold = getattr(run_cfg, threshold_attr, None)
    if primary_threshold is None:
        primary_threshold = _METHOD_DEFAULTS.get(method)
    if primary_threshold is None:
        logger.warning(
            f"regression_method='{method}' requires {threshold_attr} to be set; skipping detection"
        )
        primary_checks = {}
    else:
        primary_checks = {method: primary_threshold}

    # With no history yet, only history-free checks can possibly run — skip
    # the per-variable work entirely when no spec contains one.
    if dataset.sizes["over_time"] < _MIN_POINTS_FOR_STEP:
        specs = [primary_checks, *overrides.values()]
        if not any(m in _HISTORY_FREE_METHODS for spec in specs for m in spec):
            return report

    time_coord = dataset["over_time"].values

    for rv in bench_cfg.result_vars:
        if not isinstance(rv, SCALAR_RESULT_TYPES):
            continue

        var_name = rv.name
        if var_name not in dataset:
            continue

        checks = overrides.get(var_name, primary_checks)
        if not checks:
            continue
        is_override = var_name in overrides

        # A changed points list leaves empty cells; compare only the points of every run.
        da = _points_cells_of_every_run(dataset[var_name], dataset)
        direction = rv.direction if hasattr(rv, "direction") else OptDir.none

        # Points since the column's birth (history reconciliation stamps the
        # birth coordinate on freshly added / meaning_version-restarted
        # columns). A baseline younger than min_history downgrades this
        # variable's history-based regressions to notify-only.
        min_history = min_history_overrides.get(var_name, default_min_history)
        history_points = _history_points_since_birth(dataset, da)

        # Split: historical = all but last, current = last. The grid mean can be
        # empty while a point still has a value (no point is in every run after a
        # new points list); the check of each cell below still runs.
        current_clean = _clean_1d(da.isel(over_time=-1).values)
        if len(current_clean):
            report.results.extend(
                _check_pooled(
                    da,
                    current_clean,
                    checks,
                    var_name=var_name,
                    direction=direction,
                    is_override=is_override,
                    dual_band_percentage=regression_percentage,
                    time_coord=time_coord,
                    young=history_points < min_history,
                )
            )

        # Each cell of the grid as well as the grid mean: a move in one cell barely
        # moves the mean. Only cells that regressed are listed, so a clean report
        # keeps its length. Each cell has its own history: a point that one earlier
        # run left out is judged on the runs that hold it, so the cells get the whole
        # variable, not the points of every run that the pooled mean needs.
        cell_results, not_judged = _check_cells(
            dataset[var_name],
            checks,
            var_name=var_name,
            direction=direction,
            is_override=is_override,
            dual_band_percentage=regression_percentage,
            time_coord=time_coord,
            young=history_points < min_history,
        )
        if not_judged:
            for r in report.results:
                if r.variable == var_name and r.cell is None:
                    r.details = f"{r.details}; {not_judged} cell(s) not judged: too few samples"
        report.results.extend(cell_results)

    return report
