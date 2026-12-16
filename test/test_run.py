"""Tests for the bn.run() convenience function."""

import contextlib
import signal
import sys
import unittest
import warnings
from unittest.mock import MagicMock, patch

import pytest

import bencher as bn
from bencher.example.example_simple_float import SimpleFloat, example_simple_float
from bencher.run import (
    _active_runners,
    _install_sigterm_handler,
    _shutdown_all_servers,
    _sigterm_handler,
)

# bencher.__init__ shadows the module with `from .run import run`, so use sys.modules.
_run_mod = sys.modules["bencher.run"]


class TestRun(unittest.TestCase):
    """Tests for bn.run() covering all three target types and parameter propagation."""

    def test_run_callable(self):
        """bn.run() with a standard benchmark function."""
        results = bn.run(example_simple_float, show=False)
        assert isinstance(results, list)
        assert len(results) > 0

    def test_run_parametrized_sweep_class(self):
        """bn.run() with a ParametrizedSweep class (not instance)."""
        results = bn.run(SimpleFloat, show=False)
        assert isinstance(results, list)
        assert len(results) > 0

    def test_run_parametrized_sweep_instance(self):
        """bn.run() with a ParametrizedSweep instance."""
        results = bn.run(SimpleFloat(), show=False)
        assert isinstance(results, list)
        assert len(results) > 0

    def test_run_callable_subsampling_divisions_propagates(self):
        """bn.run() propagates subsampling_divisions to the benchmark result for callables."""
        results = bn.run(example_simple_float, subsampling_divisions=3, show=False)
        assert len(results) > 0
        assert results[0].last_run_cfg.subsampling_divisions == 3

    def test_run_callable_repeats_propagates(self):
        """bn.run() propagates repeats to the benchmark result for callables."""
        results = bn.run(example_simple_float, subsampling_divisions=2, repeats=3, show=False)
        assert len(results) > 0
        assert results[0].last_run_cfg.repeats == 3

    def test_run_sweep_class_subsampling_divisions_propagates(self):
        """bn.run() propagates subsampling_divisions to the benchmark result for ParametrizedSweep classes."""
        results = bn.run(SimpleFloat, subsampling_divisions=3, show=False)
        assert len(results) > 0
        assert results[0].last_run_cfg.subsampling_divisions == 3

    def test_run_sweep_class_repeats_propagates(self):
        """bn.run() propagates repeats to the benchmark result for ParametrizedSweep classes."""
        results = bn.run(SimpleFloat, subsampling_divisions=2, repeats=2, show=False)
        assert len(results) > 0
        assert results[0].last_run_cfg.repeats == 2

    def test_run_sweep_instance_subsampling_divisions_propagates(self):
        """bn.run() propagates subsampling_divisions to the benchmark result for ParametrizedSweep instances."""
        results = bn.run(SimpleFloat(), subsampling_divisions=3, show=False)
        assert len(results) > 0
        assert results[0].last_run_cfg.subsampling_divisions == 3

    def test_run_sweep_instance_repeats_propagates(self):
        """bn.run() propagates repeats for ParametrizedSweep instances."""
        results = bn.run(SimpleFloat(), subsampling_divisions=2, repeats=2, show=False)
        assert len(results) > 0
        assert results[0].last_run_cfg.repeats == 2

    def test_run_with_explicit_run_cfg(self):
        """bn.run() respects an explicit BenchRunCfg."""
        cfg = bn.BenchRunCfg()
        cfg.repeats = 2
        results = bn.run(example_simple_float, run_cfg=cfg, show=False)
        assert isinstance(results, list)
        assert len(results) > 0

    def test_run_with_save(self):
        """bn.run() with save=True doesn't crash."""
        results = bn.run(example_simple_float, show=False, save=True)
        assert isinstance(results, list)

    def test_run_level_and_subsampling_divisions_conflict_raises(self):
        """bn.run() raises TypeError when both level= and subsampling_divisions= are passed."""
        with pytest.raises(TypeError):
            bn.run(example_simple_float, subsampling_divisions=3, level=4, show=False)

    def test_run_level_and_subsampling_divisions_default_conflict_raises(self):
        """bn.run(subsampling_divisions=2, level=3) raises even when subsampling_divisions equals the default."""
        with pytest.raises(TypeError):
            bn.run(example_simple_float, subsampling_divisions=2, level=3, show=False)

    def test_run_max_level_and_max_subsampling_divisions_conflict_raises(self):
        """bn.run() raises TypeError when both max_level= and max_subsampling_divisions= are passed."""
        with pytest.raises(TypeError):
            bn.run(example_simple_float, max_subsampling_divisions=3, max_level=4, show=False)

    def test_run_progressive_levels(self):
        """bn.run() with max_subsampling_divisions produces results for each subsampling_divisions."""
        results = bn.run(
            example_simple_float, subsampling_divisions=2, max_subsampling_divisions=3, show=False
        )
        assert len(results) == 2  # subsampling_divisions 2 and subsampling_divisions 3

    def test_run_progressive_repeats(self):
        """bn.run() with max_repeats produces results for each repeat count."""
        results = bn.run(example_simple_float, repeats=1, max_repeats=2, show=False)
        assert len(results) == 2  # repeats 1 and repeats 2

    def test_run_progressive_levels_and_repeats(self):
        """bn.run() with both max_subsampling_divisions and max_repeats produces the cross product."""
        results = bn.run(
            example_simple_float,
            subsampling_divisions=2,
            max_subsampling_divisions=3,
            repeats=1,
            max_repeats=2,
            show=False,
        )
        # 2 levels x 2 repeat counts = 4 results
        assert len(results) == 4

    def test_run_default_show_is_true(self):
        """Verify the default for show is True (documented API contract)."""
        import inspect

        sig = inspect.signature(bn.run)
        assert sig.parameters["show"].default

    def test_run_returns_bench_objects(self):
        """bn.run() returns a list of Bench objects with last_run_cfg."""
        results = bn.run(example_simple_float, show=False)
        for r in results:
            assert hasattr(r, "last_run_cfg")
            assert hasattr(r, "report")


