"""clear_all() between two sweeps on one live Bench: the next sweep runs and recomputes."""

import pytest

import bencher as bn
from bencher.cache_management import clear_all


class DoubleSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=3)
    out = bn.ResultFloat()

    def benchmark(self):
        self.out = self.x * 2


# cache_size set: the sweep also closes the old sample cache before it opens a new one.
@pytest.mark.parametrize("cache_size", [None, 100])
def test_sweep_after_clear_all_on_a_live_bench_recomputes(
    tmp_path, monkeypatch, cache_size
) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(
        cache_samples=True, cache_results=True, auto_plot=False, cache_size=cache_size
    )
    bench = DoubleSweep().to_bench(run_cfg)

    first = bench.plot_sweep("clear_all_live")
    assert bench.sample_cache.worker_fn_call_count == 3

    clear_all()
    assert not (tmp_path / "cachedir").exists()

    # The Bench still holds the sample cache of the first sweep. Its database
    # file is gone, so the second sweep must open a new one, not fail on the old one.
    second = bench.plot_sweep("clear_all_live")
    # A new sample cache, and every sample computed again, none read from a cache.
    assert bench.sample_cache.worker_fn_call_count == 3
    assert bench.sample_cache.worker_cache_call_count == 0
    assert second.ds["out"].values.tolist() == first.ds["out"].values.tolist()
    assert (tmp_path / "cachedir" / "sample_cache").is_dir()


class _SpyExecutor:
    def __init__(self) -> None:
        self.shut_down = False

    def shutdown(self) -> None:
        self.shut_down = True


def test_sweep_after_clear_all_shuts_down_the_old_executor(tmp_path, monkeypatch) -> None:
    """A failed sweep can leave the sample cache's executor running; the next sweep stops it."""
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(cache_samples=True, auto_plot=False)
    bench = DoubleSweep().to_bench(run_cfg)
    bench.plot_sweep("clear_all_executor")

    old_cache = bench.sample_cache
    spy = _SpyExecutor()
    old_cache.executor = spy
    clear_all()

    bench.plot_sweep("clear_all_executor")
    assert spy.shut_down
    assert old_cache.executor is None
    assert bench.sample_cache is not old_cache
