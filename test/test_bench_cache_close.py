"""A sweep closes the result-collector caches it opened, and the next sweep reopens them."""

import gc
import warnings

import pytest

import bencher as bn


class CloseSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=3)
    out = bn.ResultFloat()

    def benchmark(self):
        self.out = self.x * 2


class FailingSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=2)
    out = bn.ResultFloat()

    def benchmark(self):
        raise RuntimeError("benchmark failed")


def _resource_warnings(caught: list[warnings.WarningMessage]) -> list[str]:
    return [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)]


def test_two_sweeps_on_one_bench_leave_no_open_database(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(cache_results=True, auto_plot=False)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        bench = CloseSweep().to_bench(run_cfg)
        first = bench.plot_sweep("close_twice")
        assert bench._collector._benchmark_cache is None
        assert bench._collector._history_cache is None

        # The second sweep on the same Bench reopens the cache and reads the first result.
        second = bench.plot_sweep("close_twice")
        assert bench._collector._benchmark_cache is None
        assert second.ds["out"].values.tolist() == first.ds["out"].values.tolist()

        del bench, first, second
        gc.collect()
    assert _resource_warnings(caught) == []


def test_failed_sweep_closes_collector_caches(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    bench = FailingSweep().to_bench(bn.BenchRunCfg(cache_results=True, auto_plot=False))
    with pytest.raises(RuntimeError, match="benchmark failed"):
        bench.plot_sweep("close_on_error")
    assert bench._collector._benchmark_cache is None
    assert bench._collector._history_cache is None


def test_over_time_sweeps_close_the_history_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(over_time=True, auto_plot=False)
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
    bench = FlakySweep().to_bench(bn.BenchRunCfg(cache_samples=True, auto_plot=False))

    def _raise() -> None:
        raise OSError("collector close failed")

    monkeypatch.setattr(bench._collector, "close_caches", _raise)
    with pytest.raises(OSError, match="collector close failed"):
        bench.plot_sweep("sample_close_after_collector_error")
    assert not _sample_cache_is_open(bench)