class TestShowEnum(unittest.TestCase):
    """Tests for the bool | str ``show`` enum on bn.run() / BenchRunner."""

    def test_normalize_show_aliases(self):
        from bencher.bench_cfg import ShowMode, normalize_show

        assert normalize_show(True) is ShowMode.LIVE
        assert normalize_show(False) is ShowMode.NONE
        assert normalize_show(None) is ShowMode.NONE
        assert normalize_show("static") is ShowMode.HTML
        for mode in ShowMode:
            assert normalize_show(mode) is mode
            assert normalize_show(mode.value) is mode

    def test_normalize_show_rejects_bogus(self):
        from bencher.bench_cfg import normalize_show

        for bad in ("bogus", 2, [], object()):
            with pytest.raises(ValueError, match="show must be one of"):
                normalize_show(bad)

    def test_published_without_publish_raises(self):
        with pytest.raises(ValueError, match="show='published' requires publish=True"):
            bn.run(example_simple_float, show="published", publish=False)

    def test_show_static_opens_browser_and_returns(self):
        """show='static' saves an HTML file, opens the browser, and does not leave a server."""
        with patch("bencher.bench_runner.webbrowser.open") as mock_open:
            results = bn.run(example_simple_float, show="html")

        assert isinstance(results, list)
        assert len(results) > 0
        mock_open.assert_called()
        opened_uri = mock_open.call_args[0][0]
        assert opened_uri.startswith("file://")
        assert opened_uri.endswith(".html")
        assert len(_active_runners) == 0

    def test_show_none_string_equivalent_to_false(self):
        """show='none' behaves like show=False — no server, no browser."""
        with patch("bencher.bench_runner.webbrowser.open") as mock_open:
            results = bn.run(example_simple_float, show="none")
        mock_open.assert_not_called()
        assert isinstance(results, list)


