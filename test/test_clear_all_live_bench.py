"""clear_all() between two sweeps on one live Bench: the next sweep runs and recomputes."""

import gc
import warnings
from pathlib import Path

import pytest

import bencher as bn
from bencher.cache_management import clear_all
from bencher.job import FutureCache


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


def test_close_after_clear_all_does_not_open_the_deleted_database(tmp_path, monkeypatch) -> None:
    """close() on a cache whose directory clear_all() deleted closes it and reads nothing."""
    monkeypatch.chdir(tmp_path)
    cache = FutureCache(cache_name="closed_after_clear")
    # An empty diskcache Cache is falsy; a truthiness check would read its length.
    assert len(cache.cache) == 0
    # As after a sweep: run_sweep closes the connection, so a read must reconnect.
    cache.close_db()
    clear_all()
    assert cache.database_missing()

    cache.close()
    assert getattr(cache.cache._local, "con", None) is None
    assert cache.executor is None
    assert not (tmp_path / "cachedir").exists()


FAIL_MARKER = "fail_the_benchmark"


class FailThenPassSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=3)
    out = bn.ResultFloat()

    def benchmark(self):
        # A file in the working directory, so a worker process sees it too.
        if Path(FAIL_MARKER).exists():
            raise RuntimeError("benchmark failed")
        self.out = self.x * 2


def _sample_cache_is_open(bench: bn.Bench) -> bool:
    cache = bench.sample_cache
    if cache is None or cache.cache is None:
        return False
    return getattr(cache.cache._local, "con", None) is not None


# Both sample-cache close paths on one Bench: run_sweep closes the connection of a
# sweep that raised (its executor stays live), and the next sweep replaces the
# cache that clear_all() deleted.
@pytest.mark.parametrize("executor", [bn.Executors.SERIAL, bn.Executors.MULTIPROCESSING])
@pytest.mark.parametrize("cache_size", [None, 100])
def test_failed_sweep_then_clear_all_then_a_good_sweep_recomputes(
    tmp_path, monkeypatch, cache_size, executor
) -> None:
    monkeypatch.chdir(tmp_path)
    run_cfg = bn.BenchRunCfg(
        cache_samples=True,
        cache_results=True,
        auto_plot=False,
        cache_size=cache_size,
        executor=executor,
    )
    # Collect what earlier tests left first: a connection they did not close would
    # otherwise warn inside the block below and count as a leak of this test.
    gc.collect()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        (tmp_path / FAIL_MARKER).touch()
        bench = FailThenPassSweep().to_bench(run_cfg)
        with pytest.raises(RuntimeError, match="benchmark failed"):
            bench.plot_sweep("fail_clear_pass")
        assert not _sample_cache_is_open(bench)
        old_cache = bench.sample_cache

        clear_all()
        (tmp_path / FAIL_MARKER).unlink()
        res = bench.plot_sweep("fail_clear_pass")

        assert bench.sample_cache is not old_cache
        assert old_cache.executor is None
        assert bench.sample_cache.worker_fn_call_count == 3
        assert bench.sample_cache.worker_cache_call_count == 0
        assert res.ds["out"].values.ravel().tolist() == [0.0, 1.0, 2.0]
        assert not _sample_cache_is_open(bench)

        bench.sample_cache.close()
        del bench, res, old_cache
        gc.collect()
    assert [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)] == []
