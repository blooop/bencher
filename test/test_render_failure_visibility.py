"""A plot that fails to render must leave a mark the caller can see.

``to_auto`` catches every plugin/callback failure so one bad plot cannot abort a
whole report. That is the right call, but recording it with ``logger.exception``
alone made it invisible: loggers are off by default in library use, so the report
was written *missing plots* while every caller-visible signal still said success
— no warning, a zero exit code, and an HTML file that looks complete unless you
already know which plot should have been there.
"""

import contextlib
import functools
import unittest
import unittest.mock
import warnings

import holoviews as hv
import panel as pn
import pytest

import bencher as bn
import bencher.results.bench_result as bench_result_module
import bencher.results.render_failure as render_failure_module
from bencher.results.render_failure import (
    RenderFailedWarning,
    held_render_failures,
    report_render_failure,
)


def _failing_plot(_res, **_kwargs):
    raise RuntimeError("synthetic plot failure")


def _working_plot(_res, **_kwargs):
    return pn.pane.Markdown("WORKING_PLOT")


def _raise_overlay_failure(*_args, **_kwargs):
    raise RuntimeError("synthetic overlay failure")


def _pane_texts(panel) -> list[str]:
    """Every pane's rendered text, at any nesting depth.

    Report sections group their panes into rows/tabs, so a failure pane is not
    necessarily a direct child of the top-level Column.
    """
    texts = [str(getattr(panel, "object", ""))]
    for child in getattr(panel, "objects", []) or []:
        texts.extend(_pane_texts(child))
    return texts


def _already_handled_exception() -> ValueError:
    """An exception whose ``except`` block has been left, so ``sys.exc_info()`` is clear."""
    try:
        raise ValueError("boom")  # noqa: TRY301 - the test needs a caught, finished exception
    except ValueError as exc:
        return exc


class _OverTimeSweep(bn.ParametrizedSweep):
    """Categorical input over time — gives the regression report some history."""

    endpoint = bn.StringSweep(["a", "b"], doc="endpoint")
    latency = bn.ResultFloat(units="ms", direction=bn.OptDir.minimize)

    def benchmark(self):
        self.latency = 10.0 if self.endpoint == "a" else 20.0


class Sweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 2])
    y = bn.ResultFloat()

    def __call__(self, **kwargs):
        self.update_params_from_kwargs(**kwargs)
        self.y = self.x * 2
        return self.get_results_values_as_dict()


def _sweep_result():
    bench = bn.Bench("render_failure_visibility", Sweep())
    return bench.plot_sweep(
        "vis",
        input_vars=[Sweep.param.x],
        result_vars=[Sweep.param.y],
        run_cfg=bn.BenchRunCfg(repeats=1, cache_samples=False),
        plot_callbacks=False,
    )