class TestAddRunDeprecation(unittest.TestCase):
    """Tests for the add_run() deprecation warning."""

    def test_add_run_emits_deprecation_warning(self):
        """add_run() emits a DeprecationWarning."""
        bench_runner = bn.BenchRunner("test_deprecation")

        def bench_fn(run_cfg):
            return None

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            bench_runner.add_run(bench_fn)
            deprecation_warnings = [x for x in w if issubclass(x.category, DeprecationWarning)]
            assert len(deprecation_warnings) == 1
            assert "add_run() is deprecated" in str(deprecation_warnings[0].message)

    def test_add_run_still_adds_function(self):
        """add_run() still adds the function despite deprecation."""
        bench_runner = bn.BenchRunner("test_deprecation")

        def bench_fn(run_cfg):
            return None

        with warnings.catch_warnings(record=True):
            warnings.simplefilter("always")
            bench_runner.add_run(bench_fn)
        assert bench_fn in bench_runner.bench_fns

    def test_add_does_not_emit_deprecation_warning(self):
        """add() does NOT emit a DeprecationWarning."""
        bench_runner = bn.BenchRunner("test_no_deprecation")

        def bench_fn(run_cfg):
            return None

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            bench_runner.add(bench_fn)
            deprecation_warnings = [x for x in w if issubclass(x.category, DeprecationWarning)]
            assert len(deprecation_warnings) == 0

    def test_add_returns_self_for_chaining(self):
        """add() returns self for method chaining."""
        bench_runner = bn.BenchRunner("test_chaining")

        def bench_fn(run_cfg):
            return None

        result = bench_runner.add(bench_fn)
        assert result is bench_runner


class TestServerShutdown(unittest.TestCase):
    """Tests for atexit/signal cleanup helpers."""

    def tearDown(self):
        _active_runners.clear()

    def test_shutdown_all_servers_calls_shutdown(self):
        """_shutdown_all_servers drains _active_runners via .shutdown()."""
        mock_runner = MagicMock()
        _active_runners.append(mock_runner)

        _shutdown_all_servers()

        mock_runner.shutdown.assert_called_once()
        assert len(_active_runners) == 0

    def test_shutdown_all_servers_noop_when_empty(self):
        """_shutdown_all_servers is a no-op when there are no active runners."""
        _shutdown_all_servers()  # should not raise
        assert len(_active_runners) == 0

    def test_shutdown_all_servers_handles_multiple_runners(self):
        """_shutdown_all_servers shuts down all runners in LIFO order."""
        runners = [MagicMock() for _ in range(3)]
        _active_runners.extend(runners)

        _shutdown_all_servers()

        for r in runners:
            r.shutdown.assert_called_once()
        assert len(_active_runners) == 0

    def test_shutdown_continues_on_error(self):
        """_shutdown_all_servers keeps going if one runner's shutdown() raises."""
        bad = MagicMock()
        bad.shutdown.side_effect = RuntimeError("boom")
        good = MagicMock()
        _active_runners.extend([good, bad])

        _shutdown_all_servers()

        bad.shutdown.assert_called_once()
        good.shutdown.assert_called_once()
        assert len(_active_runners) == 0

    def test_sigterm_handler_calls_shutdown(self):
        """_sigterm_handler shuts down servers then exits."""
        mock_runner = MagicMock()
        _active_runners.append(mock_runner)

        with pytest.raises(SystemExit) as ctx:
            _sigterm_handler(signal.SIGTERM, None)

        mock_runner.shutdown.assert_called_once()
        assert ctx.value.code == 128 + signal.SIGTERM

    def test_sigterm_handler_chains_previous(self):
        """_sigterm_handler calls the previous handler when it is callable."""
        prev_called = []
        original_prev = _run_mod._prev_sigterm_handler
        _run_mod._prev_sigterm_handler = lambda signum, frame: prev_called.append(signum)
        try:
            _sigterm_handler(signal.SIGTERM, None)
            assert prev_called == [signal.SIGTERM]
        finally:
            _run_mod._prev_sigterm_handler = original_prev

    def test_install_sigterm_handler_is_idempotent(self):
        """_install_sigterm_handler installs once then is a no-op."""
        current = signal.getsignal(signal.SIGTERM)
        _run_mod._sigterm_installed = False
        self.addCleanup(signal.signal, signal.SIGTERM, current)
        self.addCleanup(setattr, _run_mod, "_sigterm_installed", False)
        _install_sigterm_handler()
        assert _run_mod._sigterm_installed
        # Calling again should be a no-op
        _install_sigterm_handler()
        assert _run_mod._sigterm_installed


