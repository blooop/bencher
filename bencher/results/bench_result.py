from __future__ import annotations

import contextlib
import logging
import warnings
from typing import TYPE_CHECKING, Any

from bencher.optional_deps import pn
from bencher.results.bench_result_base import EmptyContainer, ReduceType
from bencher.results.composable_container.composable_container_base import (
    ComposeType,
    PaneLayout,
)
from bencher.results.composable_container.composable_container_panel import (
    ComposableContainerPanel,
)
from bencher.results.render_failure import report_render_failure

try:
    from bencher.results.rerun_result import RerunResult
except ModuleNotFoundError:

    class RerunResult:
        pass


from bencher.plugins.bench_data import BenchData, RunMeta
from bencher.plugins.builtins import (
    CALLBACK_TO_PLUGIN,
    PANES_PLUGIN_NAME,
    register_builtin_plugins,
)
from bencher.plugins.registry import decisions_to_table, get_registry
from bencher.results.dataset_result import DataSetResult
from bencher.results.histogram_result import HistogramResult
from bencher.results.holoview_results.band_result import BandResult
from bencher.results.holoview_results.bar_result import BarResult
from bencher.results.holoview_results.curve_result import CurveResult

# Updated imports for distribution result classes
from bencher.results.holoview_results.distribution_result.box_whisker_result import BoxWhiskerResult
from bencher.results.holoview_results.distribution_result.scatter_jitter_result import (
    ScatterJitterResult,
)
from bencher.results.holoview_results.distribution_result.violin_result import ViolinResult
from bencher.results.holoview_results.heatmap_result import HeatmapResult
from bencher.results.holoview_results.holoview_result import (
    DEFAULT_PLOT_SIZE,
    HoloviewResult,
)
from bencher.results.holoview_results.line_result import LineResult
from bencher.results.holoview_results.scatter_result import ScatterResult
from bencher.results.holoview_results.surface_result import SurfaceResult
from bencher.results.holoview_results.table_result import TableResult
from bencher.results.holoview_results.tabulator_result import TabulatorResult
from bencher.results.holoview_results.xy_curve_result import XYCurveResult
from bencher.results.holoview_results.xy_hexbin_result import XYHexbinResult
from bencher.results.holoview_results.xy_histogram_result import XYHistogramResult
from bencher.results.holoview_results.xy_scatter_result import XYScatterResult
from bencher.results.optuna_result import OptunaResult
from bencher.results.pane_result import PaneResult
from bencher.results.rerun_summary import RerunSummaryResult
from bencher.results.rerun_timeline import RerunTimelineResult
from bencher.results.svg_result import SvgResult
from bencher.results.video_summary import VideoSummaryResult
from bencher.results.volume_result import VolumeResult
from bencher.utils import AggFn, listify, resolve_aggregate

if TYPE_CHECKING:
    # Runtime import would be circular: identity imports bench_cfg, which this
    # module's own import chain pulls in.
    from collections.abc import Callable, Sequence

    import pandas as pd
    from param import Parameter

    from bencher.bench_cfg import BenchCfg
    from bencher.identity import SweepIdentity
    from bencher.regression import RegressionResult

logger = logging.getLogger(__name__)

# What `to_auto` puts in an otherwise empty row. A constant because `to_auto_plots`
# renders the pane group on its own and has to tell "nothing to show" apart from a
# real pane -- matching the sentence as a literal in two places would rot.
NO_PLOTTERS_MESSAGE = "No Plotters are able to represent these results"


def _says_nothing_to_show(panes: pn.layout.ListPanel) -> bool:
    """Whether a ``to_auto`` result is only its "nothing to show" placeholder."""
    return (
        len(panes) == 1
        and isinstance(panes[0], pn.pane.Markdown)
        and panes[0].object == NO_PLOTTERS_MESSAGE
    )


def _callback_name(cb: Callable) -> str:
    """A readable name for a plot callback, also when ``add_plot_callback`` wrapped it in a partial."""
    # The object's own __name__ first, then the wrapped function's. repr() only as
    # the fallback: a getattr default is evaluated first, and a __repr__ that
    # raises would then escape the failure handler that calls this.
    name = getattr(cb, "__name__", None)
    if isinstance(name, str):
        return name
    func = getattr(cb, "func", cb)
    name = getattr(func, "__name__", None)
    return name if isinstance(name, str) else repr(func)


