"""clear_all() between two sweeps on one live Bench: the next sweep runs and recomputes."""

import pytest

import bencher as bn
from bencher.cache_management import clear_all


class CountingSweep(bn.ParametrizedSweep):
    x = bn.FloatSweep(default=0, bounds=[0, 1], samples=3)
    out = bn.ResultFloat()

    calls = 0

    def benchmark(self):
        CountingSweep.calls += 1
        self.out = self.x * 2


# cache_size set: the sweep also closes the old sample cache before it opens a new one.
@pytest.mark.parametrize("cache_size", [None, 100])
def test_sweep_after_clear_all_on_a_live_bench_recomputes(
    tmp_path, monkeypatch, cache_size
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(CountingSweep, "calls", 0)
    run_cfg = bn.BenchRunCfg(
        cache_samples=True, cache_results=True, auto_plot=False, cache_size=cache_size
    )
    bench = CountingSweep().to_bench(run_cfg)

    first = bench.plot_sweep("clear_all_live")
    assert CountingSweep.calls == 3

    clear_all()
    assert not (tmp_path / "cachedir").exists()

    # The Bench still holds the sample cache of the first sweep. Its database
    # file is gone, so the second sweep must open a new one, not fail on the old one.
    second = bench.plot_sweep("clear_all_live")
    assert CountingSweep.calls == 6
    assert second.ds["out"].values.tolist() == first.ds["out"].values.tolist()
    assert (tmp_path / "cachedir" / "sample_cache").is_dir()