class TestSamplingContext(unittest.TestCase):
    """Tests for the sampling_context parameter of bn.run()."""

    def test_none_preserves_default_code_path(self):
        """sampling_context=None calls br.run() with the original show value."""
        with patch("bencher.bench_runner.BenchRunner") as mock_runner:
            mock_br = MagicMock()
            mock_br.run.return_value = []
            mock_br.servers = []
            mock_runner.return_value = mock_br

            bn.run(lambda run_cfg: None, show=False, sampling_context=None)

            mock_br.run.assert_called_once()
            call_kwargs = mock_br.run.call_args[1]
            assert not call_kwargs["show"]
            mock_br.show.assert_not_called()

    def test_context_exit_before_show(self):
        """With sampling_context, __exit__ runs before br.show() is invoked."""
        exit_called = False

        @contextlib.contextmanager
        def tracking_ctx():
            nonlocal exit_called
            yield
            exit_called = True

        with patch("bencher.bench_runner.BenchRunner") as mock_runner:
            mock_br = MagicMock()
            mock_br.run.return_value = []
            mock_br.servers = [MagicMock()]  # simulate a running server

            def fake_show(**_kwargs):
                # At the time show() is called, __exit__ must have already run.
                assert exit_called, "__exit__ must run before show()"

            mock_br.show.side_effect = fake_show
            mock_runner.return_value = mock_br

            bn.run(lambda run_cfg: None, show=True, sampling_context=tracking_ctx())

            # br.run() was called with show=False (sampling phase only)
            call_kwargs = mock_br.run.call_args[1]
            assert not call_kwargs["show"]
            mock_br.show.assert_called_once()

    def test_show_false_with_context_no_show_call(self):
        """show=False + sampling_context calls __exit__ but not br.show()."""
        exit_called = False

        @contextlib.contextmanager
        def tracking_ctx():
            nonlocal exit_called
            yield
            exit_called = True

        with patch("bencher.bench_runner.BenchRunner") as mock_runner:
            mock_br = MagicMock()
            mock_br.run.return_value = []
            mock_br.servers = []
            mock_runner.return_value = mock_br

            bn.run(lambda run_cfg: None, show=False, sampling_context=tracking_ctx())

            assert exit_called
            mock_br.show.assert_not_called()

    def test_exception_during_sampling_still_exits_context(self):
        """An exception during sampling still calls __exit__ and skips br.show()."""
        exit_called = False

        @contextlib.contextmanager
        def tracking_ctx():
            nonlocal exit_called
            try:
                yield
            finally:
                exit_called = True

        with patch("bencher.bench_runner.BenchRunner") as mock_runner:
            mock_br = MagicMock()
            mock_br.run.side_effect = RuntimeError("sampling exploded")
            mock_br.servers = []
            mock_runner.return_value = mock_br

            with pytest.raises(RuntimeError):
                bn.run(lambda run_cfg: None, show=True, sampling_context=tracking_ctx())

            assert exit_called
            mock_br.show.assert_not_called()


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize(
    ("optuna", "plotting"),
    [
        (False, True),
        # optuna added to a light install: the optimise step still writes report panes.
        (True, False),
    ],
)
def test_optimise_without_optuna_stops_before_the_first_sample(monkeypatch, optuna, plotting):
    import bencher as bn
    from bencher import optional_deps

    monkeypatch.setattr(optional_deps, "OPTUNA_INSTALLED", optuna)
    monkeypatch.setattr(optional_deps, "PLOTTING_INSTALLED", plotting)
    sampled = []

    class _Cfg(bn.ParametrizedSweep):
        x = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0), samples=2)
        y = bn.ResultFloat()

        def benchmark(self):
            sampled.append(self.x)
            self.y = self.x

    with pytest.raises(optional_deps.FullInstallRequiredError, match="optimise=0"):
        bn.run(_Cfg, optimise=3, show=False, cache_samples=False)
    assert sampled == []


