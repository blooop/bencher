"""Built-in chart types wrapped as plot plugins (A1 Phase 2).

Each wrapper delegates to the existing renderer method on the live BenchResult
(carried in ``BenchData.legacy_result``), so renderer logic is unchanged — this
phase only moves *dispatch* onto the plugin registry. The registry-level match
rule is permissive by default (a ``PlotFilter()``, which matches every shape) because
today's renderers build their shape filters dynamically inside ``to_plot`` (scenario
lists, over_time special cases) and return ``None`` on mismatch; centralizing those into
declarative signatures is the plot-selection redesign (A2), not this phase. A renderer
*sharing* a chart type with another backend is the exception and declares its rule
here: selection picks one implementation per chart type, so a shape rule the registry
cannot see makes the renderer win a sweep it then declines to draw, and the other
backend's output is lost rather than fallen back to.

Priorities are positional: the first spec below gets 100 and each subsequent one
5 less, and ``select`` orders the chosen plugins by descending priority. So the
list order *is* the order plots appear in a report. ``panes`` leads it because
that group renders the sample itself -- the Rerun viewer, images, videos -- and
the charts below it are derived from those samples; on a sweep whose subject is a
per-sample recording, burying the viewer under every heatmap the sweep drew hides
the thing the report is for. The two ``panes`` entries must stay adjacent and in
this order (panel above rerun): priority is also what arbitrates between two
backends implementing the *same* chart type, which is what makes
``BenchRunCfg(backend="rerun")`` a backend swap rather than a different report.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bencher.plotting.plot_filter import PlotFilter
from bencher.plugins.registry import register_plugin

if TYPE_CHECKING:
    from collections.abc import Callable

    import panel as pn

    from bencher.plugins.bench_data import BenchData


@dataclass(frozen=True)
class LegacyResultPlugin:
    """Thin plugin adapter over a legacy ``BenchResult`` renderer method."""

    name: str
    backend: str
    match: PlotFilter
    priority: int
    requires: frozenset[str]
    callback: Callable
    auto: bool = True

    def render(self, data: BenchData) -> pn.viewable.Viewable | None:
        kwargs = data.render_kwargs
        # to_auto always rides `override` (+ plot-size kwargs) along; renderers with a
        # fixed signature (no **kwargs, e.g. RerunResult.to_rerun) only get the ones
        # they declare.
        declared = _declared_kwargs(self.callback)
        if declared is not None:
            kwargs = {k: v for k, v in kwargs.items() if k in declared}
        return self.callback(data.legacy_result, **kwargs)


def _declared_kwargs(callback: Callable) -> frozenset[str] | None:
    """The keyword names a fixed-signature callback accepts.

    Returns None when it takes ``**kwargs`` or its signature cannot be introspected (no filtering in either case).
    Deliberately uncached: an lru_cache here would pin every callback — including
    per-run closures and bound methods with their captured data — for process
    lifetime, and would crash on unhashable callables.
    """
    try:
        params = inspect.signature(callback).parameters
    except (TypeError, ValueError):  # C-extension/builtin callables, odd wrappers
        return None
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return None
    return frozenset(params)


def _builtin_specs() -> list[tuple[str, str, Callable, PlotFilter]]:
    """(name, backend, callback, match) for the default chart set, in report order."""
    # Imported here (not module level) to avoid a circular import: the result
    # classes' module tree imports the plugin registry for to_auto dispatch.
    from bencher.results.histogram_result import HistogramResult
    from bencher.results.holoview_results.bar_result import BarResult
    from bencher.results.holoview_results.curve_result import CurveResult
    from bencher.results.holoview_results.distribution_result.box_whisker_result import (
        BoxWhiskerResult,
    )
    from bencher.results.holoview_results.heatmap_result import HeatmapResult
    from bencher.results.holoview_results.line_result import LineResult
    from bencher.results.pane_result import PaneResult
    from bencher.results.rerun_timeline import TIMELINE_PLOT_FILTER, RerunTimelineResult
    from bencher.results.volume_result import VolumeResult

    anything = PlotFilter()
    return [
        # The sample itself leads the report; the charts below are derived from it.
        ("panes", "panel", PaneResult.to_panes, anything),
        # The same chart type on the rerun backend: panel tiles the samples as one
        # pane each, rerun lays them along a timeline named after the swept
        # variable. Registering both under one name is what makes
        # BenchRunCfg(backend="rerun") a backend swap rather than a different report.
        # Its rule is declared rather than permissive because it shares the name: a
        # 0-D sweep has no dimension to animate, and the panel tiling has to keep it.
        ("panes", "rerun", RerunTimelineResult.to_rerun_timeline, TIMELINE_PLOT_FILTER),
        ("bar", "holoviews", BarResult.to_plot, anything),
        ("box_whisker", "holoviews", BoxWhiskerResult.to_plot, anything),
        ("curve", "holoviews", CurveResult.to_plot, anything),
        ("line", "holoviews", LineResult.to_plot, anything),
        ("heatmap", "holoviews", HeatmapResult.to_plot, anything),
        ("histogram", "holoviews", HistogramResult.to_plot, anything),
        ("volume", "plotly", VolumeResult.to_plot, anything),
    ]


def _named_only_specs() -> list[tuple[str, str, Callable]]:
    """(name, backend, callback) for chart types that are never auto-selected.

    They can be requested by name in ``plot_list`` (A1 Phase 3). Plotly appears only where a
    plot already required it (surface, like volume above); rerun is its own backend
    and imports the rerun SDK lazily inside the renderer, so registration is safe
    without the package installed.
    """
    from bencher.results.dataset_result import DataSetResult
    from bencher.results.holoview_results.band_result import BandResult
    from bencher.results.holoview_results.distribution_result.scatter_jitter_result import (
        ScatterJitterResult,
    )
    from bencher.results.holoview_results.distribution_result.violin_result import ViolinResult
    from bencher.results.holoview_results.scatter_result import ScatterResult
    from bencher.results.holoview_results.surface_result import SurfaceResult
    from bencher.results.holoview_results.table_result import TableResult
    from bencher.results.holoview_results.tabulator_result import TabulatorResult
    from bencher.results.holoview_results.xy_curve_result import XYCurveResult
    from bencher.results.holoview_results.xy_hexbin_result import XYHexbinResult
    from bencher.results.holoview_results.xy_histogram_result import XYHistogramResult
    from bencher.results.holoview_results.xy_scatter_result import XYScatterResult
    from bencher.results.rerun_result import RerunResult
    from bencher.results.rerun_summary import RerunSummaryResult
    from bencher.results.video_summary import VideoSummaryResult

    # Order here is inert: priority only decides between backends implementing the
    # *same* chart type, and a named-only plugin is reached by name, never by rank.
    return [
        ("violin", "holoviews", ViolinResult.to_plot),
        ("scatter_jitter", "holoviews", ScatterJitterResult.to_plot),
        ("scatter", "holoviews", ScatterResult.to_plot),
        ("band", "holoviews", BandResult.to_plot),
        ("surface", "plotly", SurfaceResult.to_plot),
        ("table", "holoviews", TableResult.to_plot),
        ("tabulator", "panel", TabulatorResult.to_plot),
        ("dataset", "panel", DataSetResult.to_plot),
        ("video_summary", "panel", VideoSummaryResult.to_video_summary),
        ("rerun", "rerun", RerunResult.to_rerun),
        # Merge every per-sample ResultRerun recording into one viewer.  Named-only
        # (like video_summary) because merging every recording is expensive.
        ("rerun_summary", "rerun", RerunSummaryResult.to_rerun_summary),
        ("rerun_grid", "rerun", RerunSummaryResult.to_rerun_grid),
        ("xy_scatter", "holoviews", XYScatterResult.to_plot),
        ("xy_curve", "holoviews", XYCurveResult.to_plot),
        ("xy_histogram", "holoviews", XYHistogramResult.to_plot),
        ("xy_hexbin", "holoviews", XYHexbinResult.to_plot),
    ]


# Name of the plugin that renders pane-type results (images, videos, rerun, ...);
# excluded by to_auto(numeric_only=True).
PANES_PLUGIN_NAME = "panes"

# callback function -> plugin name, so to_auto can translate legacy
# plot_list/remove_plots entries (callables) into registry names.
CALLBACK_TO_PLUGIN: dict[Callable, str] = {}


def register_builtin_plugins() -> None:
    """Register the default chart set with the global registry. Idempotent."""
    priority = 100
    twins: dict[str, LegacyResultPlugin] = {}
    for name, backend, callback, match in _builtin_specs():
        plugin = LegacyResultPlugin(
            name=name,
            backend=backend,
            match=match,
            priority=priority,
            requires=frozenset({"legacy_result"}),
            callback=callback,
        )
        register_plugin(plugin)
        if backend in _SVG_TWIN_BACKENDS:
            twins[name] = plugin
        CALLBACK_TO_PLUGIN[callback] = name
        priority -= 5
    for name, backend, callback in _named_only_specs():
        plugin = LegacyResultPlugin(
            name=name,
            backend=backend,
            match=PlotFilter(),
            priority=priority,
            requires=frozenset({"legacy_result"}),
            callback=callback,
            auto=False,
        )
        register_plugin(plugin)
        if backend in _SVG_TWIN_BACKENDS:
            twins[name] = plugin
        CALLBACK_TO_PLUGIN[callback] = name
        priority -= 5
    _register_svg_plugins(twins)


# The backends whose charts the svg backend draws a twin of.
_SVG_TWIN_BACKENDS = ("holoviews", "plotly")


def _register_svg_plugins(twins: dict[str, LegacyResultPlugin]) -> None:
    """Register the svg backend's twin of each holoviews or plotly chart it covers.

    Each twin shares its chart name with the holoviews (or, for ``surface`` and
    ``volume``, plotly) implementation, so (as the module docstring requires) it declares
    a real shape rule: a sweep outside it selects the twin. The priority sits one below
    the twin's, so the default backend keeps winning ties and the report order is
    unchanged; only ``backend="svg"`` picks these. The twin is also the render-time fallback for a matching sweep whose
    result vars the svg chart cannot draw. A twin that is named-only (``violin``,
    ``table``, ``xy_scatter``...) has a named-only svg chart: ``auto`` comes from the
    chart, and each chart's ``auto`` matches its twin's.
    """
    from bencher.results.svg_result import CHARTS, SvgPlugin

    for name, chart in CHARTS.items():
        twin = twins[name]
        if chart.auto != twin.auto:
            raise ValueError(f"svg chart {name!r} has auto={chart.auto}, its twin {twin.auto}")
        register_plugin(SvgPlugin(chart=chart, priority=twin.priority - 1, fallback=twin))
