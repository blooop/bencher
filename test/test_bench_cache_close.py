"""A sweep closes the result-collector caches it opened, and the next sweep reopens them."""

import gc
import warnings
import weakref

import pytest

import bencher as bn
from bencher.result_collector import ResultCollector


class CloseSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1])
    out = bn.ResultFloat()

    def benchmark(self):
        self.out = self.x * 2


class FailingSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1])
    out = bn.ResultFloat()

    def benchmark(self):
        raise RuntimeError("benchmark failed")


def _resource_warnings(caught: list[warnings.WarningMessage]) -> list[str]:
    return [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)]


def test_two_sweeps_on_one_bench_leave_no_open_database(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(cache_results=True, auto_plot=False, subsampling_divisions=3)
    # Count benchmark calls from the outside, so the benchmark itself stays pure.
    calls = []
    real_benchmark = CloseSweep.benchmark

    def _counting_benchmark(self):
        calls.append(self.x)
        real_benchmark(self)

    monkeypatch.setattr(CloseSweep, "benchmark", _counting_benchmark)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        bench = CloseSweep().to_bench(run_cfg)
        first = bench.plot_sweep("close_twice")
        assert bench._collector._benchmark_cache is None
        assert len(calls) == 3

        # The second sweep on the same Bench reopens the cache and reads the first
        # result: the benchmark does not run again.
        second = bench.plot_sweep("close_twice")
        assert bench._collector._benchmark_cache is None
        assert len(calls) == 3
        assert second.ds["out"].values.tolist() == first.ds["out"].values.tolist()

        del bench, first, second
        gc.collect()
    assert _resource_warnings(caught) == []


def test_failed_sweep_closes_collector_caches(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(cache_results=True, auto_plot=False, subsampling_divisions=2)
    bench = FailingSweep().to_bench(run_cfg)
    with pytest.raises(RuntimeError, match="benchmark failed"):
        bench.plot_sweep("close_on_error")
    assert bench._collector._benchmark_cache is None


def test_sweep_that_fails_after_history_load_closes_the_history_cache(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(over_time=True, auto_plot=False, subsampling_divisions=2)
    bench = CloseSweep().to_bench(run_cfg)
    opened = []
    closed = []
    real_get_history_cache = bench._collector.get_history_cache

    def _get_history_cache():
        cache = real_get_history_cache()
        if cache not in opened:
            opened.append(cache)
            real_close = cache.close

            def _close():
                closed.append(cache)
                real_close()

            cache.close = _close
        return cache

    def _fail_after_history(*_args, **_kwargs):
        raise RuntimeError("failed after history load")

    monkeypatch.setattr(bench._collector, "get_history_cache", _get_history_cache)
    # report_results runs after load_history_cache, so the history cache is open here.
    monkeypatch.setattr(bench, "report_results", _fail_after_history)
    with pytest.raises(RuntimeError, match="failed after history load"):
        bench.plot_sweep("close_history_on_error")
    assert opened, "the sweep must open the history cache before it fails"
    assert closed == opened, "the sweep must close the history cache it opened"
    assert bench._collector._history_cache is None


def test_over_time_sweeps_close_the_history_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(over_time=True, auto_plot=False, subsampling_divisions=3)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        bench = CloseSweep().to_bench(run_cfg)
        bench.plot_sweep("close_history")
        assert bench._collector._history_cache is None

        # The second sweep reopens the history cache and appends to the first event.
        second = bench.plot_sweep("close_history")
        assert bench._collector._history_cache is None
        assert second.ds.sizes["over_time"] == 2

        del bench, second
        gc.collect()
    assert _resource_warnings(caught) == []


class FlakySweep(bn.ParametrizedSweep):
    """Raises; a test swaps in ``_double_x`` so one Bench can run a failed sweep and then a good one."""

    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=2)
    out = bn.ResultFloat()

    def benchmark(self):
        raise RuntimeError("benchmark failed")


def _double_x(self) -> None:
    self.out = self.x * 2


def _sample_cache_is_open(bench: bn.Bench) -> bool:
    cache = bench.sample_cache
    if cache is None or cache.cache is None:
        return False
    return getattr(cache.cache._local, "con", None) is not None


def test_failed_sweep_closes_the_sample_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(cache_samples=True, auto_plot=False)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        bench = FlakySweep().to_bench(run_cfg)
        with pytest.raises(RuntimeError, match="benchmark failed"):
            bench.plot_sweep("sample_close_on_error")
        assert not _sample_cache_is_open(bench)

        # The next sweep on the same Bench opens the sample cache again and runs.
        monkeypatch.setattr(FlakySweep, "benchmark", _double_x)
        res = bench.plot_sweep("sample_close_on_error")
        assert res.ds["out"].values.ravel().tolist() == [0.0, 2.0]
        assert not _sample_cache_is_open(bench)

        del bench, res
        gc.collect()
    assert _resource_warnings(caught) == []


def test_sample_cache_closes_when_a_collector_cache_close_raises(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    # Collect connections that earlier tests left open, so only this test's count.
    gc.collect()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        bench = FlakySweep().to_bench(bn.BenchRunCfg(cache_samples=True, auto_plot=False))
        # A weak reference, so that only the bench keeps the collector alive.
        collector_ref = weakref.ref(bench._collector)

        def _close_then_raise() -> None:
            # Close the real caches first, so the fake failure leaves no open
            # connection for garbage collection to report in a later test.
            ResultCollector.close_caches(collector_ref())
            raise OSError("collector close failed")

        # The context undoes the patch before the check below; otherwise the patch
        # keeps the collector alive and a leak shows only after this test.
        with monkeypatch.context() as patch:
            patch.setattr(bench._collector, "close_caches", _close_then_raise)
            with pytest.raises(OSError, match="collector close failed"):
                bench.plot_sweep("sample_close_after_collector_error")
            assert not _sample_cache_is_open(bench)

        del bench
        gc.collect()
    assert _resource_warnings(caught) == []


def _diskcache_is_open(cache) -> bool:
    return getattr(cache._local, "con", None) is not None


def test_close_caches_closes_the_history_cache_when_the_benchmark_cache_close_raises(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    collector = ResultCollector()
    benchmark_cache = collector.get_benchmark_cache()
    history_cache = collector.get_history_cache()
    benchmark_cache.check()  # open the sqlite connection of each cache
    history_cache.check()
    real_close = benchmark_cache.close

    def _close_then_raise() -> None:
        real_close()
        raise OSError("benchmark cache close failed")

    monkeypatch.setattr(benchmark_cache, "close", _close_then_raise)
    with pytest.raises(OSError, match="benchmark cache close failed"):
        collector.close_caches()
    assert not _diskcache_is_open(history_cache)
    assert collector._history_cache is None


def test_close_caches_keeps_a_cache_whose_close_failed_so_a_later_call_retries(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    collector = ResultCollector()
    benchmark_cache = collector.get_benchmark_cache()
    benchmark_cache.check()  # open the sqlite connection

    def _raise() -> None:
        raise OSError("benchmark cache close failed")

    monkeypatch.setattr(benchmark_cache, "close", _raise)
    try:
        with pytest.raises(OSError, match="benchmark cache close failed"):
            collector.close_caches()
        assert collector._benchmark_cache is benchmark_cache
    finally:
        monkeypatch.undo()
    collector.close_caches()
    assert not _diskcache_is_open(benchmark_cache)
    assert collector._benchmark_cache is None


def test_bench_close_closes_the_collector_caches_when_the_sample_cache_close_raises(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    bench = CloseSweep().to_bench(bn.BenchRunCfg(auto_plot=False))
    benchmark_cache = bench._collector.get_benchmark_cache()
    history_cache = bench._collector.get_history_cache()
    benchmark_cache.check()  # open the sqlite connection of each cache
    history_cache.check()

    def _raise() -> None:
        raise OSError("sample cache close failed")

    monkeypatch.setattr(bench._executor, "close_cache", _raise)
    with pytest.raises(OSError, match="sample cache close failed"):
        bench.close()
    assert not _diskcache_is_open(benchmark_cache)
    assert not _diskcache_is_open(history_cache)
    assert bench._collector._benchmark_cache is None
    assert bench._collector._history_cache is None


def test_bench_close_raises_the_first_error_when_both_closes_raise(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    bench = CloseSweep().to_bench(bn.BenchRunCfg(auto_plot=False))

    def _raise_sample() -> None:
        raise OSError("sample cache close failed")

    def _raise_collector() -> None:
        raise OSError("collector close failed")

    monkeypatch.setattr(bench._executor, "close_cache", _raise_sample)
    monkeypatch.setattr(bench._collector, "close_caches", _raise_collector)
    with pytest.raises(OSError, match="sample cache close failed") as raised:
        bench.close()
    assert any("collector close failed" in note for note in raised.value.__notes__)


class FlakyObjective(bn.ParametrizedSweep):
    """An optimize target that raises; a test swaps in ``_minimize_x`` to make it pass."""

    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=2)
    out = bn.ResultFloat(direction=bn.OptDir.minimize)

    def benchmark(self):
        raise RuntimeError("objective failed")


def _minimize_x(self) -> None:
    self.out = self.x


class NoDirection(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=2)
    out = bn.ResultFloat(direction=bn.OptDir.none)

    def benchmark(self):
        self.out = self.x


def test_failed_optimize_closes_the_sample_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(cache_samples=True, auto_plot=False)
    # Collect connections that tests in other files leave open, so only this
    # test's connections count.
    gc.collect()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        bench = FlakyObjective().to_bench(run_cfg)
        with pytest.raises(RuntimeError, match="objective failed"):
            bench.optimize(n_trials=2, plot=False)
        assert not _sample_cache_is_open(bench)

        # The next optimize on the same Bench opens the sample cache again and runs.
        monkeypatch.setattr(FlakyObjective, "benchmark", _minimize_x)
        res = bench.optimize(n_trials=2, plot=False)
        assert res is not None
        assert len(res.study.trials) >= 2
        assert not _sample_cache_is_open(bench)

        del bench, res
        gc.collect()
    assert _resource_warnings(caught) == []


def test_optimize_without_a_direction_closes_the_sample_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    bench = NoDirection().to_bench(bn.BenchRunCfg(cache_samples=True, auto_plot=False))
    assert bench.optimize(n_trials=2, plot=False) is None
    assert not _sample_cache_is_open(bench)