class _HeldRenderFailures:
    """Report render failures, but hold their warnings until every plot has run.

    A filter that turns the warning into an error (``-W error``) would otherwise
    raise inside report_render_failure, before it builds the failure pane, and stop
    the plots after the failed one. Call :meth:`release` after the loop to emit the
    held warnings, so such a filter still raises, once every plot has had its turn.
    """

    def __init__(self) -> None:
        self._held: list[warnings.WarningMessage] = []

    def report(self, what: str, exc: BaseException) -> pn.pane.Markdown:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            pane = report_render_failure(what, exc)
        self._held.extend(caught)
        return pane

    def release(self) -> None:
        """Emit the held warnings, attributed to the caller of the rendering method."""
        held, self._held = self._held, []
        for w in held:
            warnings.warn(w.message, stacklevel=3)

    def release_on_error(self) -> None:
        """Emit the held warnings while an exception propagates.

        A filter that turns a warning into an error must not replace that exception,
        so such an error is suppressed and the caller re-raises the original.
        """
        held, self._held = self._held, []
        for w in held:
            with contextlib.suppress(Warning):
                warnings.warn(w.message, stacklevel=3)


class BenchResult(
    # RerunResult resolves to either the real class or a fallback stub via the
    # try/except import above; ty sees that union and can't compute an MRO, but at
    # runtime exactly one definition is bound.
    RerunResult,  # ty: ignore[unsupported-base]
    VolumeResult,
    BoxWhiskerResult,
    ViolinResult,
    ScatterJitterResult,
    ScatterResult,
    LineResult,
    BarResult,
    HeatmapResult,
    CurveResult,
    BandResult,
    SurfaceResult,
    HistogramResult,
    # Late in the base list (but before their base HoloviewResult) so they never
    # shadow the earlier renderers; BenchResult must inherit them for the named-only
    # plugin callbacks (TabulatorResult.to_plot -> self.to_tabulator) to be callable
    # unbound on a BenchResult.
    TableResult,
    TabulatorResult,
    XYScatterResult,
    XYCurveResult,
    XYHistogramResult,
    XYHexbinResult,
    HoloviewResult,
    VideoSummaryResult,
    RerunSummaryResult,
    RerunTimelineResult,
    DataSetResult,
    OptunaResult,
    SvgResult,
):
    """Contains the results of the benchmark and has methods to cast the results to various datatypes and graphical representations."""

    def __init__(self, bench_cfg: BenchCfg) -> None:
        """Initialize a BenchResult instance.

        Args:
            bench_cfg: The benchmark configuration object containing settings and result data
        """
        VolumeResult.__init__(self, bench_cfg)
        HoloviewResult.__init__(self, bench_cfg)
        self.timings = None  # Populated by Bench.run_sweep() with SweepTimings
        # Samples that failed without aborting the sweep: raised and tolerated
        # because of run_cfg.catch, or dropped for breaking the worker contract
        # (None return / wrong-shape ResultVec — recorded unconditionally).
        self.failed_samples: list = []
        # Samples this run actually executed, set by calculate_benchmark_results.
        # Needed because neither the dataset's own size nor the job count is the
        # answer: the former grows once over_time history is merged in, and the
        # latter counts cache hits that never reached the worker.
        self.n_attempted: int = 0
        self.collected_identity: SweepIdentity | None = None
        self.collected_series: str | None = None

    @classmethod
    def from_dataframe(
        cls,
        df: pd.DataFrame,
        input_vars: list[str],
        result_vars: list[str | Parameter],
        *,
        bench_name: str = "imported",
        title: str | None = None,
    ) -> BenchResult:
        """Make a result from a table of samples that you measured outside bencher.

        Each row is one sample. Rows with equal values in the ``input_vars`` columns
        become repeats of one point, in row order; a point with fewer rows is padded
        with NaN. The result is a points sweep (one ``point`` dim, the inputs as
        coordinates), so ``bencher compare``, claims, ``result_to_json`` and the report
        accept it. Compare pairs it with another points result by input values; against
        a grid sweep each metric is "not comparable". It does not fill the sample cache and does not join a history.

        Args:
            df: one row per sample.
            input_vars: the names of the input columns.
            result_vars: result columns: a name (becomes a ``ResultFloat``) or a
                ``ResultFloat`` or ``ResultBool`` whose ``name`` is the column name.
            bench_name: the benchmark name of the result.
            title: the title of the result; defaults to ``bench_name``.

        Raises:
            ValueError: a missing column, no rows, an empty input value, a result
                column that is not numeric, a column named ``point``, ``repeat`` or
                ``over_time``, or a column that is both an input and a result. The
                message names the column.
            TypeError: a result var that is not a ``ResultFloat`` or ``ResultBool``.
        """
        from bencher.results.points_result import _points_result

        return _points_result(df, input_vars, result_vars, bench_name=bench_name, title=title)

    @property
    def n_failed(self) -> int:
        """How many samples raised and were tolerated.

        Tolerance without accounting is worse than fail-fast: without this a run
        in which *every* sample failed would produce an all-sentinel dataset, a
        valid-looking report and a successful exit.
        """
        # getattr, not self.failed_samples: BenchResult objects are pickled into
        # the benchmark cache, and unpickling restores __dict__ without calling
        # __init__ -- so a result cached by a pre-plan-21 bencher has no such
        # attribute at all. Reading it directly turns "upgrade, then set
        # fail_on_sample_error, then hit a warm cache" into an AttributeError.
        return len(getattr(self, "failed_samples", ()))

    @property
    def failed_fraction(self) -> float:
        """Failed samples as a fraction of the samples this run *executed*.

        Cache hits are excluded from the denominator deliberately: they never
        reached the worker and so could not have failed. Counting them would make
        one ``fail_on_sample_error`` threshold mean different things on a cold and
        a warm cache -- the single failure in a 4-sample sweep whose other 3 came
        from cache is 100% of what ran, not 25%.
        """
        attempted = getattr(self, "n_attempted", 0)  # absent on pre-plan-21 pickles
        return self.n_failed / attempted if attempted else 0.0

    def failed_samples_markdown(self, max_rows: int = 20) -> str:
        """Markdown summary of this run's failed samples, for the report.

        Bencher's contract is that a failing or contract-breaking sample never
        aborts a sweep (the expensive samples already collected must survive),
        so the report has to carry the loudness instead: this block is
        auto-inserted by :meth:`to_auto_plots` whenever ``n_failed > 0``.
        """
        attempted = getattr(self, "n_attempted", 0)
        of_attempted = f" of {attempted} executed" if attempted else ""
        lines = [
            "### ⚠ Failed samples\n",
            (
                f"**{self.n_failed}{of_attempted} sample(s) failed.** Their cells hold "
                f"the missing-value sentinel and are excluded from reductions.\n"
            ),
            "| Inputs | Error |",
            "|--------|-------|",
        ]
        failures = getattr(self, "failed_samples", ())
        for failure in failures[:max_rows]:
            inputs = ", ".join(f"{k}={v}" for k, v in failure.inputs.items()) or "—"
            # First line of the exception repr; the full traceback is in the log.
            error = failure.exception.splitlines()[0] if failure.exception else "—"
            lines.append(f"| {inputs} | {error} |")
        if len(failures) > max_rows:
            lines.append(f"\n*… and {len(failures) - max_rows} more (see the run log).*")
        return "\n".join(lines)

    @property
    def identity(self) -> SweepIdentity:
        """The keys this result was stored under, as an inspectable value.

        The config has already been through ``run_sweep``'s run_cfg merge, so no
        run config is needed here.
        """
        from bencher.identity import identity_of

        return getattr(self, "collected_identity", None) or identity_of(self.bench_cfg)

    @classmethod
    def from_existing(cls, original: BenchResult) -> BenchResult:
        new_instance = cls(original.bench_cfg)
        new_instance.ds = original.ds
        new_instance.bench_cfg = original.bench_cfg
        new_instance.plt_cnt_cfg = original.plt_cnt_cfg
        new_instance.regression_report = original.regression_report
        new_instance.collected_identity = getattr(original, "collected_identity", None)
        new_instance.collected_series = getattr(original, "collected_series", None)
        # A render-time cache dir override has to reach whatever object actually
        # renders the cells, and that is this one, not the original.
        new_instance.blob_cache_dir = getattr(original, "blob_cache_dir", None)
        return new_instance

    def to(
        self,
        result_type: BenchResult,
        result_var: Parameter | None = None,
        override: bool = True,
        reduce: ReduceType | None = None,
        # Aggregation controls (applied in filter())
        aggregate: bool | int | list[str] | None = None,
        agg_fn: AggFn | str = AggFn.MEAN,
        **kwargs: Any,
    ) -> BenchResult:
        """Return the current instance of BenchResult.

        Returns:
            BenchResult: The current instance of the benchmark result
        """
        input_var_names = [iv.name for iv in self.bench_cfg.input_vars]
        agg_over_dims = resolve_aggregate(aggregate, input_var_names)

        result_instance = result_type(self.bench_cfg)
        result_instance.ds = self.ds
        result_instance.plt_cnt_cfg = self.plt_cnt_cfg
        # getattr: a result pickled before dataset_list existed (or with it stripped)
        # must still render — the legacy read path degrades to a placeholder instead.
        result_instance.dataset_list = getattr(self, "dataset_list", [])
        result_instance.regression_report = self.regression_report
        # Same as from_existing: the override follows the object that renders.
        result_instance.blob_cache_dir = getattr(self, "blob_cache_dir", None)
        # Build kwargs for the plot call, only include reduce if explicitly set
        plot_kwargs = {
            "result_var": result_var,
            "override": override,
            "agg_over_dims": agg_over_dims,
            "agg_fn": agg_fn,
        }
        if reduce is not None:
            plot_kwargs["reduce"] = reduce
        plot_kwargs.update(kwargs)
        return result_instance.to_plot(**plot_kwargs)

    @staticmethod
    def default_plot_callbacks() -> list[callable]:
        """Get the default list of plot callback functions.

        Kept as the legacy reference for the default chart set. ``to_auto`` no longer
        calls it: it dispatches through the plot plugin registry, whose registration
        order in :mod:`bencher.plugins.builtins` sets the order plots appear in --
        which is not this list's order (the pane group leads the report).

        Returns:
            list[callable]: A list of plotting callback functions
        """
        return [
            # VideoSummaryResult.to_video_summary, #quite expensive so not turned on by default
            BarResult.to_plot,
            BoxWhiskerResult.to_plot,
            # ViolinResult.to_violin,
            # ScatterJitterResult.to_plot,
            CurveResult.to_plot,
            LineResult.to_plot,
            HeatmapResult.to_plot,
            HistogramResult.to_plot,
            VolumeResult.to_plot,
            # PanelResult.to_video,
            PaneResult.to_panes,
        ]

    @staticmethod
    def plotly_callbacks() -> list[callable]:
        """Get the list of Plotly-specific callback functions.

        Returns:
            list[callable]: A list of Plotly-based visualization callback functions
        """
        return [SurfaceResult.to_surface, VolumeResult.to_volume]

    def plot(self) -> pn.panel:
        """Plots the benchresult using the plot callbacks defined by the bench run.

        This method uses the plot_callbacks defined in the bench_cfg to generate
        plots for the benchmark results.

        Returns:
             pn.panel: A panel representation of the results, or None if no plot_callbacks defined
        """
        if self.bench_cfg.plot_callbacks is not None:
            col = pn.Column()
            failures = _HeldRenderFailures()
            for cb in self.bench_cfg.plot_callbacks:
                try:
                    col.append(cb(self))
                except Exception as exc:  # noqa: BLE001 - a failed callback shows as a pane
                    col.append(failures.report(f"Plot callback '{_callback_name(cb)}'", exc))
            failures.release()
            return col
        return None

    def to_bench_data(self, render_kwargs: dict | None = None) -> BenchData:
        """Snapshot this result as the frozen plugin data contract.

        The transitional ``legacy_result``/``render_kwargs`` fields carry the live
        result object and the plot kwargs for the wrapped built-in renderers; they
        disappear once renderers consume BenchData directly.

        Returns:
            BenchData: The frozen data handle plot plugins receive.
        """
        return BenchData(
            dataset=self.ds,
            input_vars=tuple(self.bench_cfg.input_vars),
            result_vars=tuple(self.bench_cfg.result_vars),
            plt_cnt_cfg=self.plt_cnt_cfg,
            run_meta=RunMeta(name=self.bench_cfg.bench_name or ""),
            legacy_result=self,
            render_kwargs=render_kwargs if render_kwargs is not None else {},
        )

    def to_auto(
        self,
        plot_list: list[callable | str] | None = None,
        remove_plots: list[callable | str] | None = None,
        default_container: Callable[[], pn.layout.ListPanel] | None = None,
        override: bool = False,  # false so that plots that are not supported are not shown
        numeric_only: bool = False,
        backend: str | None = None,
        **kwargs: Any,
    ) -> pn.layout.ListPanel:
        """Automatically generate plots by dispatching through the plot plugin registry.

        Every registered plugin whose match rule fits this sweep renders, in
        priority order — the built-in chart types (registered in
        :mod:`bencher.plugins.builtins`) plus any user plugins registered with
        ``bencher.register_plugin`` / ``@bencher.plot_plugin`` or discovered via
        the ``bencher.plot_plugins`` entry-point group.

        Args:
            plot_list (list[callable | str], optional): Restrict to these plots. Entries are
                plugin names ("line", "heatmap", ...) or, for backward compatibility, legacy
                plot callbacks (e.g. ``LineResult.to_plot``); unrecognized callables are
                invoked directly as before. Defaults to None (all matching plugins).
            remove_plots (list[callable | str], optional): Plots to exclude, same entry
                forms as plot_list. Defaults to None.
            default_container (type, optional): Default container type for the plots. Defaults to pn.Column.
            override (bool, optional): Whether to override unsupported plots. Defaults to False.
            numeric_only (bool, optional): When True, skip the pane-type result plugin
                (images, videos, rerun, etc.) that cannot be numerically aggregated.
                Defaults to False.
            backend (str, optional): Preferred rendering backend. Chart types the
                preferred backend implements render through it; the rest keep their
                best other implementation. Defaults to None (highest priority wins).
            **kwargs: Additional keyword arguments for plot configuration.

        Returns:
            pn.layout.ListPanel: `default_container` holding the generated plots (one
                pane per plugin that rendered), or holding a "nothing to show" message
                when none did. Iterable and indexable like the list the annotation used
                to claim, which is how callers already treat it.
        """
        self.plt_cnt_cfg.print_debug = False
        include_names, extra_callbacks = self._normalize_plot_list(listify(plot_list))
        exclude_names, extra_callbacks = self._plot_exclusions(
            listify(remove_plots), extra_callbacks, numeric_only
        )

        kwargs = self.set_plot_size(**kwargs)
        data = self.to_bench_data(render_kwargs=dict(override=override, **kwargs))

        if default_container is None:
            default_container = pn.Column
        row = EmptyContainer(default_container())
        failures = _HeldRenderFailures()
        for plugin in get_registry().select(
            data, include=include_names, exclude=exclude_names or None, backend=backend
        ):
            try:
                row.append(plugin.render(data))
            except Exception as exc:  # noqa: BLE001 - a failed plugin shows as a pane
                row.append(failures.report(f"Plot plugin '{plugin.name}'", exc))
        for plot_callback in extra_callbacks:
            try:
                row.append(plot_callback(self, override=override, **kwargs))
            except Exception as exc:  # noqa: BLE001 - a failed callback shows as a pane
                row.append(failures.report(f"Plot callback '{_callback_name(plot_callback)}'", exc))

        self.plt_cnt_cfg.print_debug = True
        failures.release()
        if len(row.pane) == 0:
            row.append(pn.pane.Markdown(NO_PLOTTERS_MESSAGE))
        return row.pane

    def explain_selection(
        self,
        plot_list: list[callable | str] | None = None,
        remove_plots: list[callable | str] | None = None,
        numeric_only: bool = False,
        backend: str | None = None,
    ) -> str:
        """Why each registered plugin would or wouldn't render for this result.

        Runs the same selection `to_auto` uses (same plot_list/remove_plots
        normalization) and renders the full decision table — chosen plugins first,
        each rejected one with the first gate that dropped it (named-only, missing
        capability, shape-filter mismatch, superseded backend, ...).

        Returns:
            str: A text table, one row per registered plugin.
        """
        include_names, _ = self._normalize_plot_list(listify(plot_list))
        exclude_names, _ = self._plot_exclusions(listify(remove_plots), [], numeric_only)
        decisions = get_registry().explain(
            self.to_bench_data(),
            include=include_names,
            exclude=exclude_names or None,
            backend=backend,
        )
        return decisions_to_table(decisions)

    @staticmethod
    def _normalize_plot_list(
        plot_list: list[callable | str] | None,
    ) -> tuple[list[str] | None, list[callable]]:
        """Split a to_auto plot_list into registry names and legacy callables.

        Known callbacks translate to their plugin names; unknown callables keep
        working through the legacy direct-call path. None means "no restriction"
        (all registered plugins participate).
        """
        if plot_list is None:
            return None, []
        include_names: list[str] = []
        extra_callbacks: list[callable] = []
        for entry in plot_list:
            if isinstance(entry, str):
                include_names.append(entry)
            elif entry in CALLBACK_TO_PLUGIN:
                include_names.append(CALLBACK_TO_PLUGIN[entry])
            else:
                extra_callbacks.append(entry)
        return include_names, extra_callbacks

    @staticmethod
    def _plot_exclusions(
        remove_plots: list[callable | str] | None,
        extra_callbacks: list[callable],
        numeric_only: bool,
    ) -> tuple[set[str], list[callable]]:
        """Compute the plugin names to exclude and drop removed legacy callables."""
        exclude_names: set[str] = set()
        if numeric_only:
            exclude_names.add(PANES_PLUGIN_NAME)
        kept_callbacks = list(extra_callbacks)
        if remove_plots is not None:
            for entry in remove_plots:
                if isinstance(entry, str):
                    exclude_names.add(entry)
                elif entry in CALLBACK_TO_PLUGIN:
                    exclude_names.add(CALLBACK_TO_PLUGIN[entry])
                elif entry in kept_callbacks:
                    kept_callbacks.remove(entry)
        return exclude_names, kept_callbacks

    def to_auto_plots(
        self,
        extra_panels: Sequence[Callable[[BenchResult], pn.viewable.Viewable] | pn.viewable.Viewable]
        | None = None,
        **kwargs: Any,
    ) -> pn.panel:
        """Given the dataset result of a benchmark run, automatically deduce how to plot the data based on the types of variables that were sampled.

        Args:
            extra_panels: Extra panel callables or static panels to inject after the sweep
                summary and before the pane group and aggregate/auto plots. Each item is
                either a callable(BenchResult) -> panel, or a static panel object.
            **kwargs: Additional keyword arguments for plot configuration.

        Returns:
            pn.panel: A panel containing plot results.
        """
        plot_cols = pn.Column()
        plot_cols.append(self.to_sweep_summary(name="Plots View"))

        # --- Failed samples (auto-inserted whenever any sample failed) ---
        # Failures never abort a sweep (caught samples and worker-contract
        # violations alike), so the report is where they must be impossible to
        # miss — a log line is not a surface anyone reads after the fact.
        if self.n_failed:
            plot_cols.append(
                pn.pane.Markdown(
                    self.failed_samples_markdown(),
                    name="Failed Samples",
                    width=800,
                )
            )

        # --- Regression report (auto-inserted when regression detection is enabled) ---
        plot_cols.extend(self._regression_section())

        # --- Extra panels (user-injected) ---
        # Held, not warned at once: under `-W error` an immediate warning would stop
        # the panels after a failed one and every report section below. Released at
        # the end, once the whole report is built.
        failures = _HeldRenderFailures()
        if extra_panels:
            for ep in extra_panels:
                try:
                    # Call only genuine factories. Excluding Viewable keeps a Viewable
                    # that defined __call__ from being invoked, while objects that are
                    # neither callable nor Viewable (a str, an hv element, a DataFrame)
                    # still fall through to append, where Column.append coerces them.
                    if callable(ep) and not isinstance(ep, pn.viewable.Viewable):
                        plot_cols.append(ep(self))
                    else:
                        plot_cols.append(ep)
                except Exception as exc:  # noqa: BLE001 - a failed panel shows as a pane
                    plot_cols.append(failures.report(f"Extra panel '{_callback_name(ep)}'", exc))

        try:
            # --- The sample itself: rerun viewer, images, videos ---
            # Ahead of Aggregated View and Over Time, not merely ahead of the charts inside
            # to_auto: both of those sections are derived from the samples, so on a sweep
            # whose subject is a per-sample recording they cannot be the first thing the
            # reader meets. Plugin priority cannot reach this -- it orders one to_auto call,
            # and this is section composition a level up. Below the regression report and
            # extra_panels on purpose: regression is a warning, extra_panels is the caller's
            # own injection, and both outrank a default layout.
            pane_group = self._pane_group_section(kwargs)
            plot_cols.extend(pane_group)

            # --- Dimension aggregation (orthogonal to over_time) ---
            # numeric_only excludes the pane group, so the aggregate call needs no change
            # to avoid drawing the viewer a second time here.
            if self.bench_cfg.agg_over_dims and self.bench_cfg.show_aggregate_plots:
                dims = ", ".join(self.bench_cfg.agg_over_dims)
                all_input_names = {iv.name for iv in self.bench_cfg.input_vars}
                agg_set = set(self.bench_cfg.agg_over_dims)
                fully_aggregated = all_input_names <= agg_set
                if fully_aggregated and not self.bench_cfg.over_time:
                    # All input dims collapsed, no over_time: scalar summary table.
                    plot_cols.append(
                        pn.pane.Markdown(f"### Aggregated View\nAggregated over: **{dims}**")
                    )
                    plot_cols.append(self._scalar_aggregate_summary())
                else:
                    # Partial aggregation (or full with over_time): let to_auto pick
                    # the right plotter for the remaining dims.
                    plot_cols.append(
                        pn.pane.Markdown(f"### Aggregated View\nAggregated over: **{dims}**")
                    )
                    agg_kwargs = {
                        k: v for k, v in kwargs.items() if k not in ("agg_over_dims", "agg_fn")
                    }
                    plot_cols.append(
                        self.to_auto(
                            numeric_only=True,
                            agg_over_dims=self.bench_cfg.agg_over_dims,
                            agg_fn=self.bench_cfg.agg_fn,
                            **agg_kwargs,
                        )
                    )

            # --- Over-time band plot (orthogonal to dimension aggregation) ---
            if (
                self.bench_cfg.over_time
                and "over_time" in self.ds.dims
                and self.ds.sizes["over_time"] > 1
                and self.bench_cfg.input_vars
            ):
                input_names = [iv.name for iv in self.bench_cfg.input_vars]
                # Every band can be suppressed (a regression overlay above already
                # shows that variable's history), and appending the heading first
                # left it stranded over nothing. Build the bands, then decide.
                bands = self.to(BandResult, aggregate=input_names)
                if bands is not None:
                    plot_cols.append(
                        pn.pane.Markdown(
                            "### Over Time\nPercentile bands across all input dimensions over time"
                        )
                    )
                    plot_cols.append(bands)

            kwargs.setdefault("pane_layout", self.bench_cfg.pane_layout)
            # The configured backend is a *preference*, so it belongs in selection rather
            # than in a separate callback list: chart types the backend implements render
            # through it, the rest keep their best other implementation. Without this,
            # `backend="rerun"` only took effect on sweeps that had no plot callbacks of
            # their own, which made it look like a different report rather than a swap.
            kwargs.setdefault("backend", self.bench_cfg.backend)
            # The pane group has its own section above, so the grid is charts only. Merged
            # with whatever the caller asked to remove rather than replacing it.
            remove_plots = [*(listify(kwargs.get("remove_plots")) or [])]
            if PANES_PLUGIN_NAME not in remove_plots:
                remove_plots.append(PANES_PLUGIN_NAME)
            kwargs["remove_plots"] = remove_plots
            grid = self.to_auto(**kwargs)
            # "No Plotters" still belongs on a sweep nothing can draw, but not when the one
            # thing that drew is the pane group already shown above.
            if not (pane_group and _says_nothing_to_show(grid)):
                plot_cols.append(grid)
            plot_cols.append(self.bench_cfg.to_post_description())
        except BaseException:
            failures.release_on_error()
            raise
        failures.release()
        return plot_cols

    def _pane_group_section(self, kwargs: dict[str, Any]) -> list[pn.viewable.Viewable]:
        """The pane group rendered as its own report section, or nothing.

        Nothing when the caller's own ``to_auto`` arguments already drop it -- a
        ``remove_plots``/``numeric_only`` that excludes it, or a ``plot_list`` that never
        asked for it -- and nothing when it draws no pane, so a sweep without a
        pane-typed result var gets no empty section and no "nothing to show" placeholder
        in this slot.

        ``kwargs`` is read, never mutated: the aggregate section builds its own
        ``to_auto`` call out of it, and a plot kwarg added here would reach renderers
        that never received one.
        """
        if not self._panes_selected(kwargs):
            return []
        pane_kwargs = {
            k: v
            for k, v in kwargs.items()
            if k not in ("plot_list", "remove_plots", "numeric_only")
        }
        pane_kwargs.setdefault("pane_layout", self.bench_cfg.pane_layout)
        # Set here rather than beside pane_layout on the grid's to_auto, because this
        # is the only call restricted to the pane group: the chart renderers below
        # take **kwargs and forward what they do not recognise into holoviews opts.
        if self.bench_cfg.pane_repeat_subsampling_divisions is not None:
            pane_kwargs.setdefault(
                "repeat_subsampling_divisions",
                self.bench_cfg.pane_repeat_subsampling_divisions,
            )
        # Resolved exactly as the final to_auto call does: with backend=None the panel
        # tiling outranks the rerun timeline and the viewer degrades to per-sample tiles.
        pane_kwargs.setdefault("backend", self.bench_cfg.backend)
        panes = self.to_auto(plot_list=[PANES_PLUGIN_NAME], **pane_kwargs)
        return [] if _says_nothing_to_show(panes) else [panes]

    def _panes_selected(self, kwargs: dict[str, Any]) -> bool:
        """Whether the caller's ``to_auto`` arguments leave the pane group renderable.

        Answered through the same normalization ``to_auto`` uses, so a caller who
        excludes the pane group cannot have it resurrected by the early render, and one
        who restricts ``plot_list`` to a chart type cannot have it added back.
        """
        include_names, _ = self._normalize_plot_list(listify(kwargs.get("plot_list")))
        exclude_names, _ = self._plot_exclusions(
            listify(kwargs.get("remove_plots")), [], bool(kwargs.get("numeric_only", False))
        )
        if PANES_PLUGIN_NAME in exclude_names:
            return False
        return include_names is None or PANES_PLUGIN_NAME in include_names

    def _regression_section(self) -> list[pn.viewable.Viewable]:
        """Build the regression block as one report section, not loose panes.

        The overlays used to be appended straight into the report Column, one
        per variable, so a two-metric sweep produced two full-width plots
        stacked above everything else with nothing tying them together. Every
        other auto-generated section (``Aggregated View``, ``Over Time``) is a
        markdown heading followed by panes laid out with the sweep's
        ``pane_layout``, so this one is too: heading and summary table in one
        pane, then the per-variable overlays beside each other.

        Returns:
            list[pn.viewable.Viewable]: Panels to append, empty when regression
                detection produced nothing worth showing.
        """
        report = self.regression_report
        if report is None:
            return []

        # An overlay needs history to plot against: the absolute method has
        # none, and a first run has a report but only one over_time point.
        overlay_vars = self.regression_overlay_vars()
        pooled = [r for r in report.results if r.cell is None]
        plottable = [r for r in pooled if r.variable in overlay_vars]
        if not report.has_regressions and not plottable:
            return []

        regressed = len({r.variable for r in report.regressed_variables})
        total = len(pooled)
        subtitle = (
            f"{regressed} of {total} metric(s) regressed against their history"
            if regressed
            else f"All {total} metric(s) within threshold"
        )
        panels: list[pn.viewable.Viewable] = [
            pn.pane.Markdown(
                f"### Regression\n{subtitle}\n\n{report.to_markdown()}",
                name="Regression Report",
                width=800,
            )
        ]
        if plottable:
            panels.append(self._regression_overlay_panes(plottable))
        return panels

    def _regression_overlay_panes(self, results: list[RegressionResult]) -> pn.viewable.Viewable:
        """Lay out the per-variable regression overlays like any other plot row.

        Sized from the sweep's plot_size/plot_width/plot_height so the overlays
        match the charts below them, and composed with the sweep's
        ``pane_layout`` — a row of plots under ``grid``, a tab per variable
        under ``tabs``/``tabs_and_grid`` — mirroring ``_to_panes_da``.

        An unconfigured sweep still has to line up: the overlay sets its own
        width and height, so it never picks up the ``hv.opts.defaults`` the
        charts below it use, and its own 700px default left it hanging over
        their right edge. Width falls back to ``DEFAULT_PLOT_SIZE``, the same
        number those defaults carry. Height does not — an overlay is a time
        series and its shorter default shape suits it — unless the sweep asked
        for a specific one.
        """
        size = self.set_plot_size()
        overlay_kwargs = {k: size[k] for k in ("width", "height") if size.get(k) is not None}
        overlay_kwargs.setdefault("width", DEFAULT_PLOT_SIZE)

        use_tabs = self.bench_cfg.pane_layout in (PaneLayout.tabs, PaneLayout.tabs_and_grid)
        container = ComposableContainerPanel(
            name="Regression",
            compose_method=ComposeType.sequence if use_tabs else ComposeType.right,
        )
        for r in results:
            try:
                pane = pn.pane.HoloViews(r.render_overlay(**overlay_kwargs), name=r.variable)
            except Exception as exc:  # noqa: BLE001 - a failed overlay shows as a pane
                pane = report_render_failure(f"Regression overlay for '{r.variable}'", exc)
            container.append((r.variable, pane) if use_tabs else pane)
        return container.render()

    def _scalar_aggregate_summary(self) -> pn.pane.Markdown:
        """Render a Markdown table for a fully-aggregated (scalar) result."""
        ds = self.to_dataset(
            reduce=ReduceType.REDUCE,
            agg_over_dims=self.bench_cfg.agg_over_dims,
            agg_fn=self.bench_cfg.agg_fn,
            deep=False,
        )
        rows = []
        for rv in self.bench_cfg.result_vars:
            name = rv.name
            if name not in ds.data_vars:
                continue
            val = float(ds[name].values)
            std_name = f"{name}_std"
            units = getattr(rv, "units", "")
            if std_name in ds.data_vars:
                std = float(ds[std_name].values)
                rows.append(f"| {name} | {val:.4g} ± {std:.4g} | {units} |")
            else:
                rows.append(f"| {name} | {val:.4g} | {units} |")
        header = "| Result | Value | Units |\n|---|---|---|"
        return pn.pane.Markdown(
            f"{header}\n" + "\n".join(rows) if rows else "No result variables found."
        )


# The built-in chart set dispatches through the plugin registry (see to_auto);
# register it as soon as the result classes exist so any import path that can
# construct a BenchResult also has the registry populated.
register_builtin_plugins()
