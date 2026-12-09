from __future__ import annotations

import argparse
import logging
import warnings
from copy import deepcopy
from datetime import datetime
from enum import auto
from typing import TYPE_CHECKING, Any, Self, TypeVar

import param
from strenum import LowercaseStrEnum

from bencher.cache_management import CACHE_VERSION
from bencher.execution import Execution
from bencher.history import OnHistoryReset
from bencher.job import Executors
from bencher.optional_deps import pn
from bencher.results.composable_container.composable_container_base import PaneLayout
from bencher.results.laxtex_result import to_latex
from bencher.source_link import SourceIdentity
from bencher.utils import AggFn
from bencher.variables.results import OptDir
from bencher.variables.sweep_base import SUBSAMPLING_DIVISIONS_SAMPLES, describe_variable, hash_sha1
from bencher.variables.time import TimeEvent, TimeSnapshot

if TYPE_CHECKING:
    from collections.abc import Iterable

    # Runtime import would be circular: identity imports this module.
    from bencher.identity import SweepIdentity

logger = logging.getLogger(__name__)

T = TypeVar("T")  # Generic type variable


class ShowMode(LowercaseStrEnum):
    """Display mode for benchmark reports."""

    LIVE = auto()
    HTML = auto()
    PUBLISHED = auto()
    NONE = auto()


_SHOW_ALIASES: dict[bool | str | None, ShowMode] = {
    True: ShowMode.LIVE,
    False: ShowMode.NONE,
    None: ShowMode.NONE,
    "static": ShowMode.HTML,
}


def normalize_show(value: bool | str | ShowMode | None) -> ShowMode:
    """Normalize a ``show`` argument to a :class:`ShowMode`.

    Accepts ``True``/``False``/``None``, any :class:`ShowMode` member, or
    the corresponding string value.  Raises :class:`ValueError` for
    anything else.
    """
    try:
        v = _SHOW_ALIASES.get(value, value)
    except TypeError:
        v = value
    try:
        return ShowMode(v)
    except ValueError:
        raise ValueError(
            f"show must be one of {[m.value for m in ShowMode]} or bool, got {value!r}"
        ) from None


class BenchPlotSrvCfg(param.Parameterized):
    """Configuration for the benchmarking plot server.

    This class defines parameters for controlling how the benchmark visualization
    server operates, including network configuration.

    Attributes:
        port (int): The port to launch panel with
        allow_ws_origin (bool): Add the port to the whitelist (warning will disable remote
                               access if set to true)
        show (bool | str | ShowMode): Where to view the report.
            ``True``/``ShowMode.LIVE`` (default) starts a Panel server and blocks.
            ``ShowMode.HTML`` saves an embedded HTML file and opens it in the browser,
            returning immediately.  ``ShowMode.PUBLISHED`` opens the published URL after
            ``publish=True`` (requires publish).  ``False``/``ShowMode.NONE`` displays
            nothing.
    """

    port: int | None = param.Integer(None, doc="The port to launch panel with")
    allow_ws_origin: bool = param.Boolean(
        False,
        doc="Add the port to the whitelist, (warning will disable remote access if set to true)",
    )
    show = param.ObjectSelector(
        True,
        objects=[True, False, None, "live", "static", "published", "none"],
        doc=(
            "Where to view the report. True/ShowMode.LIVE (default) starts a Panel server "
            "and blocks. ShowMode.HTML saves an embedded HTML file and opens it in the "
            "browser, returning immediately. ShowMode.PUBLISHED opens the published URL "
            "after publish=True (requires publish=True). False/ShowMode.NONE displays nothing."
        ),
    )