class TestFailureIsVisible(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = _sweep_result()

    def _to_auto(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            panes = self.res.to_auto(plot_list=[_failing_plot, _working_plot])
        return panes, caught

    def test_failure_warns(self):
        """A warning reaches a test runner that never configured logging."""
        _, caught = self._to_auto()
        msgs = [str(w.message) for w in caught if issubclass(w.category, RenderFailedWarning)]
        assert msgs, "expected a RenderFailedWarning"
        assert "synthetic plot failure" in " ".join(msgs)

    def test_failure_leaves_a_visible_pane(self):
        """The gap is legible to whoever opens the HTML, not only whoever re-runs it."""
        panes, _ = self._to_auto()
        markers = [p for p in panes if isinstance(p, pn.pane.Markdown)]
        assert any("failed to render" in m.object for m in markers), (
            "expected a visible failure pane"
        )
        assert any("_failing_plot" in m.object for m in markers), (
            "failure pane should name what failed"
        )

    def test_working_plot_still_renders(self):
        """One failure must not cost the plots that did work."""
        panes, _ = self._to_auto()
        objs = [getattr(p, "object", "") for p in panes]
        assert "WORKING_PLOT" in objs

    def test_failure_does_not_raise(self):
        """Unchanged contract: a bad plot never aborts the report."""
        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            self.res.to_auto(plot_list=[_failing_plot])

    def test_failing_partial_leaves_a_pane_named_after_the_function(self):
        """A ``functools.partial`` has no ``__name__``; its failure must still show as a pane."""
        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            panes = self.res.to_auto(plot_list=[functools.partial(_failing_plot)])
        markers = [p.object for p in panes if isinstance(p, pn.pane.Markdown)]
        assert any("Plot callback '_failing_plot' failed to render" in m for m in markers), markers

    def test_failing_callback_with_a_bad_repr_leaves_a_pane(self):
        """The pane name reads ``__name__`` first; a ``__repr__`` that raises is never called."""

        class _BadRepr:
            __name__ = "bad_repr_plot"

            def __call__(self, _res, **_kwargs):
                raise RuntimeError("synthetic plot failure")

            def __repr__(self):
                raise RuntimeError("repr must not be called")

        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            panes = self.res.to_auto(plot_list=[_BadRepr()])
        markers = [p.object for p in panes if isinstance(p, pn.pane.Markdown)]
        assert any("Plot callback 'bad_repr_plot' failed to render" in m for m in markers), markers


class TestReportRenderFailureHelper(unittest.TestCase):
    def test_helper_warns_and_returns_a_pane(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            pane = report_render_failure("Thing 'x'", ValueError("boom"))
        assert isinstance(pane, pn.pane.Markdown)
        assert "Thing 'x'" in pane.object
        assert "boom" in pane.object
        assert len(caught) == 1
        assert issubclass(caught[0].category, RenderFailedWarning)

    def test_helper_still_logs(self):
        """Callers already capturing the logger keep working."""
        with (
            self.assertLogs(level="ERROR") as captured,
            warnings.catch_warnings(record=True),
        ):
            warnings.simplefilter("always")
            report_render_failure("Thing 'y'", ValueError("boom"))
        assert any("Thing 'y'" in m for m in captured.output)

    def test_logged_traceback_comes_from_the_exception(self):
        """The traceback must not depend on the caller still being in ``except``.

        The helper takes the exception explicitly, so it is legitimate to call it
        after the ``except`` block has been left. Deriving the traceback from the
        ambient ``sys.exc_info()`` instead logs a bare "no exception" placeholder
        with no traceback header at all.
        """
        exc = _already_handled_exception()
        with (
            self.assertLogs(level="ERROR") as captured,
            warnings.catch_warnings(record=True),
        ):
            warnings.simplefilter("always")
            report_render_failure("Thing 'z'", exc)
        joined = "\n".join(captured.output)
        assert "ValueError: boom" in joined
        # Only a real traceback renders this header; the sys.exc_info() fallback
        # would emit a placeholder line instead.
        assert "Traceback (most recent call last)" in joined

    def test_warning_is_publicly_importable(self):
        """Filtering the warning is the point, so the class must be public API."""
        assert bn.RenderFailedWarning is RenderFailedWarning


class TestRegressionOverlayFailureIsVisible(unittest.TestCase):
    """The regression overlay shares ``to_auto_plots``' best-effort contract.

    It sits ten lines above the ``extra_panels`` handler in the same function and
    had the same silent-skip problem: a regression overlay that raised vanished
    from the report with no caller-visible signal.
    """

    @classmethod
    def setUpClass(cls):
        run_cfg = bn.BenchRunCfg()
        run_cfg.over_time = True
        run_cfg.regression_detection = True
        run_cfg.auto_plot = False
        run_cfg.headless = True
        bench = bn.Bench("render_failure_overlay", _OverTimeSweep(), run_cfg=run_cfg)
        for i in range(2):
            run_cfg.clear_history = i == 0
            run_cfg.clear_cache = True
            bench.plot_sweep(
                input_vars=["endpoint"],
                result_vars=["latency"],
                run_cfg=run_cfg,
                time_src=f"2026-0{i + 1}-01 renderfail{i}",
            )
        cls.res = bench.results[-1]

    def test_failing_overlay_warns_and_leaves_a_visible_pane(self):
        report = self.res.regression_report
        assert report is not None, "fixture should produce a regression report"
        for r in report.results:
            assert r.historical is not None, "fixture needs history for the overlay path"
            r.render_overlay = _raise_overlay_failure

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            panel = self.res.to_auto_plots()

        msgs = [str(w.message) for w in caught if issubclass(w.category, RenderFailedWarning)]
        assert msgs, "expected a RenderFailedWarning for the failing overlay"
        assert "synthetic overlay failure" in " ".join(msgs)
        assert panel is not None, "one bad overlay must not abort the report"
        objs = _pane_texts(panel)
        assert any("Regression overlay" in o and "failed to render" in o for o in objs), (
            "expected a visible failure pane naming the failing overlay"
        )

    def test_warning_as_error_still_renders_the_later_overlays(self):
        # Under `-W error` the warning must still raise, but only after every overlay
        # has had its turn.
        later_calls = []

        def _later_overlay(**_kwargs):
            later_calls.append(1)
            return hv.Curve([1, 2])

        failing = unittest.mock.Mock(variable="first", render_overlay=_raise_overlay_failure)
        later = unittest.mock.Mock(variable="second", render_overlay=_later_overlay)
        with (
            warnings.catch_warnings(action="error", category=RenderFailedWarning),
            pytest.raises(RenderFailedWarning, match="synthetic overlay failure"),
            held_render_failures() as failures,
        ):
            self.res._regression_overlay_panes([failing, later], failures)
        assert later_calls == [1], "an overlay after the failed one must still render"

    def test_warning_as_error_still_builds_the_whole_report(self):
        # Under `-W error` a failed overlay must not stop the report sections below it.
        with contextlib.ExitStack() as stack:
            for r in self.res.regression_report.results:
                stack.enter_context(
                    unittest.mock.patch.object(r, "render_overlay", _raise_overlay_failure)
                )
            post_description = stack.enter_context(
                unittest.mock.patch.object(
                    self.res.bench_cfg,
                    "to_post_description",
                    wraps=self.res.bench_cfg.to_post_description,
                )
            )
            stack.enter_context(
                warnings.catch_warnings(action="error", category=RenderFailedWarning)
            )
            with pytest.raises(RenderFailedWarning, match="synthetic overlay failure"):
                self.res.to_auto_plots()
        post_description.assert_called_once()


class _CountingSweep(bn.ParametrizedSweep):
    """Counts its samples, so a test can see that the sweep ran to the end."""

    calls = 0
    x = bn.FloatSweep(default=0, bounds=[0, 1])
    y = bn.ResultFloat()

    def benchmark(self):
        _CountingSweep.calls += 1
        self.y = self.x * 2


def _raising_plot_callback(_res):
    raise ValueError("bad plot callback")


def _good_plot_callback(_res):
    return pn.pane.Markdown("GOOD_PLOT_CALLBACK")


_LATER_CALLS: list[int] = []


def _later_plot_callback(_res):
    _LATER_CALLS.append(1)
    return pn.pane.Markdown("LATER_PLOT_CALLBACK")


class TestPlotCallbackFailureIsVisible(unittest.TestCase):
    """A raising ``plot_callbacks`` entry must not abort a sweep after sampling."""

    def test_raising_callback_leaves_a_pane_and_keeps_the_good_one(self):
        _CountingSweep.calls = 0
        bench = bn.Bench("plot_callback_failure", _CountingSweep())
        bench.add_plot_callback(_raising_plot_callback)
        bench.add_plot_callback(_good_plot_callback)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            res = bench.plot_sweep(
                "cb",
                input_vars=["x"],
                result_vars=["y"],
                run_cfg=bn.BenchRunCfg(cache_samples=False, subsampling_divisions=3),
            )
            plotted = res.plot()
        assert _CountingSweep.calls == 3
        assert any(issubclass(w.category, RenderFailedWarning) for w in caught)

        texts = _pane_texts(plotted)
        joined = "\n".join(texts)
        assert "failed to render" in joined
        assert "Plot callback '_raising_plot_callback' failed to render" in joined
        assert "bad plot callback" in joined
        assert "GOOD_PLOT_CALLBACK" in texts

        report_texts = "\n".join(_pane_texts(bench.report.pane))
        assert "failed to render" in report_texts
        assert "GOOD_PLOT_CALLBACK" in report_texts

    def test_warning_as_error_still_runs_every_callback(self):
        # Under `-W error` the warning must still raise, but only after every
        # callback has run and every failure pane has been built.
        _LATER_CALLS.clear()
        bench = bn.Bench("plot_callback_failure_strict", _CountingSweep())
        res = bench.plot_sweep(
            "cb_strict",
            input_vars=["x"],
            result_vars=["y"],
            run_cfg=bn.BenchRunCfg(cache_samples=False, subsampling_divisions=1, auto_plot=False),
        )
        res.bench_cfg.plot_callbacks = [_raising_plot_callback, _later_plot_callback]
        built_panes = []

        def _spy_report(what, exc):
            pane = report_render_failure(what, exc)
            built_panes.append(pane.name)
            return pane

        with (
            unittest.mock.patch.object(render_failure_module, "report_render_failure", _spy_report),
            warnings.catch_warnings(action="error", category=RenderFailedWarning),
            pytest.raises(RenderFailedWarning, match="bad plot callback"),
        ):
            res.plot()
        assert _LATER_CALLS == [1], "a callback after the failed one must still run"
        assert built_panes == ["Plot callback '_raising_plot_callback' (failed)"]


def _auto_callback(res):
    return res.to_auto(plot_list=[_failing_plot])


def test_plot_callback_that_calls_to_auto_keeps_its_panes_under_warnings_as_errors():
    # The failure inside the callback's to_auto goes to plot()'s holder. A release of
    # its own raised there, and plot() then replaced the callback's panes with one
    # failure pane.
    bench = bn.Bench("plot_callback_nested_to_auto", _CountingSweep())
    res = bench.plot_sweep(
        "cb_nested",
        input_vars=["x"],
        result_vars=["y"],
        run_cfg=bn.BenchRunCfg(cache_samples=False, subsampling_divisions=1, auto_plot=False),
    )
    res.bench_cfg.plot_callbacks = [_auto_callback, _raising_plot_callback]
    built_panes = []

    def _spy_report(what, exc):
        pane = report_render_failure(what, exc)
        built_panes.append(pane.name)
        return pane

    with (
        unittest.mock.patch.object(render_failure_module, "report_render_failure", _spy_report),
        warnings.catch_warnings(action="error", category=RenderFailedWarning),
        pytest.raises(RenderFailedWarning) as raised,
    ):
        res.plot()
    assert built_panes == [
        "Plot callback '_failing_plot' (failed)",
        "Plot callback '_raising_plot_callback' (failed)",
    ]
    reported = "\n".join([str(raised.value), *getattr(raised.value, "__notes__", [])])
    assert "synthetic plot failure" in reported
    assert "bad plot callback" in reported


def test_plot_callback_that_calls_to_auto_plots_keeps_its_panes_under_warnings_as_errors():
    bench = bn.Bench("plot_callback_nested_to_auto_plots", _CountingSweep())
    res = bench.plot_sweep(
        "cb_nested_plots",
        input_vars=["x"],
        result_vars=["y"],
        run_cfg=bn.BenchRunCfg(cache_samples=False, subsampling_divisions=1, auto_plot=False),
    )
    returned = []

    def _auto_plots_callback(r):
        panel = r.to_auto_plots(extra_panels=[_failing_extra_panel, _later_extra_panel])
        returned.append(panel)
        return panel

    res.bench_cfg.plot_callbacks = [_auto_plots_callback, _raising_plot_callback]
    built_panes = []

    def _spy_report(what, exc):
        pane = report_render_failure(what, exc)
        built_panes.append(pane.name)
        return pane

    with (
        unittest.mock.patch.object(render_failure_module, "report_render_failure", _spy_report),
        warnings.catch_warnings(action="error", category=RenderFailedWarning),
        pytest.raises(RenderFailedWarning) as raised,
    ):
        res.plot()
    assert built_panes == [
        "Extra panel '_failing_extra_panel' (failed)",
        "Plot callback '_raising_plot_callback' (failed)",
    ]
    assert len(returned) == 1
    assert "LATER_EXTRA_PANEL" in _pane_texts(returned[0])
    reported = "\n".join([str(raised.value), *getattr(raised.value, "__notes__", [])])
    assert "synthetic extra panel failure" in reported
    assert "bad plot callback" in reported


def test_extra_panel_that_calls_plot_keeps_its_panes_under_warnings_as_errors():
    # plot() inside to_auto_plots joins the report's holder. A release of its own
    # raised inside the extra-panel loop, which reported the panel as failed.
    bench = bn.Bench("extra_panel_nested_plot", _CountingSweep())
    res = bench.plot_sweep(
        "panel_nested_plot",
        input_vars=["x"],
        result_vars=["y"],
        run_cfg=bn.BenchRunCfg(cache_samples=False, subsampling_divisions=1, auto_plot=False),
    )
    res.bench_cfg.plot_callbacks = [_raising_plot_callback, _good_plot_callback]
    returned = []

    def _plot_panel(r):
        panel = r.plot()
        returned.append(panel)
        return panel

    built_panes = []

    def _spy_report(what, exc):
        pane = report_render_failure(what, exc)
        built_panes.append(pane.name)
        return pane

    with (
        unittest.mock.patch.object(render_failure_module, "report_render_failure", _spy_report),
        warnings.catch_warnings(action="error", category=RenderFailedWarning),
        pytest.raises(RenderFailedWarning, match="bad plot callback"),
    ):
        res.to_auto_plots(extra_panels=[_plot_panel])
    assert built_panes == ["Plot callback '_raising_plot_callback' (failed)"]
    assert len(returned) == 1
    assert "GOOD_PLOT_CALLBACK" in _pane_texts(returned[0])


_LATER_AUTO_CALLS: list[int] = []


def _later_auto_plot(_res, **_kwargs):
    _LATER_AUTO_CALLS.append(1)
    return pn.pane.Markdown("LATER_AUTO_PLOT")


class TestToAutoWarningAsError(unittest.TestCase):
    """``to_auto`` keeps the ``plot()`` contract when render warnings are errors."""

    @classmethod
    def setUpClass(cls):
        cls.res = _sweep_result()

    def test_warning_as_error_still_runs_every_callback(self):
        _LATER_AUTO_CALLS.clear()
        with (
            warnings.catch_warnings(action="error", category=RenderFailedWarning),
            pytest.raises(RenderFailedWarning, match="synthetic plot failure"),
        ):
            self.res.to_auto(plot_list=[_failing_plot, _later_auto_plot])
        assert _LATER_AUTO_CALLS == [1], "a callback after the failed one must still run"

    def test_failing_plugin_does_not_stop_the_callbacks(self):
        _LATER_AUTO_CALLS.clear()
        failing_plugin = unittest.mock.Mock()
        failing_plugin.name = "synthetic"
        failing_plugin.render.side_effect = RuntimeError("synthetic plugin failure")
        registry = unittest.mock.Mock()
        registry.select.return_value = [failing_plugin]
        with (
            unittest.mock.patch.object(bench_result_module, "get_registry", return_value=registry),
            warnings.catch_warnings(action="error", category=RenderFailedWarning),
            pytest.raises(RenderFailedWarning, match="synthetic plugin failure"),
        ):
            self.res.to_auto(plot_list=[_later_auto_plot])
        assert _LATER_AUTO_CALLS == [1], "a callback after a failed plugin must still run"


_LATER_PANEL_CALLS: list[int] = []


def _failing_extra_panel(_res):
    raise RuntimeError("synthetic extra panel failure")


def _later_extra_panel(_res):
    _LATER_PANEL_CALLS.append(1)
    return pn.pane.Markdown("LATER_EXTRA_PANEL")


class TestExtraPanelWarningAsError(unittest.TestCase):
    """``to_auto_plots`` keeps the ``plot()`` contract for ``extra_panels``."""

    @classmethod
    def setUpClass(cls):
        cls.res = _sweep_result()

    def test_warning_as_error_still_builds_the_whole_report(self):
        # Under `-W error` the warning must still raise, but only after every extra
        # panel has run and the rest of the report has been built.
        _LATER_PANEL_CALLS.clear()
        built_panes = []

        def _spy_report(what, exc):
            pane = report_render_failure(what, exc)
            built_panes.append(pane.name)
            return pane

        with (
            unittest.mock.patch.object(render_failure_module, "report_render_failure", _spy_report),
            unittest.mock.patch.object(
                self.res.bench_cfg,
                "to_post_description",
                wraps=self.res.bench_cfg.to_post_description,
            ) as post_description,
            warnings.catch_warnings(action="error", category=RenderFailedWarning),
            pytest.raises(RenderFailedWarning, match="synthetic extra panel failure"),
        ):
            self.res.to_auto_plots(extra_panels=[_failing_extra_panel, _later_extra_panel])
        assert _LATER_PANEL_CALLS == [1], "a panel after the failed one must still run"
        assert built_panes == ["Extra panel '_failing_extra_panel' (failed)"]
        post_description.assert_called_once()

    def test_warning_as_error_reports_a_failed_panel_and_a_failed_plugin(self):
        # The plugin fails inside the nested to_auto calls. Under `-W error` both
        # failures must come out, after the whole report is built.
        failing_plugin = unittest.mock.Mock()
        failing_plugin.name = "synthetic"
        failing_plugin.render.side_effect = RuntimeError("synthetic plugin failure")
        registry = unittest.mock.Mock()
        registry.select.return_value = [failing_plugin]
        with (
            unittest.mock.patch.object(bench_result_module, "get_registry", return_value=registry),
            unittest.mock.patch.object(
                self.res.bench_cfg,
                "to_post_description",
                wraps=self.res.bench_cfg.to_post_description,
            ) as post_description,
            warnings.catch_warnings(action="error", category=RenderFailedWarning),
            pytest.raises(RenderFailedWarning) as raised,
        ):
            self.res.to_auto_plots(extra_panels=[_failing_extra_panel])
        reported = "\n".join([str(raised.value), *getattr(raised.value, "__notes__", [])])
        assert "synthetic extra panel failure" in reported
        assert "synthetic plugin failure" in reported
        post_description.assert_called_once()

    def test_failed_panel_and_failed_plugin_both_warn(self):
        failing_plugin = unittest.mock.Mock()
        failing_plugin.name = "synthetic"
        failing_plugin.render.side_effect = RuntimeError("synthetic plugin failure")
        registry = unittest.mock.Mock()
        registry.select.return_value = [failing_plugin]
        with (
            unittest.mock.patch.object(bench_result_module, "get_registry", return_value=registry),
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always")
            self.res.to_auto_plots(extra_panels=[_failing_extra_panel])
        msgs = [str(w.message) for w in caught if issubclass(w.category, RenderFailedWarning)]
        # One warning per failure: the panel fails once, and the plugin fails each
        # time the report renders it. A warning emitted twice, or also at report
        # time before release, changes these counts.
        plugin_failures = failing_plugin.render.call_count
        assert plugin_failures >= 1
        assert len(msgs) == 1 + plugin_failures, msgs
        assert sum("synthetic extra panel failure" in m for m in msgs) == 1
        assert sum("synthetic plugin failure" in m for m in msgs) == plugin_failures
        assert all(w.filename == __file__ for w in caught if w.category is RenderFailedWarning)

    def test_failure_pane_and_later_panel_both_show(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            panel = self.res.to_auto_plots(extra_panels=[_failing_extra_panel, _later_extra_panel])
        texts = _pane_texts(panel)
        assert "Extra panel '_failing_extra_panel' failed to render" in "\n".join(texts)
        assert "LATER_EXTRA_PANEL" in texts
        render_warnings = [w for w in caught if issubclass(w.category, RenderFailedWarning)]
        assert len(render_warnings) == 1
        assert render_warnings[0].filename == __file__

    def test_later_report_error_still_emits_the_held_warning(self):
        with (
            unittest.mock.patch.object(
                self.res, "_pane_group_section", side_effect=ValueError("later section failed")
            ),
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always")
            with pytest.raises(ValueError, match="later section failed"):
                self.res.to_auto_plots(extra_panels=[_failing_extra_panel])
        render_warnings = [w for w in caught if issubclass(w.category, RenderFailedWarning)]
        assert len(render_warnings) == 1

    def test_warning_as_error_does_not_replace_a_later_report_error(self):
        with (
            unittest.mock.patch.object(
                self.res, "_pane_group_section", side_effect=ValueError("later section failed")
            ),
            warnings.catch_warnings(action="error", category=RenderFailedWarning),
            pytest.raises(ValueError, match="later section failed"),
        ):
            self.res.to_auto_plots(extra_panels=[_failing_extra_panel])


class TestExtraPanelFailureName(unittest.TestCase):
    """The failure pane for an ``extra_panels`` entry reads ``__name__`` before ``repr``."""

    @classmethod
    def setUpClass(cls):
        cls.res = _sweep_result()

    def test_failing_extra_panel_with_a_bad_repr_leaves_a_pane(self):
        class _BadRepr:
            __name__ = "bad_repr_panel"

            def __call__(self, _res):
                raise RuntimeError("synthetic panel failure")

            def __repr__(self):
                raise RuntimeError("repr must not be called")

        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            panel = self.res.to_auto_plots(extra_panels=[_BadRepr()])
        texts = "\n".join(_pane_texts(panel))
        assert "Extra panel 'bad_repr_panel' failed to render" in texts

    def test_own_name_wins_over_an_unnamed_func_attribute(self):
        class _Unnamed:
            def __repr__(self):
                raise RuntimeError("repr must not be called")

        class _NamedWithFunc:
            __name__ = "named_panel"
            func = _Unnamed()

            def __call__(self, _res):
                raise RuntimeError("synthetic panel failure")

        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            panel = self.res.to_auto_plots(extra_panels=[_NamedWithFunc()])
        texts = "\n".join(_pane_texts(panel))
        assert "Extra panel 'named_panel' failed to render" in texts


if __name__ == "__main__":
    unittest.main()