def test_run_says_it_returns_the_benches():
    # bn.run returns what each bench function returns: a Bench, not a BenchCfg.
    import bencher as bn
    from bencher.bench_runner import BenchRunner

    for fn in (bn.run, BenchRunner.run):
        assert "list[Bench]" in str(fn.__annotations__["return"]), fn
        assert "list[Bench]:" in (fn.__doc__ or ""), fn
        assert "BenchCfg]" not in (fn.__doc__ or ""), fn


def test_optimise_without_optuna_closes_the_bench_of_a_sweep_instance(monkeypatch):
    """The early error comes before the try/finally that closes the bench: close it too."""
    import bencher as bn
    from bencher import optional_deps

    monkeypatch.setattr(optional_deps, "OPTUNA_INSTALLED", False)
    closed = []
    real_close = bn.Bench.close

    def _close(self):
        closed.append(self)
        real_close(self)

    monkeypatch.setattr(bn.Bench, "close", _close)

    class _Cfg(bn.ParametrizedSweep):
        x = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0), samples=2)
        y = bn.ResultFloat()

        def benchmark(self):
            self.y = self.x

    with pytest.raises(optional_deps.FullInstallRequiredError):
        bn.run(_Cfg(), optimise=3, show=False, cache_samples=False)
    assert len(closed) == 1


class _MinimizeX(bn.ParametrizedSweep):
    """Module level, so the sample cache can pickle it."""

    x = bn.FloatSweep(default=0.0, bounds=(0.0, 1.0), samples=2)
    y = bn.ResultFloat(direction=bn.OptDir.minimize)

    def benchmark(self):
        self.y = self.x


def test_optimise_plots_every_result_when_render_warnings_are_errors(monkeypatch):
    """Under `-W error` a failed optuna plot still raises, but only after every result's turn."""
    import bencher as bn
    from bencher.results.bench_result import BenchResult
    from bencher.results.render_failure import RenderFailedWarning

    benches = []

    def _two_sweeps(run_cfg=None):
        bench = _MinimizeX().to_bench(run_cfg)
        bench.plot_sweep("first")
        bench.plot_sweep("second")
        benches.append(bench)
        return bench

    calls = []

    def _failing_optuna_plots(self, *_args, **_kwargs):
        calls.append(self)
        raise RuntimeError("synthetic optuna plot failure")

    monkeypatch.setattr(BenchResult, "to_optuna_plots", _failing_optuna_plots)
    with (
        warnings.catch_warnings(action="error", category=RenderFailedWarning),
        pytest.raises(RenderFailedWarning, match="synthetic optuna plot failure"),
    ):
        bn.run(_two_sweeps, optimise=2, show=False, cache_samples=False)
    assert len(benches[0].results) >= 2
    assert calls == benches[0].results, "every result must still get its optuna plots"


def test_optimise_keeps_the_good_optuna_plots_of_a_result_when_render_warnings_are_errors(
    monkeypatch,
):
    """A failed plot inside to_optuna_plots must not cost the result its other plots."""
    import optuna.visualization

    import bencher as bn
    from bencher.results.bench_result import BenchResult
    from bencher.results.render_failure import RenderFailedWarning

    def _one_sweep(run_cfg=None):
        bench = _MinimizeX().to_bench(run_cfg)
        bench.plot_sweep("only")
        return bench

    def _failing_history(*_args, **_kwargs):
        raise ValueError("synthetic history failure")

    raised = []
    real_optuna_plots = BenchResult.to_optuna_plots

    def _spy_optuna_plots(self, *args, **kwargs):
        try:
            return real_optuna_plots(self, *args, **kwargs)
        except BaseException as exc:
            raised.append(exc)
            raise

    monkeypatch.setattr(optuna.visualization, "plot_optimization_history", _failing_history)
    monkeypatch.setattr(BenchResult, "to_optuna_plots", _spy_optuna_plots)
    with (
        warnings.catch_warnings(action="error", category=RenderFailedWarning),
        pytest.raises(RenderFailedWarning, match="synthetic history failure"),
    ):
        bn.run(_one_sweep, optimise=2, show=False, cache_samples=False)
    assert raised == [], "to_optuna_plots must return its plots and hold the failure"