class BenchRunCfg(BenchPlotSrvCfg):
    """Configuration class for benchmark execution parameters.

    This class extends BenchPlotSrvCfg to provide comprehensive control over benchmark execution,
    including caching behavior, reporting options, visualization settings, and execution strategy.
    It defines numerous parameters that control how benchmark runs are performed, cached,
    and displayed to the user.

    Two groups of parameters have dedicated guides, because their interactions matter more
    than any single flag:

    * Caching (``cache_results``, ``cache_samples``, ``clear_cache``,
      ``clear_sample_cache``, ``overwrite_sample_cache``, ``run_tag``,
      ``only_plot``, ``cache_size``) — see ``docs/caching.md``, which also records
      which of these have real readers (``only_hash_tag`` does not).
    * Time tracking and regression detection (``over_time``, ``clear_history``,
      ``max_time_events``, ``max_slider_points``, ``show_aggregated_time_tab``,
      ``on_history_reset``, ``time_event``, and the ``regression_*`` family) — see
      ``docs/over_time.md``.

    Quick-start examples::

        # Use defaults — each variable uses its own ``samples`` setting:
        run_cfg = BenchRunCfg()

        # Set a sampling subsampling_divisions (geometrically increasing sample counts):
        run_cfg = BenchRunCfg(subsampling_divisions=5)        # 9 samples per variable
        run_cfg = BenchRunCfg(subsampling_divisions=8)        # 65 samples per variable

        # Or set an exact sample count directly:
        run_cfg = BenchRunCfg(samples_per_var=20)

    Subsampling Divisions-to-samples mapping
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~
    ========= ======= ========= ======= ========= =======
    Subsampling Divisions  Samples Subsampling Divisions  Samples Subsampling Divisions  Samples
    ========= ======= ========= ======= ========= =======
    1         1       5         9       9         129
    2         2       6         17      10        257
    3         3       7         33      11        513
    4         5       8         65      12        1025
    ========= ======= ========= ======= ========= =======

    Attributes:
        repeats (int): The number of times to sample the inputs
        over_time (bool): If true each time the function is called it will plot a
                         timeseries of historical and the latest result
        use_optuna (bool): Show optuna plots
        summarise_constant_inputs (bool): Print the inputs that are kept constant
                                         when describing the sweep parameters
        print_bench_inputs (bool): Print the inputs to the benchmark function
                                  every time it is called
        print_bench_results (bool): Print the results of the benchmark function
                                   every time it is called
        clear_history (bool): Clear historical results
        max_time_events (int): Maximum number of over_time events to retain. None means unlimited.
        max_slider_points (int): Maximum time points in the over_time slider, and in the
                                image, video, rerun and other pane over_time layouts.
                                Defaults to 10, None means all.
        show_aggregated_time_tab (bool): Show the aggregated tab for over_time plots.
                                        Defaults to False.
        show_aggregate_plots (bool): Show aggregated BandResult plots when aggregate is set.
        print_pandas (bool): Print a pandas summary of the results to the console
        print_xarray (bool): Print an xarray summary of the results to the console
        serve_pandas (bool): Serve a pandas summary on the results webpage
        serve_pandas_flat (bool): Serve a flattened pandas summary on the results webpage
        serve_xarray (bool): Serve an xarray summary on the results webpage
        auto_plot (bool): Automatically deduce the best type of plot for the results
        raise_duplicate_exception (bool): Used to debug unique plot names
        cache_results (bool): Benchmark level cache for completed benchmark results
        clear_cache (bool): Clear the cache of saved input->output mappings
        cache_samples (bool): Enable per-sample caching
        only_hash_tag (bool): Dead flag; no reader. The sample cache key is
                             unconditionally tag-only. See docs/caching.md.
        clear_sample_cache (bool): Clear the per-sample cache
        overwrite_sample_cache (bool): Recalculate and overwrite cached sample values
        only_plot (bool): Do not calculate benchmarks if no results are found in cache
        use_holoview (bool): Use holoview for plotting
        nightly (bool): Run a more extensive set of tests for a nightly benchmark
        time_event (str): String representation of a sequence over time
        headless (bool): Run the benchmarks headlessly
        dry_run (bool): Preview sweep grid without executing the benchmark function
        subsampling_divisions (int): Method of defining the number of samples to sweep over
        samples_per_var (int | None): Explicit sample count per variable (overrides subsampling_divisions)
        run_tag (str): Tag for isolating cached results
        run_date (datetime): Date the benchmark run was performed
        executor (Executors): Executor for running the benchmark
        plot_size (int): Sets both width and height of the plot
        plot_width (int): Sets width of the plots
        plot_height (int): Sets height of the plot
    """

    # ==================== EXECUTION PARAMETERS ====================
    # These parameters control how the benchmark function is executed

    repeats: int = param.Integer(1, doc="The number of times to sample the inputs")

    catch: tuple[type[BaseException], ...] = param.Parameter(
        (),
        doc="Exception types a single sample may raise without aborting the sweep. "
        "Default () keeps today's fail-fast behaviour. Spelled exactly as on "
        "Bench.optimize(catch=...), which has had this knob since #962. A caught "
        "sample leaves the missing-value sentinel at its coordinate, is logged at "
        "WARNING, and is recorded in BenchResult.failed_samples; nothing is written "
        "to the sample cache for it, so a transient flake cannot become permanent. "
        "A bare exception type is accepted and wrapped, so catch=RuntimeError and "
        "catch=(RuntimeError,) are the same; anything that is not an exception type "
        "raises TypeError at the start of the run rather than from inside the "
        "sampling loop. Use with fail_on_sample_error -- they are a pair, not "
        "independent "
        "knobs: catch alone turns real breakage into a green run over an "
        "all-sentinel dataset.",
    )

    fail_on_sample_error: bool | float = param.Parameter(
        False,
        doc="Fail the run after the fact if samples were caught. True raises when "
        "any sample failed; a float in (0, 1] raises when the failed *fraction* "
        "reaches it, so a flake is tolerated but a run made of flakes is not. The "
        "fraction is over samples this run *executed*, not over every coordinate: "
        "a cache hit never reached the worker and so could not have failed, and "
        "counting it would make one threshold mean different things on a cold and a "
        "warm cache. A truthy integer is rejected rather than guessed at: 1 could "
        "mean True or 100%, so write True or 1.0. Falsy values (False, 0, 0.0) mean "
        "off; out-of-range thresholds are rejected before sampling starts. The "
        "raise happens after the dataset and report are assembled, so the partial "
        "results survive it -- losing the artifact would defeat catching in the "
        "first place. It fires only for a run that actually sampled: on a "
        "benchmark-result cache hit the loaded result carries a previous run's "
        "failure counts, which are not this run's errors (read n_failed for that).",
    )

    subsampling_divisions: int = param.Integer(
        default=0,
        bounds=(0, 12),
        doc="Controls sample count for every sweep variable at once. "
        "Subsampling Divisions 0 (default) uses each variable's own `samples` setting. "
        "Subsampling Divisions 1-12 override with geometrically increasing counts: "
        "1→1, 2→2, 3→3, 4→5, 5→9, 6→17, 7→33, 8→65, 9→129, 10→257, 11→513, 12→1025. "
        "Use `BenchRunCfg.subsampling_divisions_to_samples(subsampling_divisions)` to query programmatically, "
        "or set `samples_per_var` for a direct sample count.",
    )

    samples_per_var: int | None = param.Integer(
        default=None,
        allow_None=True,
        bounds=(1, None),
        doc="Explicit number of samples per sweep variable. "
        "When set, takes precedence over `subsampling_divisions`. "
        "Example: samples_per_var=20 gives exactly 20 samples for every input variable.",
    )

    executor = param.Selector(
        objects=list(Executors),
        doc="The function can be run serially or in parallel with different futures executors",
    )

    nightly: bool = param.Boolean(
        False, doc="Run a more extensive set of tests for a nightly benchmark"
    )

    headless: bool = param.Boolean(False, doc="Run the benchmarks headlessly")

    dry_run: bool = param.Boolean(
        False,
        doc="When True, plot_sweep() computes the sweep grid and logs a summary "
        "(total combinations, parameter ranges, evaluation count) without "
        "executing the benchmark function.",
    )

    # ==================== CACHE PARAMETERS ====================
    # These parameters control caching behavior at both benchmark and sample level

    cache_results: bool = param.Boolean(
        False,
        doc="This is a benchmark level cache that stores the results of a fully completed benchmark. At the end of a benchmark the values are added to the cache but are not if the benchmark does not complete.  If you want to cache values during the benchmark you need to use the cache_samples option. Beware that depending on how you change code in the objective function, the cache could provide values that are not correct.",
    )

    cache_samples: bool = param.Boolean(
        False,
        doc="If true, every time the benchmark function is called, bencher will check if that value has been calculated before and if so load the from the cache.  Note that the sample level cache is different from the benchmark level cache which only caches the aggregate of all the results at the end of the benchmark. This cache lets you stop a benchmark halfway through and continue. However, beware that depending on how you change code in the objective function, the cache could provide values that are not correct.",
    )

    clear_cache: bool = param.Boolean(
        False, doc=" Clear the cache of saved input->output mappings."
    )

    clear_sample_cache: bool = param.Boolean(
        False,
        doc="Clears the per-sample cache.  Use this if you get unexpected behavior.  The per_sample cache is tagged by the specific benchmark it was sampled from. So clearing the cache of one benchmark will not clear the cache of other benchmarks.",
    )

    overwrite_sample_cache: bool = param.Boolean(
        False,
        doc="If True, recalculate the value and overwrite the value stored in the sample cache",
    )

    only_hash_tag: bool = param.Boolean(
        False,
        doc="DEAD FLAG -- nothing reads this, and setting it changes nothing. The "
        "per-sample cache key is unconditionally hash_sha1((sorted function inputs, "
        "tag)) (see WorkerJob.function_input_signature_pure), so tag-only matching is "
        "always on and cannot be turned off. Benchmarks sharing a tag therefore share "
        "cached samples; use distinct run_tag values to isolate them. This flag "
        "previously documented an opt-in to that behaviour, implying a safer "
        "context-hashing default that does not exist -- see docs/caching.md. Tracked "
        "as W6 in plans/architecture/A4-caching-architecture.md and scheduled for "
        "removal in A5 phase 0.",
    )

    only_plot: bool = param.Boolean(
        False, doc="Do not attempt to calculate benchmarks if no results are found in the cache"
    )

    cache_size: int = param.Integer(
        default=None,
        allow_None=True,
        bounds=(1, None),
        doc="Maximum size of the disk cache in megabytes (MB). If None, uses the default (100 GB).",
    )

    # ==================== DISPLAY PARAMETERS ====================
    # These parameters control console output and reporting

    print_bench_inputs: bool = param.Boolean(
        True, doc="Print the inputs to the benchmark function every time it is called"
    )

    print_bench_results: bool = param.Boolean(
        True, doc="Print the results of the benchmark function every time it is called"
    )

    summarise_constant_inputs: bool = param.Boolean(
        True, doc="Print the inputs that are kept constant when describing the sweep parameters"
    )

    print_pandas: bool = param.Boolean(
        False, doc="Print a pandas summary of the results to the console."
    )

    print_xarray: bool = param.Boolean(
        False, doc="Print an xarray summary of the results to the console"
    )

    serve_pandas: bool = param.Boolean(
        False,
        doc="Serve a pandas summary on the results webpage.  If you have a large dataset consider setting this to false if the page loading is slow",
    )

    serve_pandas_flat: bool = param.Boolean(
        True,
        doc="Serve a flattened pandas summary on the results webpage.  If you have a large dataset consider setting this to false if the page loading is slow",
    )

    serve_xarray: bool = param.Boolean(
        False,
        doc="Serve an xarray summary on the results webpage. If you have a large dataset consider setting this to false if the page loading is slow",
    )

    # ==================== VISUALIZATION PARAMETERS ====================
    # These parameters control plotting and visualization

    auto_plot: bool = param.Boolean(
        True, doc=" Automatically dedeuce the best type of plot for the results."
    )

    use_holoview: bool = param.Boolean(False, doc="Use holoview for plotting")

    use_optuna: bool = param.Boolean(False, doc="show optuna plots")

    plot_size: int | None = param.Integer(default=None, doc="Sets the width and height of the plot")

    plot_width: int | None = param.Integer(
        default=None,
        doc="Sets with width of the plots, this will override the plot_size parameter",
    )

    plot_height: int | None = param.Integer(
        default=None, doc="Sets the height of the plot, this will override the plot_size parameter"
    )

    raise_duplicate_exception: bool = param.Boolean(False, doc=" Used to debug unique plot names.")

    pane_layout = param.Selector(
        default=PaneLayout.grid,
        objects=list(PaneLayout),
        doc="Controls how multi-dimensional data is laid out in panel displays. "
        "'grid' uses rows/columns (default). "
        "'tabs' uses tabs for all outer dimensions. "
        "'tabs_and_grid' uses tabs for the outermost dimension and grid for inner ones.",
    )

    pane_repeat_subsampling_divisions: int | None = param.Integer(
        default=None,
        bounds=(1, None),
        doc="Resolution the 'repeat' dimension is subsampled to in sample panes. "
        "Display-side only: every repeat is still sampled and still counted by the "
        "summary statistics, so a sweep can measure 5 repeats per cell and put the "
        "first 2 on screen. Defaults to None (every repeat gets a pane).",
    )

    backend = param.Selector(
        default="panel",
        objects=["panel", "rerun", "svg"],
        doc="Visualization backend. 'panel' uses the default holoviews/panel plotting pipeline. "
        "'rerun' renders N-dimensional benchmark data in the rerun viewer. "
        "'svg' draws charts as self-contained SVGs that embed in a GitHub PR "
        "(see BenchResult.to_svg_files); charts with no svg twin keep the panel pipeline.",
    )

    svg_layout = param.Selector(
        default="auto",
        objects=["auto", "grid", "frames"],
        doc="How backend='svg' shows the dims a chart does not put on an axis. 'grid' draws "
        "one small panel per combination of their values, all at once, with shared axes, "
        "and a highlight that walks the panels. 'frames' steps one chart through them as "
        "an animation. 'auto' draws a grid up to bn.MAX_SVG_PANELS panels and frames "
        "past it.",
    )

    svg_style = param.Selector(
        default="seaborn-ticks",
        objects=["seaborn", "seaborn-ticks", "plain"],
        doc="The look of backend='svg' charts. 'seaborn-ticks' (the default) draws with "
        "seaborn's ticks style (white axes, outward ticks, no top or right spine) and its "
        "deep palette; 'seaborn' with seaborn's darkgrid style (grey axes, white grid); "
        "'plain' with plain matplotlib (tab10). The seaborn styles need the seaborn extra; without it every "
        "style draws 'plain'.",
    )

    # ==================== TIME & HISTORY PARAMETERS ====================
    # These parameters control time-based features and historical tracking

    over_time: bool = param.Boolean(
        False,
        doc="If true each time the function is called it will plot a timeseries of historical and the latest result.",
    )

    clear_history: bool = param.Boolean(False, doc="Clear historical results")

    history_namespace: str = param.String(
        "",
        doc="Independent history namespace, for example a machine identity. Empty preserves legacy keys.",
    )
    time_event_metadata: dict | None = param.Dict(
        default=None,
        allow_None=True,
        doc="Provenance of this execution, including an ISO-8601 executed_at for ordered history transfers.",
    )
    uuid_events: bool = param.Boolean(
        False, doc="Use execution UUIDs for history unless a time event was explicitly supplied."
    )

    on_history_reset: str = param.Selector(
        default=OnHistoryReset.WARN,
        objects=list(OnHistoryReset),
        doc="Policy for history-affecting schema changes detected at history-load "
        "time (a result column removed or redefined, or the whole history "
        "orphaned by an input/const change). 'warn' (default): log a WARNING "
        "naming the change and continue. 'error': raise HistoryResetError so a "
        "CI run can never silently lose a baseline; use 'warn'/'ignore' for one "
        "run (or clear_history) to acknowledge a deliberate change. 'ignore': "
        "log at DEBUG only. Retained data is never deleted by any policy — "
        "removed columns stay dormant in the stored history and resume if the "
        "variable returns with the same identity.",
    )

    max_time_events: int | None = param.Integer(
        None,
        bounds=(1, None),
        allow_None=True,
        doc="Maximum number of over_time events to retain. "
        "Oldest events are trimmed. Set to None for unlimited.",
    )

    max_slider_points: int | None = param.Integer(
        10,
        bounds=(2, None),
        allow_None=True,
        doc="Maximum number of time points shown in the over_time slider, and in the "
        "over_time layouts of pane results (images, videos, rerun, strings, datasets). "
        "Evenly subsampled (first and last always included). "
        "The aggregated tab still uses all data. "
        "Defaults to 10 to cap embed cost. Set to None for no subsampling.",
    )

    show_aggregated_time_tab: bool = param.Boolean(
        False,
        doc="When over_time is active, show an 'All Time Points (aggregated)' tab "
        "alongside the per-time-point slider. Defaults to False for performance. "
        "Set True to enable the aggregation view.",
    )

    show_aggregate_plots: bool = param.Boolean(
        True,
        doc="When aggregate is set on plot_sweep, show the aggregated BandResult "
        "plots in the auto-plots view. Set False to skip the aggregation "
        "computation and extra render, improving performance.",
    )

    time_event: str | None = param.String(
        None,
        doc="A string representation of a sequence over time, i.e. datetime, pull request number, or run number",
    )

    run_tag: str = param.String(
        default="",
        doc="Define a tag for a run to isolate the results stored in the cache from other runs",
    )

    run_date: datetime = param.Date(
        default=None,
        doc="The date the bench run was performed",
    )

    # ==================== REGRESSION DETECTION PARAMETERS ====================
    # These parameters control automatic regression detection for over_time benchmarks

    regression_detection: bool = param.Boolean(
        False,
        doc="Enable regression detection when over_time is True. After loading history, "
        "statistically compare the latest run against historical data.",
    )

    regression_method: str = param.Selector(
        default="adaptive",
        objects=["percentage", "adaptive", "delta", "absolute"],
        doc="Detection method. 'percentage': mean comparison vs historical mean. "
        "'adaptive': robust MAD-based step + drift test for noisy metrics. "
        "'delta': absolute-unit change vs historical mean (uses regression_delta). "
        "'absolute': hard directional threshold, no history required (uses "
        "regression_absolute).",
    )

    regression_min_history: int = param.Integer(
        default=1,
        bounds=(1, None),
        doc="Minimum number of historical over_time points a result variable "
        "needs before its regressions can *fail* the run. A variable with a "
        "younger baseline (freshly added, or restarted by a meaning_version "
        "bump) still runs detection and reports regressions, but they are "
        "marked young_baseline and never trigger regression_fail — warn-only "
        "until the baseline matures. The default of 1 preserves the previous "
        "behavior (any history gates). Override per variable with a "
        "'min_history' key in regression_overrides.",
    )

    regression_mad: float = param.Number(
        default=3.5,
        doc="Step-test threshold for the 'adaptive' method, in robust MAD-sigma "
        "units. A current value more than this many MAD-sigma from the historical "
        "median (in the regression direction) is flagged. Higher = less sensitive.",
    )

    regression_percentage: float = param.Number(
        default=10.0,
        doc="Minimum directional percent change required to flag a regression. "
        "For 'percentage' method this is the primary threshold. For 'adaptive' "
        "method it acts as a dual-band AND gate alongside regression_mad: a "
        "regression only fires when BOTH the MAD-based test AND the percent "
        "change exceed their thresholds. Suppresses noise-floor false positives "
        "on low-repeat or integer-valued metrics where the MAD noise floor can "
        "collapse to zero.",
    )

    regression_delta: float = param.Number(
        default=None,
        allow_None=True,
        doc="Threshold for regression_method='delta'. Largest acceptable "
        "absolute-unit delta of the current run's mean from the mean of all "
        "historical per-time means, respecting the result variable's OptDir "
        "(minimize: curr - hist must not exceed; maximize: hist - curr must "
        "not exceed). Ignored when regression_method is not 'delta'.",
    )

    regression_absolute: float = param.Number(
        default=None,
        allow_None=True,
        doc="Threshold for regression_method='absolute'. Hard directional limit "
        "the current run's mean must not violate in the direction of the result "
        "variable's OptDir (minimize: ceiling; maximize: floor). No history "
        "required — fires on the first recording. Ignored when regression_method "
        "is not 'absolute'.",
    )

    regression_overrides: dict = param.Dict(
        default=None,
        allow_None=True,
        doc="Per-variable regression check overrides. Maps result variable name "
        "to either a bare number — shorthand for {'absolute': value}, a hard "
        "directional limit (minimize: ceiling; maximize: floor) — or a dict of "
        "{method: threshold} drawn from 'percentage', 'adaptive', 'delta' and "
        "'absolute'. A listed variable is checked by exactly the methods in "
        "its spec instead of the benchmark-wide regression_method, so a "
        "threshold can be loosened or tightened per variable; multiple "
        "entries run as independent checks (e.g. {'percentage': 15.0, "
        "'absolute': 1.0} tracks the trend and holds a hard floor). An empty "
        "dict opts the variable out of regression detection entirely. "
        "'absolute' checks need no history and fire from the very first "
        "recording; the other methods skip until history exists. An adaptive "
        "override's threshold is its MAD limit; the dual-band percent gate "
        "still comes from regression_percentage, and while history is too "
        "sparse for MAD the check skips rather than falling back to a "
        "percentage check. Malformed entries are dropped with a warning, "
        "never raised; a spec left with no valid checks keeps the "
        "benchmark-wide method. Variables not listed keep the benchmark-wide "
        "method, and override names matching no scalar result variable are "
        "silently skipped, so one override map can be shared across "
        "benchmarks with different result_vars.",
    )

    regression_fail: bool = param.Boolean(
        False,
        doc="If True, raise RegressionError when a regression is detected. "
        "Useful for failing CI pipelines on benchmark regressions.",
    )

    def __init__(self, **params: Any) -> None:
        """Initialize BenchRunCfg with current datetime if not provided."""
        if "level" in params:
            warnings.warn(
                "The 'level' parameter is deprecated; use 'subsampling_divisions' instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            params.setdefault("subsampling_divisions", params.pop("level"))
        if "run_date" not in params:
            params["run_date"] = datetime.now()
        super().__init__(**params)

    @staticmethod
    def from_cmd_line() -> BenchRunCfg:  # pragma: no cover
        """Create a BenchRunCfg by parsing command line arguments.

        Parses command line arguments to create a configuration for benchmark runs.

        Returns:
            BenchRunCfg: Configuration object with settings from command line arguments
        """
        parser = argparse.ArgumentParser(description="benchmark")

        parser.add_argument(
            "--use-cache",
            action="store_true",
            help=BenchRunCfg.param.cache_results.doc,
        )

        parser.add_argument(
            "--only-plot",
            action="store_true",
            help=BenchRunCfg.param.only_plot.doc,
        )

        parser.add_argument(
            "--port",
            type=int,
            help=BenchRunCfg.param.port.doc,
        )

        parser.add_argument(
            "--nightly",
            action="store_true",
            help="Turn on nightly benchmarking",
        )

        parser.add_argument(
            "--time_event",
            type=str,
            default=BenchRunCfg.param.time_event.default,
            help=BenchRunCfg.param.time_event.doc,
        )

        parser.add_argument(
            "--repeats",
            type=int,
            default=BenchRunCfg.param.repeats.default,
            help=BenchRunCfg.param.repeats.doc,
        )

        return BenchRunCfg(**vars(parser.parse_args()))

    @staticmethod
    def subsampling_divisions_to_samples(
        subsampling_divisions: int, max_subsampling_divisions: int = 12
    ) -> int:
        """Return the number of samples-per-variable for a given *subsampling_divisions*.

        Args:
            subsampling_divisions: Sampling subsampling_divisions (1-12).
            max_subsampling_divisions: Cap applied before lookup. Defaults to 12.

        Returns:
            The sample count for this subsampling_divisions.

        Raises:
            ValueError: If *subsampling_divisions* is out of range.

        Example::

            >>> BenchRunCfg.subsampling_divisions_to_samples(5)
            9
        """
        if subsampling_divisions < 1 or subsampling_divisions >= len(SUBSAMPLING_DIVISIONS_SAMPLES):
            raise ValueError(
                f"subsampling_divisions must be between 1 and {len(SUBSAMPLING_DIVISIONS_SAMPLES) - 1}, got {subsampling_divisions}"
            )
        return SUBSAMPLING_DIVISIONS_SAMPLES[min(max_subsampling_divisions, subsampling_divisions)]

    @staticmethod
    def level_to_samples(level: int, max_level: int = 12) -> int:
        """Deprecated: use :meth:`subsampling_divisions_to_samples` instead."""
        warnings.warn(
            "'level_to_samples' is deprecated; use 'subsampling_divisions_to_samples' instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return BenchRunCfg.subsampling_divisions_to_samples(
            subsampling_divisions=level, max_subsampling_divisions=max_level
        )

    def deep(self) -> Self:
        return deepcopy(self)

    @classmethod
    def with_defaults(cls, run_cfg: Self | None = None, **defaults: Any) -> Self:
        """Merge *defaults* into *run_cfg*, creating a new instance when needed.

        When *run_cfg* is ``None`` a fresh ``BenchRunCfg`` is created with *defaults*.
        When *run_cfg* is provided, a shallow copy is made and each default is applied
        only if the corresponding field is still at its param-level default value
        (i.e. the caller did not explicitly set it).  The original *run_cfg* is never
        mutated.  This lets benchmark functions declare sensible defaults while still
        allowing callers to override::

            run_cfg = bn.BenchRunCfg.with_defaults(run_cfg, repeats=5, subsampling_divisions=4)

        Raises:
            ValueError: If any key in *defaults* is not a recognised parameter.
        """
        if "level" in defaults:
            warnings.warn(
                "The 'level' parameter is deprecated; use 'subsampling_divisions' instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            defaults.setdefault("subsampling_divisions", defaults.pop("level"))
        unknown = set(defaults) - set(cls.param)
        if unknown:
            raise ValueError(f"Unknown BenchRunCfg parameter(s): {', '.join(sorted(unknown))}")
        if run_cfg is None:
            return cls(**defaults)
        result = deepcopy(run_cfg)
        for key, value in defaults.items():
            if getattr(result, key) == cls.param[key].default:
                setattr(result, key, value)
        return result


class BenchCfg(BenchRunCfg):
    """Complete configuration for a benchmark protocol.

    This class extends BenchRunCfg and provides a comprehensive set of parameters
    for configuring benchmark runs. It maintains a unique hash value based on its
    configuration to ensure that benchmark results can be consistently referenced
    and that plots are uniquely identified across runs.

    The class handles input variables, result variables, constant values, meta variables,
    and various presentation options. It also provides methods for generating
    descriptive summaries and visualizations of the benchmark configuration.

    Attributes:
        input_vars (list): A list of ParameterizedSweep variables to perform a parameter sweep over
        result_vars (list): A list of ParameterizedSweep results to collect and plot
        const_vars (list): Variables to keep constant but are different from the default value
        result_hmaps (list): A list of holomap results
        meta_vars (list): Meta variables such as recording time and repeat id
        all_vars (list): Stores a list of both the input_vars and meta_vars
        iv_time (list[TimeSnapshot | TimeEvent]): Parameter for sampling the same inputs over time
        over_time (bool): Controls whether the function is sampled over time
        name (str): The name of the benchmarkCfg
        title (str): The title of the benchmark
        raise_duplicate_exception (bool): Used for debugging filename generation uniqueness
        bench_name (str): The name of the benchmark and save folder
        description (str): A longer description of the benchmark function
        post_description (str): Comments on the output of the graphs
        has_results (bool): Whether this config has results
        pass_repeat (bool): Whether to pass the 'repeat' kwarg to the benchmark function
        tag (str): Tags for grouping different benchmarks
        hash_value (str): Stored hash value of the config
        plot_callbacks (list): Callables that take a BenchResult and return panel representation

    Parameter interactions:
        The caching and history knobs below are declared on ``BenchRunCfg`` and
        inherited here; the ``run_cfg`` passed to ``plot_sweep`` is merged onto
        the ``BenchCfg`` before the run, so a run_cfg value wins over the one
        stored on the config (except for parameters declared constant, which are
        skipped with a warning).

        Benchmark-level result cache (``cache_results``, ``clear_cache``):
            * The *write* is unconditional. Whenever a sweep actually runs, the
              finished ``BenchResult`` is stored under the config hash regardless
              of ``cache_results`` — so a later run with ``cache_results=True``
              can hit an entry left by a run that had it off.
            * ``cache_results`` controls only the *read*: with it True, a stored
              result under the same config hash is loaded and the entire sweep is
              skipped.
            * ``clear_cache=True`` takes precedence over ``cache_results``: the
              entry is deleted and no read is attempted, so the sweep always
              re-runs (and repopulates the entry at the end).
            * ``only_plot=True`` forces ``cache_results=True``, and turns a cache
              miss into ``FileNotFoundError`` instead of a re-run.

        Per-sample cache (``cache_samples``, ``overwrite_sample_cache``,
        ``clear_sample_cache``):
            * Independent of the benchmark-level cache: this one caches individual
              benchmark-function calls rather than the finished result.
            * With ``cache_samples=False`` no sample cache is opened at all, so
              nothing is read or written per sample and the other two flags have
              nothing to act on — clearing a tag then logs a warning rather than
              letting "nothing happened" look like "the tag was cleared".
            * ``overwrite_sample_cache=True`` keeps writing but stops reading:
              every sample is recomputed and its stored value replaced.
            * ``clear_sample_cache=True`` evicts this benchmark's ``tag`` from the
              sample cache before any sampling starts.

        History and ``over_time`` (``clear_history``, ``max_time_events``):
            * History is only loaded, merged and written back when
              ``over_time=True``. With it False the run is a single snapshot and
              neither ``clear_history`` nor ``max_time_events`` does anything.
            * The history key deliberately excludes result variables, so adding or
              removing a metric reconciles per column instead of orphaning the
              whole series. The benchmark-level result cache above stays strict —
              a hit there requires the exact result-var set.
            * ``clear_history=True`` skips the load: a fresh series starts from
              this run and is written back.
            * ``max_time_events`` trims the merged dataset after reconciliation,
              keeping the newest N events and dropping older ones; ``None`` means
              unlimited. A result variable may additionally carry its own
              ``max_time_events``, which nulls that variable's older cells (and
              deletes any media files they owned) without shortening the shared
              ``over_time`` axis.
    """

    # These six declare *lists of variables*, and "no variables" is spelled `[]`, not
    # `None`. They defaulted to None until plan 23 P12b. That default is what obliged every
    # reader to carry an `or []`, and 26 iteration sites across eight modules did not, so
    # `BenchCfg()` built outside `plot_sweep` raised `TypeError: 'NoneType' object is not
    # iterable` from inside describe/plot code (the per-module breakdown is in plan 23 §10
    # P12b item 1). param.List instantiates mutable defaults per instance -- verified, not
    # assumed -- so `[]` is not shared state.
    input_vars = param.List(
        default=[],
        doc="A list of ParameterizedSweep variables to perform a parameter sweep over",
    )
    result_vars = param.List(
        default=[],
        doc="A list of ParameterizedSweep results collect and plot.",
    )

    const_vars = param.List(
        default=[],
        doc="Variables to keep constant but are different from the default value",
    )

    result_hmaps = param.List(default=[], doc="a list of holomap results")

    execution = param.ClassSelector(
        class_=Execution, default=None, doc="Collection-time identity; excluded from cache keys."
    )

    source = param.ClassSelector(
        class_=SourceIdentity,
        default=None,
        doc="Hash and repo-relative path of the file that defines the benchmark "
        "(bencher.source_link); excluded from cache keys.",
    )

    meta_vars = param.List(
        default=[],
        doc="Meta variables such as recording time and repeat id",
    )
    all_vars = param.List(
        default=[],
        doc="Stores a list of both the input_vars and meta_vars that are used to define a unique hash for the input",
    )
    iv_time = param.List(
        default=[],
        item_type=TimeSnapshot | TimeEvent,
        doc="A parameter to represent the sampling the same inputs over time as a scalar type",
    )

    # Note: over_time is already inherited from BenchRunCfg
    name: str | None = param.String(None, doc="The name of the benchmarkCfg")
    title: str | None = param.String(None, doc="The title of the benchmark")
    raise_duplicate_exception: bool = param.Boolean(
        False, doc="Use this while debugging if filename generation is unique"
    )
    bench_name: str | None = param.String(
        None, doc="The name of the benchmark and the name of the save folder"
    )
    description: str | None = param.String(
        None,
        doc="A place to store a longer description of the function of the benchmark",
    )
    post_description: str | None = param.String(
        None, doc="A place to comment on the output of the graphs"
    )

    has_results: bool = param.Boolean(
        False,
        doc="If this config has results, true, otherwise used to store titles and other bench metadata",
    )

    pass_repeat: bool = param.Boolean(
        False,
        doc="By default do not pass the kwarg 'repeat' to the benchmark function.  Set to true if you want the benchmark function to be passed the repeat number",
    )

    tag: str = param.String(
        "",
        doc="Use tags to group different benchmarks together. By default benchmarks are considered distinct from each other and are identified by the hash of their name and inputs, constants and results and tag, but you can optionally change the hash value to only depend on the tag.  This way you can have multiple unrelated benchmarks share values with each other based only on the tag value.",
    )

    series_id: str = param.String(
        None,
        allow_None=True,
        doc="Names the over_time *trend* this benchmark appends to, independently of "
        "what identifies its configuration. tag partitions storage; series_id names "
        "the trend. Deliberately NOT part of hash_persistent: two benchmarks with the "
        "same name, tag, inputs and consts stay one cache entry whatever their "
        "series_id, and folding it in would re-key every existing cache and history "
        "on upgrade. Declare it to keep a trend across a rename of the worker class "
        "or a change of cache tag; leave it unset and the series is bench_name:tag, "
        "exactly as before.",
    )

    hash_value: str = param.String(
        "",
        doc="store the hash value of the config to avoid having to hash multiple times",
    )

    plot_callbacks = param.List(
        None,
        doc="A callable that takes a BenchResult and returns panel representation of the results",
    )

    agg_over_dims = param.List(
        default=None,
        doc="Dimension names to aggregate over when auto-appending aggregated views. "
        "When set, run_sweep will automatically append CurveResult (mean +/- std) "
        "and BandResult (percentile bands) with these dims collapsed.",
    )
    # The objects derive from AggFn (the single source of the vocabulary, plan 23
    # C11/P11) but stay plain strings: param stores whatever the caller assigns, so
    # readers of this field must construct the enum at the boundary via
    # normalize_agg_fn before matching on it (plan 24 A2/A3).
    agg_fn = param.ObjectSelector(
        default=AggFn.MEAN.value,
        objects=[m.value for m in AggFn],
        doc="Aggregation function to use when agg_over_dims is set.",
    )

    def __init__(self, **params: Any) -> None:
        """Initialize a BenchCfg with the given parameters.

        Args:
            **params (Any): Parameters to set on the BenchCfg
        """
        super().__init__(**params)
        self.plot_lib = None
        self.hmap_kdims = None
        self.iv_repeat = None

    def hash_persistent(self, include_repeats: bool, include_result_vars: bool = True) -> str:
        """Generate a persistent hash for the benchmark configuration.

        Overrides the default hash function because the default hash function does not
        return the same value for the same inputs. This method references only stable
        variables that are consistent across instances of BenchCfg with the same
        configuration.

        ``input_vars`` are folded in list order because their order determines the
        dimension layout of the result arrays. ``result_vars`` and ``const_vars``
        contribute as an *unordered set* (their per-var digests are sorted before
        hashing): result vars become name-keyed xarray data variables and const
        order only affects the title string, so reordering either is a
        presentation change that must not move the cache key.

        Args:
            include_repeats (bool): Whether to include repeats as part of the hash
                                   (True by default except when using the sample cache)
            include_result_vars (bool): Whether result variables contribute to the
                hash. True for the benchmark-level result cache, where a cached
                result must match the exact result-var set. False for the
                over_time history key, so the history survives result-var
                changes and per-column reconciliation can retain, retire, or
                backfill individual columns (see ``bencher.history``).

        Returns:
            str: A persistent hash value for the benchmark configuration
        """
        # Hashing repeats keeps the historical xarray arrays the same size.
        repeats_hash = hash_sha1(self.repeats) if include_repeats else 0

        # NOTE: title is intentionally excluded from the hash so that renaming
        # a benchmark's display title does not invalidate cached results or
        # lose over_time history.  The benchmark is uniquely identified by
        # bench_name + input/result/const vars + tag + over_time + repeats.
        #
        # CACHE_VERSION is folded in so that bumping it atomically invalidates
        # every benchmark-level and over_time history key without relying
        # solely on the on-disk version-file check in ``ensure_cache_version``.
        hash_val = hash_sha1(
            (
                CACHE_VERSION,
                hash_sha1(str(self.bench_name)),
                hash_sha1(self.over_time),
                repeats_hash,
                hash_sha1(self.tag),
            )
        )
        # The three `or []` folds here and below are unreachable since plan 23 P12b gave
        # these fields `default=[]` -- param rejects None outright now. They are kept
        # deliberately, because they are *why* that change could not move a stored digest:
        # `[]` and `None` were already folded identically, so the pre- and post-change
        # digests match (measured, not argued). Deleting them is a provable no-op and is
        # logged as entry L7 of plans/27-cache-version-bump-ledger.md, to be swept with the
        # next CACHE_VERSION bump rather than as a drive-by that removes the evidence.
        for v in self.input_vars or []:
            hash_val = hash_sha1((hash_val, v.hash_persistent()))

        # Folded as sets -- sorted *unique* digests -- so that a variable appearing twice
        # cannot move the key, which is what "unordered set" above has always claimed.
        # A sorted tuple delivered the ordering half of that contract but not the
        # uniqueness half: a repeat appeared twice in the hashed sequence, while the
        # dataset's data_vars and history's per-column metadata are keyed by name and
        # collapsed it. That disagreement is the bug plan 20 documents.
        # validate_declared_vars rejects or dedupes duplicates before they reach here on
        # the plot_sweep path; deduping here too keeps identity correct on the paths that
        # bypass it -- a BenchCfg built or deserialized directly. Configurations without a
        # duplicate hash exactly as before, since sorted(set(xs)) == sorted(xs) when xs is
        # already unique.
        if include_result_vars:
            result_hashes = tuple(sorted({v.hash_persistent() for v in self.result_vars or []}))
        else:
            result_hashes = ()

        const_hashes = tuple(
            sorted(
                {
                    hash_sha1((v[0].hash_persistent(), hash_sha1(v[1])))
                    for v in self.const_vars or []
                }
            )
        )

        return hash_sha1((hash_val, result_hashes, const_hashes))

    def identity(self, run_cfg: BenchRunCfg | None = None) -> SweepIdentity:
        """This config's cache/history/sample keys as an inspectable value.

        *run_cfg* replays the merge :meth:`bencher.bencher.Bench.run_sweep`
        performs before hashing; pass it for a config that has not been run, whose
        ``repeats`` and ``over_time`` are still the class defaults. The replay runs
        against a copy, so asking for an identity never reconfigures *self*.
        """
        from bencher.identity import identity_of

        return identity_of(self, run_cfg)

    @property
    def series(self) -> str:
        """The series this run appends to: the declared ``series_id`` or the default."""
        from bencher.history import default_series_id

        return self.series_id or default_series_id(self.bench_name, self.tag)

    def inputs_as_str(self) -> list[str]:
        """Get a list of input variable names.

        Returns:
            list[str]: List of the names of input variables
        """
        return [i.name for i in self.input_vars]

    def to_latex(self) -> pn.pane.LaTeX | None:
        """Convert benchmark configuration to LaTeX representation.

        Returns:
            pn.pane.LaTeX | None: LaTeX representation of the benchmark configuration
        """
        return to_latex(self)

    def to_cartesian_animation(self) -> str | None:
        """Render an animation of the Cartesian product data collection.

        Delegates to :func:`bencher.results.manim_cartesian.render_animation`.
        Returns the filesystem path to the generated animated SVG, or ``None``
        on failure so callers can degrade gracefully.

        Returns:
            str | None: Path to the rendered animation file, or None on failure.
        """
        try:
            from bencher.results.manim_cartesian import from_bench_cfg, render_animation

            cfg = from_bench_cfg(self)
            return render_animation(cfg, width=350, height=250)
        except (ImportError, AttributeError, ValueError, RuntimeError, OSError):
            # Log the exception so failures remain diagnosable while preserving
            # the existing graceful fallback behavior.
            logger.exception("Failed to render Cartesian animation for bench config %r", self)
            return None

    def describe_sweep(
        self, width: int = 800, accordion: bool = True
    ) -> pn.pane.Markdown | pn.Column:
        """Produce a markdown summary of the sweep settings.

        Args:
            width (int): Width of the markdown panel in pixels. Defaults to 800.
            accordion (bool): Whether to wrap the description in an accordion. Defaults to True.

        Returns:
            pn.pane.Markdown | pn.Column: Panel containing the sweep description
        """
        latex = self.to_latex()
        desc = pn.pane.Markdown(self.describe_benchmark(), width=width)
        if accordion:
            desc = pn.Accordion(("Expand Full Data Collection Parameters", desc))

        sentence = self.sweep_sentence()

        parts = [sentence]
        if latex is not None:
            parts.append(latex)

        # Render Cartesian product animation (gracefully skipped on error)
        animation_path = self.to_cartesian_animation()
        if animation_path is not None:
            from pathlib import Path

            abs_path = str(Path(animation_path).resolve())
            # A base64 <img>, as for ResultSVG: SMIL still plays, and the raw page
            # stays smaller than with Panel's HTML-escaped inline markup.
            parts.append(pn.pane.SVG(abs_path, width=350, encode=True))

        parts.append(desc)
        return pn.Column(*parts)

    def sweep_sentence(self) -> pn.pane.Markdown:
        """Generate a concise summary sentence of the sweep configuration.

        Returns:
            pn.pane.Markdown: A panel containing a markdown summary sentence
        """
        inputs = " by ".join([iv.name for iv in self.all_vars])

        all_vars_lens = [len(iv.values()) for iv in reversed(self.all_vars)]
        if len(all_vars_lens) == 1:
            all_vars_lens.append(1)
        result_sizes = "x".join([str(iv) for iv in all_vars_lens])
        results = ", ".join([rv.name for rv in self.result_vars])

        return pn.pane.Markdown(
            f"Sweeping {inputs} to generate a {result_sizes} result dataframe containing {results}. "
        )

    def describe_benchmark(self) -> str:
        """Generate a detailed string summary of the inputs and results from a BenchCfg.

        Returns:
            str: Comprehensive summary of BenchCfg
        """
        benchmark_sampling_str = ["```text"]
        benchmark_sampling_str.append("")

        benchmark_sampling_str.append("Input Variables:")
        for iv in self.input_vars:
            benchmark_sampling_str.extend(describe_variable(iv, True))

        if self.const_vars and (self.summarise_constant_inputs):
            benchmark_sampling_str.append("\nConstants:")
            for cv in self.const_vars:
                benchmark_sampling_str.extend(describe_variable(cv[0], False, cv[1]))

        benchmark_sampling_str.append("\nResult Variables:")
        for rv in self.result_vars:
            benchmark_sampling_str.extend(describe_variable(rv, False))

        benchmark_sampling_str.append("\nMeta Variables:")
        benchmark_sampling_str.append(f"    run date: {self.run_date}")
        if self.run_tag:
            benchmark_sampling_str.append(f"    run tag: {self.run_tag}")
        if self.subsampling_divisions is not None:
            benchmark_sampling_str.append(
                f"    bench subsampling_divisions: {self.subsampling_divisions}"
            )
        benchmark_sampling_str.append(f"    cache_results: {self.cache_results}")
        benchmark_sampling_str.append(f"    cache_samples {self.cache_samples}")
        benchmark_sampling_str.append(f"    only_hash_tag: {self.only_hash_tag}")
        benchmark_sampling_str.append(f"    executor: {self.executor}")

        for mv in self.meta_vars:
            benchmark_sampling_str.extend(describe_variable(mv, True))

        benchmark_sampling_str.append("```")

        return "\n".join(benchmark_sampling_str)

    def to_title(self, panel_name: str | None = None) -> pn.pane.Markdown:
        """Create a markdown panel with the benchmark title.

        Args:
            panel_name (str | None): The name for the panel. Defaults to the benchmark title.

        Returns:
            pn.pane.Markdown: A panel with the benchmark title as a heading
        """
        if panel_name is None:
            panel_name = self.title
        return pn.pane.Markdown(f"# {self.title}", name=panel_name)

    def to_description(self, width: int = 800) -> pn.pane.Markdown:
        """Create a markdown panel with the benchmark description.

        Args:
            width (int): Width of the markdown panel in pixels. Defaults to 800.

        Returns:
            pn.pane.Markdown: A panel with the benchmark description
        """
        return pn.pane.Markdown(self.description or "", width=width)

    def to_post_description(self, width: int = 800) -> pn.pane.Markdown:
        """Create a markdown panel with the benchmark post-description.

        Args:
            width (int): Width of the markdown panel in pixels. Defaults to 800.

        Returns:
            pn.pane.Markdown: A panel with the benchmark post-description
        """
        return pn.pane.Markdown(self.post_description or "", width=width)

    def to_sweep_summary(
        self,
        name: str | None = None,
        description: bool = True,
        describe_sweep: bool = True,
        results_suffix: bool = True,
        title: bool = True,
    ) -> pn.Column:
        """Produce panel output summarising the title, description and sweep setting.

        Args:
            name (str | None): Name for the panel. Defaults to benchmark title or
                                 "Data Collection Parameters" if title is False.
            description (bool): Whether to include the benchmark description. Defaults to True.
            describe_sweep (bool): Whether to include the sweep description. Defaults to True.
            results_suffix (bool): Whether to add a "Results:" heading. Defaults to True.
            title (bool): Whether to include the benchmark title. Defaults to True.

        Returns:
            pn.Column: A panel with the benchmark summary
        """
        if name is None:
            name = self.title if title else "Data Collection Parameters"
        col = pn.Column(name=name)
        if title:
            col.append(self.to_title())
        if self.description is not None and description:
            col.append(self.to_description())
        if describe_sweep:
            col.append(self.describe_sweep())
        if results_suffix:
            col.append(pn.pane.Markdown("## Results:"))
        return col

    @staticmethod
    def partition_input_vars(vars_: Iterable[param.Parameter]) -> tuple[list, list]:
        """Split variables into (optimized, non-optimized) based on the optimize flag."""
        opt = [v for v in vars_ if getattr(v, "optimize", True)]
        non_opt = [v for v in vars_ if not getattr(v, "optimize", True)]
        return opt, non_opt

    @property
    def optimized_input_vars(self) -> list:
        """Return input variables where optimize=True (suggested by Optuna)."""
        return self.partition_input_vars(self.input_vars or [])[0]

    @property
    def non_optimized_input_vars(self) -> list:
        """Return input variables where optimize=False (swept/aggregated, not suggested)."""
        return self.partition_input_vars(self.input_vars or [])[1]

    def optuna_targets(self, as_var: bool = False) -> list[Any]:
        """Get the list of result variables that are optimization targets.

        Args:
            as_var (bool): If True, return the variable objects rather than their names.
                          Defaults to False.

        Returns:
            list[Any]: List of result variable names or objects that are optimization targets
        """
        targets = []
        for rv in self.result_vars:
            if hasattr(rv, "direction") and rv.direction != OptDir.none:
                if as_var:
                    targets.append(rv)
                else:
                    targets.append(rv.name)
        return targets


class DimsCfg:
    """A class to store data about the sampling and result dimensions.

    This class processes a BenchCfg object to extract and organize information about
    the dimensions of the benchmark, including names, ranges, sizes, and coordinates.
    It is used to set up the structure for analyzing and visualizing benchmark results.

    Attributes:
        dims_name (list[str]): Names of the benchmark dimensions
        dim_ranges (list[list[Any]]): Values for each dimension
        dims_size (list[int]): Size (number of values) for each dimension
        dim_ranges_index (list[list[int]]): Indices for each dimension value
        dim_ranges_str (list[str]): String representation of dimension ranges
        coords (dict[str, list[Any]]): Mapping of dimension names to their values
    """

    def __init__(self, bench_cfg: BenchCfg) -> None:
        """Initialize the DimsCfg with dimension information from a benchmark configuration.

        Extracts dimension names, ranges, sizes, and coordinates from the provided benchmark
        configuration for use in organizing and analyzing benchmark results.

        Args:
            bench_cfg (BenchCfg): The benchmark configuration containing dimension information
        """
        self.dims_name: list[str] = [i.name for i in bench_cfg.all_vars]

        self.dim_ranges: list[list[Any]] = [i.values() for i in bench_cfg.all_vars]
        self.dims_size: list[int] = [len(p) for p in self.dim_ranges]
        self.dim_ranges_index: list[list[int]] = [list(range(i)) for i in self.dims_size]
        self.dim_ranges_str: list[str] = [f"{s}\n" for s in self.dim_ranges]
        self.coords: dict[str, list[Any]] = dict(zip(self.dims_name, self.dim_ranges, strict=True))

        logger.debug(f"dims_name: {self.dims_name}")
        logger.debug(f"dim_ranges {self.dim_ranges_str}")
        logger.debug(f"dim_ranges_index {self.dim_ranges_index}")
        logger.debug(f"coords: {self.coords}")
