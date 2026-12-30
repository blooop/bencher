"""The sample cache is opened by a run and handed to the code that uses it."""

import pytest

import bencher as bn
from bencher.job import FutureCache


class DoubleSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1])
    out = bn.ResultFloat()

    def benchmark(self):
        self.out = self.x * 2


class MinimiseSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1])
    out = bn.ResultFloat(direction=bn.OptDir.minimize)

    def benchmark(self):
        self.out = self.x * 2


class OwnCacheBench(bn.Bench):
    """A Bench that builds its own sample cache, as the init_sample_cache signature allows."""

    def init_sample_cache(self, run_cfg: bn.BenchRunCfg) -> FutureCache:
        self.own_cache = FutureCache(cache_samples=False, cache_name="sample_cache", tag_index=True)
        return self.own_cache


def test_clear_call_counts_before_any_run_is_a_no_op(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    bench = bn.Bench("no_run_yet", DoubleSweep())
    assert bench.sample_cache is None
    bench.clear_call_counts()


def test_computing_samples_with_no_cache_open_names_the_cause(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    bench = bn.Bench("no_cache", DoubleSweep())
    assert bench.sample_cache is None
    with pytest.raises(RuntimeError, match="no sample cache is open"):
        bench.calculate_benchmark_results(
            bn.BenchCfg(), "now", "hash", bn.BenchRunCfg(auto_plot=False)
        )


def test_a_sweep_closes_the_cache_it_opened_and_counts_its_samples(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    closed: list[FutureCache] = []
    real_close = FutureCache.close

    def recording_close(self: FutureCache) -> None:
        closed.append(self)
        real_close(self)

    monkeypatch.setattr(FutureCache, "close", recording_close)
    run_cfg = bn.BenchRunCfg(cache_samples=True, auto_plot=False, subsampling_divisions=3)
    bench = bn.Bench("sweep", DoubleSweep(), run_cfg=run_cfg)
    res = bench.plot_sweep(input_vars=["x"], result_vars=["out"])
    assert res.n_attempted == 3
    opened = bench.sample_cache
    assert opened is not None
    assert closed
    assert closed[-1] is opened
    assert opened.worker_fn_call_count == 3
    bench.clear_call_counts()
    assert opened.worker_fn_call_count == 0
    assert opened.worker_wrapper_call_count == 0
    res = bench.plot_sweep(input_vars=["x"], result_vars=["out"])
    assert res.n_attempted == 0


def test_a_sweep_uses_the_cache_that_an_overridden_init_sample_cache_returns(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(auto_plot=False, subsampling_divisions=2)
    bench = OwnCacheBench("own_cache", DoubleSweep(), run_cfg=run_cfg)
    res = bench.plot_sweep(input_vars=["x"], result_vars=["out"])
    assert res.n_attempted == 2
    assert bench.sample_cache is bench.own_cache


def test_optimize_keeps_the_cache_that_an_overridden_init_sample_cache_returns(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(auto_plot=False, subsampling_divisions=2)
    bench = OwnCacheBench("own_cache_opt", MinimiseSweep(), run_cfg=run_cfg)
    bench.plot_sweep(input_vars=["x"], result_vars=["out"])
    first_cache = bench.own_cache
    result = bench.optimize(n_trials=2, warm_start=False, plot=False)
    assert result is not None
    assert bench.own_cache is not first_cache
    assert bench.sample_cache is bench.own_cache
